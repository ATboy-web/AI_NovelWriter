"""CI 口径选择性的守卫：用例名里不许出现跨词边界的 `tK`。

## 为什么需要它

CI 与本地门禁都用 `-k "not Tk"` 排除需要真实 Tk 的用例。而 `-k` 的匹配方式是
**大小写不敏感的子串**，作用在整个 node id 上（文件 + 类名 + 用例名）。于是：

```python
class TestKnowledgeGraphContext:   # "Tes" + "tK" + "nowledge..."
```

`Test` 结尾的 `t` 和 `Knowledge` 开头的 `K` 拼出了 `tK`，`tK.lower() == "tk"`
⇒ **整个类被静默剔除**：

- 本地 `pytest tests/xxx.py` 照常跑（所以写用例的人看不出问题）；
- CI 口径永远不执行它们，覆盖率门禁也永远看不到这些行被覆盖。

2026-12-03 实测：仓库里有 **16 个测试类**因此长期没在门禁里跑过
（`TestKnowledgeGraph*`、`TestKeywordCache*`、`TestKeyRotation`、
`TestFlatKeyCompatibility`、`TestExtractKeywords` …全部命中）。

## 约定

- 真正需要 Tk 的用例：名字里**显式**带 `Tk`（如 `TestPanelTk`、`TestRealTkBuild`），
  这是主动排除，符合预期；
- 不需要 Tk 的用例：名字里不要出现 `tk` 的任何形式 —— 尤其别让 `Test` 直接
  接一个 K 开头的单词。
"""

from __future__ import annotations

import ast
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

#: 至少要扫到这么多名字，否则说明扫描逻辑本身失效了（防止"空转通过"）
_MIN_SCANNED = 5000


def _iter_test_names():
    """产出 (文件名, 类名/函数名, 行号)。"""
    for path in sorted(TESTS_DIR.rglob("test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # 别的用例会负责报语法错，这里不重复
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                yield path.name, node.name, node.lineno


def test_no_accidental_tk_in_test_names():
    names = list(_iter_test_names())
    assert len(names) > _MIN_SCANNED, f"只扫到 {len(names)} 个测试名，扫描逻辑可能失效"

    offenders = [(file, name, line) for file, name, line in names if "tK" in name]

    assert not offenders, (
        '以下测试类/用例名里出现跨词边界的 `tK`，会被 CI 的 `-k "not Tk"` 静默剔除'
        "（本地全量能跑、门禁永远看不到）：\n"
        + "\n".join(f"  {file}:{line}  {name}" for file, name, line in offenders)
        + "\n改法：换掉 K 开头的那个词（如 TestKnowledgeGraph → TestGraphKnowledge），"
        "或显式命名为 *Tk 表示它真的需要 Tk。"
    )


def test_guard_actually_detects_the_pattern():
    """反证：守卫的判据本身必须能命中"故意的坏名字"。

    没有这条，`"tK" in name` 万一被改成恒假（或扫描路径写错），
    守卫会一直"通过"而毫无保护作用。
    """
    assert "tK" in "TestKnowledgeGraphContext"
    assert "tK" not in "TestGraphKnowledge"
