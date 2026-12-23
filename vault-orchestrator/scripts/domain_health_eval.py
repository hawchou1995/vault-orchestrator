#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""domain_health_eval.py — 各领域目录健康汇总（只读）。

目录无关：知识库根目录只从 --vault 或环境变量 VAULT_ROOT 取，运行期解析；
源码里没有盘符、家目录、工作目录或固定层级依赖。

发现知识库内匹配 NN-Name-Slug 的域目录，逐域统计并给出 0-100 分与字母等级：
  文件数 / 总字节 / 最新·最旧 mtime / 距上次变更天数 / 是否存在 index-*.md /
  是否存在 AGENTS.md 或 _SPEC-*.md / 平均页大小 / 含 frontmatter 的页数 /
  含 ^[ambiguous] 或 ^[inferred] 标记的页数 / 分数与等级。

评分（满分 100）：
  index 存在            15
  AGENTS 或 _SPEC 存在  15
  新鲜度（<= stale-days）25（超期线性衰减到 0）
  frontmatter 覆盖率    25 * 覆盖率
  标记洁净度            20 * (1 - 含标记页占比)
等级：>=90 A / >=80 B / >=70 C / >=60 D / 其余 F。

用法：
  python domain_health_eval.py --vault "$VAULT_ROOT" [--json] [--stale-days 90] [--domain <NN-Name-Slug>]
退出码：0 完成；1 出错。
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass  # 老控制台：保持默认编码继续跑

DOMAIN_RE = re.compile(r"^(\d{2})-(.+)-([A-Za-z][A-Za-z0-9]*)$")
INDEX_RE = re.compile(r"^index-.+\.md$", re.I)
SPEC_RE = re.compile(r"^_SPEC-.*\.md$", re.I)
FM_RE = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|$)", re.S)
MARK_RE = re.compile(r"\^\[(?:ambiguous|inferred)\]")


def resolve_vault(cli_value):
    """知识库根目录：--vault > $VAULT_ROOT；都没有则明确报错，不猜默认位置。"""
    raw = (cli_value or os.environ.get("VAULT_ROOT") or "").strip()
    if not raw:
        raise SystemExit("缺少知识库根目录：请传 --vault，或先设置环境变量 VAULT_ROOT。")
    root = Path(raw).resolve()
    if not root.is_dir():
        raise SystemExit("知识库根目录不存在或不是目录：%s" % raw)
    return root


def discover_domains(root):
    out = []
    try:
        entries = sorted(root.iterdir())
    except OSError as exc:
        raise SystemExit("知识库根目录无法读取: %s" % exc)
    for entry in entries:
        if entry.is_dir() and DOMAIN_RE.match(entry.name):
            out.append(entry.name)
    return out


def scan_domain(root, name, now):
    d = root / name
    files, total = [], 0
    newest = oldest = None
    fm_count = mark_count = 0
    top_index = top_spec = False
    for entry in d.iterdir():
        if INDEX_RE.match(entry.name):
            top_index = True
        if entry.name.lower() == "agents.md" or SPEC_RE.match(entry.name):
            top_spec = True
    for dirpath, dirnames, filenames in os.walk(d):
        dirnames[:] = sorted(x for x in dirnames
                             if not x.startswith(".") and not x.startswith("_bak"))
        for fname in sorted(filenames):
            if not fname.lower().endswith((".md", ".markdown")):
                continue
            page = Path(dirpath) / fname
            try:
                st = page.stat()
                raw = page.read_bytes()
            except OSError:
                continue
            files.append(page)
            total += st.st_size
            mt = datetime.datetime.fromtimestamp(st.st_mtime)
            newest = mt if newest is None else max(newest, mt)
            oldest = mt if oldest is None else min(oldest, mt)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", "replace")
            if FM_RE.match(text):
                fm_count += 1
            if MARK_RE.search(text):
                mark_count += 1

    n = len(files)
    days = (now - newest).days if newest else None
    avg = int(total / n) if n else 0
    fm_ratio = fm_count / n if n else 0.0
    mark_ratio = mark_count / n if n else 0.0
    return {
        "domain": name,
        "fileCount": n,
        "totalBytes": total,
        "avgPageBytes": avg,
        "newestMtime": newest.isoformat(timespec="seconds") if newest else None,
        "oldestMtime": oldest.isoformat(timespec="seconds") if oldest else None,
        "daysSinceChange": days,
        "hasIndex": top_index,
        "hasAgentsOrSpec": top_spec,
        "frontmatterPages": fm_count,
        "markedPages": mark_count,
        "_fm_ratio": fm_ratio,
        "_mark_ratio": mark_ratio,
    }


def score(d, stale_days):
    s = 0.0
    s += 15 if d["hasIndex"] else 0
    s += 15 if d["hasAgentsOrSpec"] else 0
    if d["daysSinceChange"] is None:
        fresh = 0.0
    else:
        days = d["daysSinceChange"]
        fresh = (1.0 if days <= stale_days
                 else max(0.0, 1.0 - (days - stale_days) / max(stale_days, 1)))
    s += 25 * fresh
    s += 25 * d["_fm_ratio"]
    s += 20 * (1.0 - d["_mark_ratio"])
    return int(round(max(0, min(100, s))))


def grade(v):
    return "A" if v >= 90 else "B" if v >= 80 else "C" if v >= 70 else "D" if v >= 60 else "F"


def main():
    ap = argparse.ArgumentParser(description="知识库各领域目录健康汇总（只读）")
    ap.add_argument("--vault", help="知识库根目录（默认取环境变量 VAULT_ROOT）")
    ap.add_argument("--domain", help="只评估某个 NN-Name-Slug 域目录")
    ap.add_argument("--stale-days", type=int, default=90, help="超过多少天视为陈旧（默认 90）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    vault = resolve_vault(args.vault)
    now = datetime.datetime.now()
    domains = discover_domains(vault)
    if args.domain:
        if args.domain not in domains:
            print("domain 不存在或不符合 NN-Name-Slug: %s" % args.domain, file=sys.stderr)
            return 1
        domains = [args.domain]

    rows = []
    for name in domains:
        d = scan_domain(vault, name, now)
        d["score"] = score(d, args.stale_days)
        d["grade"] = grade(d["score"])
        d["stale"] = (d["daysSinceChange"] is None) or (d["daysSinceChange"] > args.stale_days)
        d["frontmatterRatio"] = round(d.pop("_fm_ratio"), 3)
        d["markedRatio"] = round(d.pop("_mark_ratio"), 3)
        rows.append(d)

    rows.sort(key=lambda r: r["score"])
    out = {"vault": vault.as_posix(), "staleDays": args.stale_days,
           "domainCount": len(rows), "domains": rows}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print("== domain health: %s (stale-days=%d) ==" % (vault.as_posix(), args.stale_days))
    print("%-34s %5s %9s %7s %5s %3s %4s %s"
          % ("domain", "files", "bytes", "avg", "days", "fm", "mk", "score"))
    for r in rows:
        print("%-34s %5d %9d %7d %5s %3d %4d %3d %s%s" % (
            r["domain"], r["fileCount"], r["totalBytes"], r["avgPageBytes"],
            "-" if r["daysSinceChange"] is None else r["daysSinceChange"],
            r["frontmatterPages"], r["markedPages"], r["score"], r["grade"],
            " STALE" if r["stale"] else ""))
    stale = [r["domain"] for r in rows if r["stale"]]
    print("stale domains (%d): %s" % (len(stale), ", ".join(stale) if stale else "none"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("内部错误: %s" % exc, file=sys.stderr)
        sys.exit(1)
