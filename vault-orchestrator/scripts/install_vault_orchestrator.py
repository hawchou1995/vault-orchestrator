# -*- coding: utf-8 -*-
"""离线制备 vault-orchestrator 独立源包，并可选择生成本机私有配置。

源包（默认只写这个）：
    $SOURCE_PARENT/vault-orchestrator/SKILL.md
本机私有配置（仅在显式给 --config-dir 时另写，绝不进源包）：
    $CONFIG_DIR/env.local.sh, $CONFIG_DIR/activate.sh

约束：
- SOURCE_PARENT 必须是绝对路径、真实空目录，或只含内容完全相同的单一份
  vault-orchestrator/ 包；非空、符号链接/junction、含 SKILL.md 的客户端
  技能目录、含 library.json/providers.json/sync-state.json 的 Magpie 内部
  库，一律拒写。
- CONFIG_DIR 必须绝对、存在、非链接，且不落在源目录、KIT、Wiki 之下或之上；
  已有同名文件不覆盖、不删除，保留本机已经可用配置。
- 不写客户端技能目录、不写家目录、不建软链、不发布、不做全量操作。

退出码：0 成功或无需改动；1 校验失败或目标不安全；2 目标已存在且内容不同。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

REQUIRED_SECTIONS = ["何时使用", "技能治理", "工作流程", "记忆层", "报错与处理", "验收", "陷阱"]
FRONT_RE = re.compile(r"^---\s*$")
BAD_PATTERNS = [
    ("盘符路径", re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]")),
    ("双反斜线目录", re.compile(r"\\\\")),
    ("家目录缩写", re.compile("(?<![\\w])" + "~" + "/")),
    ("HOME 拼路径", re.compile("\\$" + "\\{?" + "HOME" + "\\b")),
    ("USERPROFILE", re.compile("%" + "USER" + "PROFILE" + "%|\\$env:" + "USER" + "PROFILE", re.I)),
    ("相对目录前缀", re.compile(r"(?:^|[\s\"'`(（])\.\.?/")),
]
FORBIDDEN_MARKERS = ["library.json", "providers.json", "sync-state.json"]
ENV_KEYS = [
    ("PYTHON_BIN", "python_bin"),
    ("ECC_PYTHON", "ecc_python"),
    ("KIT_DIR", "kit_dir"),
    ("VAULT_ROOT", "vault_root"),
    ("VAULT_DB", "index_db"),
    ("BACKUP_ROOT", "backup_root"),
    ("VAULT_EMBED_PY", "embed_py"),
]
ACTIVATE_TEXT = """#!/usr/bin/env bash
# 本机私有加载器：从本文件所在目录读 env.local.sh。必须 source，不可执行。
_vo_src="${BASH_SOURCE[0]:-$0}"
_vo_dir=$(CDPATH= cd -- "$(dirname -- "$_vo_src")" && pwd)
export VO_SKILL_DIR="$_vo_dir"
if [ -r "$_vo_dir/env.local.sh" ]; then . "$_vo_dir/env.local.sh"; fi
unset _vo_src _vo_dir
"""


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


def inside(child: Path, parent: Path) -> bool:
    c, p = os.path.normcase(os.path.realpath(str(child))), os.path.normcase(os.path.realpath(str(parent)))
    return c == p or c.startswith(p + os.sep)


def linked(p: Path) -> bool:
    try:
        if os.path.islink(str(p)):
            return True
        st = os.lstat(str(p))
        if getattr(st, "st_file_attributes", 0) & 0x400:  # Windows reparse point / junction
            return True
        return not same_path(p, p.absolute())
    except OSError:
        return True

def parse_front(text: str):
    lines = text.split("\n")
    if not lines or not FRONT_RE.match(lines[0]):
        return None, ["文件没有以 --- 开头的 frontmatter"]
    end = next((i for i in range(1, len(lines)) if FRONT_RE.match(lines[i])), None)
    if end is None:
        return None, ["frontmatter 没有闭合的 --- 行"]
    meta = {}
    for line in lines[1:end]:
        if ":" in line and not line.lstrip().startswith("#"):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, []


def check_structure(text: str):
    problems, warnings, facts = [], [], {}
    meta, errs = parse_front(text)
    problems.extend(errs)
    if meta is not None:
        facts["frontmatter"] = meta
        if meta.get("name") != "vault-orchestrator":
            problems.append("frontmatter.name 必须是 vault-orchestrator，实际为 %r" % (meta.get("name"),))
        if not meta.get("description"):
            problems.append("frontmatter.description 不能为空")
        elif len(meta["description"]) > 200:
            problems.append("frontmatter.description 超过 200 字符")
        if not re.match(r"^\d+\.\d+\.\d+$", meta.get("version", "")):
            problems.append("frontmatter.version 必须是 x.y.z，实际为 %r" % (meta.get("version"),))

    for sec in REQUIRED_SECTIONS:
        if not re.search(r"^##\s+[^\n]*" + re.escape(sec), text, re.M):
            problems.append("缺少必需小节：## " + sec)

    flow = text.split("## 工作流程", 1)
    if len(flow) == 2:
        body = flow[1].split("\n## ", 1)[0]
        found = sorted({int(m.group(1)) for m in re.finditer(r"^(\d)\.\s", body, re.M)})
        if found != list(range(1, 10)):
            problems.append("工作流程的步骤编号应为 1..9，实际为 %s" % (found or "无"))

    tilde = tick = 0
    for line in text.split("\n"):
        if re.match(r"^~{3,}", line):
            tilde += 1
        elif re.match(r"^`{3,}", line):
            tick += 1
    if tick:
        problems.append("技能内出现三反引号围栏（%d 行），请改用 ~~~" % tick)
    if tilde % 2:
        problems.append("波浪号围栏行数为奇数（%d），存在未闭合代码块" % tilde)

    for label, pat in BAD_PATTERNS:
        for m in pat.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            problems.append("禁项[%s] 第 %d 行：%r" % (label, line, m.group(0)))

    for marker in FORBIDDEN_MARKERS:
        if marker in text:
            warnings.append("正文提到 %s：确认它不是从 Magpie 内部库复制来的内容" % marker)

    facts["fences"] = tilde
    facts["lines"] = text.count("\n") + (0 if text.endswith("\n") else 1)
    return problems, warnings, facts


def check_parent(raw: str):
    p = Path(raw)
    if not p.is_absolute():
        return None, "SOURCE_PARENT 必须是绝对路径"
    if not p.exists():
        return None, "SOURCE_PARENT 不存在：%s" % raw
    if linked(p):
        return None, "SOURCE_PARENT 是符号链接或 junction，拒绝写入"
    if not p.is_dir():
        return None, "SOURCE_PARENT 不是目录"
    for marker in FORBIDDEN_MARKERS:
        if (p / marker).exists():
            return None, "SOURCE_PARENT 含 %s，疑似 Magpie 内部库或客户端技能目录" % marker
    if (p / "SKILL.md").exists():
        return None, "SOURCE_PARENT 直接含 SKILL.md，疑似已有技能目录；请给一个只放待导入源的独立目录"
    extra = [e.name for e in p.iterdir() if e.name != "vault-orchestrator"]
    if extra:
        return None, "SOURCE_PARENT 非空（除 vault-orchestrator 外还有 %s），拒绝写入" % ",".join(sorted(extra)[:3])
    return p, None


def check_config_dir(raw: str, parent: Path, args):
    c = Path(raw)
    if not c.is_absolute():
        return None, "CONFIG_DIR 必须是绝对路径"
    if not c.exists():
        return None, "CONFIG_DIR 不存在：%s" % raw
    if linked(c):
        return None, "CONFIG_DIR 是符号链接或 junction，拒绝写入"
    if not c.is_dir():
        return None, "CONFIG_DIR 不是目录"
    for other, label in ((parent, "SOURCE_PARENT"), (Path(args.kit_dir) if args.kit_dir else None, "KIT_DIR"),
                         (Path(args.vault_root) if args.vault_root else None, "VAULT_ROOT")):
        if other is not None and (inside(c, other) or inside(other, c)):
            return None, "CONFIG_DIR 与 %s 重叠，必须完全独立" % label
    return c, None


def build_env_text(args):
    rows = []
    for key, attr in ENV_KEYS:
        val = getattr(args, attr, None)
        if val:
            rows.append("export %s=%s" % (key, shlex.quote(str(val))))
    head = ["# 本机私有配置：仅本机使用，不进入源包、不上传、不进知识库。",
            "# 已有同名文件不会被覆盖或删除；需要更新请先人工核对。", ""]
    return "\n".join(head + rows) + "\n" if rows else None


def write_config(cfg: Path, args, report):
    env_path, act_path = cfg / "env.local.sh", cfg / "activate.sh"
    env_text = build_env_text(args)
    if env_text is None:
        report.setdefault("warnings", []).append("未提供任何环境取值，CONFIG_DIR 只生成 activate.sh")
    if env_path.exists():
        report["env_file"] = "env.local.sh（已存在，保留不覆盖）"
    elif env_text is not None:
        with env_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(env_text)
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
        report["env_file"] = "env.local.sh"
    if act_path.exists():
        report["activate_file"] = "activate.sh（已存在，保留不覆盖）"
    else:
        with act_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(ACTIVATE_TEXT)
        report["activate_file"] = "activate.sh"


def prepare(args):
    src = Path(args.source).expanduser()
    if not src.is_file():
        return 1, {"error": "技能正文文件不存在", "source": src.name}
    text = read_text(src)
    problems, warnings, facts = check_structure(text)
    report = {"source": src.name, "action": "checked", "problems": problems, "warnings": warnings, "facts": facts}
    if problems:
        return 1, report

    parent, bad = check_parent(args.source_parent)
    if bad:
        report["problems"].append(bad)
        return 1, report

    cfg = None
    if args.config_dir:
        cfg, bad = check_config_dir(args.config_dir, parent, args)
        if bad:
            report["problems"].append(bad)
            return 1, report

    dest, skill_md = parent / "vault-orchestrator", parent / "vault-orchestrator" / "SKILL.md"
    report["target"] = "vault-orchestrator/SKILL.md"
    if dest.exists():
        if not dest.is_dir():
            report["problems"].append("目标同名但不是目录，拒绝")
            return 1, report
        extra = [e.name for e in dest.iterdir() if e.name != "SKILL.md"]
        if extra:
            report["problems"].append("目标目录含额外内容（%s），拒绝猜测" % ",".join(sorted(extra)[:3]))
            return 2, report
        if not skill_md.exists():
            report["problems"].append("目标目录缺 SKILL.md，拒绝猜测，请换空目录")
            return 2, report
        if read_text(skill_md) != text:
            report["problems"].append("目标已存在且内容不同，拒绝覆盖；换一个空目录或人工合并")
            return 2, report
        report["action"] = "unchanged"
    else:
        if not args.prepare:
            report["action"] = "would-create"
        else:
            dest.mkdir(parents=True, exist_ok=False)
            with skill_md.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            report["action"] = "created"

    if cfg is not None and args.prepare:
        write_config(cfg, args, report)
        report["config_dir"] = "已写入（不进入源包）"
    elif cfg is not None:
        report["config_dir"] = "预演：--prepare 时才写"

    if report["action"] in ("created", "unchanged"):
        report["next"] = "在 Magpie 里添加本地来源时选 %s（含 SKILL.md 的子目录），不要选父目录" % "vault-orchestrator"
    return 0, report


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="离线制备 vault-orchestrator 独立源包（可选生成私有配置）")
    ap.add_argument("--source", required=True, help="技能正文文件")
    ap.add_argument("--source-parent", required=True,
                    help="绝对路径的独立目录：空目录，或只含内容相同的单一份 vault-orchestrator/")
    ap.add_argument("--config-dir", help="可选的绝对路径私有配置目录；不落在源目录/KIT/Wiki；显式给出才生成")
    ap.add_argument("--check", action="store_true", help="只校验与预演，不写盘（缺省行为）")
    ap.add_argument("--prepare", action="store_true", help="正式制备（与 --check 互斥）")
    for key, attr in ENV_KEYS:
        ap.add_argument("--" + attr.replace("_", "-"), dest=attr, help="写入 env.local.sh 的 %s" % key)
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()
    if args.check and args.prepare:
        ap.error("--check 与 --prepare 不能同时使用")

    rc, report = prepare(args)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("动作：" + report.get("action", "?"))
        if report.get("facts"):
            f = report["facts"]
            print("行数：%s｜围栏行：%s" % (f.get("lines", "?"), f.get("fences", "?")))
        if report.get("target"):
            print("目标：" + report["target"])
        for w in report.get("warnings", []):
            print("提示：" + w)
        for p in report.get("problems", []):
            print("问题：" + p, file=sys.stderr)
        if report.get("error"):
            print("错误：" + report["error"], file=sys.stderr)
        if report.get("config_dir"):
            print("私有配置：" + report["config_dir"])
        if report.get("env_file"):
            print("  env.local.sh：" + report["env_file"])
        if report.get("activate_file"):
            print("  activate.sh：" + report["activate_file"])
        if report.get("next"):
            print("下一步：" + report["next"])
    return rc


if __name__ == "__main__":
    sys.exit(main())
