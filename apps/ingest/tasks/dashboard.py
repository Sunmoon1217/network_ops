"""大屏供数任务壳：采集（async）→ 按任务名投写库、A/C payload 中转、链路缓存心跳。

采集与写库只靠 ``settings.DASHBOARD_WRITE_TASK`` 字符串衔接；业务在
``ingest/collectors/dashboard.py``（采集）与 ``ingest/services/dashboard_writer.py``（写库）。
"""

import asyncio
import logging
from functools import lru_cache

from celery import shared_task
from django.conf import settings

from core import config
from core.integrations.errors import is_integration_error
from core.integrations.health import ensure_healthy
from core.tasks import record_failed_task
from netops.observability import collect_stage

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _dashboard_redis():
    """C 方案下中转 payload 的连接池；A 方案不会调用到。"""
    import redis

    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


def _deliver(payload):
    """A：payload 随消息直接投递；C：payload 写 Redis，只把 key 交给写库任务。"""
    import json
    from uuid import uuid4

    if not config.get_bool("DASHBOARD_PAYLOAD_VIA_REDIS"):
        return payload
    key = f"dashboard:batch:{uuid4().hex}"
    _dashboard_redis().set(key, json.dumps(payload), ex=config.get_int("DASHBOARD_PAYLOAD_TTL"))
    return {"__redis_key__": key}


@shared_task(name=settings.DASHBOARD_COLLECT_TASK)
def collect_dashboard(source):
    """采集一个数据源 → 按任务名投递写库任务 ``ingest.write_dashboard``；采集侧不写业务库。

    采集与写库只靠 ``settings.DASHBOARD_WRITE_TASK`` 字符串衔接，async 采集与同步投递
    分开，ORM 不会进 event loop。采集失败仍投递一条 failed 记录让大屏可见数据新鲜度；
    外部连接缺失 / 连接失败只记一行 ERROR 并落失败记录，不向 Celery 上抛（避免 traceback 刷屏）；
    其它异常照常上抛让 Celery 记 FAILURE。失败时额外落一条失败 Task
    （``core.tasks.record_failed_task``），成功心跳不入表。
    """
    from celery import current_app

    from ingest.collectors.dashboard import DashboardPayload, build_failed_payload, collect

    failed: Exception | None = None
    payload: DashboardPayload
    try:
        # 连接实例状态异常直接失败：不要等采集器逐个超时，也不要把空结果当成功
        ensure_healthy("autotask" if source == "autotask" else "zabbix")
        payload = asyncio.run(collect(source))
    except Exception as exc:
        if is_integration_error(exc):
            logger.error("Dashboard 采集任务异常: source=%s: %s", source, exc)
        else:
            logger.exception("Dashboard 采集任务异常: source=%s", source)
        failed = exc
        payload = build_failed_payload(source, exc)

    send_error: Exception | None = None
    try:
        current_app.send_task(settings.DASHBOARD_WRITE_TASK, args=[_deliver(payload)])
    except Exception as exc:
        send_error = exc

    # 只记异常：成功的心跳不建 Task；采集失败 / 投递失败才补一条失败记录
    reason = ""
    if failed is not None:
        reason = str(failed)
    elif payload["run"].get("status") == "failed":
        reason = payload["run"].get("error") or "采集失败"
    if send_error is not None:
        reason = f"{reason}；投递写库任务失败: {send_error}".strip("；")
    if reason:
        try:
            record_failed_task(
                settings.DASHBOARD_COLLECT_TASK_TYPE,
                settings.DASHBOARD_COLLECT_TASK_TYPE,
                reason,
                params={"source": source, "batch_at": payload.get("batch_at") or ""},
                target_label=source,
            )
        except Exception:
            logger.exception("大屏采集失败任务记录失败: source=%s", source)

    if failed is not None and not is_integration_error(failed):
        raise failed
    if send_error is not None:
        raise send_error

    logger.info(
        "Dashboard 采集已投递: source=%s, metrics=%d, run=%s",
        source,
        len(payload["metrics"]),
        payload["run"]["status"],
    )
    return {
        "source": source,
        "run": payload["run"],
        "metrics": len(payload["metrics"]),
        "cases": len(payload["cases"]),
    }


def _record_link_cache_failure(error: str) -> None:
    """只记异常：链路缓存是高频心跳，成功不入表，失败补一条失败 Task。"""
    try:
        record_failed_task(
            settings.DASHBOARD_LINK_CACHE_TASK_TYPE,
            settings.DASHBOARD_LINK_CACHE_TASK_TYPE,
            error,
            target_label="链路缓存",
        )
    except Exception:
        logger.exception("链路缓存失败任务记录失败")


@shared_task(name=settings.DASHBOARD_LINK_CACHE_TASK)
def refresh_link_cache_task():
    """大屏链路带宽：Zabbix 直取 → Redis（不落库）。

    全部链路不可用（``LinkCollectionError``）只记单行 error、不 raise，等下个周期重试；
    其它异常照常上抛让 Celery 记 FAILURE。两类失败都补一条失败 Task（成功不建任务）。
    口径见 handbook/analysis.md。
    """
    from ingest.collectors.link_cache import LinkCollectionError, refresh_link_cache

    try:
        summary = refresh_link_cache()
    except LinkCollectionError as exc:
        logger.error("链路缓存刷新失败（全部链路不可用，下个周期重试）: %s", exc)
        _record_link_cache_failure(str(exc))
        return {"status": "failed", "error": str(exc)}
    except Exception as exc:
        _record_link_cache_failure(str(exc))
        raise

    return {"status": "success", **summary}


# 巡检采集任务：采集与存储分离（统一引擎见 ingest/collectors/inspection.py）


def _resolve_payload(delivery):
    """A：delivery 就是 payload；C：delivery 只带 Redis key（取完即删，TTL 兜底）。"""
    if isinstance(delivery, dict) and "__redis_key__" in delivery:
        import json

        key = delivery["__redis_key__"]
        raw = _dashboard_redis().get(key)
        if raw is None:
            raise ValueError(f"Dashboard payload 已过期或丢失: {key}")
        _dashboard_redis().delete(key)
        return json.loads(raw)
    return delivery


def _record_dashboard_write_failure(source: str, error: str, batch_at: str = "") -> None:
    """只记异常：大屏写库是高频心跳，成功不入表，失败补一条失败 Task。"""
    try:
        record_failed_task(
            settings.DASHBOARD_WRITE_TASK_TYPE,
            settings.DASHBOARD_WRITE_TASK_TYPE,
            error,
            params={"source": source, "batch_at": batch_at},
            target_label=source or "未知数据源",
        )
    except Exception:
        logger.exception("大屏写库失败任务记录失败: source=%s", source)


@shared_task(name=settings.DASHBOARD_WRITE_TASK)
def write_dashboard(delivery):
    """消费采集 payload → upsert 大屏表；写库实现在 ``ingest.services.dashboard_writer``。

    任务壳只做 payload 中转解析（A/C 方案）与失败口径（``record_failed_task``）；
    整批一个事务、重复投递由唯一键保证幂等，写库中途失败补 failed 批次的逻辑在业务层。
    """
    from ingest.services.dashboard_writer import apply_dashboard_payload

    try:
        payload = _resolve_payload(delivery)
    except Exception as e:
        logger.exception("Dashboard payload 解析失败")
        _record_dashboard_write_failure("", f"payload 解析失败: {e}")
        raise
    try:
        with collect_stage("大屏写库", source=payload.get("source") or "", batch_at=payload.get("batch_at") or "") as stage:
            stage.extra["items"] = apply_dashboard_payload(payload)
            stage.ok += 1
    except Exception as e:
        _record_dashboard_write_failure(payload.get("source") or "", str(e), payload.get("run", {}).get("started_at") or "")
        raise

    return payload["run"]["item_count"]
