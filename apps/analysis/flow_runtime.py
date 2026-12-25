"""访问流重建运行时工具：Redis 连接与同设备互斥锁。"""

from __future__ import annotations

import threading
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


#: 设备锁 TTL：正常由后台线程每 RENEW_INTERVAL 续期；进程被杀后锁最多残留这么久
DEVICE_LOCK_TIMEOUT = 120
#: 续期间隔（小于 TTL，避免任务执行中被误过期）
DEVICE_LOCK_RENEW_INTERVAL = 30


@contextmanager
def device_lock(device_id: int, timeout: int = DEVICE_LOCK_TIMEOUT):
    """同设备互斥：同设备同时只允许一个重建任务在跑（重投/并发任务拿到锁失败即重试）。

    ``blocking=False``：拿不到立刻返回 False，由调用方转 retry 释放 worker 进程。
    持锁期间由后台线程定时续期（长任务不会被 TTL 误释放）；进程被杀后续期停止，
    锁最多残留一个 TTL（120s），小于等待方 150×2s 的重试预算。
    """
    # token 不能放 thread_local：续期在后台线程执行，thread_local 令牌会让续期线程
    # 读不到 acquire 写入的 token（AttributeError / 永不续期）
    lock = get_redis().lock(f"access_flow:device:{device_id}", timeout=timeout, blocking_timeout=0, thread_local=False)
    acquired = lock.acquire(blocking=False)
    stop = threading.Event()
    renewer: threading.Thread | None = None
    if acquired:
        interval = max(0.05, min(DEVICE_LOCK_RENEW_INTERVAL, timeout / 2))

        def _renew() -> None:
            while not stop.wait(interval):
                try:
                    lock.extend(timeout, replace_ttl=True)
                except Exception:
                    logger.warning("设备锁续期失败（锁可能已过期）: device=%s", device_id, exc_info=True)
                    return

        renewer = threading.Thread(target=_renew, name=f"af-lock-{device_id}", daemon=True)
        renewer.start()
    try:
        yield acquired
    finally:
        if acquired:
            stop.set()
            if renewer is not None:
                renewer.join(timeout=2)
            try:
                lock.release()
            except Exception:
                # 超过 timeout 后锁已被 Redis 自动释放，release 会失败——任务已跑完，别掩盖结果
                logger.warning("释放设备锁失败（可能已自动释放）: device=%s", device_id, exc_info=True)
