"""Celery 异步任务 - 采集→解析→存储阶段式工作流"""

import logging
from functools import lru_cache

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# 阶段推进表（storage / inspection_write 是各自链的最后一个阶段）
_NEXT_STAGE = {
    "collection": "parsing",
    "parsing": "storage",
    "config_parse": "config_storage",
    "inspection_collect": "inspection_write",
}


def _update_stage_status(stage_id, status, output_data=None, error_message=""):
    """更新阶段状态并把本链的阶段映射交给 core 推进。"""
    from core.tasks import update_stage_status

    update_stage_status(stage_id, status, output_data=output_data, error_message=error_message, next_stages=_NEXT_STAGE)


def _task_device(task):
    """按软引用取任务的作用设备：类型不是设备、或设备已被删 → ``None``。"""
    from assets.models import Device

    if task.target_type != "device" or not task.target_id:
        return None
    return Device.objects.filter(pk=task.target_id).first()


@shared_task(bind=True, name="ingest.run_collection_stage")
def run_collection_stage(self, stage_id):
    """采集阶段 - 通过连接设备获取配置"""
    logger.info("Starting collection stage %s", stage_id)
    try:
        from core.models import Stage

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        device = _task_device(stage.task)
        if not device:
            raise ValueError("任务无关联设备")

        # 堆叠备机不持有接入信息：先解析配置属主，再取属主的 SSH 接入
        from assets.services.access import get_enabled_access, to_connector_kwargs
        from configs.config_owner import resolve_config_owner

        access = get_enabled_access(resolve_config_owner(device), "ssh")
        if access is None:
            raise ValueError(f"设备 {device.hostname} 无可用接入信息")

        # TODO: 调用实际采集器（napalm/netmiko），目前是占位结果
        connector = to_connector_kwargs(access)
        logger.info("采集 %s → %s:%s", device.hostname, connector["host"], connector["port"])
        config_text = f"# placeholder config for {device.hostname}"

        _update_stage_status(stage_id, "success", output_data={"config": config_text})
    except Exception as e:
        logger.exception("Collection stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 必须向上抛：否则 Celery 会把失败任务记为 SUCCESS，
        # 导致 AsyncResult / Flower 的失败告警与重试全部失效
        raise


@shared_task(bind=True, name="ingest.run_parsing_stage")
def run_parsing_stage(self, stage_id):
    """解析阶段 - 解析配置文本为结构化数据"""
    logger.info("Starting parsing stage %s", stage_id)
    try:
        from core.models import Stage

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        task = stage.task
        device = _task_device(task)
        if device is None:
            raise ValueError("任务未关联设备，无法解析")

        collection_stage = task.stages.filter(stage_type="collection", status="success").first()
        if not collection_stage or not collection_stage.output_data:
            raise ValueError("无成功的采集阶段")

        raw_config = collection_stage.output_data.get("config", "")

        from configs.parsers.factory import ParserFactory

        try:
            parser = ParserFactory.get_parser(device)
        except ValueError:
            logger.warning("设备 %s 无匹配解析器，跳过解析", device.hostname)
            _update_stage_status(stage_id, "success", output_data={"raw": raw_config})
            return

        parsed_data = parser.parse(raw_config)
        _update_stage_status(stage_id, "success", output_data=parsed_data)
    except Exception as e:
        logger.exception("Parsing stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集阶段：不抛出会让 Celery 记成 SUCCESS
        raise


@shared_task(bind=True, name="ingest.run_storage_stage")
def run_storage_stage(self, stage_id):
    """存储阶段 - 将解析结果保存到数据库"""
    logger.info("Starting storage stage %s", stage_id)
    try:
        from core.models import Stage

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        task = stage.task
        device = _task_device(task)
        if device is None:
            raise ValueError("任务未关联设备，无法入库")

        parsing_stage = task.stages.filter(stage_type="parsing", status="success").first()
        if not parsing_stage or not parsing_stage.output_data:
            raise ValueError("无成功的解析阶段")

        parsed_data = parsing_stage.output_data

        # 分组规则（一个 Saver 可注册多个 key、payload 只含自己有值的键）见 build_saver_payloads
        from configs.savers.registry import build_saver_payloads

        total_created, total_updated = 0, 0
        for saver, payload in build_saver_payloads(device.device_type, parsed_data):
            created, updated = saver.save(device, payload)
            total_created += created
            total_updated += updated

        _update_stage_status(stage_id, "success", output_data={"created": total_created, "updated": total_updated})

        # 配置行已更新 → 请求刷新软资产（刷新入口合并到事务提交后执行）
        from configs.refresh import request_soft_asset_sync

        request_soft_asset_sync("存储阶段完成")
    except Exception as e:
        logger.exception("Storage stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集/解析阶段：不抛出会让 Celery 记成 SUCCESS
        raise


def _config_from_stage(stage):
    """取阶段对应的 ``DeviceConfig``（缺失 ``config_id`` 视为阶段失败）。"""
    config_id = (stage.task.params or {}).get("config_id")
    if not config_id:
        raise ValueError("任务参数缺少 config_id")

    from configs.models import DeviceConfig

    return DeviceConfig.objects.select_related("device").filter(pk=config_id).first(), config_id


@shared_task(bind=True, name="ingest.run_config_parse_stage")
def run_config_parse_stage(self, stage_id):
    """导入配置·解析阶段：读 Git → 解析 → 写回 ``config_json``（中间产物落库）。

    跳过（堆叠备机 / Git 无配置 / 无解析器）记 success + ``output_data.skipped``：
    推进逻辑见 ``advance_stage``，会把整个任务按成功收尾、不再投递入库阶段。
    """
    logger.info("Starting config parse stage %s", stage_id)
    try:
        from core.models import Stage

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        config, config_id = _config_from_stage(stage)
        if config is None:
            # 设备被删会连同快照一起 CASCADE：目标已不存在，按「无事可做」收尾
            _update_stage_status(stage_id, "success", output_data={"skipped": "配置或设备已删除"})
            logger.info("DeviceConfig %s 已不存在，跳过", config_id)
            return

        from ingest.pipeline import parse_device_config

        result = parse_device_config(config.device, config)
        _update_stage_status(stage_id, "success", output_data={"parsed": result.parsed, "skipped": result.skipped})
    except Exception as e:
        logger.exception("Config parse stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        # 同采集/解析/存储阶段：不抛出会让 Celery 记成 SUCCESS
        raise


@shared_task(bind=True, name="ingest.run_config_storage_stage")
def run_config_storage_stage(self, stage_id):
    """导入配置·入库阶段：读已落库的 ``config_json`` → 分发 Saver 写库。"""
    logger.info("Starting config storage stage %s", stage_id)
    try:
        from core.models import Stage

        stage = Stage.objects.get(id=stage_id)
        _update_stage_status(stage_id, "running")
        config, config_id = _config_from_stage(stage)
        if config is None:
            _update_stage_status(stage_id, "success", output_data={"skipped": "配置或设备已删除"})
            logger.info("DeviceConfig %s 已不存在，跳过", config_id)
            return

        from ingest.pipeline import apply_device_config

        result = apply_device_config(config.device, config)
        output_data = {
            "created": result.created,
            "updated": result.updated,
            "skipped": result.skipped,
            "outcomes": [{"keys": outcome.keys, "created": outcome.created, "updated": outcome.updated} for outcome in result.outcomes],
        }

        # 配置行可能被 Saver 改过 → 请求刷新域名 / 负载均衡资产（事务提交后执行）
        if result.outcomes:
            from configs.refresh import request_soft_asset_sync

            request_soft_asset_sync(f"导入配置入库完成: DeviceConfig {config_id}")

        if result.errors:
            # 部分 Saver 失败：数据可能已部分入库，阶段判失败让人看见
            detail = "；".join(f"{outcome.label}: {outcome.error}" for outcome in result.errors)
            _update_stage_status(stage_id, "failed", output_data=output_data, error_message=detail)
            raise RuntimeError(f"配置入库部分失败: {detail}")

        _update_stage_status(stage_id, "success", output_data=output_data)
    except Exception as e:
        # 同采集/解析/存储阶段：不抛出会让 Celery 记成 SUCCESS
        logger.exception("Config storage stage %s failed", stage_id)
        _update_stage_status(stage_id, "failed", error_message=str(e))
        raise


# Dashboard 采集任务：采集与存储分离（采集编排见 ingest/collectors/dashboard.py）


@lru_cache(maxsize=1)
def _dashboard_redis():
    """C 方案下中转 payload 的连接池；A 方案不会调用到。"""
    import redis
    from django.conf import settings

    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


def _deliver(payload):
    """A：payload 随消息直接投递；C：payload 写 Redis，只把 key 交给写库任务。"""
    import json
    from uuid import uuid4

    from django.conf import settings

    if not settings.DASHBOARD_PAYLOAD_VIA_REDIS:
        return payload
    key = f"dashboard:batch:{uuid4().hex}"
    _dashboard_redis().set(key, json.dumps(payload), ex=settings.DASHBOARD_PAYLOAD_TTL)
    return {"__redis_key__": key}


@shared_task(name=settings.DASHBOARD_COLLECT_TASK)
def collect_dashboard(source):
    """采集一个数据源 → 按任务名投递给 analysis 的写库任务；**正常不写业务库**。

    ingest 侧只认 ``settings.DASHBOARD_WRITE_TASK`` 这个字符串（与 configs.trigger
    同一套接缝），绝不 import analysis；async 采集与同步投递分开，ORM 不会进 event loop。
    采集失败仍投递一条 failed 记录让大屏可见数据新鲜度，随后向上抛让 Celery 记 FAILURE；
    异常时只额外落一条失败 Task（``core.tasks.record_failed_task``），成功心跳不入表。
    """
    import asyncio

    from celery import current_app
    from django.conf import settings
    from django.utils import timezone

    from ingest.collectors.dashboard import DashboardPayload, collect

    failed: Exception | None = None
    payload: DashboardPayload
    try:
        from core.integrations.health import ensure_healthy

        # 连接实例状态异常直接失败：不要等采集器逐个超时，也不要把空结果当成功
        ensure_healthy("autotask" if source == "autotask" else "zabbix")
        payload = asyncio.run(collect(source))
    except Exception as exc:
        logger.exception("Dashboard 采集任务异常: source=%s", source)
        failed = exc
        now = timezone.now().isoformat()
        payload = {
            "source": source,
            "batch_at": now,
            "metrics": [],
            "samples": [],
            "cases": [],
            "run": {"status": "failed", "item_count": 0, "started_at": now, "finished_at": now, "error": str(exc)},
        }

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
        from core.tasks import record_failed_task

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

    if failed is not None:
        raise failed
    if send_error is not None:
        raise send_error

    logger.info(
        "Dashboard 采集已投递: source=%s, metrics=%d, samples=%d, run=%s",
        source,
        len(payload["metrics"]),
        len(payload["samples"]),
        payload["run"]["status"],
    )
    return {
        "source": source,
        "run": payload["run"],
        "metrics": len(payload["metrics"]),
        "samples": len(payload["samples"]),
        "cases": len(payload["cases"]),
    }


def _record_link_cache_failure(error: str) -> None:
    """只记异常：链路缓存是高频心跳，成功不入表，失败补一条失败 Task。"""
    from django.conf import settings

    from core.tasks import record_failed_task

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

    logger.info("链路缓存刷新完成: %s", summary)
    return {"status": "success", **summary}


# 巡检采集任务：采集与存储分离（统一引擎见 ingest/collectors/inspection.py）


@shared_task(bind=True, name=settings.INSPECTION_COLLECT_TASK)
def run_inspection_collect_stage(self, stage_id):
    """巡检采集阶段：读 ``Task.params``（统一目标清单）→ Zabbix 采集 → 把 payload 落在阶段输出。

    中间产物（采集结果）落 ``Stage.output_data``，写库阶段从同一任务的采集阶段读取——
    ingest 只认阶段类型字符串，不 import analysis。采集失败也交给写库阶段落 failed 批次，
    任务最终由写库阶段判失败（巡检页仍能看到当天的新鲜度）。
    """
    import asyncio
    from datetime import timedelta

    from core.models import Stage

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检采集", stage_id)
        return {}

    _update_stage_status(stage_id, "running")
    params = stage.task.params or {}

    from ingest.collectors.inspection import InspectionPayload, collect

    # 两个分支都要对齐 TypedDict：字面量分支若被 join 成宽 dict，run/devices 索引会报错
    payload: InspectionPayload
    try:
        from core.integrations.health import ensure_healthy

        # Zabbix 连接实例状态异常直接失败，不进入采集（异常走下方 except 落 failed 批次）
        ensure_healthy("zabbix")
        payload = asyncio.run(
            collect(
                params.get("targets") or [],
                date_start=params.get("date_start"),
                date_end=params.get("date_end"),
                window_start=params.get("window_start"),
                window_end=params.get("window_end"),
            )
        )
    except Exception as exc:
        # 采集失败也产出一条 failed payload：写库阶段会落失败批次，保证巡检页可见新鲜度
        logger.exception("巡检采集任务异常: %s ~ %s", params.get("date_start"), params.get("date_end"))
        now = timezone.now()
        fallback_day = (timezone.localdate() - timedelta(days=1)).isoformat()
        payload = {
            "date_start": params.get("date_start") or fallback_day,
            "date_end": params.get("date_end") or fallback_day,
            "targets": [],
            "samples": [],
            "stats": [],
            "run": {
                "status": "failed",
                "target_count": 0,
                "sample_count": 0,
                "started_at": now.isoformat(),
                "finished_at": now.isoformat(),
                "error": str(exc),
            },
        }

    # 两阶段架构：采集阶段只落产物，任务成败由写库阶段判定（含 payload 内部失败）
    _update_stage_status(stage_id, "success", output_data=payload)
    logger.info(
        "巡检采集完成: %s ~ %s, targets=%d, samples=%d, run=%s",
        payload["date_start"],
        payload["date_end"],
        len(payload["targets"]),
        len(payload["samples"]),
        payload["run"]["status"],
    )
    return {
        "date_start": payload["date_start"],
        "date_end": payload["date_end"],
        "run": payload["run"],
        "targets": len(payload["targets"]),
        "samples": len(payload["samples"]),
    }
