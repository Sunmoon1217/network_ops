"""巡检写库与滚存实现（``ingest.tasks`` 巡检任务链的业务体）。

``write_inspection_payload`` 是巡检唯一写库实现：回写目标缓存 → 明细 / 统计 upsert →
批次，并把当天统计物化成大屏巡检面板；``prune_inspection_data`` 按保留期清理历史。
异常上抛交任务壳回写阶段状态；failed 批次补录在本模块内（另起事务）。
"""

from __future__ import annotations

from logging import getLogger

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from ingest.models import DashboardMetric, InspectionMetricDaily, InspectionRun, InspectionSample, InspectionTarget
from ingest.services.bulk import bulk_upsert

logger = getLogger(__name__)

# 大屏巡检物化行的分组名：三类明细 group 与 InspectionTarget.topic 同字面值，汇总行单独一个 group
OVERVIEW_GROUP = "dashboard_overview"
TOPIC_LABELS = {"device": "设备巡检", "dwdm": "DWDM 巡检", "ext_line": "专线巡检"}


def _summarize_stats(rows: list[dict]) -> dict:
    """一组统计行的汇总：样本总数、按样本数加权的日均、全局峰值（空值不参与）。"""
    counts = [int(row.get("count") or 0) for row in rows]
    avg_pairs = [(int(row.get("count") or 0), float(row["avg"])) for row in rows if row.get("avg") is not None]
    weight = sum(count for count, _ in avg_pairs)
    maxima = [float(row["max"]) for row in rows if row.get("max") is not None]
    return {
        "count": sum(counts),
        "avg": round(sum(count * avg for count, avg in avg_pairs) / weight, 2) if weight else None,
        "max": round(max(maxima), 2) if maxima else None,
    }


def _materialize_group(panel_group: str, source: list[dict]) -> list[DashboardMetric]:
    """把一组统计行物化成大屏两行：name=list 明细（前端渲染 TOP5）+ name=summary 概览（卡片直读）。

    汇总口径（哪些 topic 进汇总）以 TOPIC_LABELS 为白名单；展示名由前端 GROUPS 自带（模型无 label 列）。
    """
    list_value = [{"name": row.get("host") or f"目标 {row['target_id']}", "avg": row.get("avg"), "max": row.get("max"), "count": row.get("count")} for row in source]
    now = timezone.now()
    return [
        DashboardMetric(panel="inspection", group=panel_group, name="list", list_value=list_value, sampled_at=now),
        DashboardMetric(panel="inspection", group=panel_group, name="summary", value=_summarize_stats(source), sampled_at=now),
    ]


def write_inspection_payload(payload: dict) -> dict:
    """巡检唯一写库实现：回写目标缓存 → 明细/统计 upsert → 批次，并把当天统计物化成大屏巡检面板。

    明细按覆盖日期先删后插（唯一键 ``target+itemid+clock``），同区间重采不产生重复；
    物化只在当天有统计行时进行——一次采集失败不清空上次成功的结果。

    Args:
        payload: 巡检采集阶段的产物（targets / samples / stats / run / date_start / date_end）。

    Returns:
        ``{"targets": n, "samples": n, "stats": n}`` 统计。
    """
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

            # 日统计按 (target, date) 唯一键批量 upsert（语义同逐条 update_or_create）
            bulk_upsert(
                InspectionMetricDaily,
                [
                    InspectionMetricDaily(
                        target_id=row["target_id"],
                        date=parse_date(row["date"]),
                        host=row.get("host") or "",
                        avg=row.get("avg"),
                        max=row.get("max"),
                        min=row.get("min"),
                        samples=row.get("count") or 0,
                    )
                    for row in stats
                ],
                key_fields=("target_id", "date"),
                update_fields=("host", "avg", "max", "min", "samples"),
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
            # 物化大屏行：每个 topic 写明细 + 概览各一行，另写一行汇总（口径 = TOPIC_LABELS 内全部 topic）；
            # 缺 topic 的行（升级前入队的旧 payload）跳过并告警；全部跳过时保留旧行不清空。
            grouped: dict[str, list[dict]] = {}
            for row in day_rows:
                topic = str(row.get("topic") or "")
                if not topic:
                    logger.warning("巡检统计行缺少 topic，跳过大屏物化: target_id=%s", row.get("target_id"))
                    continue
                grouped.setdefault(topic, []).append(row)
            if grouped:
                overview_rows = [row for topic, topic_rows in grouped.items() if topic in TOPIC_LABELS for row in topic_rows]
                metric_rows = [metric for topic, topic_rows in grouped.items() for metric in _materialize_group(topic, topic_rows)]
                if overview_rows:
                    metric_rows.extend(_materialize_group(OVERVIEW_GROUP, overview_rows))
                # 全删本轮面板行再重建：自然清掉 topic 停用后残留的旧分组，同时保证同轮重跑幂等
                DashboardMetric.objects.filter(panel="inspection", name__in=("list", "summary")).delete()
                DashboardMetric.objects.bulk_create(metric_rows)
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


def prune_inspection_data(retention_days: int) -> dict:
    """按保留期删除业务日期早于保留期的巡检历史（明细 / 日统计 / 批次），单事务。

    Args:
        retention_days: 保留天数（``InspectionConfig.retention_days``）；``<= 0`` 表示
            永久保留，直接返回 skipped 不删任何行。

    Returns:
        ``{"skipped": True}``（永久保留）或 ``{"cutoff": ..., "samples": n,
        "metrics": n, "runs": n}`` 各表删除行数。
    """
    from datetime import timedelta

    if retention_days <= 0:
        logger.info("巡检保留期为 0（永久保留），跳过清理")
        return {"skipped": True}

    cutoff = timezone.localdate() - timedelta(days=retention_days)
    with transaction.atomic():
        sample_deleted = InspectionSample.objects.filter(date__lt=cutoff).delete()[0]
        metric_deleted = InspectionMetricDaily.objects.filter(date__lt=cutoff).delete()[0]
        run_deleted = InspectionRun.objects.filter(date__lt=cutoff).delete()[0]

    summary = {"cutoff": cutoff.isoformat(), "samples": sample_deleted, "metrics": metric_deleted, "runs": run_deleted}
    logger.info("巡检滚存完成: %s", summary)
    return summary
