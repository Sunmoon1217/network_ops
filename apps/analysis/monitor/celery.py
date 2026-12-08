"""Celery worker 与任务巡检（inspect 口径），web 监控页「Celery」面板轮询。

只读广播 ``ping`` / ``stats`` / ``active`` / ``reserved`` / ``scheduled``，回答「谁活着、
在跑什么、排了什么」；每个方法独立 try/except，一段拿不到不影响其余段。不 revoke、
不 terminate，也不因 Redis 不可达抛异常（返回 ``ok=False`` + ``error``）。
"""

from __future__ import annotations

import time
from logging import getLogger
from typing import Any, cast

from celery.app.control import Inspect

from analysis.monitor import task_clock
from netops.celery import app as celery_app

logger = getLogger(__name__)

#: inspect 广播超时（秒）。kombu 在没有 limit 时会等满整个 timeout 才返回，而前端 axios
#: 是 10s——0.5s 既在预算内（局域网 RTT 是毫秒级），又不至于把慢应答误判成没应答。
INSPECT_TIMEOUT = 0.5

#: ping 是唯一等满超时的调用（后续段带 limit 收满即返），放宽到 2s：worker 刚重启
#: 或 GIL 忙时的慢应答不该被误判成「不在线」——在线名单以 ping 应答为准，漏列比多等更糟。
PING_TIMEOUT = 2.0

#: active 任务的 args/kwargs 展示上限（字符），防整份配置原文进响应
_ARG_CLIP = 200


def _clip(value, limit: int = _ARG_CLIP) -> str:
    """任务参数转展示字符串，超长截断（原样 repr，不做反序列化）。"""
    text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _task_brief(task: dict, extra: dict | None = None) -> dict:
    """inspect 返回的任务字典 → 前端行（id/名称/参数/worker/时间）。"""
    brief = {
        "id": str(task.get("id") or ""),
        "name": str(task.get("name") or ""),
        "args": _clip(task.get("args")),
        "kwargs": _clip(task.get("kwargs")),
        "worker": str(task.get("hostname") or task.get("worker") or ""),
    }
    if extra:
        brief.update(extra)
    return brief


def _workers(stats: dict, ping: dict) -> list[dict]:
    """worker 名单：ping 应答者（活性）+ stats 的并发/已处理量（容量）。"""
    rows = []
    for name in sorted(ping or {}):
        info = (stats or {}).get(name) or {}
        pool = info.get("pool") or {}
        total = info.get("total") or {}
        rows.append(
            {
                "name": name,
                "concurrency": int(pool.get("max-concurrency") or 0),
                "processed": sum(int(v) for v in total.values()) if isinstance(total, dict) else 0,
                "status": "online",
            }
        )
    return rows


def _make_inspector(timeout: float, limit: int | None = None) -> Inspect:
    """构建 inspect 广播客户端，等价于 ``celery_app.control.inspect(timeout=..., limit=...)``。

    不直写而包一层的原因（stub 失真，不是代码问题）：celery-stubs 0.1.3 把
    ``Celery.control`` 与 ``Control.inspect`` 都声明成普通方法，而真身是 kombu 的
    ``cached_property``（后者解出来还是个绑定好 app 的可调用子类）——pyrefly 按 stub
    把 ``celery_app.control`` 当成 FunctionType，直写会误报 missing-attribute。
    cast 只绕过这个误报，运行时行为与直写完全一致。
    """
    return cast(Inspect, cast(Any, celery_app.control).inspect(timeout=timeout, limit=limit))


def collect(inspector=None, clock=None) -> dict:
    """采集一轮 Celery worker / 任务全貌（只读）；broker 无应答降级为 ok=False。

    每个任务行会补上「提交 / 领取开始 / 完成」三个时间点（来自 ``task_clock`` 的
    Celery 信号埋点），并额外返回 ``completed``（最近完成任务）。``clock`` 可注入，
    测试用假实现避免连 Redis。

    为什么两段式 inspector（别改回一个）：kombu 的收包循环在**没有 limit** 时收满
    现有应答后还会把 timeout 等满才返回（它不知道还会有谁应答）——5 个方法各等
    一次 = 5 × timeout，曾经 5 × 3s = 15s 撞穿前端 axios 10s 超时，页面只显示
    「接口不可达」。所以先用 ping 问出 worker 数（这一步省不掉，只能等满一次），
    后续调用带 ``limit=len(ping)``：收满应答立即返回，不再空等。
    """
    clock = clock if clock is not None else task_clock
    injected = inspector is not None
    inspector = inspector or _make_inspector(PING_TIMEOUT)
    stats: dict = {
        "checked_at": time.time(),
        "ok": True,
        "error": None,
        "workers": [],
        "worker_queues": {},
        "active": [],
        "reserved": [],
        "scheduled": [],
        "completed": [],
    }

    def safe(fn, fallback=None):
        """一段 inspect 挂掉只空那一段（打日志、不打断其余段）。"""
        try:
            return fn()
        except Exception:
            logger.warning("Celery inspect 分段读取失败（忽略）", exc_info=True)
            return fallback

    try:
        ping = inspector.ping() or {}
    except Exception as exc:
        logger.warning("Celery 巡检失败", exc_info=True)
        stats["ok"] = False
        stats["error"] = str(exc)
        return stats
    if not ping:
        stats["ok"] = False
        stats["error"] = "没有 worker 应答（进程未启动或 broker 不可达）"
        return stats
    if not injected:
        # limit=worker 数：收满应答立即返回（语义见 docstring）
        inspector = _make_inspector(INSPECT_TIMEOUT, limit=len(ping))

    stats["workers"] = _workers(safe(inspector.stats, {}) or {}, ping)
    # 每个 worker 声明消费的队列（active_queues）：监控页 worker 展开面板用。
    # getattr 走 lambda：旧 fake / 异常时整段降级为空，不影响其余段
    for worker, queues in (safe(lambda: inspector.active_queues(), {}) or {}).items():
        stats["worker_queues"][worker] = [
            {
                "name": str(q.get("name") or ""),
                "exchange": str((q.get("exchange") or {}).get("name") or ""),
                "routing_key": str(q.get("routing_key") or ""),
            }
            for q in queues or []
        ]
    now = time.time()
    for worker, tasks in (safe(inspector.active, {}) or {}).items():
        for task in tasks or []:
            started = float(task.get("time_start") or 0)
            stats["active"].append(_task_brief(task, {"started": started, "runtime": round(now - started, 1) if started else None}))
    for worker, tasks in (safe(inspector.reserved, {}) or {}).items():
        for task in tasks or []:
            stats["reserved"].append(_task_brief(task))
    for worker, entries in (safe(inspector.scheduled, {}) or {}).items():
        for entry in entries or []:
            # scheduled 条目是 {eta, priority, request: {...}}，任务本体在 request 里
            request = entry.get("request") or entry
            stats["scheduled"].append(_task_brief(request, {"eta": entry.get("eta")}))

    # 补齐三个时间点：inspect 只给执行中任务的 time_start，提交 / 完成时间靠信号埋点。
    rows = [*stats["active"], *stats["reserved"], *stats["scheduled"]]
    times = clock.read_many([row["id"] for row in rows])
    for row in rows:
        info = times.get(row["id"]) or {}
        row["submitted"] = info.get("submitted")
        if not row.get("started"):
            row["started"] = info.get("started")
        row["finished"] = info.get("finished")
        if info.get("state"):
            row["state"] = info["state"]
        if not row.get("worker") and info.get("worker"):
            row["worker"] = info["worker"]
    stats["completed"] = clock.recent()
    return stats
