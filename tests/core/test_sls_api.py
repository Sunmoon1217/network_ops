"""SLS 查询接口：登记项只读 + 按 Logstore 查询日志。"""

import pytest
from django.core.exceptions import ImproperlyConfigured
from rest_framework.test import APIClient

from core.models import SlsLogstore, SlsProject, SlsQueryTemplate, User

QUERY_URL = "/api/core/sls/query/"
LOGSTORES_URL = "/api/core/sls-logstores/"


@pytest.fixture
def client(db):
    user = User.objects.create_user(username="_t_sls_api", password="x", role="normal")
    api = APIClient()
    api.force_authenticate(user=user)
    return api


@pytest.fixture
def logstore(db):
    project = SlsProject.objects.create(name="_t_sls_project", account="prod", endpoint="cn-hangzhou.log.aliyuncs.com")
    return SlsLogstore.objects.create(project=project, name="_t_sls_store", description="测试日志库")


def test_registry_lists_logstore_with_project(client, logstore):
    """登记项是只读列表，前端靠 project_name 分组。"""
    SlsQueryTemplate.objects.create(logstore=logstore, name="错误日志", query="level: ERROR", time_range=900)

    resp = client.get(LOGSTORES_URL)

    assert resp.status_code == 200
    item = resp.json()["results"][0]
    assert item["name"] == "_t_sls_store"
    assert item["project_name"] == "_t_sls_project"


def test_query_requires_auth(db, logstore):
    resp = APIClient().post(
        QUERY_URL,
        {"logstore": logstore.pk, "from_time": 1_700_000_000, "to_time": 1_700_003_600},
        format="json",
    )

    assert resp.status_code in (401, 403)


def test_query_uses_registered_project_and_returns_logs(client, logstore, monkeypatch):
    """查询入参补全为登记项上的 Project/账号/endpoint，结果原样透出。"""
    captured = {}

    def fake_query(**kwargs):
        captured.update(kwargs)
        return {
            "logs": [{"time": 1_700_000_100, "contents": {"level": "ERROR", "msg": "boom"}}],
            "total": 1,
            "completed": True,
            "elapsed_ms": 12,
        }

    monkeypatch.setattr("core.api.sls.query_logs", fake_query)
    monkeypatch.setattr(
        "core.api.sls.query_histogram",
        lambda **kwargs: {"buckets": [{"from": 1_700_000_000, "to": 1_700_003_600, "count": 1}], "total": 1, "completed": True},
    )

    resp = client.post(
        QUERY_URL,
        {
            "logstore": logstore.pk,
            "query": "level: ERROR",
            "from_time": 1_700_000_000,
            "to_time": 1_700_003_600,
            "limit": 50,
            "reverse": False,
        },
        format="json",
    )

    assert resp.status_code == 200, resp.content
    assert captured["account"] == "prod"
    assert captured["endpoint"] == "cn-hangzhou.log.aliyuncs.com"
    assert captured["project"] == "_t_sls_project"
    assert captured["logstore"] == "_t_sls_store"
    assert captured["limit"] == 50
    assert captured["reverse"] is False
    body = resp.json()
    assert body["logs"][0]["contents"]["msg"] == "boom"
    assert body["histogram"]["buckets"][0]["count"] == 1
    assert body["logstore"] == {"id": logstore.pk, "name": "_t_sls_store", "project": "_t_sls_project"}


def test_query_rejects_inverted_time_range(client, logstore):
    resp = client.post(
        QUERY_URL,
        {"logstore": logstore.pk, "from_time": 1_700_003_600, "to_time": 1_700_000_000},
        format="json",
    )

    assert resp.status_code == 400
    assert "to_time" in resp.json()


def test_query_accepts_custom_limit(client, logstore, monkeypatch):
    """limit 接受自定义大值（接口不设总条数上限）。"""
    captured = {}

    def fake_query(**kwargs):
        captured.update(kwargs)
        return {"logs": [], "total": 0, "completed": True, "elapsed_ms": 1}

    monkeypatch.setattr("core.api.sls.query_logs", fake_query)
    monkeypatch.setattr("core.api.sls.query_histogram", lambda **kwargs: None)

    resp = client.post(
        QUERY_URL,
        {"logstore": logstore.pk, "from_time": 1_700_000_000, "to_time": 1_700_003_600, "limit": 5000},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    assert captured["limit"] == 5000


def test_query_returns_503_when_aliyun_not_configured(client, logstore, monkeypatch):
    def fail(**kwargs):
        raise ImproperlyConfigured("阿里云未配置")

    monkeypatch.setattr("core.api.sls.query_logs", fail)

    resp = client.post(
        QUERY_URL,
        {"logstore": logstore.pk, "from_time": 1_700_000_000, "to_time": 1_700_003_600},
        format="json",
    )

    assert resp.status_code == 503
    assert "阿里云未配置" in resp.json()["error"]


def test_query_returns_logs_when_histogram_fails(client, logstore, monkeypatch):
    """直方图失败不影响日志查询结果。"""
    monkeypatch.setattr(
        "core.api.sls.query_logs",
        lambda **kwargs: {
            "logs": [{"time": 1_700_000_100, "contents": {"msg": "boom"}}],
            "total": 1,
            "completed": True,
            "elapsed_ms": 12,
        },
    )

    def fail_histogram(**kwargs):
        raise RuntimeError("histogram boom")

    monkeypatch.setattr("core.api.sls.query_histogram", fail_histogram)

    resp = client.post(
        QUERY_URL,
        {"logstore": logstore.pk, "from_time": 1_700_000_000, "to_time": 1_700_003_600},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["logs"][0]["contents"]["msg"] == "boom"
    assert body["histogram"] is None
