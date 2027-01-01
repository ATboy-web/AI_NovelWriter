"""API 并发上限探测脚本（逐步加压，找出从哪一档并发开始 429）。

## 用法

    # 用当前软件配置里的服务商 / 地址 / 密钥 / 模型（推荐）
    python scripts/api_concurrency_probe.py --levels 1,2,3,4 --requests 4

    # 指定模型（其余仍取当前配置）
    python scripts/api_concurrency_probe.py --model qiniu/conatus-free --levels 1,2,4

    # 看完整帮助
    python scripts/api_concurrency_probe.py -h

## 做什么

对每个并发档位 `L`：

1. 一次同时发出 `L` 个请求（`threading.Barrier` 对齐起跑，确保真的并发）；
2. 记录每个请求的 HTTP 状态、耗时、以及错误响应体里的 `error.code`
   （例如七牛 Conatus 免费模型的 `free_campaign_global_limit`）；
3. 该档位全部 200 记为「通过」，出现 429 记为「触限」并默认停止加压
   （`--no-stop` 可继续探测更高档位）；
4. 结束后打印每档摘要与建议的最大并发数。

> 注意：`qiniu/conatus-free` 的 429 是**全活动免费池共享**的闸门（不是本账号额度），
> 所以同一档位的结果可能时好时坏；付费模型（如 `deepseek/deepseek-v4.1-flash-1214`）
> 的限流才是按账号/模型计的，探测结果更稳定。探测本身会消耗少量真实 token 费用。

脚本只读配置、不修改任何配置；探测完成后请自己在「设置 → AI 模型 → 网络与重试」
里把「最大并发请求数」设成结论值（或略小一档），需要时再配合「请求最小间隔」。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from _console_utf8 import make_stdout_utf8_safe

    make_stdout_utf8_safe()
except Exception:  # pragma: no cover - 控制台编码兜底失败不影响探测
    pass


# ============================================================ 纯函数（可单测）


def parse_levels(text: str) -> list:
    """解析 `--levels`，返回升序正整数列表（去重）。非法输入抛 `ValueError`。"""
    levels = []
    for part in str(text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        level = int(part)
        if level <= 0:
            raise ValueError(f"并发档位必须是正整数：{part!r}")
        if level not in levels:
            levels.append(level)
    if not levels:
        raise ValueError("至少需要一个并发档位，例如 --levels 1,2,3")
    return sorted(levels)


def extract_error_code(text: str) -> str:
    """从错误响应体里取 `error.code`（取不到返回空串，绝不抛）。"""
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001 - 非 JSON 响应体
        return ""
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str):
            return code
    return ""


def extract_error_message(text: str) -> str:
    """从错误响应体里取 `error.message`（取不到返回截断的原始文本）。"""
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return (text or "").strip()[:120]
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        message = data["error"].get("message")
        if isinstance(message, str) and message:
            return message[:120]
    return (text or "").strip()[:120]


def summarize_level(results: list) -> dict:
    """统计一个并发档位的结果：成功数 / 429 数 / 其他失败数 / 主要错误码。"""
    ok = sum(1 for r in results if r.get("status") == 200)
    limited = [r for r in results if r.get("status") == 429]
    other = [r for r in results if r.get("status") not in (200, 429)]
    codes = {}
    for r in limited:
        code = r.get("code") or "429"
        codes[code] = codes.get(code, 0) + 1
    latencies = [r.get("elapsed", 0.0) for r in results if r.get("status") == 200]
    return {
        "total": len(results),
        "ok": ok,
        "limited": len(limited),
        "other": len(other),
        "codes": codes,
        "avg_elapsed": (sum(latencies) / len(latencies)) if latencies else 0.0,
        "passed": len(results) > 0 and ok == len(results),
    }


# ============================================================ 探测


def _post_one(client, url: str, headers: dict, payload: dict, timeout: float) -> dict:
    started = time.perf_counter()
    try:
        response = client.post(url, headers=headers, json=payload, timeout=timeout)
        elapsed = time.perf_counter() - started
        code = ""
        message = ""
        if response.status_code >= 400:
            body = response.text or ""
            code = extract_error_code(body)
            message = extract_error_message(body)
        return {
            "status": response.status_code,
            "code": code,
            "message": message,
            "elapsed": elapsed,
        }
    except Exception as exc:  # noqa: BLE001 - 网络异常要记录而不是中断探测
        return {
            "status": None,
            "code": "",
            "message": f"{type(exc).__name__}: {exc}",
            "elapsed": time.perf_counter() - started,
        }


def run_wave(client, url: str, headers: dict, payload: dict, size: int, timeout: float) -> list:
    """一次同时发出 `size` 个请求（Barrier 对齐起跑），返回结果列表。"""
    barrier = threading.Barrier(size)

    def _worker():
        try:
            barrier.wait(timeout=10.0)
        except threading.BrokenBarrierError:
            pass
        return _post_one(client, url, headers, payload, timeout)

    with ThreadPoolExecutor(max_workers=size) as pool:
        futures = [pool.submit(_worker) for _ in range(size)]
        return [f.result() for f in futures]


def probe_levels(
    client,
    url: str,
    headers: dict,
    model: str,
    levels: list,
    requests_per_level: int = 4,
    max_tokens: int = 8,
    timeout: float = 60.0,
    wave_pause: float = 0.5,
    stop_on_limit: bool = True,
    output=print,
) -> dict:
    """逐档加压，返回 `{"levels": [...], "max_ok": int|None, "first_limited": int|None}`。"""
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "回复 OK"}],
        "max_tokens": max_tokens,
        "stream": False,
    }
    summary = {"levels": [], "max_ok": None, "first_limited": None}

    for level in levels:
        results = []
        remaining = max(1, int(requests_per_level))
        while remaining > 0:
            batch = min(level, remaining)
            results.extend(run_wave(client, url, headers, payload, batch, timeout))
            remaining -= batch
            if remaining > 0 and wave_pause > 0:
                time.sleep(wave_pause)
        stats = summarize_level(results)
        stats["level"] = level
        summary["levels"].append(stats)

        verdict = "通过" if stats["passed"] else ("触限 429" if stats["limited"] else "有失败")
        codes = "，".join(f"{k}×{v}" for k, v in stats["codes"].items())
        output(
            f"并发 {level}：成功 {stats['ok']}/{stats['total']}，429 {stats['limited']}，"
            f"其他失败 {stats['other']}，成功请求均值 {stats['avg_elapsed']:.2f}s → {verdict}"
            + (f"（{codes}）" if codes else "")
        )

        if stats["passed"]:
            summary["max_ok"] = level
        elif stats["limited"] and summary["first_limited"] is None:
            summary["first_limited"] = level
        if not stats["passed"] and stats["limited"] and stop_on_limit:
            output(f"并发 {level} 出现 429，停止继续加压（--no-stop 可强制继续）。")
            break

    return summary


def recommendation(summary: dict) -> str:
    """根据探测结果给出一句可照做的并发设置建议。"""
    max_ok = summary.get("max_ok")
    first_limited = summary.get("first_limited")
    if first_limited and max_ok:
        return f"建议「最大并发请求数」设为 {max_ok}（并发 {first_limited} 已出现 429）"
    if first_limited and not max_ok:
        return (
            "即使并发 1 也出现 429 —— 这是平台侧全局限流（如免费的 free_campaign_global_limit），"
            "降并发解决不了，建议改用付费模型或稍后重试"
        )
    if max_ok:
        return f"探测范围内最高并发 {max_ok} 全部成功；可设为 {max_ok} 或更保守的一档"
    return "没有拿到任何成功结果，请检查地址 / 密钥 / 模型名是否正确"


# ============================================================ CLI


def _load_config():
    """读取当前软件配置：返回 `(provider, api_base, model, api_key)`。"""
    from app.config import AppConfig

    cfg = AppConfig()
    return (
        cfg.get("api_provider", "custom"),
        cfg.get("api_base", ""),
        cfg.get("model", ""),
        cfg.get("api_key", ""),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="api_concurrency_probe.py",
        description="逐步提高并发，探测 API 从哪一档开始返回 429（只读配置，不改配置）。",
    )
    parser.add_argument("--provider", default="", help="服务商 key；默认取软件当前配置")
    parser.add_argument("--base", default="", help="API 地址；默认取软件当前配置 / 服务商默认地址")
    parser.add_argument("--model", default="", help="模型名；默认取软件当前配置")
    parser.add_argument("--levels", default="1,2,4", help="并发的档位，逗号分隔（默认 1,2,4）")
    parser.add_argument("--requests", type=int, default=4, help="每一档总请求数（默认 4）")
    parser.add_argument("--max-tokens", type=int, default=8, help="每个请求的输出上限（默认 8，省费用）")
    parser.add_argument("--timeout", type=float, default=60.0, help="单请求超时秒数（默认 60）")
    parser.add_argument("--wave-pause", type=float, default=0.5, help="每波之间的间隔秒数（默认 0.5）")
    parser.add_argument("--no-stop", action="store_true", help="出现 429 后仍继续探测更高档位")
    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        levels = parse_levels(args.levels)
    except ValueError as exc:
        print(f"参数错误：{exc}")
        return 2

    provider = args.provider
    api_base = args.base
    model = args.model
    api_key = ""
    if not (provider and api_base and model):
        try:
            cfg_provider, cfg_base, cfg_model, cfg_key = _load_config()
        except Exception as exc:  # noqa: BLE001 - 配置读不到时退回命令行参数
            print(f"读取软件配置失败（{type(exc).__name__}: {exc}）；请用 --provider/--base/--model 指定。")
            return 2
        provider = provider or cfg_provider
        api_base = api_base or cfg_base
        model = model or cfg_model
        api_key = cfg_key

    from app.providers import get_spec

    spec = get_spec(provider)
    url = spec.resolved_url(api_base)
    if not url:
        print("API 地址为空：请用 --base 指定，或在软件设置里填写 API 地址。")
        return 2
    if not api_key:
        print("未找到 API 密钥：请先在软件设置里保存密钥（脚本不接收命令行明文密钥）。")
        return 2

    print(f"服务商：{provider}（{spec.name}）")
    print(f"请求地址：{url}")
    print(f"模型：{model}")
    print(f"并发档位：{levels}，每档请求数：{args.requests}，max_tokens：{args.max_tokens}")
    print("-" * 72)

    import httpx

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    with httpx.Client() as client:
        summary = probe_levels(
            client,
            url,
            headers,
            model,
            levels,
            requests_per_level=args.requests,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            wave_pause=args.wave_pause,
            stop_on_limit=not args.no_stop,
        )

    print("-" * 72)
    print(recommendation(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
