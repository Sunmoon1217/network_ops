"""周期任务目录接口：只读列表 + 开关（写 ``PeriodicTask.enabled``）。

开关语义与 admin 一致：链内任务没有开关；开关用 ``update()`` 落库，
beat 下一轮 tick 才生效（不触发 change 信号）。
"""

import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from core.models import User

URL = "/api/core/schedule-tasks/"

pytestmark = pytest.mark.django_db


@pytest.fixture
def client(db):
    """开关是写操作，用操作员身份。"""
    user = User.objects.create_user(username="_t_schedule_api", password="x", role="operator")
    api = APIClient()
    api.force_authenticate(user=user)
    call_command("seed_periodic_tasks")
    return api


def _rows(resp):
    """列表响应是分页 dict，取 results。"""
    return resp.json()["results"]


def _row(rows, name):
    return next(r for r in rows if r["name"] == name)


@pytest.mark.django_db
def test_requires_auth():
    assert APIClient().get(URL).status_code in (401, 403)


def test_list_exposes_schedule_state(client):
    """列表带分组 / 周期 / 开关 / 执行台账；链内任务 enabled 恒 null。"""
    resp = client.get(URL)
    assert resp.status_code == 200
    rows = _rows(resp)

    collect = _row(rows, "dashboard-collect-zabbix")
    assert collect["display_name"] == "大屏采集（Zabbix 设备状态）"
    assert collect["group_display"] == "大屏供数"
    assert collect["kind_display"] == "周期调度"
    assert collect["schedule_display"] == "每 180 秒"
    assert collect["enabled"] is True
    assert collect["last_run_at"] is None  # 测试环境 beat 没跑过
    assert collect["total_run_count"] == 0

    chain = _row(rows, "analysis.write_dashboard")
    assert chain["kind"] == "chain"
    assert chain["enabled"] is None
    assert chain["schedule_display"] == ""


def test_toggle_flips_periodic_task(client):
    """开关动作写 ``PeriodicTask.enabled``，目录行实时反映新状态。"""
    rows = _rows(client.get(URL))
    entry_id = _row(rows, "dashboard-collect-zabbix")["id"]

    resp = client.post(f"{URL}{entry_id}/toggle/")
    assert resp.status_code == 200
    assert resp.json()["enabled"] is False

    resp = client.post(f"{URL}{entry_id}/toggle/")
    assert resp.status_code == 200
    assert resp.json()["enabled"] is True


def test_toggle_rejects_chain_entry(client):
    """链内触发的条目没有调度开关。"""
    rows = _rows(client.get(URL))
    chain_id = _row(rows, "analysis.write_dashboard")["id"]

    resp = client.post(f"{URL}{chain_id}/toggle/")
    assert resp.status_code == 400
