"""Grafana 代理接口：实例清单 + dashboard / 面板选项拉取。"""

import pytest
from rest_framework.test import APIClient

from core.integrations import grafana as grafana_client
from core.models import IntegrationConfig, IntegrationCredential, User

INSTANCES_URL = "/api/core/grafana/instances/"
DASHBOARDS_URL = "/api/core/grafana/dashboards/"
PANELS_URL = "/api/core/grafana/panels/"


@pytest.fixture
def client(db):
    user = User.objects.create_user(username="_t_grafana_api", password="x", role="normal")
    api = APIClient()
    api.force_authenticate(user=user)
    return api


@pytest.fixture
def grafana_row(db):
    row = IntegrationConfig.objects.create(system="grafana", instance="default", base_url="http://grafana.local:3000")
    IntegrationCredential.objects.create(config=row, name="只读", auth_type="token", token="gsec_token", is_default=True)
    return row


def test_instances_requires_auth(db):
    assert APIClient().get(INSTANCES_URL).status_code in (401, 403)


def test_instances_lists_enabled_only(client, grafana_row, db):
    """未启用 / 未配地址的实例不下发，前端只拿可直接嵌入的实例。"""
    IntegrationConfig.objects.create(system="grafana", instance="disabled", base_url="http://x", enabled=False)
    IntegrationConfig.objects.create(system="dify", instance="default", base_url="http://dify.local")

    resp = client.get(INSTANCES_URL)

    assert resp.status_code == 200
    items = resp.json()
    assert [i["instance"] for i in items] == ["default"]
    assert items[0]["base_url"] == "http://grafana.local:3000"


def test_dashboards_requires_instance(client, grafana_row):
    assert client.get(DASHBOARDS_URL).status_code == 400


def test_dashboards_unconfigured_returns_503(client, db):
    resp = client.get(DASHBOARDS_URL, {"instance": "missing"})

    assert resp.status_code == 503


def test_dashboards_proxies_grafana(client, grafana_row, monkeypatch):
    def fake_list_dashboards(cfg):
        assert cfg["base_url"] == "http://grafana.local:3000"
        assert cfg["token"] == "gsec_token"
        return [{"uid": "ad86r9v", "title": "Zabbix Server"}]

    monkeypatch.setattr(grafana_client, "list_dashboards", fake_list_dashboards)

    resp = client.get(DASHBOARDS_URL, {"instance": "default"})

    assert resp.status_code == 200, resp.content
    assert resp.json() == [{"uid": "ad86r9v", "title": "Zabbix Server"}]


def test_dashboards_grafana_down_returns_502(client, grafana_row, monkeypatch):
    def broken(cfg):
        raise grafana_client.GrafanaError("Grafana 请求失败：超时")

    monkeypatch.setattr(grafana_client, "list_dashboards", broken)

    resp = client.get(DASHBOARDS_URL, {"instance": "default"})

    assert resp.status_code == 502


def test_panels_requires_params(client, grafana_row):
    assert client.get(PANELS_URL, {"instance": "default"}).status_code == 400
    assert client.get(PANELS_URL, {"dashboard": "ad86r9v"}).status_code == 400


def test_get_dashboard_panels_flattens_rows(monkeypatch):
    """旧版 row 容器里的嵌套面板要拍平，与现代扁平结构混合出现时都收齐。"""

    def fake_get(cfg, path, params=None):
        assert path == "/api/dashboards/uid/ad86r9v"
        return {
            "dashboard": {
                "panels": [
                    {"id": 1, "title": "CPU", "type": "timeseries"},
                    {"id": 2, "title": "行", "type": "row", "panels": [{"id": 3, "title": "内存", "type": "gauge"}]},
                ]
            }
        }

    monkeypatch.setattr(grafana_client, "_get", fake_get)
    cfg = {"base_url": "http://grafana.local:3000", "token": "t", "timeout": 5}

    panels = grafana_client.get_dashboard_panels(cfg, "ad86r9v")

    assert panels == [
        {"id": 1, "title": "CPU", "type": "timeseries"},
        {"id": 3, "title": "内存", "type": "gauge"},
    ]


def test_panels_proxies_grafana(client, grafana_row, monkeypatch):
    def fake_panels(cfg, uid):
        assert uid == "ad86r9v"
        return [{"id": 1, "title": "CPU", "type": "timeseries"}]

    monkeypatch.setattr(grafana_client, "get_dashboard_panels", fake_panels)

    resp = client.get(PANELS_URL, {"instance": "default", "dashboard": "ad86r9v"})

    assert resp.status_code == 200, resp.content
    assert resp.json() == [{"id": 1, "title": "CPU", "type": "timeseries"}]
