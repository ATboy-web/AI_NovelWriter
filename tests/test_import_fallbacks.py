"""模块级导入兜底（`except ImportError` / `except Exception`）的真实覆盖。

## 为什么单独一个文件

这些行在**正常安装环境里永远走不到**：`loguru` 是硬依赖，`app/storage.py`
裸导入它，缺了它整个包都起不来（已有哨兵断言钉住这个事实）。所以它们不是
"运行时分支"，而是"依赖缺失时给出可诊断降级"的**准备**。

## 做法：换名重跑源码 + 屏蔽依赖

直接用 `importlib.reload()` 也能覆盖到，但代价太大——reload 会**替换掉模块里的
类对象**，其它模块 `from .novel_agent import NovelAgent` 拿到的是旧类，
`isinstance` 判定会在后续用例里悄悄失效（这类污染极难排查）。

改为把源码在**另一个模块名下**执行一遍：

- `spec_from_file_location("app._probe_xxx", 真实文件)` ⇒ `__package__` 仍是
  `"app"`，相对导入照常工作；
- 代码对象的 filename 仍是**真实文件路径** ⇒ coverage 按文件正常记账；
- 真实模块对象一个字节都没动 ⇒ 不会污染其它用例。
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parent.parent / "app"

_MISSING = object()


class _Blocked:
    """`with` 块内把指定模块从 `sys.modules` 里屏蔽掉。

    置 `None` 而不是 `del`：CPython 对 `sys.modules[name] is None` 有专门处理，
    `import name` 会立刻抛 `ImportError`（"import of ... halted; None in
    sys.modules"）。这样无论目标模块之前有没有被导入过，效果都一致。
    """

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
    """把 `app/<rel_path>` 在 `probe_name` 名下执行一遍，返回该模块对象。"""
    path = APP_DIR / rel_path
    assert path.is_file(), f"找不到待探测的模块文件: {path}"

    spec = importlib.util.spec_from_file_location(probe_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # ❗ 必须先登记到 `sys.modules`：`@dataclass` 解析字符串注解时会用
    # `sys.modules.get(cls.__module__).__dict__` 回查（PEP 563 路径），
    # 拿不到模块就直接 AttributeError。`image_generator` 正好命中。
    sys.modules[probe_name] = module
    try:
        with _Blocked(*blocked):
            spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(probe_name, None)
        raise
    return module


@pytest.fixture(autouse=True)
def _restore_modules():
    """兜底复原：探测中途若抛异常，`_Blocked.__exit__` 已经复原；
    这里再清掉探测模块名，避免 `sys.modules` 里留一堆 `app._probe_*`。"""
    yield
    for name in [n for n in sys.modules if n.startswith("app._probe_")]:
        sys.modules.pop(name, None)


class TestLoguruFallback:
    """四个模块共用同一段兜底：缺 `loguru` 时退回标准库 `logging`。

    为什么值得逐个测：`logger` 是模块级名字，一旦这段兜底写错（比如漏了
    `logging.getLogger`），表现是**导入就 NameError**，用户看到的是
    "程序起不来"而不是"日志级别不对"。
    """

    @pytest.mark.parametrize(
        ("rel_path", "probe_name"),
        [
            ("novel_agent.py", "app._probe_novel_agent"),
            ("memory_manager.py", "app._probe_memory_manager"),
            ("image_generator.py", "app._probe_image_generator"),
            ("character_system.py", "app._probe_character_system"),
        ],
    )
    def test_module_falls_back_to_stdlib_logging(self, rel_path, probe_name):
        module = _exec_probe(rel_path, probe_name, blocked=("loguru",))

        assert isinstance(module.logger, logging.Logger), (
            f"{rel_path} 在缺 loguru 时没有退回到 logging.getLogger（拿到的是 {type(module.logger).__name__}）"
        )

    def test_fallback_keeps_same_api_shape(self):
        """兜底后的 logger 至少要能用 `debug` —— 这两个模块写日志全是 `logger.debug`。"""
        module = _exec_probe("novel_agent.py", "app._probe_na_api", blocked=("loguru",))

        module.logger.debug("兜底 logger 可用")  # 不抛即通过


class TestDiagnosticLoggerFallback:
    """`get_logger()` 取不到时降级为 `None`（不是"抛错"也不是"空对象"）。

    `_diag = None` 之后所有调用点都走 `_diag_logger()` → `if diag is None` 的
    短路，所以这里必须真的是 `None`；给个空壳对象会让那些判断全部失效。
    """

    def test_novel_agent_diag_is_none(self):
        module = _exec_probe("novel_agent.py", "app._probe_na_diag", blocked=("app.diagnostic_logger",))

        assert module._diag is None

    def test_ai_client_diag_is_none(self):
        module = _exec_probe("ai_client.py", "app._probe_ac_diag", blocked=("app.diagnostic_logger",))

        assert module._diag_logger is None


class TestProbeIsolation:
    """守卫：探测**不能**改动真实模块。

    这是本文件的核心前提。`reload` 方案会替换模块里的类对象，导致其它模块
    用 `from .x import Y` 拿到旧类、`isinstance` 静默失效。这里把"真实模块
    对象没被换掉"钉住，防止将来有人图省事改成 reload。
    """

    def test_real_module_object_untouched(self):
        import app.novel_agent as real

        before_class = real.NovelAgent
        before_logger = real.logger

        _exec_probe("novel_agent.py", "app._probe_na_iso", blocked=("loguru",))

        import app.novel_agent as after

        assert after is real, "真实模块对象被替换了"
        assert after.NovelAgent is before_class, "真实模块里的类对象被换掉了（其它模块的 isinstance 会失效）"
        assert after.logger is before_logger, "真实模块的 logger 被换掉了"

    def test_blocked_module_is_restored(self):
        """`_Blocked` 退出后 `sys.modules` 必须复原（否则后续用例 import 会炸）。"""
        import loguru

        with _Blocked("loguru"):
            assert sys.modules["loguru"] is None
            with pytest.raises(ImportError):
                importlib.import_module("loguru")

        assert sys.modules["loguru"] is loguru
