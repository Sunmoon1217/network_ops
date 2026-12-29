"""大屏供数接口：匿名可读（大屏无人值守，不依赖登录态）。"""

from pathlib import Path

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from assets.models import Cabinet, CIType, ConfigurationItem, DataCenter, Device, LoadBalancerService, Room

SEED = Path(__file__).parent / "fixtures" / "links_seed.json"


@pytest.mark.django_db
def test_lb_panel_reads_assets_and_splits_cloud_from_onprem():
    """负载均衡面板现算资产：云平台 SLB 实例 / 监听 + 云下（本地）服务数。

    云下口径是 ``LoadBalancerService.devices`` 非空的服务行（资产页同一口径），
    只有云实例的服务不重复计入云下。
    """
    from configs.models import AliyunLbListener, AliyunLoadBalancer

    lb = AliyunLoadBalancer.objects.create(account="aliyun/a", load_balancer_id="lb-bp1")
    AliyunLbListener.objects.create(load_balancer=lb, port="80", protocol="TCP")
    AliyunLbListener.objects.create(load_balancer=lb, port="443", protocol="HTTPS")

    onprem_ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name="10.1.1.10#443")
    LoadBalancerService.objects.create(ci=onprem_ci, asset_key="10.1.1.10#443", vip="10.1.1.10", port="443", devices=["ltm-a"])
    cloud_ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name="10.2.2.2#80")
    LoadBalancerService.objects.create(ci=cloud_ci, asset_key="10.2.2.2#80", vip="10.2.2.2", port="80", cloud_instances=["lb-bp1"])

    body = APIClient().get("/api/dashboard/?panel=lb").json()

    assert body["status"] == 200
    row = body["result"][0]
    assert row["panel"] == "lb"
    assert row["list_value"][0] == {"cloud_instances": 1, "cloud_listeners": 2, "onprem_services": 1}


@pytest.mark.django_db
def test_lb_panel_filters_out_mismatched_group_and_name():
    """lb 分支仍遵守 group / name 过滤：别的 group / name 取不到这一行。"""
    assert APIClient().get("/api/dashboard/?panel=lb&group=cloud").json()["result"] == []
    assert APIClient().get("/api/dashboard/?panel=lb&name=slb").json()["result"] == []


@pytest.mark.django_db
def test_dashboard_metrics_allow_anonymous():
    """大屏不带 Token 也能拿到指标（响应仍是旧包装）。"""
    response = APIClient().get("/api/dashboard/")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == 200
    assert isinstance(body["result"], list)


@pytest.mark.django_db
def test_dashboard_cabinets_allow_anonymous_and_project_minimal_fields():
    """机柜接口同样免认证，且只投影画 U 位需要的字段。"""
    datacenter = DataCenter.objects.create(name="DC-A")
    room = Room.objects.create(datacenter=datacenter, name="R1")
    cabinet = Cabinet.objects.create(room=room, name="A01", total_u=42)
    Device.objects.create(hostname="SW-01", device_type="switch", cabinet=cabinet, u_position=40, height=2)

    response = APIClient().get("/api/dashboard/cabinets/")

    assert response.status_code == 200
    result = response.json()["result"]
    assert set(result) == {"cabinets", "devices"}
    assert result["cabinets"][0]["datacenter_name"] == "DC-A"
    assert result["cabinets"][0]["room_name"] == "R1"
    assert result["devices"][0]["cabinet"] == cabinet.pk
    assert result["devices"][0]["device_type_display"] == "交换机"
    assert "remark" not in result["devices"][0]


@pytest.mark.django_db
def test_link_linechart_reads_cache_and_returns_meta(monkeypatch):
    """链路 linechart 读 Redis 缓存：拼回旧 EAV 行视图，并带脱敏 meta。"""
    payload = {
        "window_hours": 3,
        "refreshed_at": "2026-11-11T10:00:00+00:00",
        "targets": [{"scope": "ipv4", "subject": "zjbgp", "label": "中金BGP", "link_type": "internet", "enabled": True}],
        "health": {"health": 1.0, "over": 0, "total": 1, "links": 1, "by_type": {}},
        "points": [{"time": "18:00", "data": {"ipv4": {"zjbgp": 12.3}}}],
    }
    monkeypatch.setattr("ingest.api.dashboard.read_link_cache", lambda: payload)

    body = APIClient().get("/api/dashboard/?panel=link&group=linechart").json()

    assert body["meta"] == {
        "targets": payload["targets"],
        "window_hours": 3,
        "refreshed_at": payload["refreshed_at"],
        "health": payload["health"],
    }
    row = [item for item in body["result"] if item["group"] == "linechart"][0]
    assert row["name"] == "bandwidth-18:00"
    assert row["list_value"][0]["data"]["ipv4"]["zjbgp"] == 12.3


@pytest.mark.django_db
def test_link_linechart_cache_miss_returns_static_meta_shell(monkeypatch):
    """缓存未生成时仍下发静态 meta 空壳：前端能画出图框，且不含任何伪造数值点。"""
    call_command("import_seed", "links", "--file", str(SEED))
    monkeypatch.setattr("ingest.api.dashboard.read_link_cache", lambda: None)

    body = APIClient().get("/api/dashboard/?group=linechart").json()

    assert body["result"] == []
    meta = body["meta"]
    assert meta["targets"]  # 来自 conf/links.json
    assert meta["refreshed_at"] is None
    assert meta["window_hours"] is None


@pytest.mark.django_db
def test_empty_link_payload_has_no_fabricated_points():
    """空壳只带静态 meta：不造 0 值曲线（全 0 会把 Zabbix 全挂伪装成零流量）。"""
    call_command("import_seed", "links", "--file", str(SEED))
    from ingest.collectors.link_cache import empty_link_payload

    payload = empty_link_payload()

    assert payload["points"] == []
    assert payload["refreshed_at"] is None
    assert {"targets"} <= set(payload)


@pytest.mark.django_db
def test_link_linechart_without_link_config_returns_empty(monkeypatch):
    """数据库没导入过链路配置：不报错，直接返回空 result 与空 meta。"""
    monkeypatch.setattr("ingest.api.dashboard.read_link_cache", lambda: None)

    response = APIClient().get("/api/dashboard/?group=linechart")

    assert response.status_code == 200
    body = response.json()
    assert body["result"] == []
    assert body["meta"] == {"targets": [], "window_hours": None, "refreshed_at": None, "health": None}


@pytest.mark.django_db
def test_lb_panel_counts_production_environment_only():
    """负载均衡面板只统计生产环境：测试环境与默认以外的环境不计入。"""
    from configs.models import AliyunLbListener, AliyunLoadBalancer

    prod_lb = AliyunLoadBalancer.objects.create(account="prod/生产账号", load_balancer_id="lb-prod", environment="prod")
    AliyunLbListener.objects.create(load_balancer=prod_lb, port="443", protocol="HTTPS")
    test_lb = AliyunLoadBalancer.objects.create(account="test/测试账号", load_balancer_id="lb-test", environment="test")
    AliyunLbListener.objects.create(load_balancer=test_lb, port="443", protocol="HTTPS")

    prod_ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name="10.1.1.10#443")
    LoadBalancerService.objects.create(ci=prod_ci, asset_key="10.1.1.10#443", vip="10.1.1.10", port="443", devices=["ltm-a"], environment="prod")
    test_ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name="10.1.1.11#443")
    LoadBalancerService.objects.create(ci=test_ci, asset_key="10.1.1.11#443", vip="10.1.1.11", port="443", devices=["ltm-test"], environment="test")

    body = APIClient().get("/api/dashboard/?panel=lb").json()

    assert body["result"][0]["list_value"][0] == {"cloud_instances": 1, "cloud_listeners": 1, "onprem_services": 1}
