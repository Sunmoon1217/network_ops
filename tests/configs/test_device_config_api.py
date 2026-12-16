"""设备配置只读 API 契约：列表轻量（不带 config_json）、详情全量、按设备过滤。

config_json 是整台设备的解析结果、单条可达数 MB；列表带着它返回会拖垮响应，
且 ORDER BY collected_at 触发 MySQL 对大行 filesort、报 Out of sort memory（1038）。
这里锁住列表 / 详情的字段契约与 (device, collected_at) 复合索引。
"""

import datetime

import pytest

from configs.models import DeviceConfig

BASE = "/api/configs/device-configs/"
CONFIG_JSON = {"interfaces": [{"name": "Gi1/0/1", "vlan": 10}], "routes": []}


def _aware(value: str):
    """naive 字符串转带时区的 datetime（USE_TZ 下 update 直接给 naive 会告警）"""
    from django.utils import timezone

    return timezone.make_aware(datetime.datetime.fromisoformat(value))


def _config(device, commit: str) -> DeviceConfig:
    return DeviceConfig.objects.create(device=device, git_commit_hash=commit, config_json=CONFIG_JSON)


@pytest.mark.django_db
def test_list_omits_config_json_and_keeps_meta(api_client):
    """列表只给元信息：config_json 不出现在任何行，元信息字段齐全"""
    from assets.models import Device

    device = Device.objects.create(hostname="dc-a", device_type="switch")
    _config(device, "a" * 40)
    _config(device, "b" * 40)

    res = api_client.get(BASE, {"device": device.pk})

    assert res.status_code == 200
    payload = res.json()
    rows = payload["results"] if isinstance(payload, dict) else payload
    assert len(rows) == 2
    assert all("config_json" not in row for row in rows)
    assert all(row["device_name"] == "dc-a" for row in rows)
    assert {row["git_commit_hash"] for row in rows} == {"a" * 40, "b" * 40}


@pytest.mark.django_db
def test_list_orders_by_collected_at_desc(api_client):
    """默认排序是采集时间倒序，最新一条在最前"""
    from assets.models import Device

    device = Device.objects.create(hostname="dc-order", device_type="switch")
    older = _config(device, "a" * 40)
    newer = _config(device, "b" * 40)
    # auto_now_add 不吃显式值，用 update 拉开时间差，避免同微秒造成顺序不稳定
    DeviceConfig.objects.filter(pk=newer.pk).update(collected_at=_aware("2026-12-16 12:00:00"))
    DeviceConfig.objects.filter(pk=older.pk).update(collected_at=_aware("2026-12-15 12:00:00"))

    res = api_client.get(BASE, {"device": device.pk})
    payload = res.json()
    rows = payload["results"] if isinstance(payload, dict) else payload

    assert rows[0]["git_commit_hash"] == "b" * 40
    assert rows[-1]["git_commit_hash"] == "a" * 40


@pytest.mark.django_db
def test_retrieve_returns_full_config_json(api_client):
    """详情仍返回全量解析结果"""
    from assets.models import Device

    device = Device.objects.create(hostname="dc-detail", device_type="switch")
    config = _config(device, "c" * 40)

    res = api_client.get(f"{BASE}{config.pk}/")

    assert res.status_code == 200
    body = res.json()
    assert body["config_json"] == CONFIG_JSON
    assert body["git_commit_hash"] == "c" * 40


@pytest.mark.django_db
def test_device_filter_and_composite_index(api_client):
    """?device= 只返回该设备的记录；(device, collected_at) 复合索引已声明"""
    from assets.models import Device

    device_a = Device.objects.create(hostname="dc-filter-a", device_type="switch")
    device_b = Device.objects.create(hostname="dc-filter-b", device_type="switch")
    _config(device_a, "a" * 40)
    _config(device_b, "b" * 40)

    res = api_client.get(BASE, {"device": device_a.pk})
    payload = res.json()
    rows = payload["results"] if isinstance(payload, dict) else payload
    assert len(rows) == 1
    assert rows[0]["git_commit_hash"] == "a" * 40

    indexes = {tuple(index.fields) for index in DeviceConfig._meta.indexes}
    assert ("device", "collected_at") in indexes


@pytest.mark.django_db
def test_device_configs_are_read_only(operator_client):
    assert operator_client.post(BASE, {}).status_code == 405
    assert operator_client.delete(f"{BASE}1/").status_code == 405
