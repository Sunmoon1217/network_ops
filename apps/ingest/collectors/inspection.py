"""Zabbix 巡检统一采集引擎：一套「解析目标 → 批量取历史 → 按天分桶」覆盖所有巡检/指标采集。

目标解析规则：``hostid`` / ``itemids`` 已给则直接用，否则按 ``host_param`` /
``item_param`` 搜索 Zabbix；解析结果随 payload 返回，由两阶段任务的写库阶段
（``ingest.run_inspection_write_stage``）写库。
产出两种数据：``samples`` 历史明细（原始样本逐条）与 ``stats`` 统计（按自然日聚合
日均/峰值/最低），分表入库。设备侧只采 ``device_hosts`` 清单内主机（``None`` 表示不限），
专线侧只采 ``targets``。窗口分桶与批次口径见 handbook/analysis.md「巡检」。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from logging import getLogger
from statistics import fmean
from typing import Any, TypedDict

from django.utils import timezone

from netops.observability import collect_stage_log

from .zabbix import get_zapi

logger = getLogger(__name__)

# history.get 单次 batch 的监控项数：一天 288 点，20 项一批约 6k 行
HISTORY_BATCH = 20
# 每天按 288 点估算的 limit 余量（多核 CPU 等会放大，给 400）
LIMIT_PER_DAY = 400


class RunPayload(TypedDict):
    status: str
    target_count: int
    sample_count: int
    started_at: str
    finished_at: str
    error: str


class TargetResolution(TypedDict):
    """目标解析结果：写库任务据此回写 ``hostid`` / ``itemids`` 缓存。"""

    id: int
    hostid: str
    itemids: list[str]


class SampleRow(TypedDict):
    target_id: int
    date: str
    itemid: str
    clock: int
    value: float


class StatRow(TypedDict):
    target_id: int
    date: str
    host: str
    topic: str
    avg: float | None
    max: float | None
    min: float | None
    count: int


class InspectionPayload(TypedDict):
    """跨任务契约：ingest 采集产出 → analysis 写库任务逐字段消费。"""

    date_start: str
    date_end: str
    targets: list[TargetResolution]
    samples: list[SampleRow]
    stats: list[StatRow]
    run: RunPayload


def _parse_day(value: str | date | None, default: date) -> date:
    """接受 ``YYYY-MM-DD`` / ``date`` / 空；空则用 ``default``。"""
    if value is None:
        return default
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _day_start(day: date) -> datetime:
    """本地时区当天 00:00（aware）。"""
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def _parse_window(window_start: str | None, window_end: str | None) -> tuple[time, time] | None:
    """``HH:MM[:SS]`` → 当天的 ``[开始, 结束]``；任一为空则不限时段（整天）。"""
    if not window_start or not window_end:
        return None
    start = time.fromisoformat(window_start)
    end = time.fromisoformat(window_end)
    if start >= end:
        raise ValueError(f"巡检时间范围结束必须晚于开始: {start} >= {end}")
    return start, end


def _bounds(date_start: date, date_end: date, window: tuple[time, time] | None) -> tuple[int, int]:
    """区间 + 时段 → unix 秒 ``[start, end]``；未配置时段时取整段自然日。"""
    tz = timezone.get_current_timezone()
    if window is None:
        return int(_day_start(date_start).timestamp()), int(_day_start(date_end + timedelta(days=1)).timestamp())
    start_time, end_time = window
    start = int(timezone.make_aware(datetime.combine(date_start, start_time), tz).timestamp())
    # 结束时刻含当秒（TimeField 精度到秒），+1 后由 history_get 的 time_till 截断
    return start, int(timezone.make_aware(datetime.combine(date_end, end_time), tz).timestamp()) + 1


def _local_time(clock: int) -> datetime:
    """Zabbix clock（unix 秒）→ 本地时区的 datetime。"""
    return timezone.localtime(datetime.fromtimestamp(clock, tz=UTC))


def _in_window(moment: datetime, window: tuple[time, time] | None) -> bool:
    return window is None or window[0] <= moment.time() <= window[1]


def _as_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def _resolve_target(target: dict[str, Any]) -> TargetResolution | None:
    """一个目标 → ``(hostid, itemids)``；ID 已给直接用，否则按参数搜索，解析不到返回 None。"""
    zapi = await get_zapi()
    hostid = str(target.get("hostid") or "").strip()
    if not hostid:
        hosts = await zapi.host_get(search={"name": target.get("host_param") or ""}, output=["hostid"])
        hostid = hosts[0].hostid if hosts else ""

    itemids = [str(itemid) for itemid in (target.get("itemids") or []) if str(itemid).strip()]
    if not itemids and hostid:
        param = (target.get("item_param") or "").strip()
        if param:
            # name / key_ 任一命中即收（searchByAny），覆盖中文名与 Zabbix key 两种写法
            items = await zapi.item_get(hostids=[hostid], search={"name": param, "key_": param}, searchByAny=True)
            itemids = [item.itemid for item in items]

    if not hostid or not itemids:
        logger.warning(
            "巡检目标解析失败: id=%s, host_param=%s, item_param=%s, hostid=%s, items=%d",
            target.get("id"),
            target.get("host_param"),
            target.get("item_param"),
            hostid,
            len(itemids),
        )
        return None
    return TargetResolution(id=target["id"], hostid=hostid, itemids=itemids)


async def _history_values(owner: dict[str, int], start: int, end: int, days: int) -> dict[int, dict[str, list[tuple[int, float]]]]:
    """批量取区间历史，返回 ``{target_id: {itemid: [(clock, value)]}}``；单批失败只 warning。

    ``owner`` 是 ``itemid → target_id`` 的归属映射。
    """
    if not owner:
        return {}
    zapi = await get_zapi()
    itemids = sorted(owner)
    batches = [itemids[index : index + HISTORY_BATCH] for index in range(0, len(itemids), HISTORY_BATCH)]
    results = await asyncio.gather(
        *(zapi.history_get(itemids=batch, history=0, time_from=start, time_till=end, limit=max(2000, LIMIT_PER_DAY * days)) for batch in batches),
        return_exceptions=True,
    )
    values: dict[int, dict[str, list[tuple[int, float]]]] = defaultdict(lambda: defaultdict(list))
    for batch, result in zip(batches, results, strict=True):
        if isinstance(result, BaseException):
            logger.warning("巡检历史采集失败，items=%s: %s", batch[:3], result)
            continue
        for row in result:
            value = _as_float(row.value)
            if value is None:
                continue
            try:
                clock = int(row.clock)
            except (TypeError, ValueError):
                continue
            target_id = owner.get(row.itemid)
            if target_id is not None:
                values[target_id][row.itemid].append((clock, value))
    return values


@collect_stage_log(
    "巡检采集",
    ctx=("date_start", "date_end"),
    summary=lambda payload: {"status": payload["run"]["status"], "targets": len(payload["targets"]), "samples": len(payload["samples"])},
)
async def collect(
    targets: list[dict[str, Any]],
    date_start: str | None = None,
    date_end: str | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
) -> InspectionPayload:
    """统一采集入口：解析目标 → 区间历史 → 按天分桶产 samples + stats；日期缺省为「昨天」。

    ``window_start`` / ``window_end`` 为每天采集时段（``HH:MM[:SS]``），缺省整天；
    单目标 / 单批失败只 warning 并跳过，整体异常交给调用方记批次 ``failed``。
    """
    started = timezone.now()
    today = timezone.localdate()

    # 日期校验放最前：纯参数检查不该依赖 Zabbix 连接（get_zapi 现在会读外部连接配置表）
    end_day = _parse_day(date_end, today - timedelta(days=1))
    start_day = _parse_day(date_start, end_day)
    if start_day > end_day:
        raise ValueError(f"date_start 不能晚于 date_end: {start_day} > {end_day}")

    # 前置登录放在分桶采集之前：连接 / 认证失败要直接上抛，而不是被逐批容错吞成空结果。
    await get_zapi()

    days = {start_day + timedelta(days=offset) for offset in range((end_day - start_day).days + 1)}
    window = _parse_window(window_start, window_end)
    start, end = _bounds(start_day, end_day, window)

    resolutions: list[TargetResolution] = []
    errors: list[str] = []
    results = await asyncio.gather(*(_resolve_target(target) for target in targets), return_exceptions=True)
    for target, result in zip(targets, results, strict=True):
        if isinstance(result, BaseException):
            logger.warning("巡检目标解析异常: id=%s: %s", target.get("id"), result)
            errors.append(f"目标 {target.get('id')}: {result}")
        elif result is not None:
            resolutions.append(result)
        else:
            # 解析不到 hostid / itemids 的目标无法取数，计入批次错误让人看见
            errors.append(f"目标 {target.get('id')}: 解析失败（host_param={target.get('host_param')}）")

    owner = {itemid: row["id"] for row in resolutions for itemid in row["itemids"]}
    histories = await _history_values(owner, start, end, max(1, len(days)))

    samples: list[SampleRow] = []
    buckets: dict[tuple[int, date], list[float]] = defaultdict(list)
    for target_id, per_item in histories.items():
        for itemid, points in per_item.items():
            for clock, value in points:
                moment = _local_time(clock)
                if moment.date() not in days or not _in_window(moment, window):
                    continue
                samples.append(SampleRow(target_id=target_id, date=moment.date().isoformat(), itemid=itemid, clock=clock, value=value))
                buckets[(target_id, moment.date())].append(value)

    stats: list[StatRow] = []
    host_of = {target.get("id"): target.get("host_param") or "" for target in targets}
    topic_of = {target.get("id"): target.get("topic") or "" for target in targets}
    for (target_id, day), values in sorted(buckets.items()):
        stats.append(
            StatRow(
                target_id=target_id,
                date=day.isoformat(),
                host=host_of.get(target_id, ""),
                topic=topic_of.get(target_id, ""),
                avg=round(fmean(values), 2),
                max=round(max(values), 2),
                min=round(min(values), 2),
                count=len(values),
            )
        )

    error = "; ".join(errors)
    finished = timezone.now()
    return {
        "date_start": start_day.isoformat(),
        "date_end": end_day.isoformat(),
        "targets": resolutions,
        "samples": samples,
        "stats": stats,
        "run": {
            "status": "failed" if error else "success",
            "target_count": len(resolutions),
            "sample_count": len(samples),
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "error": error,
        },
    }


def build_failed_payload(params: dict, exc: Exception) -> InspectionPayload:
    """采集失败时的占位 payload：写库阶段据此落 failed 批次，保证巡检页可见当天新鲜度。

    Args:
        params: 任务的日期与窗口参数（date_start / date_end 缺省补「昨天」）。
        exc: 触发失败的异常，写进 run.error。
    """
    now = timezone.now()
    fallback_day = (timezone.localdate() - timedelta(days=1)).isoformat()
    return {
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
