"""阿里云 SLS 日志查询：SDK 装配与结果组装。

出站不触网：``_config`` 与 ``LogClient`` 都替换为记录用的假对象，``GetLogsRequest`` 用真实类。
"""

import pytest

from core.integrations.aliyun.sls import MAX_LIMIT, query_logs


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

    def get_logs(self) -> list[_FakeLogItem]:
        return [_FakeLogItem(1_700_000_100, {"level": "ERROR", "msg": "boom"})]

    def get_count(self) -> int:
        return 1

    def is_completed(self) -> bool:
        return True

    def get_elapsed_mills(self) -> int:
        return 12


class _FakeLogClient:
    """替身 LogClient：记下构造参数与请求，不发网络请求。"""

    instances: list["_FakeLogClient"] = []

    def __init__(self, endpoint, access_key_id, access_key_secret):
        self.endpoint = endpoint
        self.access_key_id = access_key_id
        self.access_key_secret = access_key_secret
        self.request = None
        _FakeLogClient.instances.append(self)

    def get_logs(self, request):
        self.request = request
        return _FakeResponse()


@pytest.fixture
def fake_config(monkeypatch):
    """扁平配置结构（与 ``core.integrations.aliyun.client._config`` 的返回一致）与假 client。"""
    _FakeLogClient.instances.clear()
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
    request = client.request
    assert request.get_project() == "_t_sls_project"
    assert request.get_logstore() == "_t_sls_store"
    assert request.get_from() == 1_700_000_000
    assert request.get_to() == 1_700_003_600
    assert request.get_query() == "*"
    assert request.get_topic() == ""
    assert request.get_line() == 50
    assert request.get_reverse() is False
    assert result == {
        "logs": [{"time": 1_700_000_100, "contents": {"level": "ERROR", "msg": "boom"}}],
        "total": 1,
        "completed": True,
        "elapsed_ms": 12,
    }


def test_query_logs_prefers_endpoint_override_and_clamps_limit(monkeypatch, fake_config):
    """显式 endpoint 优先；limit 被裁到 SDK 上限。"""
    result = query_logs(
        account="prod",
        endpoint="cn-shanghai.log.aliyuncs.com",
        project="_t_sls_project",
        logstore="_t_sls_store",
        from_time=1_700_000_000,
        to_time=1_700_003_600,
        limit=MAX_LIMIT * 10,
    )

    client = fake_config[0]
    assert client.endpoint == "cn-shanghai.log.aliyuncs.com"
    assert client.request.get_line() == MAX_LIMIT
    assert client.request.get_reverse() is True
    assert result["elapsed_ms"] == 12
