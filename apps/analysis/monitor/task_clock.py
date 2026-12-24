"""Celery 任务的三个时间点：提交 / 领取开始 / 完成。

``inspect`` 只给执行中任务的 ``time_start``，排队中的任务没有任何时间，无法回答
「排了多久、什么时候被 worker 领取」。这里在 Celery 信号上埋三个点，写 Redis：

* ``task_sent``    → ``submitted``（生产者真正投递）
* ``task_prerun``  → ``started``（worker 领取并开始执行）
* ``task_postrun`` → ``finished`` + ``state``

只服务运行监控：每个 task_id 一个 1 小时 TTL 的 hash，最近完成另存一个 100 条的 list。
Redis 不可达时所有读写都吞异常返回空——埋点失败绝不能影响任务本身。
"""

from __future__ import annotations

import json
import time
from logging import getLogger
from typing import Any

from django.conf import settings

logger = getLogger(__name__)

HASH_PREFIX = "netops:taskclock:"
RECENT_KEY = "netops:taskclock:recent"
HASH_TTL = 3600
RECENT_LIMIT = 100

_client_cache: Any = None


def _client():
    """进程内复用一个 Redis 客户端（连接池线程安全，fork 后 redis-py 会自检重置）。"""
    global _client_cache
    if _client_cache is None:
        import redis

        _client_cache = redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_timeout=2,
            socket_connect_timeout=1,
        )
    return _client_cache


def _key(task_id: str) -> str:
    return f"{HASH_PREFIX}{task_id}"


def _num(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _normalize(meta: dict) -> dict:
    return {
        "submitted": _num(meta.get("submitted")),
        "started": _num(meta.get("started")),
        "finished": _num(meta.get("finished")),
        "state": meta.get("state") or "",
        "worker": meta.get("worker") or "",
    }


def record_submitted(task_id: str | None, name: str = "") -> None:
    """生产者投递时记提交时间；``hsetnx`` 保证重试不会覆盖首次提交时刻。"""
    if not task_id:
        return
    try:
        client = _client()
        pipe = client.pipeline()
        pipe.hsetnx(_key(task_id), "submitted", time.time())
        if name:
            pipe.hset(_key(task_id), "name", name)
        pipe.expire(_key(task_id), HASH_TTL)
        pipe.execute()
    except Exception:
        logger.debug("任务提交时间写入失败（忽略）: %s", task_id, exc_info=True)


def record_started(task_id: str | None, name: str = "", worker: str = "") -> None:
    """记录任务开始时间戳（Redis 时钟，写失败只记 debug 不影响任务）。"""
    if not task_id:
        return
    try:
        mapping: dict[str, Any] = {"started": time.time()}
        if name:
            mapping["name"] = name
        if worker:
            mapping["worker"] = worker
        client = _client()
        pipe = client.pipeline()
        pipe.hset(_key(task_id), mapping=mapping)
        pipe.expire(_key(task_id), HASH_TTL)
        pipe.execute()
    except Exception:
        logger.debug("任务开始时间写入失败（忽略）: %s", task_id, exc_info=True)


def record_finished(task_id: str | None, name: str = "", worker: str = "", state: str = "") -> None:
    """完成时同时写 hash 与「最近完成」列表（JSON 里带齐三个时间点，前端一次读出）。"""
    if not task_id:
        return
    now = time.time()
    try:
        client = _client()
        meta = client.hgetall(_key(task_id)) or {}
        mapping: dict[str, Any] = {"finished": now}
        if state:
            mapping["state"] = state
        if name:
            mapping["name"] = name
        if worker:
            mapping["worker"] = worker
        pipe = client.pipeline()
        pipe.hset(_key(task_id), mapping=mapping)
        pipe.expire(_key(task_id), HASH_TTL)
        entry = {
            "id": task_id,
            "name": name or meta.get("name") or "",
            "worker": worker or meta.get("worker") or "",
            "state": state,
            "submitted": _num(meta.get("submitted")),
            "started": _num(meta.get("started")),
            "finished": now,
        }
        pipe.lpush(RECENT_KEY, json.dumps(entry, ensure_ascii=False))
        pipe.ltrim(RECENT_KEY, 0, RECENT_LIMIT - 1)
        pipe.execute()
    except Exception:
        logger.debug("任务完成时间写入失败（忽略）: %s", task_id, exc_info=True)


def read_many(task_ids: list[str]) -> dict[str, dict]:
    """批量读多个任务的时间点（一次 pipeline），任何异常都降级为空。"""
    ids = [task_id for task_id in task_ids if task_id]
    if not ids:
        return {}
    try:
        client = _client()
        pipe = client.pipeline()
        for task_id in ids:
            pipe.hgetall(_key(task_id))
        rows = pipe.execute()
    except Exception:
        logger.debug("任务时间点读取失败（忽略）", exc_info=True)
        return {}

    out: dict[str, dict] = {}
    for task_id, meta in zip(ids, rows, strict=True):
        if meta:
            out[task_id] = _normalize(meta)
    return out


def recent(limit: int = RECENT_LIMIT) -> list[dict]:
    """最近的完成记录（新的在前）；Redis 不可达返回空列表，监控页自行降级。"""
    try:
        rows = _client().lrange(RECENT_KEY, 0, max(0, limit - 1))
    except Exception:
        logger.debug("最近完成任务读取失败（忽略）", exc_info=True)
        return []

    out: list[dict] = []
    for raw in rows:
        try:
            entry = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(entry, dict) and entry.get("id"):
            out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Celery 信号：生产者在 task_sent、worker 在 prerun/postrun 各记一笔
# ---------------------------------------------------------------------------


def _worker_name(task: Any, kwargs: dict) -> str:
    request = getattr(task, "request", None)
    return str(getattr(request, "hostname", "") or kwargs.get("hostname") or "")


def _on_task_sent(sender=None, task_id=None, task=None, **kwargs) -> None:
    record_submitted(task_id, str(task or ""))


def _on_task_prerun(sender=None, task_id=None, task=None, **kwargs) -> None:
    record_started(task_id, str(getattr(task, "name", "") or ""), _worker_name(task, kwargs))


def _on_task_postrun(sender=None, task_id=None, task=None, state=None, **kwargs) -> None:
    record_finished(task_id, str(getattr(task, "name", "") or ""), _worker_name(task, kwargs), str(state or ""))


def connect_signals() -> None:
    """挂 Celery 信号（``dispatch_uid`` 幂等，web / worker 各自进程连一次）。"""
    import celery.signals as celery_signals
    from celery.signals import task_postrun, task_prerun

    # celery-stubs 0.1.3 没声明 task_sent（运行时存在），getattr 只绕类型检查
    task_sent = getattr(celery_signals, "task_sent")
    task_sent.connect(_on_task_sent, dispatch_uid="analysis.task_clock.sent", weak=False)
    task_prerun.connect(_on_task_prerun, dispatch_uid="analysis.task_clock.prerun", weak=False)
    task_postrun.connect(_on_task_postrun, dispatch_uid="analysis.task_clock.postrun", weak=False)
