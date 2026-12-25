"""版本检查（「有没有新版本」这一件事的唯一实现）。

## 为什么单独成模块

1. **可测**：网络请求通过 `http_get` 注入，纯解析/比较函数不依赖 Tk、不依赖 httpx，
   无显示环境（CI Linux）也能完整覆盖。
2. **诚实**：检查失败**不等于**「已是最新」。本模块把「失败」与「确实一致」分成
   两个不同的返回值，UI 据此给出不同文案 —— 否则用户会以为自己在用最新版。

## 数据来源

GitHub Releases 的公开 API：

    GET https://api.github.com/repos/ATboy-web/AI_NovelWriter/releases/latest

返回 JSON 里的 `tag_name`（形如 `v3.4.2`）、`html_url`、`name`、`body`（发布说明）。
该接口对公开仓库**无需鉴权**，但未登录时限额为 60 次/小时/IP —— 对一个
「用户手动点一下才查」的功能完全够用，所以**不做缓存、不做定时轮询**。

## 版本号比较规则（刻意保守）

- 只认 `MAJOR.MINOR.PATCH` 三段数字；前导 `v`/`V` 可有可无；
- 预发布后缀（`-beta.1`）被忽略 —— 它只影响"是否比当前新"，不影响"是否同一版"。
  例：当前 `3.4.2`、远端 `v3.4.3` ⇒ 有新版本；远端 `v3.4.2` ⇒ 无更新；
  远端 `v3.4.1` ⇒ 无更新（**不回退**）。
- 解析不了的远端 tag（比如 `nightly`）走 `error` 分支，**不猜**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "REPO",
    "LATEST_RELEASE_API",
    "RELEASES_PAGE",
    "UpdateInfo",
    "parse_version",
    "compare_versions",
    "is_newer",
    "check_for_update",
]

#: 仓库坐标（与 README / 关于页展示的地址保持一致）
REPO = "ATboy-web/AI_NovelWriter"

#: GitHub Releases 最新发布接口（公开仓库，无需 token）
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"

#: 给人看的下载页（API 失败时让用户自己去看）
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"

_VERSION_RE = re.compile(r"^\s*[vV]?(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str) -> tuple[int, int, int] | None:
    """把 `v3.4.2` / `3.4.2-beta.1` 解析成 `(3, 4, 2)`；解析不了返回 `None`。

    返回 `None` 是有意为之：调用方必须显式处理"我不知道这个版本号是什么"，
    而不是拿到 `(0, 0, 0)` 后得出"远端比当前旧"这种看似合理的错误结论。
    """
    if not isinstance(text, str):
        return None
    m = _VERSION_RE.match(text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def compare_versions(current: str, latest: str) -> int | None:
    """比较两个版本号。返回 `1`（latest 更新）/ `0`（相同）/ `-1`（latest 更旧）。

    任一方解析失败返回 `None`。
    """
    cur = parse_version(current)
    lat = parse_version(latest)
    if cur is None or lat is None:
        return None
    if lat > cur:
        return 1
    if lat < cur:
        return -1
    return 0


def is_newer(current: str, latest: str) -> bool:
    """远端版本是否比当前版本新；解析失败一律 `False`（不提示不存在的更新）。"""
    return compare_versions(current, latest) == 1


@dataclass
class UpdateInfo:
    """一次版本检查的结果。

    | 字段 | 含义 |
    |---|---|
    | `current` | 调用方传入的当前版本（如 `3.4.2`） |
    | `latest` | 远端 tag 去掉前导 `v` 后的版本号；未知为空串 |
    | `has_update` | **确定**有新版本时才为 `True` |
    | `url` |  Releases 页面地址（打不开 API 也给得出） |
    | `notes` | 发布说明正文（可能为空） |
    | `error` | 非空表示**这次检查没做成**，此时 `has_update` 必为 `False` |
    """

    current: str
    latest: str = ""
    has_update: bool = False
    url: str = RELEASES_PAGE
    notes: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        """检查本身是否成功完成（与"有没有新版本"是两件事）。"""
        return not self.error

    def summary(self) -> str:
        """一句话结论，直接可给用户看。"""
        if self.error:
            return f"检查更新失败：{self.error}（当前 v{self.current}，可手动到 {self.url} 查看）"
        if self.has_update:
            return f"发现新版本 v{self.latest}（当前 v{self.current}）"
        return f"已是最新版本 v{self.current}"


def _default_http_get(url: str, headers: dict, timeout: float):
    """默认 HTTP GET（独立函数便于替换，与 `app.ai_client._http_get` 同构）。"""
    import httpx

    return httpx.get(url, headers=headers, timeout=timeout)


def check_for_update(
    current_version: str,
    *,
    http_get=None,
    timeout: float = 5.0,
    api_url: str = LATEST_RELEASE_API,
    user_agent: str = "AI_NovelWriter-UpdateCheck",
) -> UpdateInfo:
    """查询 GitHub Releases，判断有没有比 `current_version` 更新的版本。

    **永不抛异常**：网络不通、限流、返回非 JSON、字段缺失，统统变成
    `UpdateInfo(error=...)`，由 UI 决定怎么提示。
    """
    getter = http_get or _default_http_get
    try:
        resp = getter(api_url, {"Accept": "application/vnd.github+json", "User-Agent": user_agent}, timeout)
    except Exception as exc:  # noqa: BLE001 - 网络异常种类多，统一转成"检查失败"
        return UpdateInfo(current=current_version, error=f"{type(exc).__name__}: {exc}")

    status = getattr(resp, "status_code", 200)
    if status == 404:
        # 仓库还没有任何 Release：不是故障，但确实拿不到"最新版"
        return UpdateInfo(current=current_version, error="远端尚无 Release 记录")
    if status != 200:
        # 403 多为匿名限流（60 次/小时）；给出可操作的提示而不是一个裸状态码
        hint = "（匿名访问被限流，稍后再试）" if status in (403, 429) else ""
        return UpdateInfo(current=current_version, error=f"远端返回 HTTP {status}{hint}")

    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 - 非 JSON 响应
        return UpdateInfo(current=current_version, error=f"响应不是合法 JSON：{type(exc).__name__}")

    if not isinstance(data, dict):
        return UpdateInfo(current=current_version, error="响应结构异常（不是对象）")

    tag = str(data.get("tag_name") or "").strip()
    parsed = parse_version(tag)
    if parsed is None:
        return UpdateInfo(current=current_version, error=f"无法解析远端版本号 {tag!r}")

    latest = ".".join(str(p) for p in parsed)
    return UpdateInfo(
        current=current_version,
        latest=latest,
        has_update=is_newer(current_version, latest),
        url=str(data.get("html_url") or "") or RELEASES_PAGE,
        notes=str(data.get("body") or "")[:2000],
    )
