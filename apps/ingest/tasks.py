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
    """采集一个数据源 → 按任务名投递写库任务 ``ingest.write_dashboard``；采集侧不写业务库。

    采集与写库只靠 ``settings.DASHBOARD_WRITE_TASK`` 字符串衔接，async 采集与同步投递
    分开，ORM 不会进 event loop。采集失败仍投递一条 failed 记录让大屏可见数据新鲜度，
    随后向上抛让 Celery 记 FAILURE；异常时只额外落一条失败 Task
    （``core.tasks.record_failed_task``），成功心跳不入表。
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


# Dashboard 写库任务：接收 collect_dashboard 的 payload，是供数表唯一写入口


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
    from core.tasks import record_failed_task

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
    """消费采集 payload → upsert 大屏表；整批一个事务，重复投递由唯一键保证幂等。"""
    from django.db import transaction
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    from ingest.models import CollectionRun, DashboardMetric, ItsmCase

    try:
        payload = _resolve_payload(delivery)
    except Exception as e:
        logger.exception("Dashboard payload 解析失败")
        _record_dashboard_write_failure("", f"payload 解析失败: {e}")
        raise
    try:
        with transaction.atomic():
            for row in payload["metrics"]:
                DashboardMetric.objects.update_or_create(
                    panel=row["panel"],
                    group=row["group"],
                    name=row["name"],
                    defaults={
                        "value": row.get("value"),
                        "list_value": row.get("list_value") or [],
                        "sampled_at": parse_datetime(row["sampled_at"]) if row.get("sampled_at") else None,
                    },
                )

            cases = payload["cases"]
            if cases:
                case_nos = [row["case_no"] for row in cases]
                for row in cases:
                    ItsmCase.objects.update_or_create(
                        case_no=row["case_no"],
                        defaults={
                            "title": row["title"],
                            "applicant": row.get("applicant") or "",
                            "raw": row.get("raw") or {},
                            "is_active": True,
                        },
                    )
                    # 读模型物化成「一条工单一行」，前端 AutomationTicketWidget 直接按 name 取工单号
                    DashboardMetric.objects.update_or_create(
                        panel="itsmtask",
                        group="case",
                        name=row["case_no"],
                        defaults={"value": None, "list_value": [row.get("raw") or {}], "sampled_at": parse_datetime(payload["batch_at"])},
                    )
                # 全量快照：消失的工单保留历史但不再出现在大屏
                ItsmCase.objects.exclude(case_no__in=case_nos).update(is_active=False)
                DashboardMetric.objects.filter(panel="itsmtask", group="case").exclude(name__in=case_nos).delete()

            run = payload["run"]
            CollectionRun.objects.create(
                source=payload["source"],
                status=run["status"],
                item_count=run["item_count"],
                error=run.get("error") or "",
                started_at=parse_datetime(run["started_at"]),
                finished_at=parse_datetime(run["finished_at"]),
            )
    except Exception as e:
        # 写库失败不能只在 celery 里红一下：CollectionRun 是大屏数据新鲜度的来源，
        # 补一条 failed 记录（主事务已回滚，这里另起事务），随后照常上抛让 Celery 记 FAILURE。
        logger.exception("Dashboard 写库失败: source=%s", payload.get("source"))
        failed_run = payload.get("run") or {}
        source = payload.get("source")
        if source:
            try:
                CollectionRun.objects.create(
                    source=source,
                    status="failed",
                    item_count=0,
                    error=str(e)[:2000],
                    started_at=parse_datetime(failed_run.get("started_at") or "") or timezone.now(),
                    finished_at=timezone.now(),
                )
            except Exception:
                logger.exception("Dashboard 失败记录写入失败")
        _record_dashboard_write_failure(source or "", str(e), failed_run.get("started_at") or "")
        raise

    logger.info("Dashboard 写库完成: source=%s, status=%s, items=%s", payload["source"], run["status"], run["item_count"])
    return run["item_count"]


# 巡检：调度（读目标投采集）/ 写库（唯一入口）/ 滚存清理。口径见 handbook/ingest.md「巡检」


@shared_task(name=settings.INSPECTION_TICK_TASK)
def inspection_tick():
    """每分钟由 beat 调用：到配置的时间点且今天未投递 → 投递当天巡检。

    ``last_dispatch_date`` 记录最近投递日，避免同一分钟重复 tick 或手工重试造成重复采集。
    """
    from django.utils import timezone

    from ingest.models import InspectionConfig

    now = timezone.localtime()
    config = InspectionConfig.load()
    # 用 >= 而不是精确相等：worker 在时间点短暂不可用时，恢复后当天仍能补跑一次
    if (now.hour, now.minute) < (config.schedule_hour, config.schedule_minute):
        return {"skipped": "not-scheduled"}
    if config.last_dispatch_date == now.date():
        return {"skipped": "already-dispatched"}

    result = dispatch_inspection(date_start=now.date().isoformat(), date_end=now.date().isoformat())
    config.last_dispatch_date = now.date()
    config.save(update_fields=["last_dispatch_date", "updated_at"])
    logger.info("巡检已按配置时间点触发: %s", now.strftime("%Y-%m-%d %H:%M"))
    return result


@shared_task(name=settings.INSPECTION_DISPATCH_TASK)
def dispatch_inspection(date_start=None, date_end=None):
    """读启用的统一巡检目标与时间范围 → 建一条巡检 ``core.Task``（采集 → 写库）。

    日期为空时由采集器取「昨天」，手动补数可传 ``date_start`` / ``date_end``；
    定时触发由 ``inspection_tick`` 传入当天日期与配置的采集时段。
    任务页因此能看到每次巡检的采集 / 写库进度与失败原因。
    """
    from core.tasks import create_task
    from ingest.models import InspectionConfig, InspectionTarget

    config = InspectionConfig.load()
    targets = list(InspectionTarget.objects.filter(enabled=True).values("id", "topic", "host_param", "hostid", "item_param", "itemids"))
    params = {
        "date_start": date_start,
        "date_end": date_end,
        "targets": targets,
        "window_start": config.window_start.isoformat(),
        "window_end": config.window_end.isoformat(),
    }
    label = f"巡检 {date_start} ~ {date_end}" if (date_start or date_end) else "巡检"
    task = create_task(settings.INSPECTION_RUN_TASK_TYPE, params=params, target_label=label)
    logger.info(
        "巡检任务已创建: task=%s %s ~ %s, window=%s-%s, targets=%d",
        task.pk,
        date_start,
        date_end,
        config.window_start,
        config.window_end,
        len(targets),
    )
    return {"date_start": date_start, "date_end": date_end, "targets": len(targets)}


def write_inspection_payload(payload):
    """巡检唯一写库实现：回写目标缓存 → 明细/统计 upsert → 批次，并把当天统计物化成大屏巡检面板。

    明细按覆盖日期先删后插（唯一键 ``target+itemid+clock``），同区间重采不产生重复；
    物化只在当天有统计行时进行——一次采集失败不清空上次成功的结果。
    任务入口是 ``run_inspection_write_stage``（两阶段巡检任务的写库阶段）。
    """
    from django.db import transaction
    from django.utils import timezone
    from django.utils.dateparse import parse_date, parse_datetime

    from ingest.models import DashboardMetric, InspectionMetricDaily, InspectionRun, InspectionSample, InspectionTarget

    resolutions = payload.get("targets") or []
    samples = payload.get("samples") or []
    stats = payload.get("stats") or []
    run = payload.get("run") or {}
    batch_date = parse_date(payload.get("date_end") or "") or timezone.localdate()

    try:
        with transaction.atomic():
            # 解析结果回写目标缓存：下次采集直接按 ID 取数，不再重复搜索
            for row in resolutions:
                changes = {}
                if row.get("hostid"):
                    changes["hostid"] = row["hostid"]
                if row.get("itemids"):
                    changes["itemids"] = row["itemids"]
                if changes:
                    InspectionTarget.objects.filter(pk=row["id"]).update(**changes)

            covered = sorted({day for row in samples if (day := parse_date(row["date"])) is not None})
            if covered:
                InspectionSample.objects.filter(target_id__in={row["target_id"] for row in samples}, date__in=covered).delete()
                InspectionSample.objects.bulk_create(
                    [
                        InspectionSample(
                            target_id=row["target_id"],
                            date=parse_date(row["date"]),
                            itemid=row["itemid"],
                            clock=row["clock"],
                            value=row["value"],
                        )
                        for row in samples
                    ],
                    batch_size=500,
                    ignore_conflicts=True,
                )

            for row in stats:
                InspectionMetricDaily.objects.update_or_create(
                    target_id=row["target_id"],
                    date=parse_date(row["date"]),
                    defaults={
                        "host": row.get("host") or "",
                        "avg": row.get("avg"),
                        "max": row.get("max"),
                        "min": row.get("min"),
                        "samples": row.get("count") or 0,
                    },
                )

            InspectionRun.objects.update_or_create(
                date=batch_date,
                defaults={
                    "status": run.get("status") or "success",
                    "target_count": run.get("target_count") or len(resolutions),
                    "sample_count": run.get("sample_count") or len(samples),
                    "error": run.get("error") or "",
                    "started_at": parse_datetime(run.get("started_at") or "") or timezone.now(),
                    "finished_at": parse_datetime(run.get("finished_at") or "") or timezone.now(),
                },
            )

            day_rows = [row for row in stats if row.get("date") == payload.get("date_end")]
            if day_rows:
                DashboardMetric.objects.update_or_create(
                    panel="inspection",
                    group="device",
                    name="list",
                    defaults={
                        "value": None,
                        "list_value": [
                            {"name": row.get("host") or f"目标 {row['target_id']}", "avg": row.get("avg"), "max": row.get("max"), "count": row.get("count")} for row in day_rows
                        ],
                        "sampled_at": timezone.now(),
                    },
                )
    except Exception as exc:
        logger.exception("巡检写库失败: date_end=%s", payload.get("date_end"))
        try:
            InspectionRun.objects.update_or_create(
                date=batch_date,
                defaults={
                    "status": "failed",
                    "target_count": 0,
                    "sample_count": 0,
                    "error": str(exc)[:2000],
                    "started_at": parse_datetime(run.get("started_at") or "") or timezone.now(),
                    "finished_at": timezone.now(),
                },
            )
        except Exception:
            logger.exception("巡检失败批次写入失败")
        raise

    logger.info(
        "巡检写库完成: date_end=%s, targets=%d, samples=%d, stats=%d",
        payload.get("date_end"),
        len(resolutions),
        len(samples),
        len(stats),
    )
    return {"targets": len(resolutions), "samples": len(samples), "stats": len(stats)}


@shared_task(bind=True, name=settings.INSPECTION_WRITE_TASK)
def run_inspection_write_stage(self, stage_id):
    """巡检写库阶段：读采集阶段的 payload → 落日表 / 批次 / 大屏物化。

    采集失败的 payload（``run.status == "failed"``）也会先落一条 failed 批次，
    再把阶段 / 任务收尾为失败——巡检页因此仍能看到当天的新鲜度。
    """
    from core.models import Stage
    from core.tasks import update_stage_status

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检写库", stage_id)
        return {}

    update_stage_status(stage_id, "running")
    collect_stage = stage.task.stages.filter(stage_type="inspection_collect").first()
    payload = collect_stage.output_data if collect_stage and isinstance(collect_stage.output_data, dict) else {}
    if not payload.get("run"):
        update_stage_status(stage_id, "failed", error_message="巡检采集结果缺失")
        raise ValueError("巡检采集结果缺失")

    try:
        result = write_inspection_payload(payload)
    except Exception as exc:
        logger.exception("巡检写库阶段失败: stage=%s", stage_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    run = payload.get("run") or {}
    if run.get("status") == "failed":
        # 采集失败但 failed 批次已经落库：任务仍要判失败，别把故障藏成成功
        error = run.get("error") or "巡检采集失败"
        update_stage_status(stage_id, "failed", output_data=result, error_message=error)
        raise RuntimeError(f"巡检采集失败: {error}")

    update_stage_status(stage_id, "success", output_data=result)
    return result


@shared_task(name=settings.INSPECTION_PRUNE_TASK)
def prune_inspection():
    """beat 每日调度：建一条巡检滚存 ``core.Task``（真正的清理在单阶段 handler 里）。"""
    from core.tasks import create_task

    task = create_task(settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    logger.info("巡检滚存任务已创建: task=%s", task.pk)
    return {"task_id": task.pk}


@shared_task(bind=True, name=settings.INSPECTION_PRUNE_STAGE_TASK)
def run_inspection_prune_stage(self, stage_id):
    """巡检滚存阶段：删除业务日期早于保留期的历史明细、日统计与批次；保留期为 0 时跳过。

    单阶段任务，成功/失败都直接反映到任务页；保留期读巡检配置（``InspectionConfig``
    页面可改，改完下一轮滚存即生效），``<= 0`` 走 ``skipped`` 收尾（任务成功但标注
    跳过），不产生误导性的「清理了 0 行」。
    """
    from datetime import timedelta

    from django.db import transaction
    from django.utils import timezone

    from core.models import Stage
    from core.tasks import update_stage_status
    from ingest.models import InspectionConfig, InspectionMetricDaily, InspectionRun, InspectionSample

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检滚存", stage_id)
        return {}

    update_stage_status(stage_id, "running")
    days = InspectionConfig.load().retention_days
    if days <= 0:
        logger.info("巡检保留期为 0（永久保留），跳过清理")
        update_stage_status(stage_id, "success", output_data={"skipped": "保留期为 0（永久保留）"})
        return {"skipped": True}

    cutoff = timezone.localdate() - timedelta(days=days)
    try:
        with transaction.atomic():
            sample_deleted = InspectionSample.objects.filter(date__lt=cutoff).delete()[0]
            metric_deleted = InspectionMetricDaily.objects.filter(date__lt=cutoff).delete()[0]
            run_deleted = InspectionRun.objects.filter(date__lt=cutoff).delete()[0]
    except Exception as exc:
        logger.exception("巡检滚存阶段失败: stage=%s", stage_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    summary = {"cutoff": cutoff.isoformat(), "samples": sample_deleted, "metrics": metric_deleted, "runs": run_deleted}
    logger.info("巡检滚存完成: %s", summary)
    update_stage_status(stage_id, "success", output_data=summary)
    return summary


# 阿里云 SLB 同步：清单层（分页全量，三个任务）+ 详情层（按实例扇出，chord 收尾刷软资产）。
# 旧实现是一条串行链（每实例逐监听查属性 / 健康 / 规则），50 个实例就是上千次外部调用；
# 拆开后清单层一次翻页拿全量、详情层按实例并行，单个任务的耗时与驻留内存都被压小。
# 拓扑与取舍见 handbook/integrations.md「阿里云通道」。


def _listeners_of(load_balancer_id: str) -> list[dict]:
    """读某实例已落库的监听清单，作为详情采集的输入（详情接口只能按监听逐个查）。"""
    from configs.models import AliyunLbListener

    return list(AliyunLbListener.objects.filter(load_balancer__load_balancer_id=load_balancer_id).values("port", "protocol", "status", "backend_port", "description"))


def _record_slb_failure(stage: str, exc: Exception, **params) -> None:
    """按心跳口径补一条失败记录：成功不建 Task，失败才落表；记录本身再失败只记日志。"""
    from core.tasks import record_failed_task

    try:
        record_failed_task(
            settings.ALIYUN_SLB_TASK_TYPE,
            stage,
            str(exc),
            params=params,
            target_label=f"阿里云SLB {params.get('account') or '默认账号'}",
        )
    except Exception:
        logger.exception("阿里云 SLB 失败记录写入失败: stage=%s", stage)


def run_aliyun_slb_sync(account=None, prune=False, dry_run=False) -> dict:
    """本进程跑完整同步（``manage.py --sync`` / ``--dry-run`` 用）：清单层 + 逐实例详情，串行。

    ``account`` 为空取第一个凭据齐全的账号；``dry_run`` 只采集与试算（事务回滚，挂在提交后的
    软资产刷新不会触发，也不会投递任何子任务）。返回统计 dict。
    """
    from django.db import transaction

    from configs.refresh import request_soft_asset_sync
    from configs.services.cloud_lb import apply_aliyun_lb_inventory, apply_aliyun_profiles, apply_aliyun_slb_detail
    from ingest.collectors.aliyun.slb import collect_acls, collect_instance_detail, collect_listeners, collect_load_balancers, collect_server_certificates

    instances = collect_load_balancers(account)
    listeners = collect_listeners(account)
    with transaction.atomic():
        stats = apply_aliyun_lb_inventory(instances, listeners, prune=prune)
        for instance in instances:
            load_balancer_id = str(instance.get("load_balancer_id") or "")
            if not load_balancer_id:
                continue
            detail = collect_instance_detail(account, load_balancer_id, _listeners_of(load_balancer_id))
            apply_aliyun_slb_detail(load_balancer_id, detail)
        apply_aliyun_profiles([*collect_acls(account), *collect_server_certificates(account)])

        if dry_run:
            transaction.set_rollback(True)
        else:
            request_soft_asset_sync("sync_aliyun_slb")

    if dry_run:
        return {"instances": len(instances), "dry_run": True}
    return {"instances": len(instances), "created": stats.created, "updated": stats.updated, "deleted": stats.deleted}


@shared_task(name=settings.ALIYUN_SLB_ACLS_TASK)
def sync_aliyun_slb_acls(account=None):
    """清单层：账号级访问控制列表 → ``AliyunProfile``（不挂实例）。"""
    from configs.services.cloud_lb import apply_aliyun_profiles
    from ingest.collectors.aliyun.slb import collect_acls

    try:
        profiles = collect_acls(account)
    except Exception as exc:
        logger.exception("阿里云 SLB 访问控制列表采集失败: account=%s", account)
        _record_slb_failure("aliyun_slb_acls", exc, account=account or "")
        raise

    stats = apply_aliyun_profiles(profiles)
    logger.info("阿里云 SLB 访问控制列表同步完成: %s", stats.as_dict())
    return stats.as_dict()


@shared_task(name=settings.ALIYUN_SLB_CERTIFICATES_TASK)
def sync_aliyun_slb_certificates(account=None):
    """清单层：账号级服务器证书 → ``AliyunProfile``（不挂实例）。"""
    from configs.services.cloud_lb import apply_aliyun_profiles
    from ingest.collectors.aliyun.slb import collect_server_certificates

    try:
        profiles = collect_server_certificates(account)
    except Exception as exc:
        logger.exception("阿里云 SLB 服务器证书采集失败: account=%s", account)
        _record_slb_failure("aliyun_slb_certificates", exc, account=account or "")
        raise

    stats = apply_aliyun_profiles(profiles)
    logger.info("阿里云 SLB 服务器证书同步完成: %s", stats.as_dict())
    return stats.as_dict()


@shared_task(name=settings.ALIYUN_SLB_INVENTORY_TASK)
def sync_aliyun_slb_inventory(account=None, prune=False):
    """清单层：实例 + 监听落库，再按实例扇出详情任务（chord，收尾统一刷软资产）。

    扇出用**本轮采集到的实例 ID**而不是全表：同一张表可能装着别的账号 / 地域的实例，
    按全表扇出会把别人的实例再采一遍。``prune`` 只在这里生效——只有本任务看到的是本账号的
    完整实例集合，详情任务看到的是子集，按「没出现」删会误删。
    """
    from celery import chord

    from configs.services.cloud_lb import apply_aliyun_lb_inventory
    from ingest.collectors.aliyun.slb import collect_listeners, collect_load_balancers

    try:
        instances = collect_load_balancers(account)
        listeners = collect_listeners(account)
    except Exception as exc:
        logger.exception("阿里云 SLB 清单采集失败: account=%s", account)
        _record_slb_failure("aliyun_slb_inventory", exc, account=account or "", prune=prune)
        raise

    stats = apply_aliyun_lb_inventory(instances, listeners, prune=prune)
    load_balancer_ids = [str(instance["load_balancer_id"]) for instance in instances if instance.get("load_balancer_id")]
    logger.info("阿里云 SLB 清单落库完成: %s，扇出 %s 个实例详情", stats.as_dict(), len(load_balancer_ids))

    header = [sync_aliyun_slb_detail.s(account, load_balancer_id) for load_balancer_id in load_balancer_ids]  # pyrefly: ignore
    if header:
        chord(header).apply_async(finalize_aliyun_slb.s())  # pyrefly: ignore
    else:
        # 一个实例都没有：清单本身就是完整结果，直接收尾刷软资产
        finalize_aliyun_slb.delay([])  # pyrefly: ignore
    return {**stats.as_dict(), "dispatched": len(load_balancer_ids)}


@shared_task(name=settings.ALIYUN_SLB_DETAIL_TASK)
def sync_aliyun_slb_detail(account=None, load_balancer_id=""):
    """详情层：单实例的监听属性 / 服务器组 / 后端健康 / 转发规则（监听清单从库里读）。

    **不抛异常**：本任务是 chord 的子任务，抛出去会让收尾回调整体不执行——一个实例的接口
    不可用不该让整批的软资产刷新停摆。失败只记日志 + 失败记录，返回 ``ok=False`` 交给收尾统计。
    """
    from configs.services.cloud_lb import apply_aliyun_slb_detail
    from ingest.collectors.aliyun.slb import collect_instance_detail

    try:
        detail = collect_instance_detail(account, load_balancer_id, _listeners_of(load_balancer_id))
        apply_aliyun_slb_detail(load_balancer_id, detail)
    except Exception as exc:
        logger.exception("阿里云 SLB 实例详情同步失败: %s", load_balancer_id)
        _record_slb_failure("aliyun_slb_detail", exc, account=account or "", load_balancer_id=load_balancer_id)
        return {"load_balancer_id": load_balancer_id, "ok": False, "error": str(exc)[:200]}

    return {
        "load_balancer_id": load_balancer_id,
        "ok": True,
        "listeners": len(detail["listeners"]),
        "server_groups": len(detail["server_groups"]),
        "rules": len(detail["rules"]),
    }


@shared_task(name=settings.ALIYUN_SLB_FINALIZE_TASK)
def finalize_aliyun_slb(results=None):
    """chord 收尾：详情全部回来后刷一次软资产。

    详情任务各自不刷（``sync_soft_assets`` 是全量归并，逐实例刷 N 次纯属浪费）。全部实例都失败
    才补一条失败记录——部分失败已经在各自任务里记过，这里再记只会淹没任务页。
    """
    from configs.refresh import request_soft_asset_sync

    rows = [row for row in results or [] if isinstance(row, dict)]
    failed = [row for row in rows if not row.get("ok")]
    request_soft_asset_sync("sync_aliyun_slb")

    summary = {"total": len(rows), "failed": len(failed)}
    if rows and len(failed) == len(rows):
        _record_slb_failure("aliyun_slb_detail", RuntimeError(f"全部 {len(rows)} 个实例详情同步失败，首个错误：{failed[0].get('error', '')}"), account="")
    logger.info("阿里云 SLB 同步收尾完成: %s", summary)
    return summary


@shared_task(name=settings.ALIYUN_SLB_SYNC_TASK)
def sync_aliyun_slb(account=None, prune=False):
    """beat 周期 / ``manage.py`` 投递的编排入口：只投清单层三个任务，自己不碰外部接口。

    投完就返回，不占 worker 等子任务；``prune`` 只转给清单任务（只有它看到本账号的完整实例集合）。
    心跳口径不变：成功不建 core.Task，投递本身出错才补失败记录。
    """
    try:
        sync_aliyun_slb_acls.delay(account)  # pyrefly: ignore
        sync_aliyun_slb_certificates.delay(account)  # pyrefly: ignore
        async_result = sync_aliyun_slb_inventory.delay(account, prune)  # pyrefly: ignore
    except Exception as exc:
        logger.exception("阿里云 SLB 同步投递失败: account=%s", account)
        _record_slb_failure("aliyun_slb_sync", exc, account=account or "", prune=prune)
        raise

    logger.info("阿里云 SLB 同步已投递清单层任务: inventory=%s account=%s", async_result.id, account or "默认账号")
    return {"inventory_task": async_result.id}
