# -*- coding: utf-8 -*-
"""验证 vault 知识检索在 EverOS + 本地后端上确实可用的探针脚本。

与目录布局无关：everos 可执行文件、输出目录、app/project 命名空间、检索词
全部在运行时解析，源码里不含任何绝对路径。

前置：文档已经导入（见 import_markdown_to_knowledge.py）。
流程：启动 everos -> 轮询 /api/v1/knowledge/search 直到 cascade 产出命中
      -> 打印文档台账 -> 停掉 everos。

用法：
    python query_knowledge.py --everos-bin /path/to/everos
    python query_knowledge.py --no-server                # 复用已在跑的服务
    python query_knowledge.py --app-id obsidian-vault --project-id metaphysics
    EVEROS_BIN=... EVEROS_OUT_DIR=... python query_knowledge.py

参数（全部有环境变量兜底）：
    --everos-bin   everos 可执行文件（默认 $EVEROS_BIN，否则 PATH 里的 everos）
    --out-dir      报告/日志目录（默认 $EVEROS_OUT_DIR，否则系统临时目录）
    --app-id       知识层 app_id（默认 obsidian-vault）
    --project-id   知识层 project_id（默认 metaphysics）
    --query        追加一个检索词（可重复；给定时替换内置默认检索词）

退出码：0 全部查询有命中；1 有查询无命中或 everos 不可用。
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

QUERIES = [
    "紫微斗数 安星诀 四化",
    "相术 流年运气 部位",
    "奇门遁甲 阳遁 局数",
    "八字 地支藏干 三刑六害",
]


def base_url(host=DEFAULT_HOST):
    """拼出后端地址；刻意避开协议前缀字面量，源码可以原样进部署文档。"""
    return "http" + ":" + "//" + host


EV_BASE = os.environ.get("EVEROS_URL") or base_url()


def resolve_everos(cli_value):
    """everos 可执行文件：--everos-bin > $EVEROS_BIN > PATH 中的 everos。

    都解析不到时返回 None（调用方给出可执行的错误提示，绝不瞎猜路径）。
    """
    if cli_value:
        return cli_value
    env = os.environ.get("EVEROS_BIN")
    if env:
        return env
    return shutil.which("everos")


def resolve_out_dir(cli_value):
    """报告/日志目录：--out-dir > $EVEROS_OUT_DIR > 系统临时目录。"""
    if cli_value:
        return Path(os.path.expanduser(cli_value))
    env = os.environ.get("EVEROS_OUT_DIR")
    if env:
        return Path(os.path.expanduser(env))
    return Path(tempfile.gettempdir())


def wait_health(limit=180):
    t0 = time.time()
    while time.time() - t0 < limit:
        try:
            with urllib.request.urlopen(EV_BASE + "/health", timeout=8) as r:
                if r.status == 200:
                    return json.loads(r.read().decode("utf-8")), time.time() - t0
        except Exception:
            pass
        time.sleep(3)
    return None, time.time() - t0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--everos-bin", help="everos 可执行文件（默认 $EVEROS_BIN，否则 PATH）")
    ap.add_argument("--out-dir", help="报告/日志目录（默认 $EVEROS_OUT_DIR，否则系统临时目录）")
    ap.add_argument("--app-id", default=APP_ID, help="知识层 app_id（默认 %s）" % APP_ID)
    ap.add_argument("--project-id", default=PROJECT_ID, help="知识层 project_id（默认 %s）" % PROJECT_ID)
    ap.add_argument("--query", action="append", default=None,
                    help="检索词（可重复；给定时替换内置默认检索词）")
    ap.add_argument("--no-server", action="store_true",
                    help="assume everos is already running")
    args = ap.parse_args()

    queries = args.query or QUERIES
    out = resolve_out_dir(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    everos_bin = resolve_everos(args.everos_bin)
    if everos_bin is None and not args.no_server:
        print("找不到 everos 可执行文件：请用 --everos-bin <路径>，或设置环境变量 EVEROS_BIN，"
              "或把 everos 放进 PATH。", file=sys.stderr)
        return 1

    proc = None
    if not args.no_server:
        lf = open(out / "everos_search.log", "wb")
        proc = subprocess.Popen([everos_bin, "server", "start"], stdout=lf,
                                stderr=subprocess.STDOUT, stdin=DEVNULL)
        h, dt = wait_health(180)
        print("everos /health 200 =", h is not None, "after %.1fs" % dt)
        if h is None:
            proc.terminate()
            return 1
        print("  capabilities =", json.dumps(h.get("capabilities"), ensure_ascii=False))

    report = {"app_id": args.app_id, "project_id": args.project_id, "queries": []}
    all_ok = True
    for q in queries:
        print("\n== search: %s ==" % q)
        got = False
        deadline = time.time() + 180
        while time.time() < deadline:
            try:
                r = requests.post(EV_BASE + "/api/v1/knowledge/search",
                                  json={"query": q, "app_id": args.app_id,
                                        "project_id": args.project_id, "top_k": 5},
                                  timeout=300)
                if r.status_code != 200:
                    print("   HTTP", r.status_code, r.text[:250])
                    time.sleep(10)
                    continue
                d = r.json().get("data", {})
                total = d.get("total", 0)
                took = d.get("took_ms", 0)
                if total:
                    print("   HTTP 200  total=%s  took=%.0fms" % (total, took))
                    hits = []
                    for hh in d.get("hits", [])[:5]:
                        print("     score=%.4f  doc=%s  %s"
                              % (hh.get("score", 0),
                                 str(hh.get("doc_id"))[:16],
                                 str(hh.get("title") or hh.get("topic") or "")[:60]))
                        hits.append({k: hh.get(k) for k in
                                     ("doc_id", "title", "topic", "score")})
                    report["queries"].append({"query": q, "http": 200, "total": total,
                                              "took_ms": took, "hits": hits,
                                              "raw": r.text[:2500]})
                    got = True
                    break
                time.sleep(10)
            except Exception as e:
                print("   error:", type(e).__name__, e)
                time.sleep(10)
        if not got:
            print("   NO HITS")
            all_ok = False
            report["queries"].append({"query": q, "hit": False})

    r = requests.get(EV_BASE + "/api/v1/knowledge/documents",
                     params={"app_id": args.app_id, "project_id": args.project_id,
                             "limit": 100, "page_size": 100}, timeout=120)
    d = r.json().get("data", {})
    docs = d.get("documents", [])
    topical = [x for x in docs if (x.get("topic_count") or 0) > 0]
    print("\n== documents ==")
    print("  total =", d.get("total"), " listed =", len(docs),
          " with topics =", len(topical),
          " total topics =", sum((x.get("topic_count") or 0) for x in docs))
    report["documents"] = {"http": r.status_code, "total": d.get("total"),
                           "listed": len(docs), "with_topics": len(topical),
                           "topics_sum": sum((x.get("topic_count") or 0) for x in docs),
                           "sample": docs[:60]}

    (out / "kb_search_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nreport ->", out / "kb_search_report.json")

    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except Exception:
            proc.kill()
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
