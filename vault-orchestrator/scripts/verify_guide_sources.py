# -*- coding: utf-8 -*-
"""校验部署指南里内联程序的块级哈希，并生成/更新技能来源清单。

两种文档格式都支持：
  - 带标记：独占一行的 file 注释（尖括号感叹号包围，内容形如 file 冒号 文件名）紧跟围栏代码块（新格式）
  - 不带标记：按 ``### N.M`` 小节定位代码块（旧格式），用于旧清单迁移

块哈希口径（与旧清单一致）：代码块按行拼接，补一个换行，再算 SHA-256。
文档哈希口径：文件原始字节的 SHA-256。

退出码：0 全部一致；3 仅文档摘要漂移（块级仍全绿）；1 有块缺失或哈希不符。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

MARK_RE = re.compile(r"^<!--\s*file:([A-Za-z0-9._-]+)\s*-->\s*$")
SECT_RE = re.compile(r"^#{2,4}\s+(\d+(?:\.\d+)*)[.、\s]")
FENCE_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
DOC_NAME = "GUIDE_MD"


def block_sha(text: str) -> str:
    return hashlib.sha256((text + "\n").encode("utf-8")).hexdigest()


def split_blocks(lines):
    """返回 (marked, plain)。marked: [{name, section, lang, text, line}]"""
    marked, plain = [], []
    section = None
    i, n = 0, len(lines)
    pending = None
    while i < n:
        line = lines[i]
        m = SECT_RE.match(line)
        if m:
            section = m.group(1)
        mm = MARK_RE.match(line)
        if mm:
            pending = (mm.group(1), i + 1, section)
            i += 1
            continue
        fm = FENCE_RE.match(line)
        if fm:
            fence = fm.group(1)
            lang = fm.group(2).strip()
            start = i + 1
            j = i + 1
            while j < n:
                close = FENCE_RE.match(lines[j])
                if close and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence) and not close.group(2).strip():
                    break
                j += 1
            body = "\n".join(lines[start:j])
            if pending is not None:
                marked.append({"name": pending[0], "section": pending[2], "lang": lang,
                               "text": body, "line": start + 1, "mark_line": pending[1]})
                pending = None
            else:
                plain.append({"name": None, "section": section, "lang": lang,
                              "text": body, "line": start + 1})
            i = j + 1
            continue
        if pending is not None and line.strip():
            pending = None  # 标记后面不是围栏：视为普通文本，忽略该标记
        i += 1
    return marked, plain


def read_doc(path: Path):
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return raw, text.split("\n")


def load_manifest(path: Path):
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def legacy_entries(man):
    """旧清单 scripts 段与新清单 legacy.scripts 段都按名字索引。"""
    out = {}
    for key in ("scripts",):
        for name, meta in (man.get(key) or {}).items():
            out[name] = dict(meta, _origin=key)
    for name, meta in ((man.get("legacy") or {}).get("scripts") or {}).items():
        out[name] = dict(meta, _origin="legacy.scripts")
    return out


def check(args):
    doc = Path(args.doc).expanduser()
    if not doc.is_file():
        return 1, {"error": "文档不存在或不是文件", "doc": str(doc)}
    man_path = Path(args.manifest).expanduser()
    man = load_manifest(man_path)
    raw, lines = read_doc(doc)
    marked, plain = split_blocks(lines)

    report = {
        "doc": doc.name,
        "doc_sha256": hashlib.sha256(raw).hexdigest(),
        "manifest": man_path.name,
        "marked_blocks": [{"name": b["name"], "section": b["section"], "lang": b["lang"]} for b in marked],
        "plain_blocks": len(plain),
        "files": {}, "legacy": {}, "problems": [], "notes": [],
    }

    names = [b["name"] for b in marked]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        report["problems"].append("内联文件名重复出现：" + dup)
    for b in marked:
        if not b["text"].strip():
            report["problems"].append("内联块内容为空：" + b["name"])
    declared = {b["mark_line"] for b in marked}
    for idx, raw_line in enumerate(lines, 1):
        mm = MARK_RE.match(raw_line)
        if mm and idx not in declared:
            report["problems"].append("第 %d 行的 file 标记后面没有紧跟围栏，已忽略：%s" % (idx, mm.group(1)))

    if not man:
        report["problems"].append("清单不存在或为空：" + man_path.name + "；先用 --write-manifest 生成再复核")
        return 1, report
    legacy = legacy_entries(man)
    if not (man.get("files") or legacy):
        report["problems"].append("清单没有任何块条目，无法校验；先用 --write-manifest 生成")
        return 1, report

    want_doc = man.get("sha256")
    report["doc_drift"] = bool(want_doc and want_doc != report["doc_sha256"])

    # 新格式：files 段按名字比对
    for name, meta in (man.get("files") or {}).items():
        hit = [b for b in marked if b["name"] == name]
        if not hit:
            report["files"][name] = {"status": "missing"}
            report["problems"].append("清单列出的内联文件在文档中没有找到：" + name)
            continue
        b = hit[0]
        got = block_sha(b["text"])
        sec_ok = (not meta.get("section")) or str(meta["section"]) == str(b["section"])
        ok = got == meta.get("sha256") and sec_ok
        report["files"][name] = {"status": "ok" if ok else "mismatch",
                                 "section": b["section"], "sha256": got,
                                 "want": meta.get("sha256")}
        if not ok:
            report["problems"].append("块哈希或章节不一致：" + name)

    # 旧格式：按 section 在同一小节内找哈希匹配的块（旧文档没有 file 标记）
    for name, meta in legacy.items():
        want = meta.get("sha256")
        sec = str(meta.get("section") or "")
        if meta.get("stale"):
            report["legacy"][name] = {"status": "stale", "section": sec}
            report["problems"].append("清单条目标记为失效（块在文档中找不到）：" + name)
            continue
        if not want:
            continue
        named = [b for b in marked if b["name"] == name]
        pool = named or [b for b in plain if str(b["section"]) == sec]
        got_list = [block_sha(b["text"]) for b in pool]
        ok = want in got_list
        report["legacy"][name] = {"status": "ok" if ok else "mismatch", "section": sec,
                                  "candidates": len(pool), "want": want}
        if not ok:
            report["problems"].append("旧清单条目无法在文档中匹配：" + name + "（section " + sec + "）")

    if report["doc_drift"]:
        report["notes"].append("文档摘要与清单不一致；块级校验结果单独列出。用 --write-manifest 刷新。")
    rule = man.get("block_rule") or ""
    if rule and not any(k in rule for k in ("补一个换行", "trailing LF", "trailing newline")):
        report["notes"].append("清单的 block_rule 与本程序口径不同，请核对。")

    if report["problems"]:
        return 1, report
    return (3 if report["doc_drift"] else 0), report


def write_manifest(args):
    doc = Path(args.doc).expanduser()
    raw, lines = read_doc(doc)
    marked, plain = split_blocks(lines)
    old = load_manifest(Path(args.manifest).expanduser())
    files = {}
    for b in marked:
        files[b["name"]] = {"section": b["section"] or "", "sha256": block_sha(b["text"])}

    legacy = {}
    for name, meta in legacy_entries(old).items():
        sec = str(meta.get("section") or "")
        pool = [b for b in marked if b["name"] == name] or [b for b in plain if str(b["section"]) == sec]
        pick = None
        for b in pool:
            if block_sha(b["text"]) == meta.get("sha256"):
                pick = b
                break
        if pick is None:
            for b in pool:
                if b["lang"].lower() in ("python", "py"):
                    pick = b
                    break
        if pick is None and pool:
            pick = pool[0]
        entry = {"section": sec}
        if pick is not None:
            entry["sha256"] = block_sha(pick["text"])
        else:
            entry["sha256"] = meta.get("sha256") or ""
            entry["stale"] = True
        legacy[name] = entry

    man = {
        "guide": DOC_NAME,
        "version": args.version or old.get("version") or "",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "hash_rule": "sha256(raw bytes)",
        "block_rule": "sha256 of block lines joined by LF plus one trailing LF",
        "files": files,
    }
    if legacy:
        man["legacy"] = {"scripts": legacy}

    out = Path(args.manifest).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(man, ensure_ascii=False, indent=2) + "\n")
    return 0, {"written": out.name, "files": len(files), "legacy": len(legacy),
               "doc_sha256": man["sha256"]}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="校验指南内联程序的块级哈希，生成或更新来源清单")
    ap.add_argument("--doc", required=True, help="部署指南 Markdown 文件")
    ap.add_argument("--manifest", required=True, help="来源清单 JSON（不存在时配合 --write-manifest 生成）")
    ap.add_argument("--write-manifest", action="store_true", help="按文档现状重写清单")
    ap.add_argument("--version", help="写入清单的指南版本号，如 6.0")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    rc, payload = (write_manifest(args) if args.write_manifest else check(args))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if args.write_manifest:
            print("已写入清单：{written}｜内联文件 {files} 个｜旧条目 {legacy} 个".format(**payload))
            print("文档摘要：" + payload["doc_sha256"])
        else:
            print("文档摘要：" + payload.get("doc_sha256", "?"))
            for name, item in payload.get("files", {}).items():
                print("  [文件] %-32s %-9s 第 %s 节" % (name, item.get("status"), item.get("section", "")))
            for name, item in payload.get("legacy", {}).items():
                print("  [旧清单] %-30s %-9s 第 %s 节（候选 %s 块）"
                      % (name, item.get("status"), item.get("section", ""), item.get("candidates", 0)))
            for note in payload.get("notes", []):
                print("说明：" + note)
            for prob in payload.get("problems", []):
                print("问题：" + prob, file=sys.stderr)
            if payload.get("error"):
                print("错误：" + payload["error"], file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
