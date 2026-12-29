"""Zabbix 采集过滤契约：告警只取未确认且非维护期；大屏 CPU/内存保留 3 位小数。"""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.integrations.providers.zabbix.schemas import ZAPIHost, ZAPIItem, ZAPIProblem, ZAPITrigger
from ingest.collectors.dashboard import _collect_group
from ingest.collectors.zabbix import queries


def _zapi(problem_rows, trigger_rows=(), host_rows=(), api_version="6.0.0"):
    zapi = AsyncMock()

    class _Version:
        major = float(".".join(api_version.split(".")[:2]))

    zapi.api_version = MagicMock(return_value=_Version())
    zapi.problem_get = AsyncMock(return_value=problem_rows)
    zapi.trigger_get = AsyncMock(return_value=trigger_rows)
    zapi.host_get = AsyncMock(return_value=host_rows)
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
    zapi = _zapi([_problem("t1")])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"], min_severity=None))

    assert [row.objectid for row in result] == ["t1"]
    assert "severities" not in zapi.problem_get.call_args.kwargs


def test_problems_keeps_unresolvable_trigger():
    """关联不到触发器的问题无法归属主机，保持原有行为：保留、字段为 None。"""
    zapi = _zapi([_problem("t1")])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert len(result) == 1
    assert result[0].trigger is None and result[0].host is None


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


def test_problems_uses_legacy_parameters_on_zabbix_5():
    """Zabbix 5.x：severity 用单值枚举 0-5、suppressed 用 0/1，逐个级别查询后合并。"""
    zapi = _zapi([], api_version="5.0.38")
    zapi.problem_get = AsyncMock(side_effect=[[_problem("t2")], [_problem("t3")], [_problem("t4")], [_problem("t5")]])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        result = asyncio.run(queries.problems(groupids=["1"]))

    assert [row.objectid for row in result] == ["t2", "t3", "t4", "t5"]
    calls = zapi.problem_get.call_args_list
    assert len(calls) == 4
    assert [call.kwargs["severity"] for call in calls] == [2, 3, 4, 5]
    for call in calls:
        assert call.kwargs["suppressed"] == 0
        assert call.kwargs["acknowledged"] == 0 and not isinstance(call.kwargs["acknowledged"], bool)
        assert "severities" not in call.kwargs
        assert call.kwargs["groupids"] == ["1"]


def test_problems_legacy_5x_without_severity_filter_queries_all_levels():
    """5.x 不过滤严重级别时查满 0-5 六级。"""
    zapi = _zapi([], api_version="5.4.10")
    zapi.problem_get = AsyncMock(side_effect=[[] for _ in range(6)])
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)):
        asyncio.run(queries.problems(groupids=["1"], min_severity=None))

    severities = [call.kwargs["severity"] for call in zapi.problem_get.call_args_list]
    assert severities == [0, 1, 2, 3, 4, 5]
    assert all(call.kwargs["acknowledged"] == 0 and call.kwargs["suppressed"] == 0 for call in zapi.problem_get.call_args_list)


def test_problems_legacy_5x_fails_when_any_severity_query_fails():
    """5.x 某个级别查询失败不能静默丢级别（否则告警数少报）：整组上抛。"""
    zapi = _zapi([], api_version="5.0.38")
    zapi.problem_get = AsyncMock(side_effect=RuntimeError("zabbix down"))
    with patch.object(queries, "get_zapi", new=AsyncMock(return_value=zapi)), pytest.raises(RuntimeError, match="zabbix down"):
        asyncio.run(queries.problems(groupids=["1"]))
