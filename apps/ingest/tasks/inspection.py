"""巡检任务壳：tick 调度 → dispatch 建任务 → 采集 / 写库两阶段 → 每日滚存。

业务在 ``ingest/collectors/inspection.py``（采集）与
``ingest/services/inspection_writer.py``（写库 / 滚存）。
"""

import asyncio
import logging

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from core.integrations.errors import is_integration_error
from core.integrations.health import ensure_healthy
from core.models import Stage
from core.tasks import update_stage_status
from ingest.models import InspectionConfig, InspectionTarget
from netops.observability import collect_stage

from .staging import _update_stage_status

logger = logging.getLogger(__name__)


@shared_task(bind=True, name=settings.INSPECTION_COLLECT_TASK)
def run_inspection_collect_stage(self, stage_id):
    """巡检采集阶段：读 ``Task.params``（统一目标清单）→ Zabbix 采集 → 把 payload 落在阶段输出。

    中间产物（采集结果）落 ``Stage.output_data``，写库阶段从同一任务的采集阶段读取——
    ingest 只认阶段类型字符串，不 import analysis。采集失败也交给写库阶段落 failed 批次，
    任务最终由写库阶段判失败（巡检页仍能看到当天的新鲜度）。
    """
    from ingest.collectors.inspection import InspectionPayload, build_failed_payload, collect

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检采集", stage_id)
        return {}

    _update_stage_status(stage_id, "running")
    params = stage.task.params or {}

    # 两个分支都要对齐 TypedDict：字面量分支若被 join 成宽 dict，run/devices 索引会报错
    payload: InspectionPayload
    try:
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
        if is_integration_error(exc):
            logger.error("巡检采集任务异常: %s ~ %s: %s", params.get("date_start"), params.get("date_end"), exc)
        else:
            logger.exception("巡检采集任务异常: %s ~ %s", params.get("date_start"), params.get("date_end"))
        payload = build_failed_payload(params, exc)

    # 两阶段架构：采集阶段只落产物，任务成败由写库阶段判定（含 payload 内部失败）
    _update_stage_status(stage_id, "success", output_data=payload)
    return {
        "date_start": payload["date_start"],
        "date_end": payload["date_end"],
        "run": payload["run"],
        "targets": len(payload["targets"]),
        "samples": len(payload["samples"]),
    }


@shared_task(name=settings.INSPECTION_TICK_TASK)
def inspection_tick():
    """每分钟由 beat 调用：到配置的时间点且今天未投递 → 投递当天巡检。

    ``last_dispatch_date`` 记录最近投递日，避免同一分钟重复 tick 或手工重试造成重复采集。
    """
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
    # 调用时导入：测试按源模块属性替换 core.tasks.create_task
    from core.tasks import create_task
    from ingest.models import InspectionConfig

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


@shared_task(bind=True, name=settings.INSPECTION_WRITE_TASK)
def run_inspection_write_stage(self, stage_id):
    """巡检写库阶段：读采集阶段的 payload → 落日表 / 批次 / 大屏物化。

    业务在 ``ingest.services.inspection_writer.write_inspection_payload``。

    采集失败的 payload（``run.status == "failed"``）也会先落一条 failed 批次，
    再把阶段 / 任务收尾为失败——巡检页因此仍能看到当天的新鲜度。
    """
    from ingest.services.inspection_writer import write_inspection_payload

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检写库", stage_id)
        return {}

    update_stage_status(stage_id, "running")
    source_stage = stage.task.stages.filter(stage_type="inspection_collect").first()
    payload = source_stage.output_data if source_stage and isinstance(source_stage.output_data, dict) else {}
    if not payload.get("run"):
        update_stage_status(stage_id, "failed", error_message="巡检采集结果缺失")
        raise ValueError("巡检采集结果缺失")

    try:
        with collect_stage("巡检写库", date_start=payload.get("date_start") or "", date_end=payload.get("date_end") or "", stage=stage_id) as written:
            result = write_inspection_payload(payload)
            written.extra.update(result)
            written.ok += 1
    except Exception as exc:
        logger.exception("巡检写库阶段失败: stage=%s", stage_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    run = payload.get("run") or {}
    if run.get("status") == "failed":
        # 采集失败但 failed 批次已经落库：任务仍要判失败，别把故障藏成成功。
        # 不再上抛：外部连接失败已在采集阶段记过一行日志，上抛只会让 Celery 再打一份 traceback。
        error = run.get("error") or "巡检采集失败"
        logger.error("巡检采集失败: %s ~ %s: %s", payload.get("date_start"), payload.get("date_end"), error)
        update_stage_status(stage_id, "failed", output_data=result, error_message=error)
        return result

    update_stage_status(stage_id, "success", output_data=result)
    return result


@shared_task(name=settings.INSPECTION_PRUNE_TASK)
def prune_inspection():
    """beat 每日调度：建一条巡检滚存 ``core.Task``（真正的清理在单阶段 handler 里）。"""
    # 调用时导入：测试按源模块属性替换 core.tasks.create_task
    from core.tasks import create_task

    task = create_task(settings.INSPECTION_PRUNE_TASK_TYPE, target_label="巡检滚存")
    logger.info("巡检滚存任务已创建: task=%s", task.pk)
    return {"task_id": task.pk}


@shared_task(bind=True, name=settings.INSPECTION_PRUNE_STAGE_TASK)
def run_inspection_prune_stage(self, stage_id):
    """巡检滚存阶段：删除业务日期早于保留期的历史明细、日统计与批次（保留期为 0 时跳过）。

    业务在 ``ingest.services.inspection_writer.prune_inspection_data``。

    单阶段任务，成功/失败都直接反映到任务页；保留期读巡检配置（``InspectionConfig``
    页面可改，改完下一轮滚存即生效），``<= 0`` 走 ``skipped`` 收尾（任务成功但标注
    跳过），不产生误导性的「清理了 0 行」。
    """
    from ingest.services.inspection_writer import prune_inspection_data

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过巡检滚存", stage_id)
        return {}

    update_stage_status(stage_id, "running")
    retention_days = InspectionConfig.load().retention_days
    try:
        with collect_stage("巡检滚存", stage=stage_id, retention_days=retention_days) as cleared:
            summary = prune_inspection_data(retention_days)
            cleared.extra.update({key: value for key, value in summary.items() if key != "skipped"})
            cleared.ok += 1
    except Exception as exc:
        logger.exception("巡检滚存阶段失败: stage=%s", stage_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    if summary.get("skipped"):
        update_stage_status(stage_id, "success", output_data={"skipped": "保留期为 0（永久保留）"})
        return {"skipped": True}

    update_stage_status(stage_id, "success", output_data=summary)
    return summary
