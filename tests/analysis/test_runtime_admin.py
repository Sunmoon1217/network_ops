"""admin「运行监控」页：changelist 位置渲染三个采集模块的快照。

不碰真实 Redis / broker：三个 ``collect`` 换成固定快照；重点对账
权限（匿名跳登录、无权限 staff 403）、面板渲染与告警展示。
"""

from types import SimpleNamespace

import pytest
from django.test import Client
from django.urls import reverse

from core.models import User

URL = "admin:analysis_runtimemonitor_changelist"

QUEUE_STATS = {
    "checked_at": 1000.0,
    "redis_ok": True,
    "error": None,
    "queues": {"access_flow": 0, "celery": 3},
    "unacked": 1,
    "stream": {"xlen": 10, "lag": 2, "pending": 1, "consumers": 1, "top_pending": []},
    "heartbeat_age": 12.0,
    "alerts": [],
}
REDIS_STATS = {
    "checked_at": 1000.0,
    "redis_ok": True,
    "error": None,
    "server": {"version": "7.2.4", "mode": "standalone", "uptime_seconds": 86400},
    "memory": {
        "used_human": "47.68M",
        "peak_human": "60.12M",
        "rss_human": "52.00M",
        "fragmentation": 1.09,
        "maxmemory_human": "95.37M",
        "used_ratio": 0.5,
    },
    "clients": {"connected": 12, "blocked": 1, "maxclients": 10000},
    "stats": {"ops_per_sec": 230, "total_commands": 100, "hits": 90, "misses": 10, "hit_rate": 0.9, "evicted_keys": 0, "expired_keys": 5},
    "keyspace": {"dbs": {"db0": {"keys": 10, "expires": 1}}, "total_keys": 10, "dbsize": 10},
}
CELERY_STATS = {
    "checked_at": 1000.0,
    "ok": True,
    "error": None,
    "workers": [{"name": "celery@w1", "concurrency": 2, "processed": 5, "status": "online"}],
    "active": [{"id": "t1", "name": "ingest.x", "args": "[1]", "kwargs": "{}", "worker": "celery@w1", "started": 1000.0, "runtime": 1.5, "submitted": 999.0}],
    "reserved": [{"id": "t2", "name": "ingest.y", "args": "[]", "kwargs": "{}", "worker": "celery@w1", "submitted": 998.0}],
    "scheduled": [],
    "completed": [{"id": "t0", "name": "ingest.z", "worker": "celery@w1", "state": "SUCCESS", "submitted": 900.0, "started": 901.0, "finished": 902.0}],
}


@pytest.fixture(autouse=True)
def fake_collects(monkeypatch):
    """三个 collect 换成固定快照（admin 视图无参调用）。

    只替换 ``analysis.admin`` 命名空间里的模块引用，不动 ``analysis.monitor.*``
    的模块属性——admin 请求会触发根 URLconf 导入 ``analysis.api.runtime``，它
    ``from ... import collect`` 按引用绑定，全局 patch 会把假函数永久泄漏给它。
    """
    monkeypatch.setattr("analysis.admin.monitor_queue", SimpleNamespace(collect=lambda *a, **k: dict(QUEUE_STATS)))
    monkeypatch.setattr("analysis.admin.monitor_redis", SimpleNamespace(collect=lambda *a, **k: dict(REDIS_STATS)))
    monkeypatch.setattr("analysis.admin.monitor_celery", SimpleNamespace(collect=lambda *a, **k: dict(CELERY_STATS)))


@pytest.mark.django_db
def test_page_renders_all_panels(admin_client):
    resp = admin_client.get(reverse(URL))
    assert resp.status_code == 200
    body = resp.content.decode()
    # 三个面板的关键内容 + 侧栏入口的模型名
    for fragment in ("运行监控", "access_flow", "unacked", "7.2.4", "celery@w1", "执行中", "最近完成"):
        assert fragment in body


@pytest.mark.django_db
def test_page_renders_alerts(admin_client, monkeypatch):
    alerts = [{"level": "critical", "code": "heartbeat_missing", "message": "访问流消费者心跳缺失"}]
    monkeypatch.setattr("analysis.admin.monitor_queue", SimpleNamespace(collect=lambda *a, **k: {**QUEUE_STATS, "alerts": alerts}))
    resp = admin_client.get(reverse(URL))
    assert resp.status_code == 200
    assert "访问流消费者心跳缺失" in resp.content.decode()


@pytest.mark.django_db
def test_degraded_panels_render_error_not_crash(admin_client, monkeypatch):
    """Redis / broker 都挂时页面照常渲染（error 展示，监控自身不炸）。"""
    monkeypatch.setattr("analysis.admin.monitor_queue", SimpleNamespace(collect=lambda *a, **k: {**QUEUE_STATS, "redis_ok": False, "error": "redis down"}))
    monkeypatch.setattr("analysis.admin.monitor_redis", SimpleNamespace(collect=lambda *a, **k: {**REDIS_STATS, "redis_ok": False, "error": "redis down"}))
    monkeypatch.setattr("analysis.admin.monitor_celery", SimpleNamespace(collect=lambda *a, **k: {**CELERY_STATS, "ok": False, "error": "没有 worker 应答"}))
    resp = admin_client.get(reverse(URL))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "redis down" in body
    assert "没有 worker 应答" in body


@pytest.mark.django_db
def test_anonymous_redirects_to_login():
    resp = Client().get(reverse(URL))
    assert resp.status_code == 302
    assert "/login" in resp.url


@pytest.mark.django_db
def test_staff_without_permission_gets_403():
    """is_staff 但未授予模型权限：admin 框架拒绝（不会静默绕过权限看运行数据）。"""
    User.objects.create_user(username="_t_no_perm", password="pw-1", is_staff=True)
    client = Client()
    client.login(username="_t_no_perm", password="pw-1")
    resp = client.get(reverse(URL))
    assert resp.status_code == 403
