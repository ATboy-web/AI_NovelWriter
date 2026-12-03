"""把 pytest 的输出尾部发布成一个**公开可读**的 check run。

## 为什么需要这个脚本

GitHub 的原始作业日志（`/actions/jobs/{id}/logs`）要求仓库 **admin** 权限，
未登录/非管理员只能看到 403。于是"CI 红了"这件事对外部贡献者、
对自动化排查都是不可见的 —— 只能看到"某一步失败"，看不到**哪条用例**失败。

而 check run 的 `output.summary` 是**公开可读**的（GET 不需要鉴权）。
本脚本把 pytest 日志尾部贴进去，失败时就能直接看到：

- `FAILED tests/xxx.py::test_yyy - AssertionError: ...`
- `Required test coverage of 98.6% not reached. Total coverage: 97.8%`

## 用法

```bash
python scripts/ci_test_summary.py pytest.log --python 3.11
```

只依赖标准库（CI 里不额外装包）。发布失败**绝不影响**作业结论：
它只是诊断通道，主判据仍是 pytest 自己的退出码。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

#: check run 的 summary 上限是 65535 字符，留一点余量
MAX_SUMMARY = 60000
#: 尾部取多少行：够覆盖所有 FAILED 行 + 汇总 + 覆盖率提示
TAIL_CHARS = 55000


def _read_tail(path: pathlib.Path) -> str:
    if not path.exists():
        return f"（未找到 {path}：pytest 可能在收集阶段就退出了）"
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[-TAIL_CHARS:]


def _counts(tail: str) -> tuple[int, int]:
    """从汇总行里取 `(failed, passed)`；取不到就给 0。"""
    failed = passed = 0
    for match in re.finditer(r"(\d+) (failed|passed|error)", tail):
        number, kind = int(match.group(1)), match.group(2)
        if kind in ("failed", "error"):
            failed = max(failed, number)
        else:
            passed = max(passed, number)
    return failed, passed


def _conclusion(tail: str, failed: int) -> str:
    """判定这次 pytest 是否失败。

    ⚠️ 只认 `not reached`：覆盖率达标时 pytest 也会打印
    `Required test coverage of 97.0% reached.` —— 早期版本写成
    `"Required test coverage" in tail`，于是**全绿也发了一个 failure 的 check run**
    （三个 Python 版本各一个红叉，比没有诊断更误导）。
    """
    if failed or "not reached" in tail or "ERROR at setup" in tail:
        return "failure"
    return "success"


def publish(
    tail: str,
    *,
    python_version: str = "",
    repo: str = "",
    sha: str = "",
    token: str = "",
    run_url: str = "",
) -> bool:
    repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
    sha = sha or os.environ.get("GITHUB_SHA", "")
    token = token or os.environ.get("GH_TOKEN", "") or os.environ.get("GITHUB_TOKEN", "")
    if not (repo and sha and token):
        print("[ci-summary] 缺少 repo/sha/token，跳过发布（本地运行属正常情况）")
        return False

    failed, passed = _counts(tail)
    title = f"{failed} failed / {passed} passed" if failed else f"all passed ({passed})"
    name = f"pytest summary{(' py' + python_version) if python_version else ''}"
    body = {
        "name": name,
        "head_sha": sha,
        "status": "completed",
        "conclusion": _conclusion(tail, failed),
        "output": {
            "title": title,
            "summary": (
                f"运行页：{run_url}\n\n```\n{tail[-MAX_SUMMARY:]}\n```"
                if run_url
                else f"```\n{tail[-MAX_SUMMARY:]}\n```"
            ),
        },
    }
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/check-runs",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(f"[ci-summary] 已发布 {name}（HTTP {response.status}）")
        return True
    except Exception as exc:  # noqa: BLE001 - 诊断通道失败绝不能拖垮作业
        # 这里刻意捕获**所有**异常（不只是 URLError）：权限不足（fork PR 的
        # GITHUB_TOKEN 是只读）、限流、DNS 失败、甚至 GitHub 改字段导致 422，
        # 任何一种都不该把"测试通过"变成"CI 失败"。主判据是 pytest 的退出码。
        print(f"[ci-summary] 发布失败（忽略）：{type(exc).__name__}: {exc}")
        return False


def main(argv: list[str]) -> int:
    log_path = pathlib.Path(argv[1] if len(argv) > 1 else "pytest.log")
    python_version = ""
    for index, arg in enumerate(argv):
        if arg == "--python" and index + 1 < len(argv):
            python_version = argv[index + 1]
    tail = _read_tail(log_path)
    publish(tail, python_version=python_version, run_url=os.environ.get("RUN_URL", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
