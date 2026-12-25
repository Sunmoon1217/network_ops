"""访问流重建运行时工具：Redis 连接与同设备互斥锁。"""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from logging import getLogger

from django.conf import settings

logger = getLogger(__name__)


def as_str(value) -> str:
    """redis 响应值统一转 str（bytes → decode，None → 空串）。"""
    if value is None:
        return ""
    return value.decode() if isinstance(value, bytes) else str(value)


@lru_cache(maxsize=1)
def get_redis():
    """进程内共享一个连接池（decode_responses=False）。"""
    import redis

    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


@contextmanager
def device_lock(device_id: int, timeout: int = 600):
    """同设备互斥：同设备同时只允许一个重建任务在跑（重投/并发任务拿到锁失败即重试）。

    ``blocking=False``：拿不到立刻返回 False，由调用方转 retry 释放 worker 进程。
    """
    lock = get_redis().lock(f"access_flow:device:{device_id}", timeout=timeout, blocking_timeout=0)
    acquired = lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            try:
                lock.release()
            except Exception:
                # 超过 timeout 后锁已被 Redis 自动释放，release 会失败——任务已跑完，别掩盖结果
                logger.warning("释放设备锁失败（可能已超时自动释放）: device=%s", device_id, exc_info=True)
