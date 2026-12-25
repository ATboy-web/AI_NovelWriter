"""版本检查（`app/version_check.py`）的回归测试。

覆盖重点（都是"看起来能用、实际会误导用户"的坑）：

| 场景 | 期望 |
|---|---|
| 远端 `v3.4.3` > 当前 `3.4.2` | `has_update=True` |
| 远端与当前相同 / 更旧 | `has_update=False`（**不得回退**） |
| 网络异常 | **不抛异常**，`error` 非空、`has_update=False` |
| HTTP 403（匿名限流） | 错误文案带可操作提示，而不是裸状态码 |
| HTTP 404（还没发过 Release） | 明确说"远端尚无 Release 记录" |
| 非 JSON / 非 dict | 落到 error 分支 |
| tag 是 `nightly` 之类解析不了 | 落到 error 分支，**不猜** |
| 检查失败时的 summary | 必须让用户看出"没查成"，不能显示成"已是最新" |
"""

from __future__ import annotations

import pytest

from app import version_check
from app.version_check import (
    LATEST_RELEASE_API,
    RELEASES_PAGE,
    REPO,
    UpdateInfo,
    check_for_update,
    compare_versions,
    is_newer,
    parse_version,
)


class _Resp:
    def __init__(self, status_code=200, payload=None, *, json_raises: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._json_raises = json_raises

    def json(self):
        if self._json_raises:
            raise ValueError("not json")
        return self._payload


def _getter(status=200, payload=None, *, json_raises=False):
    """返回一个记录调用情况的假 http_get。"""
    calls = []

    def _get(url, headers, timeout):
        calls.append({"url": url, "headers": headers, "timeout": timeout})
        return _Resp(status, payload, json_raises=json_raises)

    _get.calls = calls
    return _get


# ───────────────────────── 版本号解析 ─────────────────────────


class TestParseVersion:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("3.4.2", (3, 4, 2)),
            ("v3.4.2", (3, 4, 2)),
            ("V3.4.2", (3, 4, 2)),
            ("  v10.20.30  ", (10, 20, 30)),
            ("3.4.2-beta.1", (3, 4, 2)),  # 预发布后缀忽略
            ("3.4.2+build.9", (3, 4, 2)),
        ],
    )
    def test_parses_valid(self, text, expected):
        assert parse_version(text) == expected

    @pytest.mark.parametrize("bad", ["", "nightly", "3.4", "v3", "3.4.x", "latest", "3.4.2.5.6.7.8"])
    def test_rejects_unparseable(self, bad):
        # "3.4.2.5.6.7.8" 会被前缀匹配成 (3,4,2) —— 见下方单独断言
        if bad == "3.4.2.5.6.7.8":
            assert parse_version(bad) == (3, 4, 2)
        else:
            assert parse_version(bad) is None

    @pytest.mark.parametrize("bad", [None, 342, 3.42, b"3.4.2", ["3.4.2"]])
    def test_non_string_returns_none(self, bad):
        assert parse_version(bad) is None


class TestCompareVersions:
    def test_newer(self):
        assert compare_versions("3.4.2", "3.4.3") == 1
        assert compare_versions("3.4.2", "3.5.0") == 1
        assert compare_versions("3.4.2", "4.0.0") == 1

    def test_numeric_not_lexicographic(self):
        """`3.10.0` 比 `3.9.0` 新 —— 字符串比较会得出相反结论。"""
        assert compare_versions("3.9.0", "3.10.0") == 1
        assert is_newer("3.9.0", "3.10.0") is True

    def test_same_and_older(self):
        assert compare_versions("3.4.2", "3.4.2") == 0
        assert compare_versions("3.4.2", "3.4.1") == -1
        assert is_newer("3.4.2", "3.4.1") is False

    @pytest.mark.parametrize(("a", "b"), [("nightly", "3.4.2"), ("3.4.2", "nightly"), ("", "3.4.2")])
    def test_unparseable_gives_none_and_is_not_newer(self, a, b):
        assert compare_versions(a, b) is None
        assert is_newer(a, b) is False


# ───────────────────────── UpdateInfo 语义 ─────────────────────────


class TestUpdateInfo:
    def test_ok_is_about_the_check_not_about_updates(self):
        # 检查成功但没有新版本 ⇒ ok=True（"没查到更新" 与 "没查成" 是两件事）
        assert UpdateInfo(current="3.4.2").ok is True
        assert UpdateInfo(current="3.4.2", error="网络不通").ok is False

    def test_summary_says_up_to_date(self):
        s = UpdateInfo(current="3.4.2").summary()
        assert "已是最新" in s and "3.4.2" in s

    def test_summary_says_has_update(self):
        s = UpdateInfo(current="3.4.2", latest="3.5.0", has_update=True).summary()
        assert "新版本" in s and "3.5.0" in s and "3.4.2" in s

    def test_summary_of_failure_does_not_claim_up_to_date(self):
        """检查失败时**绝不能**渲染成"已是最新" —— 这是最容易犯的误导。"""
        s = UpdateInfo(current="3.4.2", error="超时").summary()
        assert "失败" in s
        assert "已是最新" not in s
        # 失败也要给出可操作出口
        assert RELEASES_PAGE in s


# ───────────────────────── check_for_update 各分支 ─────────────────────────


class TestCheckForUpdate:
    def test_new_release_detected(self):
        getter = _getter(
            200,
            {
                "tag_name": "v3.5.0",
                "html_url": "https://github.com/x/y/releases/tag/v3.5.0",
                "body": "### 更新内容\n- 新功能",
            },
        )
        info = check_for_update("3.4.2", http_get=getter)
        assert info.ok and info.has_update
        assert info.latest == "3.5.0"
        assert info.url.endswith("/tag/v3.5.0")
        assert "新功能" in info.notes

    def test_same_version_is_not_an_update(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"tag_name": "v3.4.2", "html_url": "u"}))
        assert info.ok and not info.has_update
        assert info.latest == "3.4.2"

    def test_older_remote_is_not_an_update(self):
        """用户本地版本比远端新（开发态）时不得提示"有更新"、更不得建议降级。"""
        info = check_for_update("3.5.0", http_get=_getter(200, {"tag_name": "v3.4.2", "html_url": "u"}))
        assert info.ok and not info.has_update

    def test_request_details(self):
        getter = _getter(200, {"tag_name": "v3.4.2"})
        check_for_update("3.4.2", http_get=getter, timeout=7.5)
        assert getter.calls[0]["url"] == LATEST_RELEASE_API
        assert getter.calls[0]["timeout"] == 7.5
        assert getter.calls[0]["headers"]["Accept"] == "application/vnd.github+json"
        assert getter.calls[0]["headers"]["User-Agent"]

    def test_missing_html_url_falls_back_to_releases_page(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"tag_name": "v3.5.0"}))
        assert info.url == RELEASES_PAGE

    def test_notes_truncated_to_2000(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"tag_name": "v3.5.0", "body": "长" * 5000}))
        assert len(info.notes) == 2000

    def test_network_exception_never_raises(self):
        def boom(url, headers, timeout):
            raise ConnectionError("无法连接")

        info = check_for_update("3.4.2", http_get=boom)
        assert not info.ok and not info.has_update
        assert "ConnectionError" in info.error and "无法连接" in info.error

    def test_http_403_mentions_rate_limit(self):
        info = check_for_update("3.4.2", http_get=_getter(403, None))
        assert not info.ok and not info.has_update
        assert "403" in info.error and "限流" in info.error

    def test_http_429_mentions_rate_limit(self):
        info = check_for_update("3.4.2", http_get=_getter(429, None))
        assert "429" in info.error and "限流" in info.error

    def test_http_404_means_no_release_yet(self):
        info = check_for_update("3.4.2", http_get=_getter(404, None))
        assert not info.ok and "Release" in info.error

    def test_http_500_is_an_error(self):
        info = check_for_update("3.4.2", http_get=_getter(500, None))
        assert "HTTP 500" in info.error

    def test_non_json_body(self):
        info = check_for_update("3.4.2", http_get=_getter(200, None, json_raises=True))
        assert not info.ok and "JSON" in info.error

    def test_non_dict_payload(self):
        info = check_for_update("3.4.2", http_get=_getter(200, ["v3.5.0"]))
        assert not info.ok and "结构" in info.error

    def test_unparseable_tag_is_an_error_not_a_guess(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"tag_name": "nightly"}))
        assert not info.ok and not info.has_update
        assert "nightly" in info.error

    def test_missing_tag_field_is_an_error(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"html_url": "u"}))
        assert not info.ok and not info.has_update

    def test_latest_drops_leading_v(self):
        info = check_for_update("3.4.2", http_get=_getter(200, {"tag_name": "v4.0.0"}))
        assert info.latest == "4.0.0"

    def test_default_http_get_is_wired(self):
        """默认走 httpx（与 `ai_client._http_get` 同构），不是某个不存在的客户端。"""
        src = version_check.__file__
        with open(src, encoding="utf-8") as f:
            text = f.read()
        assert "import httpx" in text
        assert "httpx.get(url" in text


# ───────────────────────── 接线守卫（入口不能"注册即遗忘"） ─────────────────────────


class TestEntryPointsWired:
    """版本检查必须真的有界面入口，否则模块再完整也等于不存在。"""

    def test_help_menu_has_check_update(self):
        import inspect

        from app.navigation import NavigationManager

        src = inspect.getsource(NavigationManager.create_menu)
        assert "检查更新" in src
        assert "_check_update" in src

    def test_shell_mixin_has_handler_and_about_button(self):
        from app.shell_ui import ShellMixin

        assert hasattr(ShellMixin, "_check_update")
        about_src = inspect_shell("_show_about")
        assert "检查更新" in about_src
        assert "check_for_update" in about_src
        # 网络请求必须走后台线程，不能在 Tk 回调里同步发
        assert "BackgroundRunner" in about_src

    def test_menu_handler_uses_background_runner(self):
        src = inspect_shell("_check_update")
        assert "BackgroundRunner" in src
        assert "check_for_update" in src
        # 结果必须分成功/失败两个出口，不能"失败静默"
        assert "on_success" in src and "on_error" in src

    def test_repo_constant_matches_about_link(self):
        """`version_check.REPO` 与关于页展示的仓库地址必须同源（不各写一份）。"""
        src = inspect_shell("_show_about")
        assert "version_check.REPO" in src
        # 硬编码的仓库地址不得再出现在关于页里（旧实现写死了两处）
        assert "github.com/ATboy-web/AI_NovelWriter" not in src
        assert version_check.REPO == REPO == "ATboy-web/AI_NovelWriter"


def inspect_shell(method_name: str) -> str:
    import inspect

    from app.shell_ui import ShellMixin

    return inspect.getsource(getattr(ShellMixin, method_name))
