"""进程级请求闸门：手动限制「同时在飞的 AI 请求数」与「相邻请求的最小间隔」。

## 为什么需要它

应用里有多个后台线程都会打 API（正文生成、角色补全、时间线、全文改写……），
而七牛云等平台的 429 往往来自**并发/速率**（RPM/TPM）而非额度耗尽 ——
2027-01-01 实测 `qiniu/conatus-free` 的 429 返回
`{"error": {"code": "free_campaign_global_limit"}}`，就是免费池被并发打满。
旧实现只有「失败后指数退避重试」，**无法在发请求前主动限流**：
四个并发请求同时撞墙、同时重试，只会把限流窗口一直续下去。

本模块把并发度与请求间隔做成可配置的闸门，由 `AIClient` 在每次 HTTP 请求前进入：

- `max_concurrency <= 0` ⇒ 不限制并发（保持旧行为）；
- `min_interval <= 0` ⇒ 不限制间隔；
- 两者可组合，例如 `max_concurrency=2, min_interval=1.0` ⇒ 最多 2 路、且每路发车至少间隔 1 秒。

## 设计

- 用 `threading.Condition` 做等待/唤醒：等待者会被 `notify_all` 唤醒，不靠轮询睡眠；
- 时钟可注入（`clock=time.monotonic`），单测可以精确断言间隔而不真的等待；
- 每次 HTTP 尝试单独进入闸门（`_send` 的重试 sleep 在闸门外）：
  退避等待期间不占着名额，不会饿死其他任务；
- 闸门是**进程级**的（模块单例），多个 `AIClient` 实例（如重建客户端后）共用同一份额度。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

__all__ = ["RequestThrottle", "get_request_throttle", "reset_request_throttle"]


class RequestThrottle:
    """限制并发数与最小请求间隔的进程内闸门。

    线程安全：所有共享状态都只在 `self._cond`（其底层为 RLock）内读写。
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._cond = threading.Condition()
        self._inflight = 0
        self._last_start = float("-inf")

    # ------------------------------------------------------------ 只读状态（诊断/测试用）

    @property
    def inflight(self) -> int:
        with self._cond:
            return self._inflight

    # ------------------------------------------------------------ 闸门

    @contextmanager
    def slot(self, max_concurrency: int = 0, min_interval: float = 0.0):
        """进入一个请求名额；`with` 块结束时释放。

        - `max_concurrency`：允许同时在飞的请求数上限；`<= 0` 表示不限制
        - `min_interval`：相邻两次放行的最小间隔（秒）；`<= 0` 表示不限制
        """
        limit = int(max_concurrency or 0)
        interval = max(0.0, float(min_interval or 0.0))

        with self._cond:
            while True:
                now = self._clock()
                count_ok = limit <= 0 or self._inflight < limit
                gap_ok = interval <= 0 or (now - self._last_start) >= interval
                if count_ok and gap_ok:
                    self._inflight += 1
                    self._last_start = now
                    break
                if not gap_ok:
                    wait = max(0.001, self._last_start + interval - now)
                else:
                    # 名额满了：等释放通知。给一个上限只是兜底，正常由 notify_all 唤醒
                    wait = 0.5
                self._cond.wait(timeout=wait)
        try:
            yield
        finally:
            with self._cond:
                self._inflight -= 1
                self._cond.notify_all()


#: 进程级单例（可被 reset 替换，便于测试隔离）
_THROTTLE = RequestThrottle()


def get_request_throttle() -> RequestThrottle:
    """取进程级请求闸门单例。"""
    return _THROTTLE


def reset_request_throttle() -> RequestThrottle:
    """重建进程级闸门（测试用；不影响正在等待的旧实例）。"""
    global _THROTTLE
    _THROTTLE = RequestThrottle()
    return _THROTTLE
