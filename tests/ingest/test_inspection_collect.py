"""巡检统一采集引擎：目标解析（ID 直用 / 参数搜索）、明细与统计产出、窗口过滤与失败隔离（全部 mock Zabbix）。"""

import asyncio
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from django.utils import timezone

from core.integrations.providers.zabbix.schemas import ZAPIHistory, ZAPIHost, ZAPIItem
from ingest.collectors import inspection


def _clock(day, hour=10):
    aware = timezone.make_aware(datetime.combine(day, time(hour=hour)), timezone.get_current_timezone())
    return int(aware.timestamp())


class FakeZapi:
    """只实现引擎用到的三个方法：host_get / item_get / history_get；记录调用便于断言。"""

    def __init__(self, items, history):
        self._items = items
        self._history = history
        self.host_calls: list[dict] = []
        self.item_calls: list[dict] = []

    async def host_get(self, **params):
        self.host_calls.append(params)
        return [ZAPIHost(hostid="h-1", host="SW-1", name="SW-1")]

    async def item_get(self, **params):
        self.item_calls.append(params)
        wanted = params.get("itemids")
        if wanted:
            return [item for item in self._items if item.itemid in set(wanted)]
        return self._items

    async def history_get(self, **params):
        wanted = set(params.get("itemids") or [])
        return [ZAPIHistory(itemid=itemid, clock=str(clock), value=str(value)) for itemid, clock, value in self._history if itemid in wanted]


def test_collect_uses_cached_ids_without_lookup():
    """hostid / itemids 已给时直接用，不再调 host_get / item_get。"""
    zapi = FakeZapi([], [])
    target = {"id": 1, "topic": "设备", "host_param": "SW-1", "hostid": "h-9", "item_param": "cpu", "itemids": ["cpu-1"]}

    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect([target], timezone.localdate().isoformat(), timezone.localdate().isoformat()))

    assert zapi.host_calls == []
    assert zapi.item_calls == []
    assert payload["targets"] == [{"id": 1, "hostid": "h-9", "itemids": ["cpu-1"]}]


def test_collect_resolves_ids_from_params():
    """未给 ID 时按 host_param / item_param 搜索，解析结果随 payload 返回供回写缓存。"""
    zapi = FakeZapi([ZAPIItem(itemid="cpu-1", key_="cpu.util", name="CPU 使用率")], [])
    target = {"id": 1, "topic": "设备", "host_param": "SW-1", "item_param": "cpu"}

    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect([target], timezone.localdate().isoformat(), timezone.localdate().isoformat()))

    assert zapi.host_calls and zapi.item_calls
    assert payload["targets"] == [{"id": 1, "hostid": "h-1", "itemids": ["cpu-1"]}]


def test_collect_unresolvable_target_is_skipped():
    """主机名搜不到的目标跳过并记入 run.error，不影响其他目标。"""
    zapi = FakeZapi([], [])

    async def no_host(**params):
        return []

    zapi.host_get = no_host
    targets = [
        {"id": 1, "topic": "设备", "host_param": "GHOST", "item_param": "cpu"},
        {"id": 2, "topic": "设备", "host_param": "SW-1", "hostid": "h-1", "itemids": []},
    ]
    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect(targets, timezone.localdate().isoformat(), timezone.localdate().isoformat()))

    assert payload["targets"] == []
    assert payload["samples"] == []
    assert payload["run"]["status"] == "failed"
    assert "目标" in payload["run"]["error"]


def test_collect_produces_samples_and_daily_stats():
    today = timezone.localdate()
    clock = _clock(today)
    zapi = FakeZapi([], [("cpu-1", clock, 10.0), ("cpu-1", clock + 60, 30.0), ("cpu-1", clock + 120, 20.0)])
    target = {"id": 7, "topic": "设备", "host_param": "SW-1", "hostid": "h-1", "item_param": "cpu", "itemids": ["cpu-1"]}

    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect([target], today.isoformat(), today.isoformat()))

    assert payload["run"]["status"] == "success"
    assert payload["run"]["target_count"] == 1
    assert len(payload["samples"]) == 3
    sample = payload["samples"][0]
    assert (sample["target_id"], sample["itemid"], sample["date"]) == (7, "cpu-1", today.isoformat())
    assert payload["stats"] == [{"target_id": 7, "date": today.isoformat(), "host": "SW-1", "topic": "设备", "avg": 20.0, "max": 30.0, "min": 10.0, "count": 3}]


def test_collect_respects_window():
    today = timezone.localdate()
    inside = _clock(today, hour=5)
    outside = _clock(today, hour=12)
    zapi = FakeZapi([], [("cpu-1", inside, 10.0), ("cpu-1", outside, 30.0)])
    target = {"id": 1, "topic": "设备", "host_param": "SW-1", "hostid": "h-1", "item_param": "cpu", "itemids": ["cpu-1"]}

    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect([target], today.isoformat(), today.isoformat(), window_start="00:00:00", window_end="06:00:00"))

    assert len(payload["samples"]) == 1
    assert payload["samples"][0]["value"] == 10.0
    assert payload["stats"][0]["count"] == 1


def test_collect_rejects_reversed_range():
    with pytest.raises(ValueError, match="date_start 不能晚于 date_end"):
        asyncio.run(inspection.collect([], "2026-11-25", "2026-11-24"))


def test_collect_defaults_to_yesterday():
    today = timezone.localdate()
    zapi = FakeZapi([], [])

    with patch.object(inspection, "get_zapi", new=AsyncMock(return_value=zapi)):
        payload = asyncio.run(inspection.collect([]))

    assert payload["date_end"] == (today - timedelta(days=1)).isoformat()
    assert payload["date_start"] == payload["date_end"]
