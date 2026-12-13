"""Dashboard 采集编排：只采集，不写业务库。

Celery 同步任务 ``ingest.tasks.collect_dashboard`` 用 ``asyncio.run(collect(source))``
取回可 JSON 序列化的纯 dict，再按任务名投递给写库任务 ``ingest.tasks.write_dashboard``。

payload 形状（``ingest.tasks.write_dashboard`` 按此消费）::

    {
      "source": "zabbix" | "autotask",
      "batch_at": "<ISO8601>",
      "metrics": [{"panel","group","name","value","list_value","sampled_at"}],
      "samples": [{"kind","scope","subject","metric_key","value","payload","sampled_at"}],
      "cases":   [{"case_no","title","applicant","raw"}],
      "run":     {"status","item_count","started_at","finished_at","error"},
    }

``sampled_at`` 是数据源采样时刻（3 分钟对齐），与落库时刻分开；单组 / 单接口失败只
warning，整批失败才写 ``run.status=failed``，不因一次抖动清空整屏。
"""

import asyncio
from datetime import timedelta
from logging import getLogger
from typing import Any, TypedDict

from django.utils import timezone

from .autotask.client import fetch_case, fetch_slb
from .zabbix import queries

logger = getLogger(__name__)


class RunPayload(TypedDict):
    status: str
    item_count: int
    started_at: str
    finished_at: str
    error: str


class MetricPayload(TypedDict):
    panel: str
    group: str
    name: str
    value: Any
    list_value: list[Any]
    sampled_at: str


class SamplePayload(TypedDict):
    kind: str
    scope: str
    subject: str
    metric_key: str
    value: float | None
    payload: dict[str, Any]
    sampled_at: str


class CasePayload(TypedDict):
    case_no: str
    title: str
    applicant: str
    raw: dict[str, Any]


class DashboardPayload(TypedDict):
    """采集结果的跨任务契约：ingest 产出 → analysis 写库任务逐字段消费。

    显式成 TypedDict 而不是 ``dict[str, Any]``：调用方在两个分支给 payload 赋值时
    类型不会退化成「值的联合」，``payload["run"]["status"]`` 之类的索引才可校验。
    """

    source: str
    batch_at: str
    metrics: list[MetricPayload]
    samples: list[SamplePayload]
    cases: list[CasePayload]
    run: RunPayload


# Zabbix 主机组名按现场配置；slug 与前端 DeviceStatusWidget.vue 的设备分组对齐。
DEVICE_GROUPS = {
    "switch": "Type:交换机",
    "router": "Type:路由器",
    "firewall": "Type:防火墙",
    "loadbalance": "Type:负载均衡",
    "dns": "Type:DNS",
}
CPU_KEYS = ["cpu.util", "cpu.utilization", "topsec.cpu", "cpu.usage"]
MEM_KEYS = ["memory.util", "mem.tmm.ratio", "zdns.mem.usage"]

# 链路带宽走数据库（ingest 链路采集目标表）+ link_cache 直取 Zabbix（不落库），不在这里维护清单


def _aligned_now():
    """对齐到最近的整 3 分钟（aware，别用 naive datetime.now()）。"""
    now = timezone.now().replace(second=0, microsecond=0)
    return now - timedelta(minutes=now.minute % 3)


def _iso(value):
    return value.isoformat()


def _metric(panel, group, name, *, value=None, list_value=None, sampled_at):
    return {
        "panel": panel,
        "group": group,
        "name": name,
        "value": value,
        "list_value": list_value or [],
        "sampled_at": _iso(sampled_at),
    }


def _sample(kind, scope, subject, value, *, metric_key="", payload=None, sampled_at):
    return {
        "kind": kind,
        "scope": scope,
        "subject": subject,
        "metric_key": metric_key,
        "value": value,
        "payload": payload or {},
        "sampled_at": _iso(sampled_at),
    }


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pct(value):
    """CPU/内存百分比统一保留 3 位小数；解析不了返回 None。"""
    value = _as_float(value)
    return None if value is None else round(value, 3)


async def _collect_group(slug, group_name, sampled_at):
    """一个设备组：数量 / 告警 / CPU / 内存；四类调用并发、失败彼此隔离。"""
    count, probs, cpu, mem = await asyncio.gather(
        queries.device_count(group_name),
        queries.problems(group_name),
        queries.items(group=group_name, key_=CPU_KEYS),
        queries.items(group=group_name, key_=MEM_KEYS),
        return_exceptions=True,
    )
    metrics, samples = [], []
    for label, result in (("设备数量", count), ("告警", probs), ("CPU", cpu), ("内存", mem)):
        if isinstance(result, BaseException):
            logger.warning("Zabbix %s 采集失败: group=%s, err=%s", label, group_name, result)

    if not isinstance(count, BaseException):
        metrics.append(_metric("devicestatus", slug, "count", value=count, sampled_at=sampled_at))
    if not isinstance(probs, BaseException):
        metrics.append(_metric("devicestatus", slug, "problems", list_value=[row.model_dump() for row in probs], sampled_at=sampled_at))

    for label, kind, result in (("cpu", "device_cpu", cpu), ("mem", "device_mem", mem)):
        if isinstance(result, BaseException):
            continue
        top = []
        for item in result:
            host = (item.hosts[0].name or item.hosts[0].host) if item.hosts else item.itemid
            value = _pct(item.lastvalue)
            samples.append(_sample(kind, slug, host, value, metric_key=item.key_ or item.itemid, sampled_at=sampled_at))
            top.append({"label": host, "value": value})
        top.sort(key=lambda row: row["value"] if row["value"] is not None else -1.0, reverse=True)
        top = top[:5]
        metrics.append(_metric("devicestatus", slug, f"{label}max", value=top[0]["value"] if top else None, sampled_at=sampled_at))
        metrics.append(_metric("devicestatus", slug, f"{label}top", list_value=top, sampled_at=sampled_at))

    return (count if not isinstance(count, BaseException) else 0), metrics, samples


def _success_rate(case_rows):
    """真实成功率：外部字段带 status 才算，没有就返回 None（不写恒为 100 的假指标）。"""
    statuses = [row["raw"].get("status") for row in case_rows if row["raw"].get("status")]
    if not statuses:
        return None
    return round(100 * sum(status == "成功" for status in statuses) / len(statuses), 1)


async def _collect_autotask(sampled_at):
    """工单 / SLB 两个接口并发；工单保留外部原字段供前端表格用。

    巡检不再走这条链路：大屏 ``inspection/device/list`` 由每日 Zabbix 巡检物化
    （analysis.run_inspection_write_stage），``fetch_inspect`` 保留给独立的定时任务。
    """
    cases, slb = await asyncio.gather(fetch_case(), fetch_slb(), return_exceptions=True)
    if isinstance(cases, BaseException) and isinstance(slb, BaseException):
        # 两个接口都失败通常意味着 autotask 不可达：整批上抛，别把「连不上」当「今天没数据」
        raise RuntimeError(f"autotask 采集失败：工单={cases}；SLB={slb}")

    metrics, case_rows = [], []

    if isinstance(cases, BaseException):
        logger.warning("工单采集失败: %s", cases)
    else:
        for case in cases:
            raw = case.model_dump()
            case_rows.append({"case_no": case.case_no, "title": case.title, "applicant": case.shenqing, "raw": raw})
        metrics.append(_metric("statusbar", "itsmtask", "count", list_value=[{"count": len(case_rows), "success": _success_rate(case_rows)}], sampled_at=sampled_at))

    if isinstance(slb, BaseException):
        logger.warning("SLB 采集失败: %s", slb)
    else:
        # 前端要 {instance, listener}；巡检数据不在这里拼
        metrics.append(_metric("slb", "slb", "slb", list_value=[row.model_dump() for row in slb], sampled_at=sampled_at))

    return metrics, case_rows


async def collect(source: str) -> DashboardPayload:
    """采集一个数据源 → 纯 payload（绝不碰数据库、绝不 import analysis）。"""
    started = timezone.now()
    sampled_at = _aligned_now()

    # 前置连接校验放在 try 之外：认证 / 配置失败要直接上抛让任务 FAILURE，
    # 不能落进下面的 per-group 容错、把「整批连不上」当成「这轮没数据」。
    if source == "zabbix":
        from .zabbix import get_zapi

        await get_zapi()
    elif source == "autotask":
        from .autotask.client import ensure_configured

        await ensure_configured()

    metrics, samples, cases, error = [], [], [], ""
    try:
        if source == "zabbix":
            grouped = await asyncio.gather(
                *(_collect_group(slug, group_name, sampled_at) for slug, group_name in DEVICE_GROUPS.items()),
                return_exceptions=True,
            )
            total = 0
            succeeded = 0
            for (slug, _), result in zip(DEVICE_GROUPS.items(), grouped, strict=True):
                if isinstance(result, BaseException):
                    logger.warning("设备组采集失败: %s, err=%s", slug, result)
                    continue
                succeeded += 1
                count, group_metrics, group_samples = result
                total += count
                metrics.extend(group_metrics)
                samples.extend(group_samples)
            if grouped and succeeded == 0:
                # 全部设备组失败 = Zabbix 这一侧整体不可用，标记 run.status=failed 让任务报错
                raise RuntimeError(f"Zabbix 设备组采集全部失败（{len(grouped)} 组）")
            metrics.append(_metric("statusbar", "devicecount", "count", list_value=[{"count": total}], sampled_at=sampled_at))
        elif source == "autotask":
            metrics, cases = await _collect_autotask(sampled_at)
        else:
            raise ValueError(f"未知采集来源: {source}")
    except Exception as exc:
        error = str(exc)
        logger.exception("Dashboard 采集失败: source=%s", source)

    finished = timezone.now()
    return {
        "source": source,
        "batch_at": _iso(sampled_at),
        "metrics": metrics,
        "samples": samples,
        "cases": cases,
        "run": {
            "status": "failed" if error else "success",
            "item_count": len(metrics) + len(samples) + len(cases),
            "started_at": _iso(started),
            "finished_at": _iso(finished),
            "error": error,
        },
    }
