"""告警 webhook 接收端：免认证 POST 入库、来源由 URL 段区分、未知来源 404。"""

from datetime import datetime

import pytest
from django.utils.timezone import get_fixed_timezone

from analysis.models import Alarm

WEBHOOK_URL = "/api/analysis/alarms/webhook/{}/"


@pytest.mark.django_db
def test_webhook_accepts_push_without_auth(client):
    """推送方不持平台会话：匿名 POST 直接入库并返回 201。"""
    resp = client.post(
        WEBHOOK_URL.format("sls"),
        {"title": "日志错误率告警", "level": "P2", "ip": "10.0.0.1", "time": "2026-12-03T10:00:00+08:00", "extra": {"k": "v"}},
        content_type="application/json",
    )
    assert resp.status_code == 201
    alarm = Alarm.objects.get(pk=resp.json()["id"])
    assert alarm.source == "sls"
    assert alarm.subject == "日志错误率告警"
    assert alarm.severity == "P2"
    assert alarm.target == "10.0.0.1"
    assert alarm.occurred_at == datetime(2026, 12, 3, 10, 0, tzinfo=get_fixed_timezone(480))
    assert alarm.payload["extra"] == {"k": "v"}


@pytest.mark.django_db
def test_webhook_supports_cloudmonitor_and_defaults(client):
    """云监控来源可入；报文缺字段时归一列留空、occurred_at 为空。"""
    resp = client.post(WEBHOOK_URL.format("cloudmonitor"), {"foo": "bar"}, content_type="application/json")
    assert resp.status_code == 201
    alarm = Alarm.objects.get(pk=resp.json()["id"])
    assert alarm.source == "cloudmonitor"
    assert alarm.subject == ""
    assert alarm.severity == ""
    assert alarm.target == ""
    assert alarm.occurred_at is None
    assert alarm.payload == {"foo": "bar"}


@pytest.mark.django_db
def test_webhook_rejects_unknown_source(client):
    resp = client.post(WEBHOOK_URL.format("zabbix"), {"a": 1}, content_type="application/json")
    assert resp.status_code == 404
    assert not Alarm.objects.exists()


@pytest.mark.django_db
def test_webhook_tolerates_non_dict_payload(client):
    """非 dict 报文（数组 / 纯文本）也落库：payload 保空 dict，原文不丢。"""
    resp = client.post(WEBHOOK_URL.format("sls"), "[1, 2]", content_type="application/json")
    assert resp.status_code == 201
    alarm = Alarm.objects.get(pk=resp.json()["id"])
    assert alarm.payload == {}
