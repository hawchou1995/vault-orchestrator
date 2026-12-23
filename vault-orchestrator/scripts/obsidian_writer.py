#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""obsidian_writer.py — 知识库安全写入路径（唯一推荐的落盘入口）。

目录无关：知识库根目录只从 --vault 或环境变量 VAULT_ROOT 取，运行期解析；
源码里没有盘符、家目录、工作目录或固定层级依赖。可被其它脚本按文件路径导入，
复用 write_page()。

特性：
  * 幂等：目标文件内容一致时不做任何写入。
  * 默认 dry-run：不加 --apply 时只在内存里算计划，磁盘零改动。
  * 内容不一致时拒绝覆盖，除非显式 --force。
  * 规范化：换行统一为 LF、保证结尾换行、可补全 frontmatter（不覆盖既有键值）。
  * 越界防护：拒绝写入知识库根之外；拒绝 99-Archive / .trash 段与 _bak 前缀段；
    拒绝含 .. 的路径。
  * 可选 --log 追加审计行（时间|动作|路径|sha256 前缀）。

用法：
  python obsidian_writer.py --vault "$VAULT_ROOT" --file "<目标笔记>" \
      --content-file "<候选稿>" [--tags a,b] [--dry-run|--apply] [--force] [--log "<日志文件>"]
  python obsidian_writer.py --vault "$VAULT_ROOT" --file "<目标笔记>" \
      --content "正文" --apply

退出码：0 成功 / 无需改动；2 拒绝（越界或路径违规）；3 冲突需 --force；1 出错。
  注意：argparse 的用法错误同样以 2 退出，与「拒绝」撞码，这是 argparse 的默认行为，
  此处保持原样不改。
"""
import argparse
import datetime
import hashlib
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

FORBIDDEN_SEGMENTS = {"99-Archive", ".trash"}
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


def _inside(child, parent):
    """child 是否在 parent 之内（大小写与分隔符按平台处理）。"""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _norm_text(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return text


def render_frontmatter(fm):
    """把 {key: value|list} 渲染成 YAML frontmatter 块。"""
    lines = ["---"]
    for k, v in fm.items():
        if isinstance(v, (list, tuple)):
            lines.append("%s: [%s]" % (k, ", ".join(str(x) for x in v)))
        else:
            lines.append("%s: %s" % (k, v))
    lines.append("---")
    return "\n".join(lines) + "\n"


def ensure_frontmatter(text, fm):
    """缺则插入；已有则把缺失的键补进现有块（不覆盖既有值）。"""
    if not fm:
        return text
    m = FM_RE.match(text)
    if not m:
        return render_frontmatter(fm) + text
    block = m.group(1)
    existing = set()
    for line in block.split("\n"):
        s = line.strip()
        if ":" in s and not s.startswith("- "):
            existing.add(s.split(":", 1)[0].strip())
    add = [k for k in fm if k not in existing]
    if not add:
        return text
    extra = render_frontmatter({k: fm[k] for k in add}).split("\n")[1:-2]
    new_block = block + "\n" + "\n".join(extra)
    return "---\n" + new_block + "\n---\n" + text[m.end():]


def check_segments(rel_parts):
    """返回拒绝原因（None 表示通过）。"""
    for seg in rel_parts:
        if seg in FORBIDDEN_SEGMENTS or seg.startswith("_bak"):
            return "路径含禁止段: %s" % seg
    return None


def write_page(vault_root, rel_path, content, *, frontmatter=None, apply=False,
               force=False, log_path=None, date=None, extra_tags=None):
    """安全写一篇知识库页。apply=False 时只返回计划，不落盘。

    返回 dict: path/action/reason/changed/sha256/bytes。
    action 属于 create|update|identical|conflict|refused|plan-create|plan-update|plan-identical
    """
    root = Path(vault_root).resolve()
    rel = rel_path.replace(chr(92), "/").lstrip("/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return {"path": rel, "action": "refused", "reason": "路径含 ..", "changed": False}
    if not parts or not parts[-1].lower().endswith(".md"):
        return {"path": rel, "action": "refused", "reason": "目标必须是 .md 文件", "changed": False}
    reason = check_segments(parts)
    if reason:
        return {"path": rel, "action": "refused", "reason": reason, "changed": False}

    abs_path = (root.joinpath(*parts)).resolve()
    if not _inside(abs_path, root) or abs_path == root:
        return {"path": abs_path.as_posix(), "action": "refused",
                "reason": "越出知识库根目录", "changed": False}

    fm = dict(frontmatter or {})
    if extra_tags:
        tags = list(fm.get("tags") or [])
        tags.extend(t for t in extra_tags if t not in tags)
        fm["tags"] = tags
    if date and "date" not in fm:
        fm["date"] = date
    text = ensure_frontmatter(_norm_text(content), fm)
    payload = text.encode("utf-8")
    sha = hashlib.sha256(payload).hexdigest()
    info = {"path": abs_path.as_posix(), "changed": False, "sha256": sha, "bytes": len(payload)}

    old = None
    if abs_path.is_file():
        try:
            old = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            old = None
    if abs_path.is_file() and old == text:
        info.update(action="identical", reason="内容一致，跳过")
        return info
    if abs_path.is_file() and not force:
        info.update(action="conflict", reason="目标已存在且内容不同（需 --force）")
        return info

    action = "update" if abs_path.is_file() else "create"
    if not apply:
        info.update(action="plan-" + action, reason="dry-run")
        return info

    try:
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        info.update(action="refused", reason="写入失败: %s" % exc)
        return info
    info.update(action=action, changed=True, reason="ok")
    if log_path:
        try:
            with open(str(log_path), "a", encoding="utf-8") as lf:
                lf.write("%s|%s|%s|%s\n" % (
                    datetime.datetime.now().isoformat(timespec="seconds"),
                    action, abs_path.as_posix(), sha[:12]))
        except OSError:
            pass
    return info


def main():
    ap = argparse.ArgumentParser(description="知识库安全写入（默认 dry-run）")
    ap.add_argument("--vault", help="知识库根目录（默认取环境变量 VAULT_ROOT）")
    ap.add_argument("--file", required=True, help="知识库内的相对路径，例如某领域目录下的一篇 .md")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--content", help="页面正文（字符串）")
    src.add_argument("--content-file", help="页面正文来源文件")
    ap.add_argument("--tags", default="", help="逗号分隔的 tags（写入 frontmatter）")
    ap.add_argument("--date", help="frontmatter date（默认今天）")
    ap.add_argument("--apply", action="store_true", help="真正写盘（缺省则 dry-run）")
    ap.add_argument("--dry-run", action="store_true", help="显式 dry-run（与默认一致）")
    ap.add_argument("--force", action="store_true", help="允许覆盖内容不同的既有文件")
    ap.add_argument("--log", help="审计日志文件路径，追加一行")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    if args.content_file:
        try:
            content = Path(args.content_file).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print("正文来源文件读取失败: %s" % exc, file=sys.stderr)
            return 1
    elif args.content is not None:
        content = args.content
    else:
        content = sys.stdin.read()

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    fm = {"tags": tags} if tags else {}
    date = args.date or datetime.date.today().isoformat()
    res = write_page(resolve_vault(args.vault), args.file, content, frontmatter=fm,
                     apply=args.apply, force=args.force, log_path=args.log, date=date)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        mode = "APPLY" if args.apply else "DRY-RUN"
        print("[%s] %s -> %s (%s)" % (mode, args.file, res["action"], res.get("reason", "")))
        if not args.apply and res["action"].startswith("plan-"):
            print("  磁盘未改动（未传 --apply）。")

    if res["action"] == "refused":
        return 2
    if res["action"] == "conflict":
        return 3
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print("内部错误: %s" % exc, file=sys.stderr)
        sys.exit(1)
