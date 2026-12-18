"""运行监控（analysis.monitor.redis / analysis.monitor.celery）：采集口径、降级、API。

不碰真实 Redis / broker：Redis 侧假 client 只实现 info / dbsize；celery 侧假
inspector 只实现 ping / stats / active / reserved / scheduled。两条降级纪律对账：
采集自身不炸（ok=False + error），API 200 如实透传。
"""

import pytest
from rest_framework.authtoken.models import Token as DRFToken
from rest_framework.test import APIClient

from analysis.monitor.celery import collect as celery_collect
from analysis.monitor.redis import collect as redis_collect
from core.models import User

REDIS_API = "/api/analysis/redis-status/"
CELERY_API = "/api/analysis/celery-status/"


class FakeRedis:
    """只实现 monitor.redis 用到的命令（info / dbsize）；抛 Exception 模拟不可达。"""

    def __init__(self, *, info=None, dbsize=0):
        self._info = info or {}
        self._dbsize = dbsize

    def info(self):
        if isinstance(self._info, Exception):
            raise self._info
        return self._info

    def dbsize(self):
        return self._dbsize


class FakeInspector:
    """只实现 monitor.celery 用到的 inspect 方法；返回 None 模拟无 worker 应答。"""

    def __init__(self, *, ping=None, stats=None, active=None, reserved=None, scheduled=None):
        self._ping = ping
        self._stats = stats
        self._active = active
        self._reserved = reserved
        self._scheduled = scheduled

    def ping(self):
        return self._ping

    def stats(self):
        return self._stats

    def active(self):
        return self._active

    def reserved(self):
        return self._reserved

    def scheduled(self):
        return self._scheduled


class FakeClock:
    """替代 task_clock：不连 Redis，按 task_id 返回预置的三个时间点与最近完成列表。"""

    def __init__(self, times=None, completed=None):
        self._times = times or {}
        self._completed = completed or []

    def read_many(self, task_ids):
        return {task_id: self._times[task_id] for task_id in task_ids if task_id in self._times}

    def recent(self):
        return self._completed


def _redis_info(**overrides) -> dict:
    info = {
        "redis_version": "7.2.4",
        "redis_mode": "standalone",
        "uptime_in_seconds": 86400,
        "used_memory": 50_000_000,
        "used_memory_human": "47.68M",
        "used_memory_peak_human": "60.12M",
        "used_memory_rss_human": "52.00M",
        "mem_fragmentation_ratio": 1.09,
        "maxmemory": 100_000_000,
        "maxmemory_human": "95.37M",
        "connected_clients": 12,
        "blocked_clients": 1,
        "maxclients": 10000,
        "instantaneous_ops_per_sec": 230,
        "total_commands_processed": 1_234_567,
        "keyspace_hits": 90,
        "keyspace_misses": 10,
        "evicted_keys": 0,
        "expired_keys": 300,
        "db0": {"keys": 1200, "expires": 30},
    }
    info.update(overrides)
    return info


# Redis：采集口径


def test_redis_collect_healthy_shape():
    stats = redis_collect(client=FakeRedis(info=_redis_info(), dbsize=1200))
    assert stats["redis_ok"] is True
    assert stats["server"]["version"] == "7.2.4"
    assert stats["memory"]["used_ratio"] == 0.5  # 50M/100M
    assert stats["clients"] == {"connected": 12, "blocked": 1, "maxclients": 10000}
    assert stats["stats"]["hit_rate"] == 0.9  # 90/(90+10)
    assert stats["keyspace"]["total_keys"] == 1200
    assert stats["keyspace"]["dbsize"] == 1200


def test_redis_maxmemory_zero_gives_null_ratio():
    """maxmemory=0（不限制）时使用率是 null 而不是 0——「不限」不是「空」。"""
    stats = redis_collect(client=FakeRedis(info=_redis_info(maxmemory=0)))
    assert stats["memory"]["used_ratio"] is None


def test_redis_zero_traffic_gives_null_hit_rate():
    """hits/misses 皆 0（没跑过读）时命中率 null 而不是 0。"""
    stats = redis_collect(client=FakeRedis(info=_redis_info(keyspace_hits=0, keyspace_misses=0)))
    assert stats["stats"]["hit_rate"] is None


def test_redis_unreachable_degrades_not_crashes():
    stats = redis_collect(client=FakeRedis(info=ConnectionError("redis down")))
    assert stats["redis_ok"] is False
    assert "redis down" in stats["error"]


def test_redis_keyspace_sums_multiple_dbs():
    info = _redis_info()
    del info["db0"]
    info["db0"] = {"keys": 100, "expires": 5}
    info["db1"] = {"keys": 200, "expires": 0}
    stats = redis_collect(client=FakeRedis(info=info, dbsize=300))
    assert stats["keyspace"]["total_keys"] == 300
    assert stats["keyspace"]["dbs"] == {"db0": {"keys": 100, "expires": 5}, "db1": {"keys": 200, "expires": 0}}


# Celery：采集口径


def test_celery_collect_healthy_shape():
    inspector = FakeInspector(
        ping={"celery@worker1": {"ok": "pong"}},
        stats={"celery@worker1": {"pool": {"max-concurrency": 2}, "total": {"ingest.tasks.x": 10, "ingest.tasks.y": 5}}},
        active={
            "celery@worker1": [
                {"id": "t1", "name": "ingest.tasks.x", "args": "[1]", "kwargs": "{}", "hostname": "celery@worker1", "time_start": 100.0},
            ]
        },
        reserved={"celery@worker1": [{"id": "t2", "name": "ingest.tasks.y", "args": "[]", "kwargs": "{}"}]},
        scheduled={"celery@worker1": [{"eta": "2026-01-01T00:00:00", "request": {"id": "t3", "name": "ingest.tasks.z"}}]},
    )
    clock = FakeClock(
        times={
            "t1": {"submitted": 90.0, "started": 100.0, "finished": None, "state": "", "worker": "celery@worker1"},
            "t2": {"submitted": 80.0, "started": None, "finished": None, "state": "", "worker": ""},
            "t3": {"submitted": 70.0, "started": None, "finished": None, "state": "", "worker": ""},
        },
        completed=[{"id": "t0", "name": "x", "state": "SUCCESS", "submitted": 1.0, "started": 2.0, "finished": 3.0}],
    )
    stats = celery_collect(inspector=inspector, clock=clock)
    assert stats["ok"] is True
    assert stats["workers"] == [{"name": "celery@worker1", "concurrency": 2, "processed": 15, "status": "online"}]
    assert stats["active"][0]["id"] == "t1"
    assert stats["active"][0]["worker"] == "celery@worker1"
    assert stats["active"][0]["submitted"] == 90.0
    assert stats["active"][0]["started"] == 100.0  # inspect 的 time_start 优先
    assert stats["reserved"][0]["id"] == "t2"
    assert stats["reserved"][0]["submitted"] == 80.0
    assert stats["scheduled"][0]["id"] == "t3"
    assert stats["scheduled"][0]["eta"] == "2026-01-01T00:00:00"
    assert stats["completed"][0]["state"] == "SUCCESS"


def test_celery_inspect_calls_after_ping_pass_limit(monkeypatch):
    """回归：ping 后的 inspect 必须带 limit=len(ping)——没有 limit 时 kombu 收包循环
    会把 timeout 等满才返回，5 个方法 × timeout 曾撞穿前端 axios 超时（接口不可达）。"""
    calls = []

    def fake_inspect(timeout, limit=None):
        calls.append(limit)
        return FakeInspector(
            ping={"w1": {"ok": "pong"}, "w2": {"ok": "pong"}},
            stats={"w1": {"pool": {"max-concurrency": 1}, "total": {}}, "w2": {"pool": {"max-concurrency": 1}, "total": {}}},
        )

    monkeypatch.setattr("analysis.monitor.celery.celery_app.control.inspect", fake_inspect)
    stats = celery_collect(clock=FakeClock())
    assert stats["ok"] is True
    assert calls[0] is None  # 第一次只做 ping（问 worker 数）
    assert all(limit == 2 for limit in calls[1:])  # 后续调用收满 2 个应答立即返回


def test_celery_no_worker_is_degraded_not_crash():
    stats = celery_collect(inspector=FakeInspector(ping=None), clock=FakeClock())
    assert stats["ok"] is False
    assert "没有 worker 应答" in stats["error"]
    assert stats["workers"] == []


def test_celery_long_args_are_clipped():
    inspector = FakeInspector(
        ping={"w": {"ok": "pong"}},
        active={"w": [{"id": "t1", "name": "x", "args": "a" * 500, "kwargs": "{}"}]},
    )
    stats = celery_collect(inspector=inspector, clock=FakeClock())
    assert len(stats["active"][0]["args"]) == 201  # 200 + 省略号
    assert stats["active"][0]["args"].endswith("…")


def test_celery_partial_inspect_failure_degrades_gracefully():
    """一段 inspect 挂掉不影响其余段；整体 ok 仍为 True（worker 还应答）。"""

    class Flaky(FakeInspector):
        def active(self):
            raise ConnectionError("boom")

    inspector = Flaky(ping={"w": {"ok": "pong"}}, stats={"w": {"pool": {"max-concurrency": 1}, "total": {}}})
    stats = celery_collect(inspector=inspector, clock=FakeClock())
    assert stats["ok"] is True  # worker 应答了，只是 active 拿不到
    assert stats["active"] == []
    assert stats["workers"][0]["name"] == "w"


# 任务时间点埋点：提交 / 领取 / 完成
class FakePipeline:
    """在 execute 前立即落到 dict：只覆盖 task_clock 用到的命令。"""

    def __init__(self, client):
        self._c = client

    def hsetnx(self, name, key, value):
        self._c.hashes.setdefault(name, {}).setdefault(key, value)
        return self

    def hset(self, name, key=None, value=None, mapping=None, items=None):
        target = self._c.hashes.setdefault(name, {})
        if mapping:
            target.update(mapping)
        if key is not None:
            target[key] = value
        return self

    def expire(self, key, ttl):
        return self

    def lpush(self, key, value):
        self._c.lists.setdefault(key, []).insert(0, value)
        return self

    def ltrim(self, key, start, end):
        if key in self._c.lists:
            self._c.lists[key] = self._c.lists[key][start : end + 1]
        return self

    def execute(self):
        return []


class FakeClockRedis:
    def __init__(self):
        self.hashes = {}
        self.lists = {}

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def pipeline(self):
        return FakePipeline(self)

    def lrange(self, key, start, end):
        return list(self.lists.get(key, []))[start : end + 1]


def test_task_clock_records_three_timestamps(monkeypatch):
    from analysis.monitor import task_clock

    fake = FakeClockRedis()
    monkeypatch.setattr(task_clock, "_client", lambda: fake)
    monkeypatch.setattr(task_clock.time, "time", lambda: 1000.0)

    task_clock.record_submitted("t1", "ingest.x")
    task_clock.record_started("t1", "ingest.x", "celery@w1")
    monkeypatch.setattr(task_clock.time, "time", lambda: 1060.0)
    task_clock.record_finished("t1", "ingest.x", "celery@w1", "SUCCESS")

    meta = fake.hgetall(task_clock._key("t1"))
    assert meta["submitted"] == 1000.0
    assert meta["started"] == 1000.0
    assert meta["finished"] == 1060.0
    assert meta["state"] == "SUCCESS"

    recent = task_clock.recent()
    assert recent[0]["id"] == "t1"
    assert recent[0]["started"] == 1000.0
    assert recent[0]["finished"] == 1060.0


# API


@pytest.fixture
def api_client(db):
    user = User.objects.create_user(username="_t_runtime_monitor", password="pw-runtime-1")
    token = DRFToken.objects.create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


@pytest.mark.django_db
def test_redis_status_api_returns_collect_shape(api_client, monkeypatch):
    monkeypatch.setattr("analysis.monitor.redis.get_redis", lambda: FakeRedis(info=_redis_info(), dbsize=1200))
    resp = api_client.get(REDIS_API)
    assert resp.status_code == 200
    body = resp.json()
    assert body["redis_ok"] is True
    assert body["memory"]["used_ratio"] == 0.5


@pytest.mark.django_db
def test_celery_status_api_returns_collect_shape(api_client, monkeypatch):
    monkeypatch.setattr("analysis.monitor.celery.task_clock", FakeClock())
    monkeypatch.setattr(
        "analysis.monitor.celery.celery_app.control.inspect",
        lambda timeout, limit=None: FakeInspector(ping={"w": {"ok": "pong"}}, stats={"w": {"pool": {"max-concurrency": 2}, "total": {}}}),
    )
    resp = api_client.get(CELERY_API)
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["workers"][0]["concurrency"] == 2


@pytest.mark.django_db
def test_monitor_apis_require_auth(monkeypatch):
    monkeypatch.setattr("analysis.monitor.redis.get_redis", lambda: FakeRedis(info=_redis_info()))
    monkeypatch.setattr("analysis.monitor.celery.celery_app.control.inspect", lambda timeout: FakeInspector(ping=None))
    assert APIClient().get(REDIS_API).status_code == 401
    assert APIClient().get(CELERY_API).status_code == 401


@pytest.mark.django_db
def test_monitor_apis_surface_outage_without_500(api_client, monkeypatch):
    """Redis / broker 都挂时 API 照样 200（ok=False 如实上报），监控自身不炸。"""
    monkeypatch.setattr("analysis.monitor.redis.get_redis", lambda: FakeRedis(info=ConnectionError("redis down")))
    monkeypatch.setattr("analysis.monitor.celery.celery_app.control.inspect", lambda timeout, limit=None: FakeInspector(ping=None))
    assert api_client.get(REDIS_API).json()["redis_ok"] is False
    assert api_client.get(CELERY_API).json()["ok"] is False
