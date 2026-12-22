"""阿里云 SLS 日志查询：SDK 装配、分页累积与结果组装。

出站不触网：``_config`` 与 ``LogClient`` 都替换为记录用的假对象，``GetLogsRequest`` 用真实类。
"""

import pytest

from core.integrations.aliyun.sls import MAX_LIMIT, MAX_TOTAL_LIMIT, query_logs


class _FakeLogItem:
    """替身日志条目：只暴露接口层会用到的方法。"""

    def __init__(self, time: int, contents: dict[str, str]):
        self._time = time
        self._contents = contents

    def get_time(self) -> int:
        return self._time

    def get_contents(self) -> dict[str, str]:
        return self._contents


class _FakeResponse:
    """替身 GetLogsResponse。"""

    def __init__(self, items: list[_FakeLogItem], total: int):
        self._items = items
        self._total = total

    def get_logs(self) -> list[_FakeLogItem]:
        return self._items

    def get_count(self) -> int:
        return self._total

    def is_completed(self) -> bool:
        return True

    def get_elapsed_mills(self) -> int:
        return 12


class _FakeLogClient:
    """替身 LogClient：按 offset/line 模拟分页，记录全部请求，不发网络请求。"""

    instances: list["_FakeLogClient"] = []
    total = 1

    def __init__(self, endpoint, access_key_id, access_key_secret):
        self.endpoint = endpoint
        self.access_key_id = access_key_id
        self.access_key_secret = access_key_secret
        self.requests: list = []
        _FakeLogClient.instances.append(self)

    def get_logs(self, request):
        self.requests.append(request)
        offset = request.get_offset()
        line = request.get_line()
        count = max(min(line, self.total - offset), 0)
        items = [_FakeLogItem(1_700_000_100 + offset + i, {"level": "ERROR", "msg": f"boom-{offset + i}"}) for i in range(count)]
        return _FakeResponse(items, self.total)


@pytest.fixture
def fake_config(monkeypatch):
    """扁平配置结构（与 ``core.integrations.aliyun.client._config`` 的返回一致）与假 client。"""
    _FakeLogClient.instances.clear()
    _FakeLogClient.total = 1
    monkeypatch.setattr(
        "core.integrations.aliyun.sls._config",
        lambda account: {
            "account": f"{account}/default",
            "access_key_id": "ak-test",
            "access_key_secret": "sk-test",
            "region": "cn-hangzhou",
            "endpoints": {},
            "timeout": 30,
        },
    )
    monkeypatch.setattr("core.integrations.aliyun.sls.LogClient", _FakeLogClient)
    return _FakeLogClient.instances


def test_query_logs_uses_flat_config_and_returns_logs(fake_config):
    """AK/SK 从扁平配置取，endpoint 按 region 推导，结果原样组装。"""
    result = query_logs(
        account="prod",
        endpoint="",
        project="_t_sls_project",
        logstore="_t_sls_store",
        from_time=1_700_000_000,
        to_time=1_700_003_600,
        query="",
        limit=50,
        topic="",
        reverse=False,
    )

    client = fake_config[0]
    assert client.endpoint == "cn-hangzhou.log.aliyuncs.com"
    assert client.access_key_id == "ak-test"
    assert client.access_key_secret == "sk-test"
    request = client.requests[0]
    assert request.get_project() == "_t_sls_project"
    assert request.get_logstore() == "_t_sls_store"
    assert request.get_from() == 1_700_000_000
    assert request.get_to() == 1_700_003_600
    assert request.get_query() == "*"
    assert request.get_topic() == ""
    assert request.get_line() == 50
    assert request.get_offset() == 0
    assert request.get_reverse() is False
    assert result == {
        "logs": [{"time": 1_700_000_100, "contents": {"level": "ERROR", "msg": "boom-0"}}],
        "total": 1,
        "completed": True,
        "elapsed_ms": 12,
    }


def test_query_logs_paginates_when_limit_exceeds_batch(fake_config):
    """limit 超过单批上限时按 offset 翻页；命中数大于 limit 时 completed 为 False。"""
    _FakeLogClient.total = 300

    result = query_logs(
        account="prod",
        endpoint="",
        project="_t_sls_project",
        logstore="_t_sls_store",
        from_time=1_700_000_000,
        to_time=1_700_003_600,
        limit=250,
    )

    client = fake_config[0]
    assert [(r.get_offset(), r.get_line()) for r in client.requests] == [(0, 100), (100, 100), (200, 50)]
    assert len(result["logs"]) == 250
    assert result["logs"][-1]["contents"]["msg"] == "boom-249"
    assert result["total"] == 300
    assert result["completed"] is False
    assert result["elapsed_ms"] == 36


def test_query_logs_stops_when_all_hits_returned(fake_config):
    """命中数少于 limit 时取完即停，completed 为 True。"""
    _FakeLogClient.total = 150

    result = query_logs(
        account="prod",
        endpoint="",
        project="_t_sls_project",
        logstore="_t_sls_store",
        from_time=1_700_000_000,
        to_time=1_700_003_600,
        limit=500,
    )

    client = fake_config[0]
    assert [(r.get_offset(), r.get_line()) for r in client.requests] == [(0, 100), (100, 100)]
    assert len(result["logs"]) == 150
    assert result["total"] == 150
    assert result["completed"] is True


def test_query_logs_prefers_endpoint_override_and_clamps_limit(fake_config):
    """显式 endpoint 优先；limit 被裁到总上限，按单批上限分批。"""
    _FakeLogClient.total = MAX_TOTAL_LIMIT * 10

    result = query_logs(
        account="prod",
        endpoint="cn-shanghai.log.aliyuncs.com",
        project="_t_sls_project",
        logstore="_t_sls_store",
        from_time=1_700_000_000,
        to_time=1_700_003_600,
        limit=MAX_TOTAL_LIMIT * 10,
    )

    client = fake_config[0]
    assert client.endpoint == "cn-shanghai.log.aliyuncs.com"
    assert [r.get_offset() for r in client.requests] == list(range(0, MAX_TOTAL_LIMIT, MAX_LIMIT))
    assert all(r.get_line() == MAX_LIMIT for r in client.requests)
    assert result["logs"][0]["contents"]["msg"] == "boom-0"
    assert len(result["logs"]) == MAX_TOTAL_LIMIT
    assert result["total"] == MAX_TOTAL_LIMIT * 10
    assert result["completed"] is False
    assert client.requests[0].get_reverse() is True
