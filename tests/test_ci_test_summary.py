"""`scripts/ci_test_summary.py` 的守卫：结论判定 + 发布失败不拖垮作业。

这个脚本是 CI 失败时**唯一的公开诊断入口**（原始日志要 admin 权限）。
它自己的结论错了，比没有更糟 —— 曾经把 "coverage ... reached" 判成失败，
于是三个 Python 版本各挂了一个红叉，而实际全绿。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ci_test_summary as cts  # noqa: E402


class TestConclusion:
    def test_all_green(self):
        tail = "7610 passed, 214 skipped in 528.38s\nRequired test coverage of 97.0% reached. Total coverage: 97.47%"

        assert cts._conclusion(tail, failed=0) == "success"

    def test_coverage_not_reached(self):
        tail = "7605 passed, 4 failed\nFAIL Required test coverage of 98.6% not reached. Total coverage: 97.41%"

        assert cts._conclusion(tail, failed=4) == "failure"

    def test_failed_count_alone_is_enough(self):
        assert cts._conclusion("4 failed, 7605 passed", failed=4) == "failure"

    def test_collection_error(self):
        assert cts._conclusion("ERROR at setup of test_x", failed=0) == "failure"


class TestCounts:
    def test_parses_failed_and_passed(self):
        assert cts._counts("===== 4 failed, 7605 passed, 214 skipped =====") == (4, 7605)

    def test_no_summary_line(self):
        assert cts._counts("完全不是 pytest 输出") == (0, 0)


class TestPublish:
    def test_missing_credentials_is_noop(self, monkeypatch):
        for name in ("GITHUB_REPOSITORY", "GITHUB_SHA", "GH_TOKEN", "GITHUB_TOKEN"):
            monkeypatch.delenv(name, raising=False)

        assert cts.publish("x", repo="", sha="", token="") is False

    def test_posts_check_run_with_summary(self, monkeypatch):
        """请求体要带 head_sha / conclusion / output.summary —— 缺一个 GitHub 会 422。"""
        captured = {}

        class _Response:
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        def fake_urlopen(request, timeout=0):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Response()

        monkeypatch.setattr(cts.urllib.request, "urlopen", fake_urlopen)

        ok = cts.publish(
            "===== 1 failed, 2 passed =====",
            python_version="3.11",
            repo="owner/repo",
            sha="abc123",
            token="t",
        )

        assert ok is True
        assert captured["url"].endswith("/repos/owner/repo/check-runs")
        body = captured["body"]
        assert body["head_sha"] == "abc123"
        assert body["conclusion"] == "failure"
        assert body["name"] == "pytest summary py3.11"
        assert "1 failed, 2 passed" in body["output"]["summary"]

    def test_network_error_is_swallowed(self, monkeypatch):
        """诊断通道失败不能改变作业结论（主判据仍是 pytest 的退出码）。"""

        def boom(*_a, **_kw):
            raise OSError("网络不通")

        monkeypatch.setattr(cts.urllib.request, "urlopen", boom)

        assert cts.publish("x", repo="o/r", sha="s", token="t") is False


@pytest.mark.parametrize("tail", ["", "没有任何汇总行"])
def test_empty_tail_still_publishes_success(tail):
    assert cts._conclusion(tail, failed=0) == "success"
