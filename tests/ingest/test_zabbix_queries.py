"""Zabbix 采集过滤契约：告警只取未确认且非维护期；大屏 CPU/内存保留 3 位小数。"""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch

from core.integrations.providers.zabbix.schemas import ZAPIAlert, ZAPIEvent, ZAPIGroup, ZAPIHost, ZAPIItem, ZAPIProblem, ZAPITrigger
from ingest.collectors.dashboard import _collect_group
from ingest.collectors.zabbix import queries


def _zapi(problem_rows, trigger_rows=(), host_rows=()):
    zapi = AsyncMock()
    zapi.problem_get = AsyncMock(return_value=problem_rows)
    zapi.trigger_get = AsyncMock(return_value=trigger_rows)
    zapi.host_get = AsyncMock(return_value=host_rows)
    zapi.hostgroup_get = AsyncMock(return_value=[])
    zapi.event_get = AsyncMock(return_value=[])
    zapi.alert_get = AsyncMock(return_value=[])
    return zapi


def _problem(objectid):
    return ZAPIProblem(eventid=f"e-{objectid}", objectid=objectid)


def _trigger(triggerid, hostid):
    return ZAPITrigger(triggerid=triggerid, hosts=[ZAPIHost(hostid=hostid)])


def test_problems_requests_unconfirmed_only():
    """未确认/未抑制/严重级别过滤都走 problem.get 参数，由 Zabbix 侧完成。"""
    zapi = _zapi([])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert result == []
    kwargs = zapi.problem_get.call_args.kwargs
    assert kwargs["acknowledged"] is False
    assert kwargs["suppressed"] is False
    assert kwargs["severities"] == [2, 3, 4, 5], "默认只取警告(2)及以上"


def test_problems_without_severity_filter():
    """min_severity=None 不过滤严重级别。"""
    zapi = _zapi([_problem("t1")], trigger_rows=(ZAPITrigger(triggerid="t1"),))
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"], min_severity=None))

    assert [row.objectid for row in result] == ["t1"]
    assert "severities" not in zapi.problem_get.call_args.kwargs


def test_problems_drops_unmatched_trigger():
    """获取触发器时用 monitored 过滤，再按结果保留正常 eventid；关联不到的问题丢弃。"""
    zapi = _zapi([_problem("t1")])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert result == []
    assert zapi.trigger_get.call_args.kwargs["monitored"] is True


def test_collect_group_rounds_pct_to_3_decimals():
    """CPU / 内存按 3 位小数进 top 列表；非数值保持 None。"""
    cpu_items = [ZAPIItem(itemid="i1", key_="cpu.util", lastvalue="23.456789", hosts=[ZAPIHost(hostid="h1", name="SW-1")])]
    mem_items = [ZAPIItem(itemid="i2", key_="memory.util", lastvalue="N/A", hosts=[ZAPIHost(hostid="h1", name="SW-1")])]
    with (
        patch.object(queries, "device_count", new=AsyncMock(return_value=1)),
        patch.object(queries, "problems", new=AsyncMock(return_value=[])),
        patch.object(queries, "items", new=AsyncMock(side_effect=[cpu_items, mem_items])),
    ):
        _, metrics = asyncio.run(_collect_group("switch", "Type:交换机", datetime(2026, 12, 13, 10, 0)))

    cputop = next(m for m in metrics if m["name"] == "cputop")["list_value"]
    assert cputop[0]["value"] == 23.457
    memtop = next(m for m in metrics if m["name"] == "memtop")["list_value"]
    assert memtop[0]["value"] is None


def test_problems_filters_by_monitored_trigger_result():
    """按 monitored 过滤器返回的触发器保留 eventid：只命中 t1 则 t2 被过滤并关联 host。"""
    zapi = _zapi(
        [_problem("t1"), _problem("t2")],
        trigger_rows=(ZAPITrigger(triggerid="t1", hosts=[ZAPIHost(hostid="h1", name="SW-1")]),),
    )
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert [row.objectid for row in result] == ["t1"]
    assert result[0].host.hostid == "h1"
    assert zapi.trigger_get.call_args.kwargs == {"triggerids": ["t1", "t2"], "monitored": True}


def test_group_and_host_ids_use_search_and_dedupe():
    """组名 / 主机名逐个查询并去重保序；空名称不查询。"""
    zapi = _zapi([])
    zapi.hostgroup_get = AsyncMock(side_effect=[[ZAPIGroup(groupid="g1", name="Type:交换机")], [ZAPIGroup(groupid="g1", name="Type:交换机")]])
    zapi.host_get = AsyncMock(return_value=[ZAPIHost(hostid="h1", host="sw1", name="SW-1")])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        groupids = asyncio.run(queries.group_ids(["Type:交换机", "Type:交换机", " "]))
        hostids = asyncio.run(queries.host_ids(["SW-1", ""]))

    assert groupids == ["g1"]
    assert hostids == ["h1"]
    assert zapi.hostgroup_get.call_count == 1
    assert zapi.host_get.call_count == 1


def test_problems_for_targets_prefers_hostids_over_groupids():
    """解析到 hostid 时用 hostid，不再查 groupid。"""
    with (
        patch.object(queries, "host_ids", new=AsyncMock(return_value=["h1"])),
        patch.object(queries, "group_ids", new=AsyncMock(return_value=["g1"])) as group_ids_fn,
        patch.object(queries, "problems", new=AsyncMock(return_value=[])) as problems_fn,
    ):
        asyncio.run(queries.problems_for_targets(groups=["Type:交换机"], hosts=["SW-1"]))

    problems_fn.assert_awaited_once_with(hostids=["h1"], limit=None, min_severity=2)
    group_ids_fn.assert_not_called()


def test_problems_for_targets_falls_back_to_groupids():
    """没有解析到 hostid 时退回 groupid 查询。"""
    with (
        patch.object(queries, "host_ids", new=AsyncMock(return_value=[])),
        patch.object(queries, "group_ids", new=AsyncMock(return_value=["g1"])),
        patch.object(queries, "problems", new=AsyncMock(return_value=[])) as problems_fn,
    ):
        asyncio.run(queries.problems_for_targets(groups=["Type:交换机"], hosts=["不存在"]))

    problems_fn.assert_awaited_once_with(groupids=["g1"], limit=None, min_severity=2)


def test_problem_page_query_params():
    """问题详情带 acknowledges / tags；告警记录按 eventid；触发器带 status 与依赖；主机带 output=extend。"""
    zapi = _zapi([])
    zapi.problem_get = AsyncMock(return_value=[])
    zapi.alert_get = AsyncMock(return_value=[])
    zapi.trigger_get = AsyncMock(return_value=[])
    zapi.host_get = AsyncMock(return_value=[])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        asyncio.run(queries.problem_details(["e1", "e1", " "]))
        asyncio.run(queries.alerts_by_event_ids(["e1"]))
        asyncio.run(queries.triggers_by_ids(["t1"], monitored=True, select_dependencies=True))
        asyncio.run(queries.hosts_by_ids(["h1"]))

    assert zapi.problem_get.call_args.kwargs == {"eventids": ["e1"], "selectAcknowledges": "extend", "selectTags": "extend"}
    assert zapi.alert_get.call_args.kwargs == {"eventids": ["e1"]}
    assert zapi.trigger_get.call_args.kwargs == {"triggerids": ["t1"], "monitored": True, "selectDependencies": "extend"}
    assert zapi.host_get.call_args.kwargs == {"hostids": ["h1"], "output": "extend"}


def test_triggers_for_events_maps_event_to_trigger():
    """eventid → objectid（triggerid）→ 触发器查询。"""
    zapi = _zapi([])
    zapi.event_get = AsyncMock(return_value=[ZAPIEvent(eventid="e1", objectid="t1"), ZAPIEvent(eventid="e2", objectid="t1")])
    zapi.trigger_get = AsyncMock(return_value=[])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        asyncio.run(queries.triggers_for_events(["e1", "e2"], monitored=True))

    assert zapi.event_get.call_args.kwargs == {"eventids": ["e1", "e2"], "source": 0, "object": 0}
    assert zapi.trigger_get.call_args.kwargs == {"triggerids": ["t1"], "monitored": True}


def test_problem_overview_assembles_problem_page_data():
    """简单组装：问题 + 详情（acknowledges/tags）+ 触发器（status=0 且带依赖）+ 主机 + 告警发送情况。"""
    problem = ZAPIProblem(eventid="e1", objectid="t1", name="down", severity="4", tags=[{"tag": "a"}])
    detail = ZAPIProblem(eventid="e1", objectid="t1", acknowledges=[{"userid": "1"}], tags=[{"tag": "a"}])
    trigger = ZAPITrigger(
        triggerid="t1",
        description="trig",
        status="0",
        hosts=[ZAPIHost(hostid="h1", host="sw1", name="SW-1")],
        dependencies=[{"triggerid": "t0"}],
    )
    alert = ZAPIAlert(alertid="a1", eventid="e1", status="1", sendto="ops")
    host = ZAPIHost(hostid="h1", host="sw1", name="SW-1", status="0")
    with (
        patch.object(queries, "problems_for_targets", new=AsyncMock(return_value=[problem])),
        patch.object(queries, "problem_details", new=AsyncMock(return_value=[detail])),
        patch.object(queries, "triggers_by_ids", new=AsyncMock(return_value=[trigger])) as triggers_fn,
        patch.object(queries, "alerts_by_event_ids", new=AsyncMock(return_value=[alert])),
        patch.object(queries, "hosts_by_ids", new=AsyncMock(return_value=[host])),
    ):
        overview = asyncio.run(queries.problem_overview(groups=["Type:交换机"]))

    assert overview["problems"][0]["eventid"] == "e1"
    assert overview["details"]["e1"]["acknowledges"] == [{"userid": "1"}]
    assert overview["triggers"]["t1"]["status"] == "0"
    assert overview["triggers"]["t1"]["dependencies"] == [{"triggerid": "t0"}]
    assert overview["hosts"]["h1"]["name"] == "SW-1"
    assert overview["alerts"]["e1"][0]["status"] == "1"
    triggers_fn.assert_awaited_once_with(["t1"], monitored=True, select_dependencies=True)
