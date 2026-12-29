"""Zabbix 查询编排层：按业务意图提供入口（device_count / items / problems / link_peak / link_history）。

``TypedZabbixAPI`` 只提供 ``<object>_get``（一次 API 调用 + 校验实例化），范围解析、
条件组合、触发器关联、峰值计算都在这层；名称→ID 等实现细节收进私有助手。
文件名不叫 ``tools.py``：Zabbix 的 MCP 工具按约定住 ``apps/ingest/mcp/tools.py``。
"""

from asyncio import gather
from collections.abc import Iterable
from itertools import product
from logging import getLogger
from typing import Any, TypedDict

from core.integrations.providers.zabbix.schemas import ZAPIAlert, ZAPIEvent, ZAPIHost, ZAPIItem, ZAPIProblem, ZAPITrigger

from .client import get_zapi

logger = getLogger(__name__)


class LinkPeak(TypedDict):
    """链路带宽峰值结果。"""

    peak: float | None  # 无可用数值时为 None，不抛异常
    current: list[str | None]  # 各监控项的当前值
    itemids: list[str]  # 参与计算的监控项ID，便于溯源


def _clean_names(names: Iterable[str] | None) -> list[str]:
    """名称 / ID 列表归一：去首尾空白、去空项、按首次出现去重保序。"""
    cleaned: list[str] = []
    for name in names or []:
        text = str(name).strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


async def group_ids(names: Iterable[str]) -> list[str]:
    """主机组名列表 → groupid 列表：逐个名称按 ``search.name`` 匹配并去重保序。"""
    cleaned = _clean_names(names)
    if not cleaned:
        return []
    zapi = await get_zapi()
    ids: list[str] = []
    for name in cleaned:
        for row in await zapi.hostgroup_get(search={"name": name}, output=["groupid", "name"]):
            if row.groupid not in ids:
                ids.append(row.groupid)
    return ids


async def host_ids(names: Iterable[str]) -> list[str]:
    """主机名列表 → hostid 列表：逐个名称按 ``search.name`` 匹配并去重保序。"""
    cleaned = _clean_names(names)
    if not cleaned:
        return []
    zapi = await get_zapi()
    ids: list[str] = []
    for name in cleaned:
        for row in await zapi.host_get(search={"name": name}, output=["hostid", "host", "name"]):
            if row.hostid not in ids:
                ids.append(row.hostid)
    return ids


async def _resolve_scope(
    group: str | None = None,
    groupids: list[str] | None = None,
    host: str | None = None,
    hostids: list[str] | None = None,
) -> dict[str, list[str]]:
    """把「名称或 ID」解析成官方 API 的过滤参数；主机组优先于主机。

    解析不到返回 ``{}``，**绝不返回空 ID 列表**：空 ``groupids`` / ``hostids`` 在
    Zabbix 里可能等于不过滤，会把一次范围查询变成全量查询。
    """
    ids = list(groupids or [])
    if not ids and group:
        ids = await group_ids([group])
    if ids:
        return {"groupids": ids}

    hosts = list(hostids or [])
    if not hosts and host:
        hosts = await host_ids([host])
    if hosts:
        return {"hostids": hosts}
    return {}


def _search_combinations(name: list[list[str]] | None, key_: list[str] | None) -> list[dict[str, Any]]:
    """把 name / key_ 两组条件做笛卡尔积，生成 ``item.get`` 的 search 条件列表。

    ``name`` 的每个元素本身是一组名称（Zabbix search 的 OR 列表），``key_`` 的每个
    元素是单个 key；两组都为空时必须拒绝，否则 ``search={}`` 会拉全量监控项。
    """
    groups: list[list[tuple[str, Any]]] = []
    if name:
        groups.append([("name", value) for value in name])
    if key_:
        groups.append([("key_", value) for value in key_])
    if not groups:
        raise ValueError("缺少监控项名称或者 key_")
    return [dict(combo) for combo in product(*groups)]


def _monitored_flag(zapi, enabled: bool) -> int | bool:
    """``trigger.get`` 的 ``monitored`` 开关值：Zabbix 5.x 用整数 1，6.x 起用布尔 true。

    Zabbix 5.0 文档里 ``monitored`` 是 flag 类型（传了非 null 即为真），5.x 沿用 0/1 口径。
    """
    return 1 if enabled and _api_major_version(zapi) == 5 else enabled


async def _trigger_map(triggerids: list[str], *, monitored: bool = True) -> dict[str, tuple[ZAPITrigger, ZAPIHost | None]]:
    """一次批量取触发器（默认 ``monitored`` 过滤：启用且属于受监控主机的触发器），按 triggerid 建映射。

    无关联主机时 host 为 None。
    """
    zapi = await get_zapi()
    params: dict[str, Any] = {"triggerids": triggerids}
    if monitored:
        params["monitored"] = _monitored_flag(zapi, True)
    triggers = await zapi.trigger_get(**params)
    # hosts 已在 schemas 声明为 list[ZAPIHost]，pydantic 完成嵌套实例化
    return {trigger.triggerid: (trigger, trigger.hosts[0] if trigger.hosts else None) for trigger in triggers}


async def _link_items(host: str, ifname: str, itemids: list[str] | None) -> list[ZAPIItem]:
    """链路带宽类监控项：给了 itemids 就按 ID 查，否则按主机名 + 接口名 / 带宽使用率搜。"""
    zapi = await get_zapi()
    if itemids:
        return await zapi.item_get(itemids=itemids)
    hostids = [row.hostid for row in await zapi.host_get(search={"name": host}, output=["hostid"])]
    if not hostids:
        return []
    return await zapi.item_get(hostids=hostids, search={"name": [ifname, "带宽使用率"]})


def _as_float(value: str | None) -> float | None:
    """Zabbix 的 lastvalue / value 是字符串，可能是小数或非数值；解析不了记 warning 并跳过。"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        logger.warning("监控项数值无法解析: %r", value)
        return None


async def device_count(group: str | None = None, *, groupids: list[str] | None = None) -> int:
    """按主机组统计设备总数。

    无组条件 / 组名未匹配到时返回 0；API 调用失败则抛异常，不把故障伪装成「0 台设备」。
    """
    ids = (await _resolve_scope(group=group, groupids=groupids)).get("groupids", [])
    if not ids:
        logger.warning("未提供主机组或组名未匹配到，设备总数按 0 处理")
        return 0
    zapi = await get_zapi()
    # countOutput 返回标量（Zabbix 5+ 是字符串），不是对象列表，直接走官方动态 API
    return int(await zapi.host.get(groupids=ids, countOutput=1))


async def items(
    group: str | None = None,
    *,
    groupids: list[str] | None = None,
    name: list[list[str]] | None = None,
    key_: list[str] | None = None,
    **filters: Any,
) -> list[ZAPIItem]:
    """查监控项当前值；给了 ``name`` / ``key_`` 时按笛卡尔积并发出多组条件。

    ``group`` / ``groupids`` 限定主机组，其余官方参数（``hostids`` / ``itemids`` /
    ``search`` / ``limit`` ...）走 ``**filters`` 透传。单组失败记 warning 后跳过，
    其余结果照常返回；没有任何过滤条件时拒绝，避免拉全量监控项。
    """
    scope = await _resolve_scope(group=group, groupids=groupids)
    params: dict[str, Any] = {**filters, **scope}
    searches = _search_combinations(name, key_) if (name or key_) else []
    if not params and not searches:
        raise ValueError("查监控项需提供过滤条件（主机组 / 主机 / 监控项 / search），避免全量拉取")

    zapi = await get_zapi()
    if not searches:
        return await zapi.item_get(**params)

    results = await gather(
        *(zapi.item_get(**{**params, "search": search}) for search in searches),
        return_exceptions=True,
    )
    collected: list[ZAPIItem] = []
    for search, batch in zip(searches, results, strict=True):
        if isinstance(batch, BaseException):
            logger.warning("监控项查询失败，search=%s: %s", search, batch)
            continue
        collected.extend(batch)
    return collected


def _api_major_version(zapi) -> int | None:
    """读 Zabbix API 主版本号；取不到按新版处理（返回 None，不回退到旧参数）。

    ``APIVersion.major`` 是 ``5.0`` / ``5.4`` 这类浮点（主.次），取整得到主版本；
    测试或异常对象没有 ``major`` 时尝试按版本串首段解析。
    """
    try:
        version = zapi.api_version()
    except Exception:
        logger.warning("Zabbix API 版本获取失败，按新版 problem.get 参数处理", exc_info=True)
        return None
    major = getattr(version, "major", None)
    if major is not None:
        try:
            return int(major)
        except (TypeError, ValueError):
            pass
    try:
        return int(str(version).split(".", 1)[0])
    except (TypeError, ValueError):
        logger.warning("无法解析 Zabbix API 版本: %r", version)
        return None


async def _legacy_problem_rows(zapi, params: dict[str, Any], *, min_severity: int | None, limit: int | None) -> list[ZAPIProblem]:
    """Zabbix 5.x 的 ``problem.get``：``severity`` 是单值枚举（0-5）、``acknowledged`` / ``suppressed`` 是枚举（0/1）。

    5.x 不支持 ``severities`` 数组，按严重级别并发查询后合并（不去重会造成重复事件）。
    任一级别查询失败直接上抛，避免部分级别缺失让告警数少报。
    """
    severities = list(range(0 if min_severity is None else min_severity, 6))
    query: dict[str, Any] = {"acknowledged": 0, "suppressed": 0}
    if limit is not None:
        query["limit"] = limit
    results = await gather(*(zapi.problem_get(**query, severity=severity, **params) for severity in severities), return_exceptions=True)
    rows: list[ZAPIProblem] = []
    seen: set[str] = set()
    for batch in results:
        if isinstance(batch, BaseException):
            raise batch
        for row in batch:
            if row.eventid not in seen:
                seen.add(row.eventid)
                rows.append(row)
    return rows[:limit] if limit is not None else rows


async def problems(
    group: str | None = None,
    *,
    groupids: list[str] | None = None,
    host: str | None = None,
    hostids: list[str] | None = None,
    limit: int | None = None,
    min_severity: int | None = 2,
) -> list[ZAPIProblem]:
    """取当前问题（触发器类）：只返回**未确认**、**未被抑制**且**严重级别达标**的告警。

    主机组优先于主机；四者皆空或名称解析不到时抛 ``ValueError``，避免空
    ``groupids`` / ``hostids`` 导致全量查询。未确认 / 非维护期 / 严重级别分别走
    ``problem.get`` 的 ``acknowledged`` / ``suppressed`` / ``severities`` 参数，
    由 Zabbix 侧过滤。``min_severity`` 默认 2（警告及以上），None 表示不过滤。
    取触发器时用 ``monitored`` 过滤（只取启用且属于受监控主机的触发器），再按结果只保留
    命中受监控触发器的问题（即正常的 eventid）；关联不到受监控触发器的问题丢弃。

    Zabbix 5.x 兼容：5.x 的 ``problem.get`` 用单值 ``severity``（enum 0-5）与整数
    ``acknowledged`` / ``suppressed``（enum 0/1），走 :func:`_legacy_problem_rows` 按级别合并；
    ``trigger.get`` 的 ``monitored`` 在 5.x 传整数 1。
    """
    params: dict[str, Any] = dict(await _resolve_scope(group=group, groupids=groupids, host=host, hostids=hostids))
    if not params:
        raise ValueError("需提供主机组或主机（名称或ID），无法获取问题列表")

    zapi = await get_zapi()
    if _api_major_version(zapi) == 5:
        rows = await _legacy_problem_rows(zapi, params, min_severity=min_severity, limit=limit)
    else:
        query: dict[str, Any] = {"acknowledged": False, "suppressed": False}
        if limit is not None:
            query["limit"] = limit
        if min_severity is not None:
            query["severities"] = list(range(min_severity, 6))  # 严重级别 0-5：未分类/信息/警告/一般/高/灾难
        rows = await zapi.problem_get(**query, **params)

    triggers = await _trigger_map(sorted({row.objectid for row in rows})) if rows else {}

    resolved: list[ZAPIProblem] = []
    for row in rows:
        pair = triggers.get(row.objectid)
        if pair is None:
            logger.debug("问题 %s 未匹配到受监控触发器 %s，已过滤", row.eventid, row.objectid)
            continue
        trigger, problem_host = pair
        resolved.append(row.model_copy(update={"trigger": trigger, "host": problem_host}))
    return resolved


async def problems_for_targets(
    groups: Iterable[str] | None = None,
    hosts: Iterable[str] | None = None,
    *,
    limit: int | None = None,
    min_severity: int | None = 2,
) -> list[ZAPIProblem]:
    """按主机 / 主机组查未确认未抑制的问题：解析到 hostid 优先用 hostids，没有再用 groupids。"""
    resolved_hostids = await host_ids(hosts or [])
    if resolved_hostids:
        return await problems(hostids=resolved_hostids, limit=limit, min_severity=min_severity)
    resolved_groupids = await group_ids(groups or [])
    if not resolved_groupids:
        raise ValueError("需提供可解析的主机组或主机，无法获取问题列表")
    return await problems(groupids=resolved_groupids, limit=limit, min_severity=min_severity)


async def problem_details(eventids: Iterable[str]) -> list[ZAPIProblem]:
    """按 eventid 查问题详情：带出确认记录（acknowledges）与标签（tags）。"""
    ids = _clean_names(eventids)
    if not ids:
        return []
    zapi = await get_zapi()
    return await zapi.problem_get(eventids=ids, selectAcknowledges="extend", selectTags="extend")


async def alerts_by_event_ids(eventids: Iterable[str]) -> list[ZAPIAlert]:
    """按 eventid 查告警发送记录（alert.get：状态 / 接收人 / 错误 / 重试次数）。"""
    ids = _clean_names(eventids)
    if not ids:
        return []
    zapi = await get_zapi()
    return await zapi.alert_get(eventids=ids)


async def hosts_by_ids(hostids: Iterable[str]) -> list[ZAPIHost]:
    """按 hostid 查主机信息（名称 / 状态等，output=extend）；空列表直接返回空。"""
    ids = _clean_names(hostids)
    if not ids:
        return []
    zapi = await get_zapi()
    return await zapi.host_get(hostids=ids, output="extend")


async def events_by_ids(eventids: Iterable[str], *, source: int = 0, object_type: int = 0) -> list[ZAPIEvent]:
    """按 eventid 查事件（默认只取触发器事件）；``objectid`` 是 triggerid。"""
    ids = _clean_names(eventids)
    if not ids:
        return []
    zapi = await get_zapi()
    return await zapi.event_get(eventids=ids, source=source, **{"object": object_type})


async def triggers_by_ids(
    triggerids: Iterable[str],
    *,
    monitored: bool = False,
    select_dependencies: bool = False,
) -> list[ZAPITrigger]:
    """按 triggerid 查触发器；``monitored=True`` 只取受监控（启用）触发器，``select_dependencies`` 带出依赖。"""
    ids = _clean_names(triggerids)
    if not ids:
        return []
    zapi = await get_zapi()
    params: dict[str, Any] = {"triggerids": ids}
    if monitored:
        params["monitored"] = _monitored_flag(zapi, True)
    if select_dependencies:
        params["selectDependencies"] = "extend"
    return await zapi.trigger_get(**params)


async def triggers_for_events(
    eventids: Iterable[str],
    *,
    monitored: bool = True,
    select_dependencies: bool = False,
) -> list[ZAPITrigger]:
    """按 eventid 查事件再取触发器（eventid → objectid → triggerid），默认用 monitored 过滤。"""
    events = await events_by_ids(eventids)
    triggerids = sorted({event.objectid for event in events if event.objectid})
    return await triggers_by_ids(triggerids, monitored=monitored, select_dependencies=select_dependencies)


async def problem_overview(
    groups: Iterable[str] | None = None,
    hosts: Iterable[str] | None = None,
    *,
    min_severity: int | None = 2,
    limit: int | None = None,
    monitored: bool = True,
) -> dict[str, Any]:
    """问题页面数据组装（Zabbix 前端问题页 9 步流程的精简版）。

    主机 hostid 优先、主机组 groupid 兜底查未确认未抑制问题；按问题 eventid 补问题详情
    （acknowledges / tags）与告警发送记录（alert.get）；按问题 objectid（triggerid）查触发器
    （默认 ``monitored=True`` 过滤受监控触发器，带 hosts 与依赖）；再按 hostid 查主机信息。

    Returns:
        可 JSON 序列化的 dict：``problems`` 列表、``details``（eventid → dict）、
        ``triggers``（triggerid → dict）、``hosts``（hostid → dict）、``alerts``（eventid → 列表）。
    """
    problem_rows = await problems_for_targets(groups=groups, hosts=hosts, limit=limit, min_severity=min_severity)
    eventids = [row.eventid for row in problem_rows]
    triggerids = sorted({row.objectid for row in problem_rows if row.objectid})

    details, triggers, alerts = await gather(
        problem_details(eventids),
        triggers_by_ids(triggerids, monitored=monitored, select_dependencies=True),
        alerts_by_event_ids(eventids),
    )
    trigger_hostids = sorted({host.hostid for trigger in triggers for host in trigger.hosts if host.hostid})
    hosts_rows = await hosts_by_ids(trigger_hostids)

    alerts_by_event: dict[str, list[dict[str, Any]]] = {}
    for alert in alerts:
        if alert.eventid:
            alerts_by_event.setdefault(alert.eventid, []).append(alert.model_dump())

    return {
        "problems": [row.model_dump() for row in problem_rows],
        "details": {row.eventid: row.model_dump() for row in details},
        "triggers": {row.triggerid: row.model_dump() for row in triggers},
        "hosts": {row.hostid: row.model_dump() for row in hosts_rows},
        "alerts": alerts_by_event,
    }


async def link_peak(
    host: str,
    ifname: str,
    *,
    itemids: list[str] | None = None,
    time_from: int | None = None,
    time_till: int | None = None,
    history_type: int = 0,
    limit: int = 180,
) -> LinkPeak:
    """取某主机某接口的带宽类监控项峰值。

    不给 ``time_from`` / ``time_till`` → 用各监控项 ``lastvalue`` 算当前峰值；
    给了（单边或成对）→ 走 ``history.get`` 算区间峰值。两种口径共用同一套
    「找监控项 → 解析数值 → 取最大值」，峰值统一为 ``float | None``；无可用
    数值时 ``peak=None`` 不抛异常，只有找不到监控项这类明确错误才抛 ``ValueError``。
    """
    monitored = await _link_items(host, ifname, itemids)
    if not monitored:
        raise ValueError(f"未找到监控项: {host}, {ifname}")

    if time_from is None and time_till is None:
        raw_values: list[str | None] = [item.lastvalue for item in monitored]
    else:
        params: dict[str, Any] = {
            "itemids": [item.itemid for item in monitored],
            "history": history_type,
            "limit": limit,
        }
        if time_from is not None:
            params["time_from"] = time_from
        if time_till is not None:
            params["time_till"] = time_till
        zapi = await get_zapi()
        histories = await zapi.history_get(**params)
        raw_values = [row.value for row in histories]

    values = [value for value in (_as_float(raw) for raw in raw_values) if value is not None]
    return LinkPeak(
        peak=round(max(values), 2) if values else None,
        current=[item.lastvalue for item in monitored],
        itemids=[item.itemid for item in monitored],
    )


async def link_history(
    host: str,
    ifname: str,
    *,
    time_from: int,
    time_till: int,
    history_type: int = 0,
    limit: int = 600,
) -> list[tuple[int, float]]:
    """某主机某接口在区间内的历史样本 ``[(clock, value)]``，保留时间维度。

    与 :func:`link_peak` 共用「找监控项」逻辑；一个 target 可能命中多个监控项
    （进出方向 / 带宽使用率），全部样本一起返回，由调用方按 3 分钟桶取 max。
    ``limit`` 按单 target 给足（3 小时 ≈ 60 个采样点 × 多个 item）。
    """
    monitored = await _link_items(host, ifname, None)
    if not monitored:
        raise ValueError(f"未找到监控项: {host}, {ifname}")
    zapi = await get_zapi()
    rows = await zapi.history_get(
        itemids=[item.itemid for item in monitored],
        history=history_type,
        time_from=time_from,
        time_till=time_till,
        limit=limit,
    )
    samples: list[tuple[int, float]] = []
    for row in rows:
        value = _as_float(row.value)
        if value is None:
            continue
        try:
            clock = int(row.clock)
        except (TypeError, ValueError):
            continue
        samples.append((clock, value))
    return samples
