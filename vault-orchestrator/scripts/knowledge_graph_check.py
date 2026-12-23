#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""knowledge_graph_check.py — 全库知识图谱完整性（只读）。

目录无关：知识库根目录只从 --vault 或环境变量 VAULT_ROOT 取，运行期解析；
源码里没有盘符、家目录、工作目录或固定层级依赖。

刻意窄于全库健康巡检：不重复 frontmatter / 命名 / 重复页 / inbox / 结构 检查，
只关注「链接图 + 标签图」。

报告项：
  * brokenLinks      出链 [[...]] 指向不存在的页
  * zeroInbound      零入链页面
  * zeroOutbound     零出链页面
  * danglingEmbeds   悬空嵌入 ![[...]]
  * duplicateTargets 仅大小写 / 空白不同的重复链接目标
  * collidingNames   仅大小写 / 空白不同的重复页面名
  * tagInventory     标签清单 + 计数
  * tagOrphans       每个标签下的孤立页（零入链）

用法：
  python knowledge_graph_check.py --vault "$VAULT_ROOT" [--json] [--top N] [--domain <NN-Name-Slug>]
退出码：0 完成；1 出错。
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass  # 老控制台：保持默认编码继续跑

SKIP_DIRS = {"_output", "_projects", "_sources", ".obsidian", ".git", "node_modules", ".trash"}
LINK_RE = re.compile(r"(!?)\[\[([^\]\n]+)\]\]")
FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)


def resolve_vault(cli_value):
    """知识库根目录：--vault > $VAULT_ROOT；都没有则明确报错，不猜默认位置。"""
    raw = (cli_value or os.environ.get("VAULT_ROOT") or "").strip()
    if not raw:
        raise SystemExit("缺少知识库根目录：请传 --vault，或先设置环境变量 VAULT_ROOT。")
    root = Path(raw).resolve()
    if not root.is_dir():
        raise SystemExit("知识库根目录不存在或不是目录：%s" % raw)
    return root


def _skip_dir(name):
    return (name.startswith(".") or name in SKIP_DIRS
            or name.startswith("_bak") or name.startswith("_archive"))


def norm_key(s):
    return re.sub(r"\s+", " ", s.strip()).lower()


def link_target(raw):
    return raw.split("|", 1)[0].split("#", 1)[0].strip()


def parse_tags(text):
    m = FM_RE.match(text)
    if not m:
        return []
    tags = []
    lines = m.group(1).split("\n")
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("tags:"):
            continue
        val = s.split(":", 1)[1].strip()
        if val.startswith("[") and val.endswith("]"):
            tags = [t.strip().strip("\"'") for t in val[1:-1].split(",") if t.strip()]
        else:
            # 块式列表
            for nxt in lines[i + 1:]:
                t = nxt.strip()
                if t.startswith("- "):
                    tags.append(t[2:].strip().strip("\"'"))
                elif t and not t.startswith("#"):
                    break
    return [t for t in tags if t]


def collect(root, domain=None):
    base = root
    if domain:
        base = root / domain
        if not base.is_dir():
            raise SystemExit("domain 不存在: %s" % domain)
    pages = {}  # rel_noext -> {"path":.., "stem":.., "out":set, "embed":set, "tags":[]}
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith((".md", ".markdown")):
                continue
            page = Path(dirpath) / name
            rel = page.relative_to(root).as_posix().rsplit(".", 1)[0]
            try:
                text = page.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            out, emb = set(), set()
            for bang, raw in LINK_RE.findall(text):
                t = link_target(raw)
                if not t:
                    continue
                if bang:
                    emb.add(t)
                else:
                    out.add(t)
            pages[rel] = {"path": page.as_posix(), "stem": page.stem,
                          "out": out, "embed": emb, "tags": parse_tags(text)}
    return pages


def main():
    ap = argparse.ArgumentParser(description="知识库知识图谱完整性检查（只读）")
    ap.add_argument("--vault", help="知识库根目录（默认取环境变量 VAULT_ROOT）")
    ap.add_argument("--domain", help="只检查某个 NN-Name-Slug 域目录")
    ap.add_argument("--top", type=int, default=20, help="各列表最多展示多少条（默认 20）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    vault = resolve_vault(args.vault)
    pages = collect(vault, args.domain)
    # 解析索引：stem 与 rel 路径（含去空白变体）
    lookup = defaultdict(list)
    for rel, meta in pages.items():
        lookup[norm_key(meta["stem"])].append(rel)
        lookup[re.sub(r"\s+", "", norm_key(meta["stem"]))].append(rel)
        lookup[norm_key(rel)].append(rel)
        lookup[re.sub(r"\s+", "", norm_key(rel))].append(rel)

    inbound = Counter()
    broken, dangling = defaultdict(list), defaultdict(list)
    target_variants = defaultdict(set)  # 归一化目标 -> 原始写法集合
    for rel, meta in pages.items():
        for raw in meta["out"]:
            target_variants[norm_key(raw)].add(raw)
            hits = lookup.get(norm_key(raw)) or lookup.get(re.sub(r"\s+", "", norm_key(raw)))
            if not hits:
                broken[rel].append(raw)
            else:
                for h in hits:
                    inbound[h] += 1
        for raw in meta["embed"]:
            hits = lookup.get(norm_key(raw)) or lookup.get(re.sub(r"\s+", "", norm_key(raw)))
            if not hits:
                dangling[rel].append(raw)

    zero_in = sorted(r for r in pages if inbound[r] == 0)
    zero_out = sorted(r for r in pages if not pages[r]["out"])
    dup_targets = sorted(k for k, v in target_variants.items() if len(v) > 1)
    collide = sorted(k for k, v in lookup.items() if len(set(v)) > 1 and " " not in k)

    tag_inv = Counter()
    tag_members = defaultdict(list)
    for rel, meta in pages.items():
        for t in meta["tags"]:
            tag_inv[t] += 1
            tag_members[t].append(rel)
    tag_orphans = {t: sorted(p for p in tag_members[t] if inbound[p] == 0) for t in tag_inv}
    tag_orphans = {t: v for t, v in tag_orphans.items() if v}

    top = args.top
    out = {
        "vault": vault.as_posix(),
        "domain": args.domain,
        "pageCount": len(pages),
        "brokenLinks": {k: v for k, v in list(broken.items())[:top]},
        "brokenLinkCount": sum(len(v) for v in broken.values()),
        "danglingEmbeds": {k: v for k, v in list(dangling.items())[:top]},
        "danglingEmbedCount": sum(len(v) for v in dangling.values()),
        "zeroInbound": zero_in[:top],
        "zeroInboundCount": len(zero_in),
        "zeroOutbound": zero_out[:top],
        "zeroOutboundCount": len(zero_out),
        "duplicateTargets": [sorted(target_variants[k]) for k in dup_targets[:top]],
        "collidingNames": [sorted(set(lookup[k])) for k in collide[:top]],
        "tagInventory": dict(tag_inv.most_common(top)),
        "tagCount": len(tag_inv),
        "tagOrphans": {t: v[:top] for t, v in list(tag_orphans.items())[:top]},
    }

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print("== knowledge graph: %s%s ==" % (vault.as_posix(),
                                           (" [" + args.domain + "]") if args.domain else ""))
    print("pages: %d  tags: %d" % (out["pageCount"], out["tagCount"]))
    print("brokenLinks: %d (页数 %d)" % (out["brokenLinkCount"], len(broken)))
    for rel in list(broken)[:top]:
        print("   ! %s -> %s" % (rel, ", ".join(broken[rel][:5])))
    print("danglingEmbeds: %d (页数 %d)" % (out["danglingEmbedCount"], len(dangling)))
    for rel in list(dangling)[:top]:
        print("   ! %s -> %s" % (rel, ", ".join(dangling[rel][:5])))
    print("zeroInbound: %d   zeroOutbound: %d"
          % (out["zeroInboundCount"], out["zeroOutboundCount"]))
    for rel in zero_in[:top]:
        print("   - in : %s" % rel)
    for rel in zero_out[:top]:
        print("   - out: %s" % rel)
    print("duplicateTargets: %d" % len(dup_targets))
    for k in dup_targets[:top]:
        print("   ~ %s" % sorted(target_variants[k]))
    print("top tags: %s" % ", ".join("%s=%d" % (t, c)
                                     for t, c in tag_inv.most_common(min(top, 10))))
    print("tagOrphans: %s" % ", ".join("%s=%d" % (t, len(v))
                                       for t, v in list(tag_orphans.items())[:10]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("内部错误: %s" % exc, file=sys.stderr)
        sys.exit(1)
