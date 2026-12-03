#!/usr/bin/env python3
"""从 CHANGELOG 生成 GitHub Release 正文。

## 为什么要有这个脚本

发布说明与 CHANGELOG 表达的是同一件事。凡是"同一事实写在两处"，就必然漂移 ——
本仓库的 README 下载表曾长期指向旧版本、`docs/README.md` 的根级文档清单曾多出
一份陈旧的 `README_CN.md`，都是同一类事故。因此发布说明**由 CHANGELOG 派生**，
而不是手工另写一份。

CI 在 `v*` 标签上运行它（见 `.github/workflows/ci.yml` 的 release 作业），
也可以本地用来预览：

```bash
python scripts/release_notes.py            # 用 pyproject.toml 里的版本
python scripts/release_notes.py 3.0.0      # 指定版本
python scripts/release_notes.py 3.0.0 --out notes.md
```
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = REPO_ROOT / "CHANGELOG.md"

HEADER = """**发布日期**：{date}　|　**版本**：`v{version}`　|　**许可证**：MIT Modified（商用需注明来源）

Windows 桌面版单文件免安装，下载后直接双击运行。

---

"""

#: 预发布后缀：`3.4.2-rc1` / `3.4.2-beta2` / `3.4.2.a1`
_PRERELEASE_RE = re.compile(r"^(?P<base>\d+\.\d+\.\d+)[-.](?P<kind>rc|a|b|alpha|beta)\d*$", re.IGNORECASE)

PRERELEASE_BANNER = """> ⚠️ **预发布版本** `v{version}`：正文取自 `v{base}` 的 CHANGELOG 条目。
> 它用于验证发版流水线（构建 / 资产上传 / 说明生成），**不是**面向普通用户的稳定版。

"""

FOOTER = """

---

## 下载

| 平台 | 文件 | 说明 |
|------|------|------|
| Windows 10/11 (64 位) | `AI_NovelWriter.exe` | 单文件免安装，首次启动在 **设置 → AI 服务** 里配置 API Key 或本地 Ollama |
| Android | 见 [v2.16.0 Release](https://github.com/ATboy-web/AI_NovelWriter/releases/tag/v2.16.0) | 沿用 v4.0.1 构建，桌面端与移动端分别发版 |

## 系统要求

- Windows 10/11（64 位），至少 4 GB 内存
- AI 服务二选一：本地 Ollama（推荐 14B+ 模型）或云端 API Key

## 校验

本文档由 `CHANGELOG.md` 的对应条目**自动派生**，版本号以 `pyproject.toml` 为唯一权威源
（`tests/test_version_consistency.py` 会拦截任何漂移）。

## 反馈

问题与建议请到 [Issues](https://github.com/ATboy-web/AI_NovelWriter/issues) 反馈。

---

感谢使用 AI小说创作工坊！
"""


def project_version() -> str:
    """读 `pyproject.toml` 的版本（唯一权威源）。"""
    import tomllib

    with open(REPO_ROOT / "pyproject.toml", "rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def changelog_section(version: str, changelog_text: str | None = None) -> str:
    """抽取 `## vX.Y.Z` 到下一个 `## ` 之间的正文。找不到时抛 `KeyError`。"""
    text = changelog_text if changelog_text is not None else CHANGELOG.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"^##\s+v?{re.escape(version)}\b.*?$(.*?)(?=^##\s|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        raise KeyError(f"CHANGELOG.md 中找不到版本 {version} 的条目")
    section = match.group(1).strip()
    if not section:
        raise KeyError(f"CHANGELOG.md 中 {version} 的条目是空的")
    return section


def base_version(version: str) -> str:
    """`3.4.2-rc1` / `v3.4.2-rc1` → `3.4.2`；正式版原样返回（去空格与 `v` 前缀）。

    CHANGELOG 只按**正式版本**分节（一个 RC 不值得单独写一节，且写了就会和
    正式版重复）。所以预发布标签的正文要回落到基础版本。
    """
    cleaned = version.strip().lstrip("vV")
    match = _PRERELEASE_RE.match(cleaned)
    return match.group("base") if match else cleaned


def is_prerelease(version: str) -> bool:
    return base_version(version) != version.strip()


def build_release_notes(version: str, date: str | None = None) -> str:
    """组装完整发布说明（头部 + 预发布横幅? + CHANGELOG 正文 + 尾部）。

    ❗ 预发布标签（`v3.4.2-rc1`）此前会让本函数 KeyError：正则按
    `^## v{version}` 精确匹配，而 CHANGELOG 里只有 `## v3.4.2` ——
    于是 release 作业在"生成发布说明"这一步失败，`Create Release` 被跳过，
    打好的 EXE 也不会出现在任何 Release 里（等于发版静默失败）。
    """
    from datetime import date as _date

    when = date or _date.today().isoformat()
    base = base_version(version)
    try:
        section = changelog_section(version)
    except KeyError:
        if base == version.strip():
            raise
        section = changelog_section(base)

    banner = PRERELEASE_BANNER.format(version=version, base=base) if base != version.strip() else ""
    return HEADER.format(version=version, date=when) + banner + section + FOOTER


def make_stdout_utf8_safe() -> None:
    """把标准输出/错误切到 UTF-8，避免在非 UTF-8 控制台上 print 中文时崩溃。

    ⚠️ **本项目已经踩过两次这个坑**：`fix_release_metadata.py` 的 `✓`，
    以及本脚本的 `已写入 …（N 字符）`。CI 的发布作业跑在 Windows runner 上，
    控制台编码是 **cp1252**，`print` 中文直接
    `UnicodeEncodeError: 'charmap' codec can't encode characters`。

    更麻烦的是它**发生在写完文件之后** ⇒ 产物其实是好的，但进程以 1 退出、
    `Create Release` 步骤被跳过、**Release 没建出来**。所以统一在入口修一次，
    而不是逐个 `print` 去改成英文。

    实现已抽到 `scripts/_console_utf8.py`（同一类修复不该写第二遍）。
    """
    from _console_utf8 import make_stdout_utf8_safe as _impl

    _impl()


def main(argv: list[str] | None = None) -> int:
    # CI 的 Windows runner 控制台是 cp1252，print 中文会直接抛 UnicodeEncodeError，
    # 且崩点在写完文件之后 ⇒ Create Release 被跳过、Release 没发布（已踩过）。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _console_utf8 import make_stdout_utf8_safe

    make_stdout_utf8_safe()

    parser = argparse.ArgumentParser(description="从 CHANGELOG 生成 GitHub Release 正文")
    parser.add_argument("version", nargs="?", default=None, help="版本号（默认取 pyproject.toml）")
    parser.add_argument("--out", default=None, help="输出文件（默认写 stdout）")
    parser.add_argument("--date", default=None, help="发布日期（默认今天）")
    args = parser.parse_args(argv)

    version = args.version or project_version()
    version = version.lstrip("v")
    try:
        notes = build_release_notes(version, args.date)
    except KeyError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    if args.out:
        Path(args.out).write_text(notes, encoding="utf-8")
        print(f"已写入 {args.out}（{len(notes)} 字符）")
    else:
        print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
