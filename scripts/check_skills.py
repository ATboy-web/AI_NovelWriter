#!/usr/bin/env python
"""技能目录自检：把「技能包能不能被正确解析」变成一条可进预检的命令。

## 为什么需要

技能包来自网络、格式全靠作者自觉。`skill_library.parse_skill()` 的底线是
「坏包不崩」，但**不崩 ≠ 能用**：缺 `description` 的技能匹配永远退化、
`INDEX.md` 指向不存在的文件时「按需读取」会落空、带控制字符的 frontmatter
会让整个面板显示成乱码 —— 这些问题在运行时都是静默的，只有跑一次自检才看得见。

## 检查项

| 项 | 判据 |
|---|---|
| 入口 | 技能根存在 `SKILL.md`（或 `skill.md` 等候选名） |
| frontmatter | 存在且含必填字段 `name` / `description`（都非空） |
| 重名 | 同一技能目录下 `name` 不重复（不区分大小写） |
| INDEX 引用 | `INDEX.md` 里声明的文件都存在、不越界（无死链） |
| 控制字符 | 入口与文本类文件不含 `\\x00`–`\\x08` 等不可见控制字符 |
| 体积 | 入口 ≤ `MAX_ENTRY_BYTES`；单个技能总体积 ≤ 50 MiB |

## 用法

    python scripts/check_skills.py                 # 检查默认技能目录（不存在则跳过，退出码 0）
    python scripts/check_skills.py path/to/skills  # 检查指定目录（显式路径不存在 ⇒ 退出码 1）
    python scripts/check_skills.py --json          # 机器可读输出

退出码非 0 表示发现至少一个问题。`scripts/preflight.py` 会调用它（无可选参数）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_SCRIPTS_DIR = str(Path(__file__).parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.append(_SCRIPTS_DIR)
from _console_utf8 import make_stdout_utf8_safe  # noqa: E402

from app.skill_library import (  # noqa: E402
    ENTRY_NAMES,
    MAX_ENTRY_BYTES,
    SKILL_INDEX_NAMES,
    default_skills_dir,
    first_entry_name,
    parse_frontmatter,
    parse_index_markdown,
)

#: 单个技能目录的总体积上限（含 references / assets / scripts）。
MAX_SKILL_BYTES = 50 * 1024 * 1024

#: 参与控制字符扫描的文本类扩展名（二进制素材不扫）。
TEXT_SUFFIXES = (
    ".md",
    ".markdown",
    ".txt",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".csv",
    ".tsv",
    ".sh",
    ".ps1",
    ".js",
    ".html",
    ".css",
)

#: 不属于技能内容的目录（与 `skill_library._SKIP_DIRS` 同口径）。
_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".idea", ".vscode"}

#: 不可见控制字符（`\t` `\n` `\r` 是正常文本，不算）。
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _skipped(rel_parts: tuple[str, ...]) -> bool:
    return any(part in _SKIP_DIRS for part in rel_parts)


def _control_issue(root: Path, path: Path, text: str) -> str:
    """返回第一条控制字符问题的描述；没有则返回空串。"""
    hit = _CONTROL_RE.search(text)
    if hit is None:
        return ""
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.name
    return f"{rel} 含控制字符 0x{ord(hit.group(0)):02x}"


def _is_unsafe_index_path(rel: str) -> bool:
    """`INDEX.md` 里的路径不得是绝对路径或跳出技能根。"""
    text = rel.replace("\\", "/")
    return text.startswith("/") or ".." in text.split("/")


def _audit_index(root: Path, issues: list[str]) -> None:
    index_name = first_entry_name(SKILL_INDEX_NAMES, lambda n: (root / n).is_file())
    if not index_name:
        return
    index_path = root / index_name
    try:
        size = index_path.stat().st_size
        if size > MAX_ENTRY_BYTES:
            issues.append(f"{index_name} 超过大小上限（{size} > {MAX_ENTRY_BYTES} 字节）")
            return
        text = index_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        issues.append(f"读取 {index_name} 失败：{exc}")
        return
    control = _control_issue(root, index_path, text)
    if control:
        issues.append(control)
    if text.strip() and not parse_index_markdown(text):
        issues.append(f"{index_name} 未解析出任何文件条目")
    seen: set[str] = set()
    for entry in parse_index_markdown(text):
        rel = entry.path
        if rel in seen:
            continue
        seen.add(rel)
        if _is_unsafe_index_path(rel):
            issues.append(f"{index_name} 引用了越界路径：{rel}")
            continue
        if not (root / rel).is_file():
            issues.append(f"{index_name} 引用的文件不存在：{rel}")


def audit_skill(root: Path) -> list[str]:
    """检查一个技能目录，返回问题描述列表（空列表 = 通过）。永不抛异常。"""
    root = Path(root)
    issues: list[str] = []
    if not root.is_dir():
        return [f"不是目录：{root}"]
    entry_name = first_entry_name(ENTRY_NAMES, lambda n: (root / n).is_file())
    if not entry_name:
        return ["缺少 SKILL.md"]
    entry = root / entry_name
    try:
        size = entry.stat().st_size
        if size > MAX_ENTRY_BYTES:
            return [f"{entry_name} 超过大小上限（{size} > {MAX_ENTRY_BYTES} 字节）"]
        text = entry.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [f"读取 {entry_name} 失败：{exc}"]

    meta, _body, _warnings = parse_frontmatter(text)
    if not meta:
        issues.append(f"{entry_name} 缺少 YAML frontmatter")
    else:
        for field in ("name", "description"):
            if not str(meta.get(field, "")).strip():
                issues.append(f"frontmatter 缺少必填字段：{field}")

    control = _control_issue(root, entry, text)
    if control:
        issues.append(control)

    total = 0
    for path in sorted(root.rglob("*")):
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if _skipped(rel.parts) or not path.is_file():
            continue
        try:
            file_size = path.stat().st_size
        except OSError:
            continue
        total += file_size
        if path == entry or path.suffix.lower() not in TEXT_SUFFIXES or file_size > MAX_ENTRY_BYTES:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        control = _control_issue(root, path, content)
        if control:
            issues.append(control)
    if total > MAX_SKILL_BYTES:
        issues.append(f"技能总体积超过上限（{total} > {MAX_SKILL_BYTES} 字节）")

    _audit_index(root, issues)
    return issues


def _skill_name(root: Path) -> str:
    """读技能声明的 `name`（读不到返回空串）。"""
    entry_name = first_entry_name(ENTRY_NAMES, lambda n: (root / n).is_file())
    if not entry_name:
        return ""
    try:
        text = (root / entry_name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    meta, _body, _warnings = parse_frontmatter(text)
    return str(meta.get("name", "") or "").strip()


def audit_library(root: Path) -> tuple[dict[str, list[str]], list[str]]:
    """检查整个技能目录。

    返回 `(每个技能目录的问题, 库级问题)`；库级目前只有「name 重复」——
    重复的 name 也**同时**记到涉及的技能条目上，调用方不必关心它挂在哪。
    """
    root = Path(root)
    if not root.is_dir():
        return {}, [f"不是目录：{root}"]
    # 直接传一个技能目录（根下有 SKILL.md）也认：按单技能检查，不用再包一层
    if first_entry_name(ENTRY_NAMES, lambda n: (root / n).is_file()):
        return {root.name: audit_skill(root)}, []
    skills: dict[str, list[str]] = {}
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and p.name not in _SKIP_DIRS)
    except OSError as exc:
        return {}, [f"读取技能目录失败：{exc}"]
    for child in children:
        skills[child.name] = audit_skill(child)

    by_name: dict[str, list[str]] = {}
    for dirname in skills:
        declared = _skill_name(root / dirname)
        if declared:
            by_name.setdefault(declared.lower(), []).append(dirname)
    library: list[str] = []
    for declared_lower, dirnames in by_name.items():
        if len(dirnames) < 2:
            continue
        others = "、".join(dirnames)
        library.append(f"name 重复：{declared_lower}（{others}）")
        for dirname in dirnames:
            skills[dirname].append(f"name「{declared_lower}」与其他技能重复：{others}")
    return skills, library


def _report_for(root: Path) -> dict[str, Any]:
    skills, library = audit_library(root)
    return {
        "root": str(root),
        "skipped": False,
        "ok": not any(skills.values()) and not library,
        "skills": skills,
        "library": library,
    }


def main(argv: list[str] | None = None) -> int:
    make_stdout_utf8_safe()
    parser = argparse.ArgumentParser(description="技能目录自检（frontmatter / 重名 / INDEX 引用 / 控制字符 / 体积）")
    parser.add_argument("paths", nargs="*", help="要检查的技能目录（默认 ~/.ai_novel_writer/skills）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    explicit = bool(args.paths)
    roots = [Path(p).expanduser() for p in args.paths] if explicit else [default_skills_dir()]
    results: list[dict[str, Any]] = []
    failed = False
    for root in roots:
        if not root.is_dir():
            if explicit:
                failed = True
                results.append({"root": str(root), "skipped": False, "ok": False, "error": "目录不存在"})
                if not args.json:
                    print(f"[skills] ✗ 目录不存在：{root}")
            else:
                results.append({"root": str(root), "skipped": True, "ok": True})
                if not args.json:
                    print(f"[skills] 跳过：默认技能目录不存在（{root}）")
            continue
        report = _report_for(root)
        results.append(report)
        if not report["ok"]:
            failed = True
        if args.json:
            continue
        print(f"[skills] 检查 {root}：{len(report['skills'])} 个技能")
        for name, issues in report["skills"].items():
            if issues:
                print(f"  ✗ {name}")
                for issue in issues:
                    print(f"      - {issue}")
            else:
                print(f"  ✓ {name}")
        for issue in report["library"]:
            print(f"  ✗ {issue}")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    elif failed:
        print("[skills] 未通过：请修正上面列出的问题")
    else:
        print("[skills] 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
