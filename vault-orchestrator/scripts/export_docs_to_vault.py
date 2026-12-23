#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""export_docs_to_vault.py — 把本地已抽取的文档包转换为知识库页面。

目录无关：知识库根目录只从 --vault 或环境变量 VAULT_ROOT 取；obsidian_writer.py
按 --writer > $OBSIDIAN_WRITER > 与本脚本同目录 的顺序查找，不依赖工作目录。

输入：一个只含 .md / .txt 的源目录（本地文件，不联网、不需要任何外部凭据）。
输出：<知识库>/<目标域>/<子目录>/ 下的页面 + 一个 index-*.md 清单。

流程：发现输入文件 -> 每个文件生成带 frontmatter 的页 -> 源文件名映射为
安全文件名 -> 追加导入清单 -> 打印台账。默认 dry-run，磁盘零改动；仅 --apply
才落盘；拒绝越界路径与禁止段。复用 obsidian_writer.write_page。

用法：
  python export_docs_to_vault.py --source <dir> --target-domain <NN-Name-Slug> \
      --out-subdir _kb/<子集名> --vault "$VAULT_ROOT" [--limit N] [--apply] [--json] [--force]
退出码：0 完成；2 有拒绝项；1 出错（argparse 用法错误同样以 2 退出）。
"""
import argparse
import datetime
import importlib.util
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
ILLEGAL_RE = re.compile(r"[<>:\"/" + chr(92) + r"|?*\x00-\x1f]")
FORBIDDEN_SEGMENTS = {"99-Archive", ".trash"}
MAX_STEM = 80


def resolve_vault(cli_value):
    """知识库根目录：--vault > $VAULT_ROOT；都没有则明确报错，不猜默认位置。"""
    raw = (cli_value or os.environ.get("VAULT_ROOT") or "").strip()
    if not raw:
        raise SystemExit("缺少知识库根目录：请传 --vault，或先设置环境变量 VAULT_ROOT。")
    root = Path(raw).resolve()
    if not root.is_dir():
        raise SystemExit("知识库根目录不存在或不是目录：%s" % raw)
    return root


def load_writer(cli_value=None):
    """找 obsidian_writer.py：--writer > $OBSIDIAN_WRITER > 本脚本同目录。"""
    here = Path(__file__).resolve().parent
    cands = []
    if cli_value:
        cands.append(Path(cli_value))
    if os.environ.get("OBSIDIAN_WRITER"):
        cands.append(Path(os.environ["OBSIDIAN_WRITER"]))
    cands.append(here / "obsidian_writer.py")
    for p in cands:
        if p.is_file():
            spec = importlib.util.spec_from_file_location("obsidian_writer", str(p))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise SystemExit("找不到 obsidian_writer.py：请用 --writer <路径>，把该文件与本脚本"
                     "放在同一目录，或设置环境变量 OBSIDIAN_WRITER。")


def safe_stem(name):
    """源文件名 -> 知识库安全文件名主干。"""
    s = Path(name).stem
    s = ILLEGAL_RE.sub("-", s)
    s = re.sub(r"\s+", "-", s.strip())
    s = re.sub(r"-{2,}", "-", s).strip("-.").strip()
    if len(s) > MAX_STEM:
        s = s[:MAX_STEM].rstrip("-.")
    return s or "untitled"


def discover(source):
    out = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for f in sorted(filenames):
            if f.lower().endswith((".md", ".txt")):
                out.append(Path(dirpath) / f)
    return sorted(out)


def check_out_path(target_domain, out_subdir):
    joined = target_domain.replace(chr(92), "/") + "/" + out_subdir.replace(chr(92), "/")
    parts = [p for p in joined.split("/") if p]
    if not DOMAIN_RE.match(target_domain):
        return "target-domain 不符合 NN-Name-Slug: %s" % target_domain
    for seg in parts:
        if seg in FORBIDDEN_SEGMENTS or seg.startswith("_bak") or seg == "..":
            return "输出路径含禁止段: %s" % seg
    return None


def domain_tag(target_domain):
    m = DOMAIN_RE.match(target_domain)
    return (m.group(3).lower() if m else "kb")


def main():
    ap = argparse.ArgumentParser(description="本地文档包 -> 知识库页面导出器")
    ap.add_argument("--source", required=True, help="来源目录（.md / .txt）")
    ap.add_argument("--target-domain", required=True, help="目标域目录，形如 NN-Name-Slug")
    ap.add_argument("--out-subdir", required=True, help="域内子目录，如 _kb/<子集名>")
    ap.add_argument("--vault", help="知识库根目录（默认取环境变量 VAULT_ROOT）")
    ap.add_argument("--writer", help="obsidian_writer.py 路径（默认 $OBSIDIAN_WRITER，"
                                     "否则与本脚本同目录）")
    ap.add_argument("--source-label", default="ima", help="来源标签，写进 frontmatter（默认 ima）")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个文件（0=不限）")
    ap.add_argument("--apply", action="store_true", help="真正写盘（缺省 dry-run）")
    ap.add_argument("--force", action="store_true", help="允许覆盖内容不同的既有文件")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    source = Path(args.source).resolve()
    if not source.is_dir():
        print("来源目录不存在: %s" % args.source, file=sys.stderr)
        return 1
    bad = check_out_path(args.target_domain, args.out_subdir)
    if bad:
        print("拒绝: %s" % bad, file=sys.stderr)
        return 2

    vault = resolve_vault(args.vault)
    writer = load_writer(args.writer)
    files = discover(source)
    if args.limit and args.limit > 0:
        files = files[:args.limit]
    today = datetime.date.today().isoformat()
    subdir = args.out_subdir.strip("/")
    base_tags = [args.source_label, domain_tag(args.target_domain), subdir.split("/")[-1]]

    ledger, imported = [], []
    for src in files:
        origin = src.relative_to(source).as_posix()
        try:
            text = src.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            ledger.append({"source": origin, "action": "skip", "reason": "读取失败: %s" % exc})
            continue
        stem = safe_stem(src.name)
        rel_out = "%s/%s/%s.md" % (args.target_domain, subdir, stem)
        fm = {"tags": base_tags, "source": args.source_label, "origin": origin, "date": today}
        res = writer.write_page(vault, rel_out, text, frontmatter=fm, apply=args.apply,
                                force=args.force, date=today)
        ledger.append({"source": origin, "target": rel_out,
                       "action": res["action"], "reason": res.get("reason", "")})
        if res["action"] in ("create", "update", "plan-create", "plan-update", "identical"):
            imported.append((stem, origin))

    # index 清单
    idx_name = "index-%s.md" % (safe_stem(subdir.split("/")[-1]) or args.source_label)
    idx_rel = "%s/%s/%s" % (args.target_domain, subdir, idx_name)
    lines = ["# 导入清单", "",
             "- 来源目录: `%s`" % source.name,
             "- 生成日期: %s" % today,
             "- 页数: %d" % len(imported), "",
             "| 页面 | 来源 |", "| --- | --- |"]
    for stem, origin in imported:
        lines.append("| [[%s]] | %s |" % (stem, origin))
    idx_res = writer.write_page(vault, idx_rel, "\n".join(lines) + "\n",
                                frontmatter={"tags": base_tags + ["索引"],
                                             "source": args.source_label, "date": today},
                                apply=args.apply, force=args.force, date=today)
    ledger.append({"source": "(index)", "target": idx_rel,
                   "action": idx_res["action"], "reason": idx_res.get("reason", "")})

    refused = [r for r in ledger if r["action"] == "refused"]
    out = {"vault": vault.as_posix(), "source": source.as_posix(),
           "targetDomain": args.target_domain, "outSubdir": subdir,
           "mode": "apply" if args.apply else "dry-run",
           "inputCount": len(files), "importedCount": len(imported),
           "indexPath": idx_rel, "ledger": ledger}
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("== export docs -> vault [%s] ==" % out["mode"])
        print("source=%s  target=%s/%s  inputs=%d"
              % (source.as_posix(), args.target_domain, subdir, len(files)))
        for row in ledger:
            print("  [%s] %s -> %s %s"
                  % (row["action"], row["source"], row["target"], row["reason"]))
        print("index: %s" % idx_rel)
        if not args.apply:
            print("磁盘未改动（未传 --apply）。")
    return 2 if refused else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("内部错误: %s" % exc, file=sys.stderr)
        sys.exit(1)
