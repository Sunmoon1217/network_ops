"""采集阶段日志：每个阶段开始 / 完成各一行（带耗时与计数）。

用法：
- 函数即阶段：``@collect_stage_log("阿里云 SLB 实例清单", ctx=("account",))``；
- 循环 / 代码块：``with collect_stage("逐实例采集", account=key) as stats: ...``，
  循环里用 ``stats.ok`` / ``stats.failed`` 累计，完成时只出一行汇总。

日志走 ``netops.observability`` logger。异常原样上抛、不额外记录失败日志（失败口径仍由
任务壳或命令负责）；阶段未完成时只留开始行。约定见 handbook/ingest.md「采集日志口径」。
"""

from __future__ import annotations

import inspect
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)


@dataclass
class StageStats:
    """阶段计数与附加指标：完成日志统一输出。"""

    ok: int = 0
    failed: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def _format_fields(fields: dict[str, Any]) -> str:
    """``key=value`` 拼成一行，跳过空值。"""
    return " ".join(f"{key}={value}" for key, value in fields.items() if value is not None and value != "")


@contextmanager
def collect_stage(name: str, *, log: logging.Logger | None = None, **context: Any):
    """采集阶段上下文管理器：进入打开始 INFO，正常退出打完成 INFO（耗时 + ok/failed + 附加指标）。

    Args:
        name: 阶段名（中文，如「阿里云 SLB 实例清单」）。
        log: 使用的 logger；缺省 ``netops.observability``。
        **context: 带进日志的定位字段（如 account / load_balancer_id），空值会被跳过。
    """
    target = log or logger
    start_fields = _format_fields(context)
    target.info("%s 开始%s", name, f": {start_fields}" if start_fields else "")
    stats = StageStats()
    started = time.perf_counter()
    completed = False
    try:
        yield stats
        completed = True
    finally:
        if completed:
            fields = _format_fields({**context, "ok": stats.ok, "failed": stats.failed, **stats.extra})
            target.info("%s 完成: %s elapsed=%.2fs", name, fields, time.perf_counter() - started)


def collect_stage_log(
    name: str,
    *,
    ctx: Iterable[str] = (),
    summary: Callable[[Any], dict[str, Any] | None] | None = None,
    log: logging.Logger | None = None,
):
    """装饰「函数 = 一个采集阶段」的函数：开始 / 完成各一行，支持同步与 async 函数。

    Args:
        name: 阶段名。
        ctx: 要写进日志的函数参数名（按签名取绑定值，缺失的键跳过）。
        summary: 从返回值提取业务计数（如 ``{"instances": ...}``），追加到完成行。
        log: 使用的 logger；缺省 ``netops.observability``。
    """
    keys = tuple(ctx)

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        def context_for(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            try:
                bound = inspect.signature(func).bind_partial(*args, **kwargs)
            except TypeError:
                return {}
            return {key: bound.arguments[key] for key in keys if key in bound.arguments}

        def finish(stats: StageStats, result: Any) -> Any:
            if summary is not None:
                stats.extra.update(summary(result) or {})
            stats.ok += 1
            return result

        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                with collect_stage(name, log=log, **context_for(args, kwargs)) as stats:
                    return finish(stats, await func(*args, **kwargs))

            return async_wrapper

        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            with collect_stage(name, log=log, **context_for(args, kwargs)) as stats:
                return finish(stats, func(*args, **kwargs))

        return sync_wrapper

    return decorator
