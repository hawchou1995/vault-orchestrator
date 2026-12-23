#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pi_sync.py — 把索引队列接到 vault_embed 客户端（唯一推荐入口）。

为什么不直接跑 vault_index_sync.py：
  队列本身只依赖后端暴露 reindex_paths() / index_all() / SchemaMismatch；
  vault_embed.py 是「一文件一向量」的客户端，只提供 connect / iter_docs /
  embed_batch / doc_id / to_blob，没有这两个方法。直接跑队列的 sync 会空转或报
  「后端缺少 reindex_paths」，所以生产入口固定为 pi_sync.py：它把客户端包成
  适配器注入队列，队列的锁、预算、脏队列、日志逻辑全部照旧。

客户端契约（vault_embed.py 需提供，缺项会明确报错而不是静默跳过）：
  VAULT, DB, EXCLUDE_DIRS, EXCLUDE_PREFIX, CHUNK_CHARS, EMBED_BATCH,
  connect(), doc_id(), iter_docs(), embed_batch(), to_blob()

文档键约定：
  相对文档键统一成「知识库内相对 POSIX 路径」（正斜线）。客户端 iter_docs()
  用正斜线还是反斜线都行，入库前一律归一；库里旧行（旧客户端留下的反斜线写法）
  用同一把尺子比对，所以不会重复建行、不会把旧行误判成孤儿。需要更新时按旧行
  id 删除、再用统一键重写，id 也由统一键算得，旧客户端仍能匹配到同一篇。

环境变量：
  VAULT_ROOT       知识库根目录（也可用 --vault 传入，二者必须与 VAULT_DB 成对）
  VAULT_DB         索引库文件（必填；不得位于知识库内部）
  VAULT_EMBED_DIR  vault_embed.py 所在目录（默认为本脚本所在目录）
  VAULT_SYNC_HOME  队列根目录（默认取索引库同级的 vault-sync 目录）

用法（与队列的三个子命令一致）：
  python pi_sync.py mark  <知识库内相对路径>...
  python pi_sync.py touch <路径>...
  python pi_sync.py sync  [--budget 45] [--targeted] [--quiet]
  python pi_sync.py status

安全设计：
  * 不清孤儿：全库扫描只统计「库里存在、磁盘已无」的行数，从不删除。
  * 并发保护：写库前比对 mtime；文件在读取后被改动则抛错并保留队列。
  * 队列按「知识库根 + 索引库」哈希分隔，换库不会串队列。
  * 误指旧库防护：选了另一个知识库却复用同一索引库时直接拒绝。
"""
import argparse
import hashlib
import importlib.util
import os
import sys
import time
from contextlib import closing
from pathlib import Path

import vault_index_sync as queue


class IndexFailure(Exception):
    """索引写入失败：路径缺失、文件被改动、库里已是更新版本等。"""


class SchemaMismatch(IndexFailure):
    """索引结构需人工升级。本适配器不主动抛出，保留给其它后端实现。"""


_SCHEMA_MISMATCH = SchemaMismatch


def _inside(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


SEP = chr(92)


def canon(rel):
    """把相对文档键归一成 POSIX 写法：正斜线、去掉空段与当前目录段。"""
    parts = [p for p in str(rel).replace(SEP, "/").split("/") if p not in ("", ".")]
    return "/".join(parts)


class PIIndex:
    """把 vault_embed 客户端包装成队列需要的后端适配器。"""

    SchemaMismatch = _SCHEMA_MISMATCH   # 队列按此名探测「结构不匹配」信号
    _backend = {"mode": "sqlite-vec (one vector per file)"}

    def __init__(self, client, root):
        self.api = client
        self.root = Path(root)
        self.VAULT = str(self.root)
        self.error = None

    # --- 队列在 mark 阶段会调用它过滤路径 ---
    def is_excluded(self, p):
        try:
            rel = Path(p).resolve().relative_to(self.root)
        except (ValueError, OSError):
            return True
        prefix = getattr(self.api, "EXCLUDE_PREFIX", ("_", "."))
        dirs = set(getattr(self.api, "EXCLUDE_DIRS", ()))
        if rel.suffix.lower() != ".md" or rel.name.startswith("."):
            return True
        if len(rel.parts) > 1 and rel.parts[0].startswith(tuple(prefix)):
            return True
        return any(part in dirs or "Archive" in part for part in rel.parts[:-1])

    def update(self, paths=None, budget=None):
        api = self.api
        deadline = time.monotonic() + budget if budget is not None else None
        # 文档键统一成知识库内相对 POSIX 路径；客户端用哪种分隔符都在这里归一
        docs = {}
        for rel, p, mt in api.iter_docs(self.VAULT):
            if not self.is_excluded(p):
                docs[canon(rel)] = (p, mt)
        stats = dict(scanned=len(docs), docs=0, ok=0, chunks=0, embedded=0,
                     reused=0, skipped=0, orphans=0, missing=0, failed=0, aborted=False)
        with closing(api.connect()) as db:
            # 库里旧行也按同一把尺子归一：旧客户端的反斜线写法与本客户端的正斜线键
            # 指向同一篇，既不会重复建行，也不会被算成孤儿
            current = {}
            for key, p, mt in db.execute("SELECT id, path, updated FROM doc_vec"):
                current[canon(p)] = (key, p, float(mt))
            if paths is None:
                # 只统计孤儿，不删除（清孤儿必须人工决定）
                stats["orphans"] = len(current.keys() - docs.keys())
                todo = [k for k, (_p, mt) in docs.items()
                        if k not in current or mt != current[k][2]]
                stats["skipped"] = len(docs) - len(todo)
            else:
                todo = list(dict.fromkeys(canon(p) for p in paths))
                absent = [p for p in todo if p not in docs]
                if absent:
                    raise IndexFailure("队列里的路径已不存在或被排除，未做任何删除："
                                       + repr(absent[:3]))
            batch_size = int(getattr(api, "EMBED_BATCH", 16))
            chunk_chars = int(getattr(api, "CHUNK_CHARS", 2000))
            for i in range(0, len(todo), batch_size):
                if deadline is not None and time.monotonic() >= deadline:
                    stats["aborted"] = True
                    break
                batch = todo[i:i + batch_size]
                texts = []
                for rel in batch:
                    with open(docs[rel][0], encoding="utf-8-sig") as fh:
                        texts.append(fh.read(chunk_chars) or rel)
                vectors = api.embed_batch(texts)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for rel, vector in zip(batch, vectors):
                        file, mt = docs[rel]
                        if os.path.getmtime(file) != mt:
                            raise IndexFailure("文件在读取后被改动，请重试：" + rel)
                        prev = current.get(rel)
                        if prev and prev[2] > mt:
                            raise IndexFailure("库里已是更新的版本，请人工核对：" + rel)
                        if prev:
                            # 旧行可能是反斜线键、id 也由它算得：按 id 删除后统一重写，
                            # 行数不变，也不会留下两种写法各一行
                            db.execute("DELETE FROM doc_vec WHERE id=?", (prev[0],))
                        doc_id = api.doc_id(rel)
                        db.execute(
                            "INSERT INTO doc_vec(id,path,updated,embedding) VALUES (?,?,?,?)",
                            (doc_id, rel, repr(mt), api.to_blob(vector)))
                        current[rel] = (doc_id, rel, mt)
                stats["docs"] += len(batch)
        stats["chunks"] = stats["embedded"] = stats["ok"] = stats["docs"]
        return stats

    def guarded(self, **kwargs):
        try:
            return self.update(**kwargs)
        except Exception as exc:
            self.error = str(exc)
            raise

    def reindex_paths(self, dirty, quiet=True):
        return self.guarded(paths=dirty)

    def index_all(self, reset=False, budget=45, quiet=True):
        if reset:
            raise IndexFailure("不支持重建索引（reset）")
        return self.guarded(budget=budget)


def load_client():
    raw = (os.environ.get("VAULT_EMBED_DIR") or "").strip()
    folder = Path(raw).resolve() if raw else Path(__file__).resolve().parent
    location = folder / "vault_embed.py"
    if not location.is_file():
        raise SystemExit("找不到 vault_embed.py：请把它与 pi_sync.py 放在同一目录，"
                         "或用环境变量 VAULT_EMBED_DIR 指向它所在目录。")
    spec = importlib.util.spec_from_file_location("pi_vault_client", str(location))
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    return api


def main():
    if len(sys.argv) < 2 or "-h" in sys.argv or "--help" in sys.argv:
        return queue.main()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--vault", default=None)
    args, _ = parser.parse_known_args()

    raw_root = (args.vault or os.environ.get("VAULT_ROOT") or "").strip()
    raw_db = (os.environ.get("VAULT_DB") or "").strip()
    if not raw_root:
        parser.error("需要 --vault 或环境变量 VAULT_ROOT")
    if not raw_db:
        parser.error("需要环境变量 VAULT_DB：索引库必须与知识库根目录成对指定")
    root = Path(raw_root).resolve()
    db = Path(raw_db).resolve()
    if not root.is_dir():
        parser.error("知识库根目录不存在或不是目录")
    if _inside(db, root):
        parser.error("VAULT_DB 不能放在知识库内部（否则会被同步或误当页面处理）")

    api = load_client()
    for name in ("connect", "iter_docs", "embed_batch", "doc_id", "to_blob"):
        if not hasattr(api, name):
            parser.error("vault_embed.py 缺少契约项: %s" % name)

    client_vault = getattr(api, "VAULT", None)
    client_db = getattr(api, "DB", None)
    if client_vault and client_db:
        same_vault = Path(str(client_vault)).resolve() == root
        same_db = Path(str(client_db)).resolve() == db
        if not same_vault and same_db:
            parser.error("选择了另一个知识库却复用同一索引库：必须给出独立的 VAULT_DB，"
                         "避免把旧库的行当成新库的结果")

    key = hashlib.sha256((str(root) + "\n" + str(db)).encode()).hexdigest()[:16]
    home = (os.environ.get("VAULT_SYNC_HOME") or "").strip()
    cache = (Path(home).resolve() if home else db.parent / "vault-sync") / key
    queue.configure(cache)

    api.VAULT = str(root)
    if hasattr(api, "DB"):
        api.DB = str(db)
    adapter = PIIndex(api, root)
    queue._VEMOD = adapter
    queue._VAULT_OVERRIDE = root

    rc = queue.main()
    if adapter.error:
        print("索引更新失败：%s" % adapter.error, file=sys.stderr)
        return 1
    return rc or 0


if __name__ == "__main__":
    sys.exit(main())
