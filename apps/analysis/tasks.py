"""分析域的 Celery 任务：访问流（AccessFlow）重建——只展开、不写库。

访问流重建是 ``core.Task`` 的单阶段任务（任务页可查），任务名与任务类型名的唯一定义处
分别是 ``settings.ACCESS_FLOW_TASK`` / ``settings.ACCESS_FLOW_TASK_TYPE``；
configs 侧只调 ``core.tasks.create_task``，不 import 本模块（依赖方向 analysis → ingest 单向）。
参数取舍与背压理由见 handbook/analysis.md
"""

import logging
from functools import lru_cache

from celery import shared_task
from celery.exceptions import Retry
from django.conf import settings

from core.runtime import get_setting

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    name=settings.ACCESS_FLOW_TASK,
    # 执行完才 ack：worker 崩溃/被杀时任务重回队列自动重投（展开是幂等投递）。
    acks_late=True,
    reject_on_worker_lost=True,
    # 背压与锁竞争都走 countdown=2 的 retry，150 次 ≈ 5 分钟上限：持续堵塞必须以可见的
    # FAILURE 收场，而不是无限重试把问题埋掉。
    max_retries=150,
    default_retry_delay=10,
)
def rebuild_access_flows(self, stage_id):
    """生产者阶段：展开一台设备的策略，结果投进 Redis Stream——**不写库**。

    由 ``core.Task`` 的单阶段 ``access_flow_rebuild`` 驱动：进度/失败原因在任务页可见；
    写库仍只有 ``access_flow_consumer`` 一个进程（单写者，见 ``analysis/access_stream.py``）。
    路由到独立的 ``access_flow`` 队列（settings 的 CELERY_TASK_ROUTES）。
    """
    from core.models import Stage
    from core.tasks import update_stage_status

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过访问流重建", stage_id)
        return 0

    update_stage_status(stage_id, "running")
    task = stage.task
    device_id = task.target_id if task.target_type == "device" else None
    if not device_id:
        update_stage_status(stage_id, "failed", error_message="任务缺少设备目标")
        raise ValueError("访问流重建任务缺少设备目标")

    from analysis.access_stream import backlog, device_lock, publish
    from analysis.policy_expand import collect_device_flows
    from assets.models import Device

    try:
        # 1) 背压：下游积压就退出重试。绝不在任务里 sleep——那会占死 worker 进程。
        try:
            waiting = backlog() > get_setting("ACCESS_FLOW_MAX_QUEUE")
        except Exception as exc:
            raise self.retry(exc=exc, countdown=2)

        # 2) 同设备互斥：拿不到锁说明另一份任务（可能是重投的）正在跑，同样退出重试
        if waiting:
            raise self.retry(countdown=2)

        with device_lock(device_id) as acquired:
            if not acquired:
                raise self.retry(countdown=2)

            device = Device.objects.filter(pk=device_id).first()
            if device is None:
                logger.info("设备 %s 已删除，跳过访问流重建", device_id)
                update_stage_status(stage_id, "success", output_data={"skipped": "设备已删除"})
                return 0

            try:
                flows = collect_device_flows(device)
                publish(device, flows)
            except Exception as exc:
                # redis 不可达等瞬时故障：转成重试，acks_late 兜底（进程死了也能重投）
                raise self.retry(exc=exc, countdown=2)
    except Retry:
        # 让路重试：阶段/任务都保持 running，由 Celery 重投同一阶段
        raise
    except Exception as exc:
        logger.exception("访问流重建失败: stage=%s device=%s", stage_id, device_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    logger.info("设备 %s 访问流展开已投递: %s 个组合", device.hostname, len(flows))
    update_stage_status(stage_id, "success", output_data={"flows": len(flows)})
    return len(flows)


# Dashboard 写库任务：接收 ingest 采集任务的 payload，是供数表唯一写入口


@lru_cache(maxsize=1)
def _dashboard_redis():
    """C 方案下读取暂存的 payload；A 方案不会调用到。"""
    import redis

    return redis.from_url(settings.REDIS_URL, socket_timeout=10, socket_connect_timeout=5)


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
    from django.conf import settings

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

    from analysis.models import CollectionRun, DashboardMetric, ItsmCase, MetricSample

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

            for row in payload["samples"]:
                MetricSample.objects.update_or_create(
                    kind=row["kind"],
                    scope=row["scope"],
                    subject=row["subject"],
                    metric_key=row.get("metric_key") or "",
                    sampled_at=parse_datetime(row["sampled_at"]),
                    defaults={"value": row.get("value"), "payload": row.get("payload") or {}},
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


# 巡检：调度（读目标投采集）/ 写库（唯一入口）/ 滚存清理。口径见 handbook/analysis.md「巡检」


@shared_task(name=settings.INSPECTION_TICK_TASK)
def inspection_tick():
    """每分钟由 beat 调用：到配置的时间点且今天未投递 → 投递当天巡检。

    ``last_dispatch_date`` 记录最近投递日，避免同一分钟重复 tick 或手工重试造成重复采集。
    """
    from django.utils import timezone

    from analysis.models import InspectionConfig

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
    from analysis.models import InspectionConfig, InspectionTarget
    from core.tasks import create_task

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

    from analysis.models import DashboardMetric, InspectionMetricDaily, InspectionRun, InspectionSample, InspectionTarget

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

    from analysis.models import InspectionConfig, InspectionMetricDaily, InspectionRun, InspectionSample
    from core.models import Stage
    from core.tasks import update_stage_status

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
