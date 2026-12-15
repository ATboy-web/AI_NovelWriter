"""分层守卫：把"单向依赖"从一句约定变成可执行的检查。

## 为什么需要

`docs/ARCHITECTURE_BOUNDARY.md` 写了分层，preflight 只查**循环依赖**（hard cycle）。
循环依赖不是唯一的分层坏味道：**反向依赖**（领域层 import 面板、面板直接调 AI）
完全可以没有环，却会让"改面板 → 测领域"变成不可能。

2026-12-05 建立时实测：domain / ports / application 三层**零违规**，面板侧有 8 处
直连实现层（记入 `scripts/layering_baseline.txt`）；**2026-12-15 已全部清零**
（面板读写改走 `app/application/` 用例或 `app/biography.py` 的读写函数），
基线剩 0 条 —— 此后本规则 = "任何跨层依赖都失败"，不存在豁免。
既然"零违规"是事实，就应该用检查把它钉住 —— 否则下一个 PR 会悄悄破坏。

## 规则

| 层 | 不得依赖 |
|---|---|
| `app/domain`、`app/ports` | 面板、适配器、Provider、应用层、`tkinter` |
| `app/application` | 面板、`tkinter` |
| `app/ui/panels` | AI 客户端 / Provider / 存储与领域实现（应走应用层或注入） |

2026-12-16 面板包搬迁到 `app/ui/panels` 后，规则里**新旧两个路径都留着**：
新路径是实际代码所在，旧路径 `app/panels` 只剩一层转发（`__init__.py`），
两条都查才既挡住"从新位置越界"、也挡住"往兼容层里塞实现"。

## 基线（只减不增）

面板侧的历史直连记在 `scripts/layering_baseline.txt`，键是 `路径::模块`
（**不含行号** —— 行号会随每次编辑漂移，那样的基线维护成本高于价值）。

- 基线里的条目不再出现 ⇒ 只提示，不失败（鼓励清理）；
- 出现**基线之外**的违规 ⇒ 退出码 1。

用法：

```bash
python scripts/check_layering.py              # 检查（CI / preflight 用）
python scripts/check_layering.py --json      # 机器可读
```
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "scripts" / "layering_baseline.txt"


@dataclass(frozen=True)
class Rule:
    name: str
    packages: tuple[str, ...]
    forbidden: tuple[str, ...]


RULES: tuple[Rule, ...] = (
    Rule(
        "领域/端口层不得依赖 UI、适配器与 Provider",
        ("app/domain", "app/ports"),
        (
            "app.ui.panels",
            "app.panels",
            "app.adapters",
            "app.providers",
            "app.application",
            "app.novel_agent",
            "tkinter",
        ),
    ),
    Rule(
        "应用层不得依赖面板",
        ("app/application",),
        ("app.ui.panels", "app.panels", "tkinter"),
    ),
    Rule(
        "面板不得直连 AI / 存储 / 领域实现",
        ("app/panels", "app/ui/panels"),
        (
            "app.ai_client",
            "app.providers",
            "app.storage",
            "app.novel_store",
            "app.memory_manager",
            "app.character_system",
        ),
    ),
)


def _module_name(path: Path, node: ast.AST, root: Path = REPO_ROOT) -> str | None:
    """把一条 import 语句解析成绝对模块名（含相对导入）。"""
    if isinstance(node, ast.Import):
        # 一条 `import a, b` 会产出多个名字；这里只取第一个，调用方按需循环
        return node.names[0].name if node.names else None
    if not isinstance(node, ast.ImportFrom):
        return None

    if node.level == 0:
        return node.module or None

    # 相对导入：由文件所在包回退 level-1 层
    package = list(path.relative_to(root).with_suffix("").parts[:-1])
    drop = node.level - 1
    base = package[: len(package) - drop] if drop else package
    if node.module:
        base = base + node.module.split(".")
    return ".".join(base) if base else None


def _all_modules(path: Path, node: ast.AST, root: Path = REPO_ROOT) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    name = _module_name(path, node, root)
    return [name] if name else []


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def scan(root: Path = REPO_ROOT) -> list[dict]:
    """返回违规列表（未去基线）。"""
    violations: list[dict] = []
    for rule in RULES:
        for base in rule.packages:
            base_dir = root / base
            if not base_dir.is_dir():
                continue
            for path in sorted(base_dir.rglob("*.py")):
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"))
                except SyntaxError as exc:  # 语法错由 ruff/测试负责，这里不重复报
                    print(f"[layering] 跳过无法解析的文件 {path}: {exc}", file=sys.stderr)
                    continue
                for node in ast.walk(tree):
                    for module in _all_modules(path, node, root):
                        for forbidden in rule.forbidden:
                            if _matches(module, forbidden):
                                violations.append(
                                    {
                                        "rule": rule.name,
                                        "path": path.relative_to(root).as_posix(),
                                        "line": getattr(node, "lineno", 0),
                                        "module": module,
                                    }
                                )
    return violations


def load_baseline(path: Path = BASELINE) -> set[tuple[str, str]]:
    """基线格式：`app/ui/panels/x.py::app.ai_client`，`#` 开头为注释。"""
    if not path.exists():
        return set()
    entries: set[tuple[str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        file_part, _, module = text.partition("::")
        if file_part and module:
            entries.add((file_part.strip(), module.strip()))
    return entries


def split_new(violations: list[dict], baseline: set[tuple[str, str]]) -> tuple[list[dict], list[dict]]:
    """拆成 (基线内的历史债, 新增违规)。"""
    known: list[dict] = []
    new: list[dict] = []
    for item in violations:
        if (item["path"], item["module"]) in baseline:
            known.append(item)
        else:
            new.append(item)
    return known, new


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="分层单向依赖检查")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--baseline", default=str(BASELINE), help="基线文件路径")
    args = parser.parse_args(argv)

    violations = scan()
    baseline = load_baseline(Path(args.baseline))
    known, new = split_new(violations, baseline)

    stale = baseline - {(v["path"], v["module"]) for v in known}

    if args.json:
        print(
            json.dumps(
                {
                    "total": len(violations),
                    "baseline": len(known),
                    "new": new,
                    "stale_baseline": sorted(f"{p}::{m}" for p, m in stale),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if new else 0

    print(f"[layering] 扫描 {sum(len(list((REPO_ROOT / p).rglob('*.py'))) for r in RULES for p in r.packages)} 个文件")
    print(f"[layering] 违规 {len(violations)}（基线内 {len(known)}，新增 {len(new)}）")
    for item in known:
        print(f"  [基线] {item['path']}:{item['line']} → {item['module']}（{item['rule']}）")
    for item in new:
        print(f"  ✗ 新增 {item['path']}:{item['line']} → {item['module']}（{item['rule']}）")
    if stale:
        print(f"  ℹ 基线里 {len(stale)} 条已不存在，可以删掉：")
        for path, module in sorted(stale):
            print(f"      {path}::{module}")
    if new:
        print("[layering] 失败：出现新的跨层依赖。请改走应用层接口，或先与本层负责人确认。")
        return 1
    print("[layering] 通过：没有新增跨层依赖")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
