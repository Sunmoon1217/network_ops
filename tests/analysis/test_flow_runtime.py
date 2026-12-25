"""设备锁（analysis.flow_runtime.device_lock）：同一设备互斥与后台续期。"""

import time

from analysis import flow_runtime


class _FakeLock:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.extends: list[tuple[float, bool]] = []
        self.released = False

    def acquire(self, blocking=True):
        return blocking is False

    def extend(self, timeout, replace_ttl=False):
        self.extends.append((timeout, replace_ttl))

    def release(self):
        self.released = True


class _FakeRedis:
    def __init__(self):
        self.lock_obj = None
        self.kwargs = {}

    def lock(self, name, **kwargs):
        self.kwargs = kwargs
        self.lock_obj = _FakeLock(**kwargs)
        return self.lock_obj


def test_lock_allows_cross_thread_renewal(monkeypatch):
    """token 不能存 thread_local：后台续期线程要能读到 acquire 写的 token。"""
    fake = _FakeRedis()
    monkeypatch.setattr(flow_runtime, "get_redis", lambda: fake)
    monkeypatch.setattr(flow_runtime, "DEVICE_LOCK_RENEW_INTERVAL", 0.05)

    with flow_runtime.device_lock(7, timeout=0.2) as acquired:
        assert acquired is True
        time.sleep(0.12)
        assert fake.lock_obj.extends, "持锁期间应由后台线程续期"
        assert fake.kwargs.get("thread_local") is False

    assert fake.lock_obj.released is True


def test_lock_not_acquired_has_no_renewal(monkeypatch):
    class _BusyLock(_FakeLock):
        def acquire(self, blocking=True):
            return False

    class _BusyRedis:
        def lock(self, name, **kwargs):
            self.lock_obj = _BusyLock(**kwargs)
            return self.lock_obj

    fake = _BusyRedis()
    monkeypatch.setattr(flow_runtime, "get_redis", lambda: fake)

    with flow_runtime.device_lock(7) as acquired:
        assert acquired is False

    assert fake.lock_obj.released is False
