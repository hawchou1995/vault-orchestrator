#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vault_index_sync.py — 知识库语义索引的「写入侧」同步器（队列 + 单飞锁）。

职责：把知识库的增 / 删 / 改及时反映进向量索引，且永不阻塞调用方。

后端由注入的模块提供：本脚本只负责脏队列、单飞锁、时间预算与日志。
直接运行本脚本时它按 VAULT_EMBED_DIR 导入后端模块；若该模块不是适配器
（缺少 reindex_paths / index_all），sync 会明确报错并保留队列——生产入口请
用 pi_sync.py 注入 vault_embed.py 客户端适配器，不要单独调用本脚本的 sync。

路径全部运行期解析：
  队列 / 锁 / 日志根  $VAULT_SYNC_HOME（必填）
  后端模块目录        $VAULT_EMBED_DIR（默认为本脚本所在目录）
  知识库根目录        --vault > $VAULT_ROOT > 后端模块自述的 VAULT

三个入口
  mark  <path>...   记录脏文件（O(1)，不嵌入）—— 极快，任何钩子都能安全调用
  touch <path>...   mark + 立即定向重嵌（单篇约 0.3-0.5s）—— 「写即索引」
  sync              mark 队列排空 + 全库增量扫描（捕获外部改动，如云同步拉下来的）
  status            查看队列 / 锁 / 上次同步 / 日志位置

安全设计
  - 单飞锁：队列根目录下的 vault_index.lock（存在且未过期 → 直接退出 0，不排队不报错）
  - 时间预算：默认 45s（钩子超时 60s，留足余量）；用尽则保留剩余待下次
  - 失败留队：定向重嵌或全库扫描失败时不清空脏队列，留给下次重试
  - 不清孤儿：全库扫描只统计孤儿数量，不删除索引行（删除须人工决定）
  - 失败静默：任何异常只写日志 + stderr，退出码 0 —— 索引坏了不能拖垮会话
  - stdout 保持干净：SessionStart 的 stdout 会被注入上下文，这里不污染它
  - 脏队列有上限（1000 条）：防止异常场景下无限增长

日志：队列根目录下的 logs/vault_index_sync.log（每行一次运行）
队列：队列根目录下的 vault_dirty.txt（一行一个「相对知识库根的路径」）

用法：
  python vault_index_sync.py mark  <知识库内相对路径>...
  python vault_index_sync.py touch <路径>... --vault "$VAULT_ROOT"
  python vault_index_sync.py sync  [--budget 45] [--targeted] [--quiet]
  python vault_index_sync.py status
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass  # 老控制台：保持默认编码继续跑

# 运行期由 configure() 填充；模块导入阶段不读环境、不建目录。
CACHE = None
LOGS = None
LOCK = None
DIRTY = None
FULL_FLAG = None
STATE = None
LOGFILE = None

LOCK_STALE = 900      # 锁超过 15 分钟视为持有者已死，可抢占
QUEUE_CAP = 1000      # 脏队列上限
DEFAULT_BUDGET = 45.0
TOUCH_BUDGET = 20.0

_VEMOD = None           # 延迟导入的后端模块
_VAULT_OVERRIDE = None  # 由 --vault / $VAULT_ROOT 设置；None 时沿用后端自述的 VAULT


def configure(home):
    """把队列根定到 home，并派生出队列、锁、状态、日志文件位置。"""
    global CACHE, LOGS, LOCK, DIRTY, FULL_FLAG, STATE, LOGFILE
    CACHE = Path(home)
    LOGS = CACHE / "logs"
    LOCK = CACHE / "vault_index.lock"
    DIRTY = CACHE / "vault_dirty.txt"
    FULL_FLAG = CACHE / "vault_full_scan.flag"
    STATE = CACHE / "vault_index_state.json"
    LOGFILE = LOGS / "vault_index_sync.log"
    return CACHE


def queue_home():
    raw = (os.environ.get("VAULT_SYNC_HOME") or "").strip()
    if not raw:
        raise SystemExit("缺少队列根目录：请设置环境变量 VAULT_SYNC_HOME（或改用 pi_sync.py，"
                         "它会按知识库与索引库派生独立队列）。")
    return Path(raw).resolve()


def ensure():
    if CACHE is None:
        configure(queue_home())
    return CACHE


def ve():
    """延迟导入后端模块：--help / 参数解析阶段不会触发。"""
    global _VEMOD
    if _VEMOD is not None:
        return _VEMOD
    raw = (os.environ.get("VAULT_EMBED_DIR") or "").strip()
    dirs = [Path(raw).resolve() if raw else Path(__file__).resolve().parent]
    for d in dirs:
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    try:
        import vault_embed as mod
    except ImportError as exc:
        print("[sync] 无法导入 vault_embed：请设置环境变量 VAULT_EMBED_DIR 指向它所在目录，"
              "或把它与本脚本放在同一目录。（%s）" % exc, file=sys.stderr)
        raise SystemExit(1)
    _VEMOD = mod
    return _VEMOD


def vroot():
    """知识库根目录：--vault > $VAULT_ROOT > 后端模块自述的 VAULT。"""
    if _VAULT_OVERRIDE is not None:
        return _VAULT_OVERRIDE
    mod = ve()
    raw = getattr(mod, "VAULT", None)
    if not raw:
        raise SystemExit("后端模块未给出 VAULT：请传 --vault 或设置环境变量 VAULT_ROOT。")
    return Path(str(raw)).resolve()


def log(msg):
    if LOGFILE is None:
        return
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with LOGFILE.open("a", encoding="utf-8") as f:
            f.write("%s | %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def _to_rel(target):
    """绝对 / 相对路径 → 相对知识库根的 posix 路径；不在库内或非 md 返回 None。"""
    try:
        root = vroot()
        p = Path(target)
        if not p.is_absolute():
            p = root / target
        rel = p.resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return None
    if not rel.lower().endswith(".md"):
        return None
    try:
        mod = ve()
    except SystemExit:
        mod = None      # 没有后端也能记脏：mark 只需要知识库根
    is_excluded = getattr(mod, "is_excluded", None)
    if is_excluded is not None:
        try:
            if is_excluded(p):
                return None
        except Exception:
            return None
    return rel


# ---------------------------- 脏队列 ----------------------------

def read_dirty():
    try:
        lines = DIRTY.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    seen, out = set(), []
    for ln in lines:
        ln = ln.strip()
        if ln and ln not in seen:
            seen.add(ln)
            out.append(ln)
    return out


def write_dirty(items):
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = DIRTY.with_suffix(".tmp")
        tmp.write_text("\n".join(items[-QUEUE_CAP:]) + ("\n" if items else ""),
                       encoding="utf-8")
        os.replace(str(tmp), str(DIRTY))
    except OSError as e:
        print("[sync] 脏队列写入失败：%s" % type(e).__name__, file=sys.stderr)


def cmd_mark(targets, full=False):
    ensure()
    if full:
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            FULL_FLAG.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass
    rels = [r for r in (_to_rel(t) for t in targets) if r]
    if not rels:
        return 0
    cur = read_dirty()
    known = set(cur)
    added = [r for r in rels if r not in known]
    if added:
        write_dirty(cur + added)
    return 0


def needs_full_scan():
    """无法定位改动文件的操作（外部批量改）会置此标记 → 下次同步升级为全库扫描。"""
    return bool(FULL_FLAG and FULL_FLAG.exists())


def clear_full_flag():
    try:
        FULL_FLAG.unlink()
    except OSError:
        pass


# ---------------------------- 单飞锁 ----------------------------

def acquire_lock():
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        if LOCK.exists():
            try:
                info = json.loads(LOCK.read_text(encoding="utf-8"))
                if time.time() - float(info.get("ts", 0)) < LOCK_STALE:
                    return False        # 有人正在跑
            except (OSError, ValueError):
                pass
            try:
                LOCK.unlink()           # 过期 / 损坏 → 抢占
            except OSError:
                return False
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, json.dumps({"pid": os.getpid(), "ts": time.time()}).encode())
        os.close(fd)
        return True
    except (OSError, FileExistsError):
        return False


def release_lock():
    try:
        LOCK.unlink()
    except OSError:
        pass


# ---------------------------- 状态 ----------------------------

def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**kw):
    st = load_state()
    st.update(kw)
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _schema_error():
    """后端若声明 SchemaMismatch 就捕获它，否则捕获空元组（什么都不拦）。"""
    return getattr(ve(), "SchemaMismatch", ())


# ---------------------------- 同步 ----------------------------

def do_sync(budget=DEFAULT_BUDGET, full=True, quiet=False):
    ensure()
    t0 = time.time()
    mod = ve()
    # 后端适配器能力检查：普通客户端没有 reindex_paths / index_all，直接说明而不空跑
    missing = [n for n in ("reindex_paths", "index_all") if not hasattr(mod, n)]
    if missing:
        print("[sync] 当前后端缺少 %s，未执行任何索引写入；请使用 pi_sync.py 注入适配器，"
              "队列内容已保留。" % ",".join(missing), file=sys.stderr)
        log("skipped | 后端缺少 %s（队列保留）" % ",".join(missing))
        return 0
    # 有 full 标记（外部工具改过知识库）时，即便调用方要 targeted 也升级为全扫
    if not full and needs_full_scan():
        full = True
        quiet = False
        print("[sync] 检测到全扫标记（外部工具改过知识库），本次升级为全库增量", file=sys.stderr)
    if not acquire_lock():
        log("skip | 另一实例持有锁（budget=%s）" % budget)
        if not quiet:
            print("[sync] 已有同步在跑，跳过", file=sys.stderr)
        return 0
    try:
        dirty = read_dirty()
        parts = []

        # ① 定向重嵌：脏队列里的文件（新增 / 修改→嵌，删除→摘）
        if dirty:
            try:
                r = mod.reindex_paths(dirty, quiet=True)
                parts.append("dirty=%d ok=%s chunks=%s(嵌%s/用%s) del=%s fail=%s"
                             % (len(dirty), r.get("ok"), r.get("chunks"),
                                r.get("embedded"), r.get("reused"),
                                r.get("missing"), r.get("failed")))
                write_dirty([])          # 成功才排空
            except _schema_error() as e:
                log("blocked | schema 不匹配：%s" % str(e).splitlines()[0])
                print("[sync] 索引结构需升级，已跳过（请人工重建索引）：%s" % e, file=sys.stderr)
                return 3
            except Exception as e:
                # 失败留队：不清空，留待下次重试
                parts.append("dirty=%d ERROR(%s)" % (len(dirty), type(e).__name__))
                log("error | 定向重嵌失败 %s: %s" % (type(e).__name__, e))
                return 0

        # ② 全库增量扫描：捕获外部改动（其他设备 / 云同步 / 其它工具里的改动）
        if full:
            remain = max(budget - (time.time() - t0), 5.0)
            try:
                st = mod.index_all(reset=False, budget=remain, quiet=True)
                parts.append("scan=%s changed=%s chunks=%s(嵌%s/用%s) skip=%s orphan=%s fail=%s%s"
                             % (st.get("scanned"), st.get("docs"), st.get("chunks"),
                                st.get("embedded"), st.get("reused"), st.get("skipped"),
                                st.get("orphans"), st.get("failed"),
                                " aborted" if st.get("aborted") else ""))
                save_state(last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
                           last_changed=st.get("docs"),
                           backend=str(getattr(mod, "_backend", {}).get("mode", "?")))
                if not st.get("aborted"):
                    clear_full_flag()   # 全扫完成才清标记；被预算截断则留待下次
            except _schema_error() as e:
                log("blocked | schema 不匹配：%s" % str(e).splitlines()[0])
                print("[sync] 索引结构需升级，已跳过（请人工重建索引）：%s" % e, file=sys.stderr)
                return 3
            except Exception as e:
                parts.append("scan ERROR(%s)" % type(e).__name__)
                log("error | 全库扫描失败 %s: %s" % (type(e).__name__, e))

        dt = time.time() - t0
        log("%s | budget=%.0fs | %s | %.1fs"
            % ("full" if full else "targeted", budget, " | ".join(parts), dt))
        if not quiet:
            print("[sync] %s | %.1fs" % (" | ".join(parts), dt), file=sys.stderr)
        return 0
    finally:
        release_lock()


def cmd_touch(targets, budget=TOUCH_BUDGET):
    ensure()
    cmd_mark(targets)
    return do_sync(budget=budget, full=False, quiet=True)


def cmd_status():
    ensure()
    st = load_state()
    dirty = read_dirty()
    print("队列根    : %s" % CACHE.as_posix())
    print("脏队列    : %d 条  %s" % (len(dirty), DIRTY.as_posix()))
    print("全扫标记  : %s" % ("有（下次同步升级全库扫描）" if needs_full_scan() else "无"))
    print("最后同步  : %s  后端 %s  上次变更 %s 篇"
          % (st.get("last_sync", "(从未)"), st.get("backend", "?"), st.get("last_changed", "?")))
    if LOCK.exists():
        try:
            info = json.loads(LOCK.read_text(encoding="utf-8"))
            age = time.time() - float(info.get("ts", 0))
            print("锁        : 存在（pid=%s，%.0fs 前，%s）"
                  % (info.get("pid"), age, "已过期可抢" if age > LOCK_STALE else "运行中"))
        except (OSError, ValueError):
            print("锁        : 存在（内容不可读）")
    else:
        print("锁        : 无")
    print("日志      : %s" % LOGFILE.as_posix())
    if dirty:
        print("队列内容  :")
        for d in dirty[:20]:
            print("  - %s" % d)
        if len(dirty) > 20:
            print("  … 其余 %d 条" % (len(dirty) - 20))


def main():
    global _VAULT_OVERRIDE
    ap = argparse.ArgumentParser(description="知识库语义索引写入侧同步器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_m = sub.add_parser("mark", help="记录脏文件（不嵌入）")
    p_m.add_argument("paths", nargs="*")
    p_m.add_argument("--full", action="store_true", help="置「需全库扫描」标记（外部批量改动）")
    p_m.add_argument("--vault", help="知识库根目录（默认取 $VAULT_ROOT）")

    p_t = sub.add_parser("touch", help="mark + 立即定向重嵌")
    p_t.add_argument("paths", nargs="+")
    p_t.add_argument("--vault", help="知识库根目录（默认取 $VAULT_ROOT）")

    p_s = sub.add_parser("sync", help="排空脏队列 + 全库增量扫描")
    p_s.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    p_s.add_argument("--targeted", action="store_true", help="只排空脏队列，不扫全库")
    p_s.add_argument("--quiet", action="store_true")
    p_s.add_argument("--vault", help="知识库根目录（默认取 $VAULT_ROOT）")

    sub.add_parser("status", help="查看队列 / 锁 / 上次同步")

    args = ap.parse_args()
    vault_arg = getattr(args, "vault", None)
    raw_root = (vault_arg or os.environ.get("VAULT_ROOT") or "").strip()
    if raw_root:
        _VAULT_OVERRIDE = Path(raw_root).resolve()
    ensure()
    try:
        if args.cmd == "mark":
            return cmd_mark(args.paths, full=args.full)
        if args.cmd == "touch":
            return cmd_touch(args.paths)
        if args.cmd == "sync":
            return do_sync(budget=args.budget, full=not args.targeted, quiet=args.quiet)
        if args.cmd == "status":
            cmd_status()
            return 0
    except Exception as e:
        # 兜底：钩子场景下永远不要抛（会变成非零退出码噪音）
        log("fatal | %s: %s" % (type(e).__name__, e))
        print("[sync] 意外错误 %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
