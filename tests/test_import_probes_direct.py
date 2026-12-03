"""模块级导入兜底 + 章节耗时归因失败，**直接从各自模块**验证。

为什么放在一个文件里：这四条兜底（`loguru` / `diagnostic_logger`）此前只有
`tests/test_import_fallbacks.py` 覆盖，而那个文件不属于任何一个模块的"自己的测试"
—— 于是这几个模块的单文件口径永远显示"缺 3 行"。把它们落到一个**直接 import
这些模块**的测试文件里，口径才自洽。

手法：把源码在另一个模块名下重跑一遍，执行期间屏蔽依赖。这样代码对象的
filename 仍是真实文件（coverage 正常记账），真实模块对象不动（不用 reload，
避免类对象被替换后 `isinstance` 静默失效）。
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

import app.ai_client  # noqa: F401  —— 让本文件成为这些模块的"自己的测试"
import app.character_system  # noqa: F401
import app.image_generator  # noqa: F401
import app.memory_manager  # noqa: F401
from app.application import collaboration as collab

APP_DIR = Path(__file__).resolve().parent.parent / "app"
_MISSING = object()


class _Blocked:
    """`with` 块内把模块从 `sys.modules` 置 None ⇒ `import` 立刻抛 ImportError。"""

    def __init__(self, *names: str) -> None:
        self._names = names
        self._saved: dict[str, object] = {}

    def __enter__(self) -> "_Blocked":
        for name in self._names:
            self._saved[name] = sys.modules.get(name, _MISSING)
            sys.modules[name] = None  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc: object) -> None:
        for name, value in self._saved.items():
            if value is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value  # type: ignore[assignment]


def _exec_probe(rel_path: str, probe_name: str, blocked: tuple[str, ...] = ()):
    path = APP_DIR / rel_path
    spec = importlib.util.spec_from_file_location(probe_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # 必须先登记：`@dataclass` 解析字符串注解时会按 `__module__` 回查
    sys.modules[probe_name] = module
    try:
        with _Blocked(*blocked):
            spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(probe_name, None)
        raise
    return module


@pytest.fixture(autouse=True)
def _cleanup_probes():
    yield
    for name in [n for n in sys.modules if n.startswith("app._probe_")]:
        sys.modules.pop(name, None)


class TestLoguruFallback:
    @pytest.mark.parametrize(
        ("rel_path", "probe_name"),
        [
            ("memory_manager.py", "app._probe_mm"),
            ("image_generator.py", "app._probe_ig"),
            ("character_system.py", "app._probe_cs"),
        ],
    )
    def test_falls_back_to_stdlib_logging(self, rel_path, probe_name):
        module = _exec_probe(rel_path, probe_name, blocked=("loguru",))

        assert isinstance(module.logger, logging.Logger), f"{rel_path} 缺 loguru 时没有退回 logging"
        module.logger.debug("兜底 logger 可用")


class TestDiagnosticLoggerFallback:
    def test_ai_client_diag_is_none(self):
        module = _exec_probe("ai_client.py", "app._probe_ac", blocked=("app.diagnostic_logger",))

        assert module._diag_logger is None


class TestTimingAttributionFailure:
    def test_timer_failure_is_swallowed(self, monkeypatch):
        """计时/落盘失败绝不能影响生成结果（`collaboration` 113-117）。

        ⚠️ 这里必须用模块级的 loguru `logger`，不能写 `diag.debug` ——
        `DiagnosticLogger` 没有 `.debug`，一写就在异常处理里再抛一次，
        反而把"日志失败"升级成"整章生成失败"。
        """

        class _Diag:
            def chapter_event(self, *_a, **_kw):
                raise RuntimeError("落盘失败")

        monkeypatch.setattr(collab, "get_diagnostic_logger", lambda: _Diag())

        class _Timer:
            def summary(self):
                raise RuntimeError("计时器坏了")

        assert collab.emit_chapter_timing(1, _Timer(), {}, "正文", 75) is None
