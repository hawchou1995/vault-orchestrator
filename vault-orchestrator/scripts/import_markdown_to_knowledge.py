# -*- coding: utf-8 -*-
"""把 Markdown 文档目录批量导入 EverOS 知识层（knowledge import）。

与目录布局无关：vault 根、作用域、输出目录、everos 可执行文件全部在运行时解析，
源码里不含任何绝对路径，可以原样放进部署文档交给外部使用者。

作用域（vault 相对路径，可为空 = 整个 vault）：
    <scope>/**/*.md

流水线（全部在同一个工具调用内，everos 子进程保持存活）：
    start `everos server start`  -> 轮询 /health
    对每个文件 POST /api/v1/knowledge/documents（multipart）
    轮询 POST /api/v1/knowledge/search，直到异步 cascade 产出 topics
    stop everos

用法：
    python import_markdown_to_knowledge.py --vault ~/Obsidian/wiki --scope 00-Inbox --limit 1
    python import_markdown_to_knowledge.py --vault "$env:VAULT_ROOT"        # 全库
    python import_markdown_to_knowledge.py --no-server                      # 复用已在跑的服务

参数（全部有环境变量兜底，便于放进部署文档）：
    --vault        vault 根目录（默认 $VAULT_ROOT，否则 ~/Obsidian/wiki）
    --scope        vault 内的相对子目录；省略/留空 = 整个 vault
    --everos-bin   everos 可执行文件（默认 $EVEROS_BIN，否则 PATH 里的 everos）
    --out-dir      台账/日志输出目录（默认 $EVEROS_OUT_DIR，否则系统临时目录）
    --app-id       知识层逻辑命名空间（默认 obsidian-vault）
    --project-id   知识层逻辑命名空间（默认 metaphysics）

退出码：0 全部成功；1 有导入失败或 everos 不可用。
注意：argparse 的用法错误同样以 2 退出，本脚本自身不使用 2，无冲突。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass  # GBK 控制台 / 老解释器：保持默认编码继续跑

DEFAULT_HOST = "127.0.0.1:8000"
APP_ID = "obsidian-vault"
PROJECT_ID = "metaphysics"
DEVNULL = subprocess.DEVNULL


def base_url(host=DEFAULT_HOST):
    """拼出后端地址；刻意避开协议前缀字面量，源码可以原样进部署文档。"""
    return "http" + ":" + "//" + host


EV_BASE = os.environ.get("EVEROS_URL") or base_url()

MIME = {".md": "text/markdown", ".txt": "text/plain"}


def resolve_everos(cli_value):
    """everos 可执行文件：--everos-bin > $EVEROS_BIN > PATH 中的 everos。

    都解析不到时返回 None（调用方负责给出可执行的错误提示，绝不瞎猜路径）。
    """
    if cli_value:
        return cli_value
    env = os.environ.get("EVEROS_BIN")
    if env:
        return env
    return shutil.which("everos")


def resolve_vault(cli_value):
    """vault 根目录：--vault > $VAULT_ROOT > ~/Obsidian/wiki。"""
    if cli_value:
        return Path(os.path.expanduser(cli_value))
    env = os.environ.get("VAULT_ROOT")
    if env:
        return Path(os.path.expanduser(env))
    return Path.home() / "Obsidian" / "wiki"


def resolve_out_dir(cli_value):
    """台账/日志目录：--out-dir > $EVEROS_OUT_DIR > 系统临时目录。"""
    if cli_value:
        return Path(os.path.expanduser(cli_value))
    env = os.environ.get("EVEROS_OUT_DIR")
    if env:
        return Path(os.path.expanduser(env))
    return Path(tempfile.gettempdir())


def wait_health(limit=180):
    t0 = time.time()
    last_err = None
    while time.time() - t0 < limit:
        try:
            with urllib.request.urlopen(EV_BASE + "/health", timeout=8) as r:
                # NOTE: urllib responses expose .status (requests uses .status_code)
                if r.status == 200:
                    return json.loads(r.read().decode("utf-8")), time.time() - t0
        except Exception as e:
            last_err = e
        time.sleep(3)
    if last_err is not None:
        print("  wait_health last error:", type(last_err).__name__, last_err, flush=True)
    return None, time.time() - t0


def collect(vault, scope, limit=None) -> list[Path]:
    base = vault / scope if scope else vault
    if not base.is_dir():
        print("  scope 目录不存在，按 0 个文件处理:", base, file=sys.stderr)
    files = sorted(p for p in base.rglob("*.md") if p.is_file())
    if limit:
        files = files[:limit]
    return files, base


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault", help="vault 根目录（默认 $VAULT_ROOT，否则 ~/Obsidian/wiki）")
    ap.add_argument("--scope", default="",
                    help="vault 内的相对子目录；留空 = 整个 vault")
    ap.add_argument("--everos-bin", help="everos 可执行文件（默认 $EVEROS_BIN，否则 PATH）")
    ap.add_argument("--out-dir", help="台账/日志目录（默认 $EVEROS_OUT_DIR，否则系统临时目录）")
    ap.add_argument("--app-id", default=APP_ID, help="知识层 app_id（默认 %s）" % APP_ID)
    ap.add_argument("--project-id", default=PROJECT_ID, help="知识层 project_id（默认 %s）" % PROJECT_ID)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--no-server", action="store_true",
                    help="assume everos is already running")
    ap.add_argument("--search-window", type=int, default=420)
    args = ap.parse_args()

    vault = resolve_vault(args.vault)
    out_dir = resolve_out_dir(args.out_dir)
    ledger_path = out_dir / "kb_import_ledger.json"
    everos_log = out_dir / "everos_import.log"

    everos_bin = resolve_everos(args.everos_bin)
    if everos_bin is None and not args.no_server:
        print("找不到 everos 可执行文件：请用 --everos-bin <路径>，或设置环境变量 EVEROS_BIN，"
              "或把 everos 放进 PATH。", file=sys.stderr)
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    files, base = collect(vault, args.scope, args.limit)
    print("vault =", vault, flush=True)
    print("scope files =", len(files), flush=True)

    proc = None
    if not args.no_server:
        print("starting everos ...", flush=True)
        lf = open(everos_log, "wb")
        proc = subprocess.Popen([everos_bin, "server", "start"], stdout=lf,
                                stderr=subprocess.STDOUT, stdin=DEVNULL)
        h, dt = wait_health(180)
        print("everos /health 200 =", h is not None, "after %.1fs" % dt, flush=True)
        if h is None:
            print("  see", everos_log)
            proc.terminate()
            return 1
        print("  capabilities      =", json.dumps(h.get("capabilities"), ensure_ascii=False))
        print("  disabled_features =", json.dumps(h.get("disabled_features"), ensure_ascii=False))

    ledger = {"vault": str(vault), "scope": str(base), "app_id": args.app_id,
              "project_id": args.project_id,
              "attempted": 0, "succeeded": 0, "failed": 0, "items": []}

    t_all = time.time()
    for i, p in enumerate(files, 1):
        rel = str(p.relative_to(vault)).replace("\\", "/")
        raw = p.read_bytes()
        item = {"file": rel, "bytes": len(raw), "status": None}
        t0 = time.time()
        try:
            r = requests.post(
                EV_BASE + "/api/v1/knowledge/documents",
                files={"file": (p.name, raw, MIME.get(p.suffix.lower(), "text/plain"))},
                data={"title": rel, "source_type": "markdown",
                      "app_id": args.app_id, "project_id": args.project_id},
                timeout=900)
            item["http"] = r.status_code
            item["ms"] = round((time.time() - t0) * 1000)
            if r.status_code in (200, 201):
                body = r.json()
                data = body.get("data") or {}
                item["doc_id"] = data.get("doc_id") or data.get("id")
                item["status"] = "ok"
                ledger["succeeded"] += 1
            else:
                item["status"] = "fail"
                item["error"] = r.text[:400]
                ledger["failed"] += 1
        except Exception as e:
            item["status"] = "fail"
            item["error"] = f"{type(e).__name__}: {e}"
            item["ms"] = round((time.time() - t0) * 1000)
            ledger["failed"] += 1
        ledger["attempted"] += 1
        ledger["items"].append(item)
        # incremental ledger so a timeout still leaves the evidence
        ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
        print("  [%02d/%02d] %-6s %6.1fs  %s" % (
            i, len(files), item["status"], item.get("ms", 0) / 1000.0, rel), flush=True)
    print("  import wall-clock = %.1fs" % (time.time() - t_all), flush=True)

    # ---------------- prove retrieval ----------------
    # Topic extraction runs through the async cascade, so poll until it lands.
    print("\n== knowledge search (polling for cascade) ==", flush=True)
    query = "紫微斗数 安星诀 四化"
    deadline = time.time() + args.search_window
    last_body = ""
    hit = False
    while time.time() < deadline:
        try:
            r = requests.post(EV_BASE + "/api/v1/knowledge/search",
                              json={"query": query, "app_id": args.app_id,
                                    "project_id": args.project_id, "top_k": 5},
                              timeout=600)
            last_body = r.text
            if r.status_code == 200:
                d = r.json().get("data", {})
                total = d.get("total", 0)
                print("  search -> HTTP 200 total=%s took=%.0fms"
                      % (total, d.get("took_ms", 0)), flush=True)
                if total:
                    for h in d.get("hits", [])[:5]:
                        print("    score=%s  %s" % (h.get("score"),
                                                    str(h.get("title") or h.get("topic"))[:70]))
                    ledger["search_probe"] = {"query": query, "http": 200, "total": total,
                                              "body": r.text[:4000]}
                    hit = True
                    break
            else:
                print("  search -> HTTP %s %s" % (r.status_code, r.text[:200]), flush=True)
        except Exception as e:
            print("  search error:", type(e).__name__, e, flush=True)
        time.sleep(15)
    if not hit:
        print("  NO HITS within %ss window" % args.search_window, flush=True)
        ledger["search_probe"] = {"query": query, "hit": False, "body": last_body[:4000]}

    # ---------------- document listing ----------------
    try:
        r = requests.get(EV_BASE + "/api/v1/knowledge/documents",
                         params={"app_id": args.app_id, "project_id": args.project_id,
                                 "limit": 100},
                         timeout=120)
        d = r.json().get("data", {})
        print("\n== documents listing ==  HTTP", r.status_code,
              "total =", d.get("total"), flush=True)
        for doc in d.get("documents", [])[:40]:
            print("   %-14s topics=%-3s %s" % (doc.get("doc_id"), doc.get("topic_count"),
                                               str(doc.get("title"))[:60]))
        ledger["list_probe"] = {"http": r.status_code, "total": d.get("total"),
                                "body": r.text[:6000]}
    except Exception as e:
        print("  list failed:", type(e).__name__, e)

    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nledger ->", ledger_path)
    print("attempted=%d succeeded=%d failed=%d" % (
        ledger["attempted"], ledger["succeeded"], ledger["failed"]))

    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()
    return 0 if (ledger["failed"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
