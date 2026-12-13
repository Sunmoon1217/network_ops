"""Zabbix 采集过滤契约：告警只取未确认且非维护期；大屏 CPU/内存保留 3 位小数。"""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch

from core.integrations.providers.zabbix.schemas import ZAPIHost, ZAPIItem, ZAPIProblem, ZAPITrigger
from ingest.collectors.dashboard import _collect_group
from ingest.collectors.zabbix import queries


def _zapi(problem_rows, trigger_rows=(), host_rows=()):
    zapi = AsyncMock()
    zapi.problem_get = AsyncMock(return_value=problem_rows)
    zapi.trigger_get = AsyncMock(return_value=trigger_rows)
    zapi.host_get = AsyncMock(return_value=host_rows)
    return zapi


def _problem(objectid):
    return ZAPIProblem(eventid=f"e-{objectid}", objectid=objectid)


def _trigger(triggerid, hostid):
    return ZAPITrigger(triggerid=triggerid, hosts=[ZAPIHost(hostid=hostid)])


def test_problems_requests_unconfirmed_only():
    """未确认过滤走 problem.get 的 acknowledged 参数，由 Zabbix 侧完成。"""
    zapi = _zapi([])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert result == []
    assert zapi.problem_get.call_args.kwargs["acknowledged"] is False


def test_problems_drops_maintenance_hosts():
    """维护期主机的告警被剔除；正常主机保留。"""
    rows = [_problem("t1"), _problem("t2")]
    triggers = [_trigger("t1", "h1"), _trigger("t2", "h2")]
    hosts = [
        ZAPIHost(hostid="h1", maintenance_status="0"),
        ZAPIHost(hostid="h2", maintenance_status="1"),
    ]
    zapi = _zapi(rows, triggers, hosts)
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert [row.objectid for row in result] == ["t1"]


def test_problems_keeps_unresolvable_trigger():
    """关联不到触发器的问题无法归属主机，保持原有行为：保留、字段为 None。"""
    zapi = _zapi([_problem("t1")])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert len(result) == 1
    assert result[0].trigger is None and result[0].host is None


def test_collect_group_rounds_pct_to_3_decimals():
    """CPU/内存按 3 位小数入库；非数值保持 None。"""
    cpu_items = [ZAPIItem(itemid="i1", key_="cpu.util", lastvalue="23.456789", hosts=[ZAPIHost(hostid="h1", name="SW-1")])]
    mem_items = [ZAPIItem(itemid="i2", key_="memory.util", lastvalue="N/A", hosts=[ZAPIHost(hostid="h1", name="SW-1")])]
    with (
        patch.object(queries, "device_count", new=AsyncMock(return_value=1)),
        patch.object(queries, "problems", new=AsyncMock(return_value=[])),
        patch.object(queries, "items", new=AsyncMock(side_effect=[cpu_items, mem_items])),
    ):
        _, metrics, samples = asyncio.run(_collect_group("switch", "Type:交换机", datetime(2026, 12, 13, 10, 0)))

    cpu_sample = next(s for s in samples if s["kind"] == "device_cpu")
    mem_sample = next(s for s in samples if s["kind"] == "device_mem")
    assert cpu_sample["value"] == 23.457
    assert mem_sample["value"] is None

    cputop = next(m for m in metrics if m["name"] == "cputop")["list_value"]
    assert cputop[0]["value"] == 23.457
