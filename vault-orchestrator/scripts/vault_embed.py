#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vault_embed.py — Markdown 语义索引客户端（单文件 SQLite + sqlite-vec）

库结构（与既有库同构，改了就与调用方不兼容）
--------------------------------------------
    create virtual table doc_vec using vec0(
        id text primary key, path text, updated text, embedding float[1024])
  · id        = sha1(相对路径) 的 40 位十六进制
  · path      = 相对库根的 posix 路径（正斜杠；跨平台与跨设备都可移植）
  · updated   = 文件 mtime 的 epoch 秒，存字符串
  · embedding = 1024 维 float32（末位 token 池化 + L2 归一化，与 embed_server.py 同口径）

对外契约（调用方按模块属性使用，改名即破坏互通）
------------------------------------------------
    VAULT  DB  EMBED_BATCH  EXCLUDE_PREFIX  EXCLUDE_DIRS  CHUNK_CHARS  EMBED_URL  DIM
    load_vec(con)  connect()  iter_docs(root)  read_text(path)
    embed_batch(texts)  to_blob(vec)  doc_id(rel)

命令行
------
    vault_embed.py index [--dry-run] [--force] [--prune-orphans]
    vault_embed.py query "<文本>" [--top N]
    vault_embed.py stats

口径
----
  · 只索引 .md；默认排除 00-Inbox / 00-raw / *Archive* / 09-Archive / 99-Archive 等目录
  · 顶层以 `_` 或 `.` 开头的目录整棵跳过（`_output` / `_projects` / `.obsidian` 这类非知识通道）
  · 增量：仅当文件 mtime 比库中 updated 新过 0.5 s 才重嵌；--force 全量
  · **孤儿默认不删**：库里 path 磁盘上已不存在时只统计并提示，需显式 --prune-orphans 才清理
  · 位置全部来自环境变量或命令行参数，代码不写死任何盘符、家目录或工作目录假设
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VAULT = os.environ.get("VAULT_ROOT", "")                  # 由调用方给出，可为空
DB = os.environ.get("VAULT_DB") or str(
    Path(os.environ.get("VAULT_EMBED_HOME") or (Path.home() / ".vault-embed")) / "vault_vec.db"
)
EMBED_URL = os.environ.get("VAULT_EMBED_URL", "http://127.0.0.1:8765/v1/embeddings")
DIM = int(os.environ.get("VAULT_EMBED_DIM", "1024"))
EMBED_BATCH = int(os.environ.get("VAULT_EMBED_BATCH", "16"))       # 每次 HTTP 请求条数
CHUNK_CHARS = int(os.environ.get("VAULT_CHUNK_CHARS", "2000"))     # 送进嵌入模型的正文上限
EMBED_TIMEOUT = int(os.environ.get("VAULT_EMBED_TIMEOUT", "120"))
EMBED_MODEL_FIELD = os.environ.get("VAULT_EMBED_MODEL", "vault")   # 响应体回显用，服务端不校验
EXCLUDE_DIRS = {
    "00-Inbox", "00-raw", "09-Archive", "99-Archive",
    ".obsidian", ".trash", ".git", "node_modules",
}
EXCLUDE_PREFIX = ("_", ".")
MIN_ROWS_FOR_BINDING_CHECK = 1     # 库非空且所有行都落不到当前 vault → 判定配错并拒写

__all__ = ["VAULT", "DB", "EMBED_BATCH", "EXCLUDE_PREFIX", "EXCLUDE_DIRS", "CHUNK_CHARS",
           "EMBED_URL", "DIM", "SchemaError", "load_vec", "connect", "iter_docs",
           "read_text", "embed_batch", "to_blob", "doc_id"]


class SchemaError(RuntimeError):
    """目标库结构与本客户端不匹配（例如指向了另一个系统的向量库）。"""


def log(msg):
    print(msg, flush=True)


def _norm_rel(rel):
    """统一成 posix 分隔；chr(92) 就是反斜杠，避免源码里出现目录样式的字面量。"""
    return str(rel).replace(chr(92), "/").lstrip("/")


# --------------------------------------------------------------------------- #
# 库
# --------------------------------------------------------------------------- #

def load_vec(con):
    """装载 sqlite-vec 扩展。缺依赖时给出可执行的错误，而不是 ImportError 堆栈。"""
    try:
        import sqlite_vec
    except ImportError as exc:
        raise RuntimeError("缺少 sqlite-vec：请先 pip install sqlite-vec（见文档依赖节）") from exc
    con.enable_load_extension(True)
    sqlite_vec.load(con)
    con.enable_load_extension(False)
    return con


def _ddl(con):
    row = con.execute("select sql from sqlite_master where name = 'doc_vec'").fetchone()
    return (row[0] or "") if row else ""


def _check_schema(con):
    ddl = _ddl(con).lower()
    if not ddl:
        raise SchemaError("目标库里没有 doc_vec 表：可能是别的系统的库，或是一个空文件。"
                          "确认无用后可删除该文件，或换一个 --db / VAULT_DB 指向本工具的库")
    if ("float[%d]" % DIM) not in ddl.replace(" ", ""):
        raise SchemaError("doc_vec 维度不匹配：期望 float[%d]，库中定义 %r" % (DIM, ddl))


def connect():
    """打开（必要时创建）索引库。任何结构不符都在这里拦下，不写到别人的库里。

    新文件：建 vec0 表；已存在的文件：必须已经是本工具的结构，
    否则抛 SchemaError（防止把别的系统的 SQLite 库当索引库写坏）。
    """
    dbf = Path(DB).expanduser()
    if dbf.exists() and dbf.is_dir():
        raise SchemaError("VAULT_DB 指向了目录而不是数据库文件：%s" % dbf)
    existed = dbf.is_file()
    dbf.parent.mkdir(parents=True, exist_ok=True)
    con = load_vec(sqlite3.connect(str(dbf)))
    if existed:
        try:
            _check_schema(con)
        except SchemaError:
            con.close()
            raise
    else:
        con.execute(
            "create virtual table if not exists doc_vec using vec0("
            "id text primary key, path text, updated text, embedding float[%d])" % DIM
        )
        con.commit()
    return con


def to_blob(vec):
    import sqlite_vec
    return sqlite_vec.serialize_float32([float(x) for x in vec])


def doc_id(rel_path):
    return hashlib.sha1(_norm_rel(rel_path).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# vault 遍历
# --------------------------------------------------------------------------- #

def iter_docs(root):
    """产出 (相对路径 posix, 绝对路径字符串, mtime)。

    root 为空或不是目录时产出空序列；路径一律 resolve，不依赖工作目录。
    """
    if not root:
        return
    rootp = Path(root).expanduser().resolve()
    if not rootp.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(rootp):
        at_root = Path(dirpath) == rootp
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in EXCLUDE_DIRS and "Archive" not in d
            # 前缀排除只在顶层生效：域内的 `_kb` / `_图说` 这类旧目录照旧索引
            and not (at_root and d.startswith(EXCLUDE_PREFIX))
        )
        for name in sorted(filenames):
            if not name.lower().endswith(".md") or name.startswith("."):
                continue
            full = Path(dirpath) / name
            try:
                mtime = full.stat().st_mtime
            except OSError:
                continue
            yield full.relative_to(rootp).as_posix(), str(full), mtime


def read_text(path):
    """读正文并按 CHUNK_CHARS 截断；读失败返回空串（由调用方回退到文件名）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            body = fh.read()
    except OSError:
        return ""
    return body[:CHUNK_CHARS]


# --------------------------------------------------------------------------- #
# 嵌入
# --------------------------------------------------------------------------- #

def embed_batch(texts, retries=1):
    """POST 常驻服务，返回 [[float]*DIM]*len(texts)。条数或维度不符直接抛错。"""
    texts = list(texts)
    payload = json.dumps({"input": texts, "model": EMBED_MODEL_FIELD}).encode("utf-8")
    body = None
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(EMBED_URL, data=payload,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=EMBED_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            last = exc
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise RuntimeError("嵌入服务返回 %s：%s" % (exc.code, detail)) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last = exc
            if attempt < retries:
                time.sleep(1.5)
                continue
            raise RuntimeError("嵌入服务不可用（%s）：%s" % (EMBED_URL, exc)) from exc
    if body is None:
        raise RuntimeError("嵌入服务无响应（%s）：%s" % (EMBED_URL, last))

    data = body.get("data") or []
    vecs = [item["embedding"] for item in sorted(data, key=lambda x: x.get("index", 0))]
    if len(vecs) != len(texts):
        raise RuntimeError("嵌入条数不符：期望 %d，实得 %d" % (len(texts), len(vecs)))
    for vec in vecs:
        if len(vec) != DIM:
            raise RuntimeError("维度不符：期望 %d，实得 %d" % (DIM, len(vec)))
    return vecs


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #

def cmd_stats(con):
    total = con.execute("select count(*) from doc_vec").fetchone()[0]
    log("[stats] 库中 %d 条 | db=%s" % (total, DB))
    for path, updated in con.execute(
            "select path, updated from doc_vec order by updated desc limit 5"):
        log("   最新：%s  (updated=%s)" % (path, updated))
    return 0


def cmd_index(con, dry_run=False, force=False, prune_orphans=False):
    """增量索引。旧行一律按**真实 id** 替换/删除，绝不按归一化 path 去匹配。

    为什么这么写：`path` 列在历史库中可能是反斜线形式，而本工具的比较键是 posix 形式。
    如果先归一化键、再用归一化后的 path 去 `where path = ?`，旧行永远匹配不到，
    插入后就变成「同一篇文档两行」（id 不同、path 不同）。所以这里保留旧行的真实 id。
    """
    if not VAULT:
        log("[ERROR] 未指定 vault 根目录：请设置 VAULT_ROOT 或用 --vault 传入")
        return 2
    t0 = time.time()

    # 旧行清点：rel(posix) -> [(真实 id, 真实 path, updated)]
    rows = {}
    for rid, rpath, ru in con.execute("select id, path, updated from doc_vec"):
        try:
            prev = float(ru or 0)
        except (TypeError, ValueError):
            prev = 0.0
        rows.setdefault(_norm_rel(rpath), []).append((rid, rpath, prev))

    conflicts = {rel: items for rel, items in rows.items() if len(items) > 1}
    if conflicts:
        log("[ERROR] 库中有 %d 篇文档在路径归一化后冲突（同一篇存在多行），本次拒绝写入。"
            % len(conflicts))
        for rel, items in sorted(conflicts.items())[:5]:
            log("    归一后 %s" % rel)
            for rid, rpath, _u in items:
                log("        id=%s path=%r" % (rid, rpath))
        log("    常见成因：旧版本先按反斜线 path 写过，之后没删干净又插了一条。"
            "为避免静默丢数据，本工具不自动合并；请人工确认后备份库并重建索引。")
        return 5

    db = {rel: items[0] for rel, items in rows.items()}
    legacy = sum(1 for rel, (_rid, rpath, _u) in db.items() if rel != rpath)

    docs = list(iter_docs(VAULT))
    log("[index] 发现 %d 篇 md（已排除 Inbox/raw/Archive 等） | vault=%s" % (len(docs), VAULT))
    if legacy:
        log("[index] 库中有 %d 条旧路径行（反斜线形式），本次按旧 id 原地替换" % legacy)

    todo = []
    for rel, full, mtime in docs:
        prev = db.get(rel)
        if force or prev is None or mtime > prev[2] + 0.5:
            todo.append((rel, full, mtime))

    on_disk = {rel for rel, _full, _mtime in docs}
    orphans = sorted(r for r in db if r not in on_disk)

    # 防跨库误用：库里一条都落不到当前 vault，说明 vault 与 DB 配错了
    if db and len(orphans) == len(db) and len(db) >= MIN_ROWS_FOR_BINDING_CHECK and not force:
        log("[ERROR] 库中 %d 条记录没有一条落在当前 vault：疑似 vault 与 DB 配错，已拒绝写入。"
            "确认无误后加 --force 强制执行。" % len(db))
        return 3

    if dry_run:
        log("[dry-run] 待嵌入/更新 %d 篇｜孤儿 %d 条（默认不删）｜旧路径行 %d 条｜库中共 %d 条"
            % (len(todo), len(orphans), legacy, len(db)))
        return 0

    written = 0
    for i in range(0, len(todo), EMBED_BATCH):
        batch = todo[i:i + EMBED_BATCH]
        texts = [read_text(full) or rel for rel, full, _mtime in batch]
        try:
            vecs = embed_batch(texts)
        except Exception as exc:
            log("[ERROR] 嵌入失败：%s" % exc)
            return 2
        for (rel, _full, mtime), vec in zip(batch, vecs):
            prev = db.get(rel)
            if prev is not None:
                # 关键：按旧行真实 id 删除；旧 path 可能是反斜线形式，用 path 匹配会漏
                con.execute("delete from doc_vec where id = ?", (prev[0],))
            con.execute(
                "insert into doc_vec(id, path, updated, embedding) values (?, ?, ?, ?)",
                (doc_id(rel), rel, repr(mtime), to_blob(vec)),
            )
            written += 1
        con.commit()
        log("   已写 %d/%d" % (written, len(todo)))

    pruned = 0
    if orphans and prune_orphans:
        for rel in orphans:
            con.execute("delete from doc_vec where id = ?", (db[rel][0],))
            pruned += 1
        con.commit()
    elif orphans:
        log("[index] 孤儿 %d 条未删除（默认策略）。确认可清理后加 --prune-orphans。" % len(orphans))

    total = con.execute("select count(*) from doc_vec").fetchone()[0]
    log("[index] 新增/更新 %d 篇，清理孤儿 %d 条，升级旧路径行 %d 条，总耗时 %.1fs，库中共 %d 条"
        % (written, pruned, legacy, time.time() - t0, total))
    return 0


def cmd_query(con, text, top):
    t0 = time.time()
    try:
        vec = embed_batch([text])[0]
    except Exception as exc:
        log("[ERROR] 嵌入失败：%s" % exc)
        return 2
    rows = con.execute(
        "select path, distance from doc_vec where embedding match ? order by distance limit ?",
        (to_blob(vec), top),
    ).fetchall()
    if not rows:
        log("[query] 库为空（先跑 index）")
        return 0
    log("[query] top-%d (elapsed %.2fs):" % (len(rows), time.time() - t0))
    for path, dist in rows:
        log("HIT\t%.4f\t%s" % (dist, path))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Markdown 语义索引客户端（SQLite + sqlite-vec）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="增量索引")
    p_index.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    p_index.add_argument("--force", action="store_true", help="全量重嵌（并跳过 vault/DB 绑定检查）")
    p_index.add_argument("--prune-orphans", action="store_true", help="清理库中已不存在的路径（默认不删）")
    p_index.add_argument("--vault", default=None)
    p_index.add_argument("--db", default=None)

    p_query = sub.add_parser("query", help="语义检索")
    p_query.add_argument("text")
    p_query.add_argument("--top", type=int, default=5)
    p_query.add_argument("--db", default=None)

    p_stats = sub.add_parser("stats", help="库统计")
    p_stats.add_argument("--db", default=None)

    args = ap.parse_args(argv)
    global VAULT, DB
    if getattr(args, "vault", None):
        VAULT = args.vault
    if getattr(args, "db", None):
        DB = args.db
    if args.cmd in ("index", "stats") and not VAULT:
        log("[ERROR] 未指定 vault 根目录：请设置 VAULT_ROOT 或用 --vault 传入")
        return 2

    try:
        con = connect()
    except SchemaError as exc:
        log("[ERROR] %s" % exc)
        return 4
    except RuntimeError as exc:
        log("[ERROR] %s" % exc)
        return 4
    try:
        if args.cmd == "index":
            return cmd_index(con, args.dry_run, args.force, args.prune_orphans)
        if args.cmd == "query":
            return cmd_query(con, args.text, args.top)
        return cmd_stats(con)
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
