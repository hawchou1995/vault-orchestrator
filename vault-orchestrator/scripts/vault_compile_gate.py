#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vault_compile_gate.py — 单页发布前的验收门禁（candidate compile gate）。

只校验「即将写入知识库的一篇候选 Markdown 页」，在发布前拦截；不扫描整库，
也不替代事后的全库巡检与健康汇总。

目录无关：知识库根目录只从 --vault 或环境变量 VAULT_ROOT 取，运行期解析；
源码里没有盘符、家目录、工作目录或固定层级依赖。

检查项：
  a) frontmatter 存在且可解析（轻量，仅标准库）                    -> error
  b) 必需键存在（--require-keys，默认 tags）                       -> error
  c) 内部 [[wikilink]] 能解析到已存在的页                          -> warning（--strict 升级为 error）
  d) 文件名 / 标题无非法字符且不过长                              -> error
  e) 正文不泄漏本地绝对路径（盘符路径 / file 协议 URL）            -> warning（--strict 升级为 error）
  f) 不含明显密钥形状（sk- / Bearer / api_key 赋值 / 云厂商 token） -> 永远 error

用法：
  python vault_compile_gate.py <candidate.md> --vault "$VAULT_ROOT"
  python vault_compile_gate.py --file <candidate.md> --vault "$VAULT_ROOT" \
      --require-keys tags,source --strict --json
退出码：0 通过；2 拒绝发布；1 内部错误。
  注意：argparse 的用法错误（缺参数、未知参数）同样以 2 退出，与「拒绝发布」撞码，
  这是 argparse 的默认行为，此处保持原样不改。
"""
import argparse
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

SKIP_DIRS = {"_output", "_projects", "_sources", ".obsidian", ".git", "node_modules", ".trash"}
BACKSLASH = chr(92)
ILLEGAL_CHARS = set('<>:"/|?*') | {BACKSLASH}
MAX_STEM = 120
MAX_TITLE = 160

FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
WIKILINK_RE = re.compile(r"(!?)\[\[([^\]\n]+)\]\]")
# 盘符路径（字母 + 冒号 + 分隔符）或 file 协议 URL。分隔符字符类用 chr(92) 拼接，
# 源码里不出现反斜线字面量，便于原样进部署文档。
SEP_CLASS = "[" + BACKSLASH + "/]"
ABS_PATH_RE = re.compile(r"(?<![0-9A-Za-z_:/])[A-Za-z]:" + SEP_CLASS + r"|file:[/][/]")
SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9]{16,}"), "OpenAI 风格密钥 sk-..."),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer token"),
    (re.compile(r"(?i)\b(?:api[_-]?key|apikey|secret|access[_-]?token|password|passwd)\b"
                r"\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']"), "api_key/secret 赋值"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS Access Key"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "GitHub token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "Slack token"),
]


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


def iter_pages(root):
    """遍历知识库内的 Markdown 页，跳过隐藏/私有/归档目录。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
        for name in sorted(filenames):
            if name.lower().endswith((".md", ".markdown")):
                yield Path(dirpath) / name


def vault_names(root):
    """返回可解析的页面名集合（小写 stem / 相对路径，另含去空白变体）。"""
    names = set()
    for page in iter_pages(root):
        stem = page.stem
        rel = page.relative_to(root).as_posix().rsplit(".", 1)[0]
        for s in (stem, rel):
            names.add(s.lower())
            names.add(re.sub(r"\s+", "", s).lower())
    return names


def parse_frontmatter(text):
    """轻量解析 frontmatter，返回 (keys_dict|None, problems)。"""
    m = FM_RE.match(text)
    if not m:
        return None, ["缺少 frontmatter（文件需以 --- 开头，并以 --- 结束）"]
    keys, problems = {}, []
    for i, line in enumerate(m.group(1).split("\n"), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("- "):
            continue  # 属于上一个键的列表项
        if ":" not in s:
            problems.append("frontmatter 第 %d 行无法解析: %r" % (i, s))
            continue
        k, v = s.split(":", 1)
        k = k.strip()
        if not k or re.search(r"\s", k):
            problems.append("frontmatter 第 %d 行键名非法: %r" % (i, k))
            continue
        keys[k] = v.strip()
    if not keys:
        problems.append("frontmatter 未解析出任何键")
    return keys, problems


def resolve_link(raw, names):
    t = raw.split("|", 1)[0].split("#", 1)[0].strip()
    if not t:
        return True  # 纯锚点 / 纯片段链接
    key = t.lower().lstrip("/")
    return key in names or re.sub(r"\s+", "", key) in names


def run_checks(path, vault, require_keys):
    errors, warnings, checks = [], [], {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"errors": ["无法读取候选文件: %s" % exc], "warnings": [], "checks": {}}

    stem = path.stem

    # (a)(b) frontmatter
    keys, fm_problems = parse_frontmatter(text)
    checks["frontmatterPresent"] = keys is not None
    checks["frontmatterKeys"] = sorted(keys or [])
    errors.extend("frontmatter: " + p for p in fm_problems)
    missing = [k for k in require_keys if not keys or k not in keys]
    checks["missingRequiredKeys"] = missing
    errors.extend("缺少必需 frontmatter 键: %s" % k for k in missing)

    # (c) wikilinks
    names = vault_names(vault)
    broken, total_links = [], 0
    for _bang, raw in WIKILINK_RE.findall(text):
        total_links += 1
        if not resolve_link(raw, names):
            broken.append(raw.strip())
    checks["wikilinks"] = total_links
    checks["brokenLinks"] = sorted(set(broken))
    warnings.extend("断链 [[%s]] 在知识库中不存在" % b for b in checks["brokenLinks"])

    # (d) 文件名 / 标题
    bad_chars = sorted(c for c in set(stem) if c in ILLEGAL_CHARS)
    title = (keys or {}).get("title", "").strip().strip("\"'")
    checks["illegalChars"] = ["[backslash]" if c == BACKSLASH else c for c in bad_chars]
    if bad_chars:
        shown = "".join("[backslash]" if c == BACKSLASH else c for c in bad_chars)
        errors.append("文件名含非法字符: %s" % shown)
    checks["stemLength"] = len(stem)
    if len(stem) > MAX_STEM:
        errors.append("文件名过长（%d > %d）" % (len(stem), MAX_STEM))
    if title and len(title) > MAX_TITLE:
        errors.append("frontmatter title 过长（%d > %d）" % (len(title), MAX_TITLE))

    # (e) 正文绝对路径泄漏
    m = FM_RE.match(text)
    body = text[m.end():] if m else text
    leaks = sorted(set(ABS_PATH_RE.findall(body)))
    checks["absolutePaths"] = ["[drive]:<sep>" if s[0].isalpha() else s for s in leaks]
    warnings.extend("正文泄漏本地绝对路径（盘符）" for _ in leaks)
    warnings = sorted(set(warnings))

    # (f) 密钥形状（硬失败，扫描全文）
    found = []
    for pat, label in SECRET_PATTERNS:
        if pat.search(text):
            found.append(label)
    checks["secrets"] = found
    errors.extend("疑似泄露密钥: %s" % s for s in found)

    return {"errors": errors, "warnings": warnings, "checks": checks}


def main():
    ap = argparse.ArgumentParser(description="知识库单页发布前验收门禁")
    ap.add_argument("path", nargs="?", help="候选 Markdown 路径")
    ap.add_argument("--file", help="候选 Markdown 路径（与位置参数等价）")
    ap.add_argument("--vault", help="知识库根目录（默认取环境变量 VAULT_ROOT）")
    ap.add_argument("--require-keys", default="tags",
                    help="必需 frontmatter 键，逗号分隔（默认 tags）")
    ap.add_argument("--strict", action="store_true", help="把 warning 也视为失败")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    target = args.file or args.path
    if not target:
        ap.error("需要候选文件路径（位置参数或 --file）")
    candidate = Path(target).resolve()
    if not candidate.is_file():
        print("候选文件不存在: %s" % target, file=sys.stderr)
        return 1
    require_keys = [k.strip() for k in args.require_keys.split(",") if k.strip()]

    res = run_checks(candidate, resolve_vault(args.vault), require_keys)
    failed = bool(res["errors"]) or (args.strict and bool(res["warnings"]))
    verdict = "REJECT" if failed else "PASS"
    out = {
        "file": candidate.as_posix(),
        "verdict": verdict,
        "ok": not failed,
        "strict": args.strict,
        "requiredKeys": require_keys,
        "errors": res["errors"],
        "warnings": res["warnings"],
        "checks": res["checks"],
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("== compile gate: %s ==" % candidate.name)
        print("verdict: %s   errors=%d warnings=%d"
              % (verdict, len(res["errors"]), len(res["warnings"])))
        for e in res["errors"]:
            print("  [ERROR] " + e)
        for w in res["warnings"]:
            print("  [WARN ] " + w)
        if not res["errors"] and not res["warnings"]:
            print("  无问题，可发布。")
    return 2 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("内部错误: %s" % exc, file=sys.stderr)
        sys.exit(1)
