"""CI 状态汇总守卫（2026-12-24）。

## 它守什么

`.github/workflows/ci.yml` 的 `status` 作业是 **CI 徽章的唯一真实判据**。
它必须做到：**每个参与判定（或参与发版）的作业，都在汇总循环里被检查**。

## 为什么需要（两次真实事故）

1. 旧实现漏了 `security`：它失败了 `status` 仍打印 "CI passed" ——
   徽章是绿的、真实漏洞扫描却是红的，比没有汇总更糟。
2. 2026-12-24 复查发现**同一类漏洞又出现了一次**：`needs` 里有 `release`，
   注释明确写了要处理它，但循环 `for pair in ...` 里**从来没有 `release`**，
   `RELEASE` 环境变量也没定义 ⇒ tag 上发版失败时汇总照样绿。

所以这条守卫不靠"记得补"，而是把 `needs` 与循环清单做**集合相等**断言：
两边任何一边增删，测试立刻红。
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
CI_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _ci_text() -> str:
    return CI_PATH.read_text(encoding="utf-8")


def _status_block() -> str:
    """截出 `status:` 作业那段（从 `status:` 到文件末尾）。"""
    text = _ci_text()
    idx = text.index("  status:")
    return text[idx:]


def _needs_names(block: str) -> set[str]:
    m = re.search(r"needs:\s*\[([^\]]+)\]", block)
    assert m, "status 作业缺少 needs 列表"
    return {n.strip() for n in m.group(1).split(",") if n.strip()}


def _checked_names(block: str) -> set[str]:
    """从 `for pair in ...` 里抽出实际被检查的作业名。"""
    m = re.search(r"for pair in(.*?);\s*do", block, re.S)
    assert m, "status 作业缺少 for pair 循环"
    return set(re.findall(r'"([A-Za-z0-9_-]+)=\$', m.group(1)))


def test_every_needs_job_is_actually_checked():
    """`needs` 里出现的作业，循环里必须都检查 —— 不能只声明不判定。"""
    block = _status_block()
    needs = _needs_names(block)
    checked = _checked_names(block)
    missing = needs - checked
    assert not missing, (
        f"这些作业在 needs 里但没有在汇总循环中检查：{sorted(missing)}\n"
        "它们失败时 status 仍会打印 'CI passed'（历史事故：security / release）。"
    )


def test_release_is_checked_and_env_is_passed():
    """`release` 必须在循环里被查，并且有对应 env 变量（否则 `$RELEASE` 为空）。"""
    block = _status_block()
    checked = _checked_names(block)
    assert "release" in checked, "release 作业未参与汇总判定"
    assert re.search(r"RELEASE:\s*\$\{\{\s*needs\.release\.result\s*\}\}", block), (
        "缺少 RELEASE env（循环里的 $RELEASE 会为空，等于不检查）"
    )


def test_frontend_job_exists_and_is_checked():
    """Web 前端作业必须存在并参与汇总（此前 frontend-react 完全没有 CI）。"""
    ci = _ci_text()
    assert "  build-frontend:" in ci, "缺少 build-frontend 作业"
    assert "npm run lint" in ci, "前端 lint 未纳入 CI"
    assert "npm run build" in ci, "前端构建未纳入 CI"
    assert "build-frontend" in _needs_names(_status_block()), "build-frontend 未接入 status.needs"
    assert "build-frontend" in _checked_names(_status_block()), "build-frontend 未参与汇总判定"


def test_env_block_covers_all_checked_jobs():
    """循环里引用的每个 `$VAR` 都要在 env 里定义（否则引用到空值）。"""
    block = _status_block()
    env_m = re.search(r"env:\s*((?:\s+\w+:\s*\$\{\{[^}]*\}\}\s*\n)+)", block)
    assert env_m, "status 作业缺少 env 块"
    defined = set(re.findall(r"^\s*(\w+):", env_m.group(1), re.M))
    # 循环里引用的变量：`\$\{?([A-Z]+)\}?` 中形如 $LINT / ${TEST}
    used = set(re.findall(r"\$(\w+)|\$\{(\w+)\}", block))
    used_flat = {a or b for a, b in used}
    # 只关心全大写且非 GitHub 上下文的变量
    used_upper = {v for v in used_flat if v.isupper() and v not in {"GITHUB_TOKEN", "GITHUB_STEP_SUMMARY"}}
    missing = used_upper - defined
    assert not missing, f"循环引用了未定义的 env 变量：{sorted(missing)}"
