"""MCP 网关中间件测试：Token 鉴权 + 限流 + 身份 contextvar。

网关是 ASGI 层的（不经过 MCP 会话），所以用假的下游应用探针断言「拦了什么、放行时
身份是否可见」；限流计数用假 Redis 客户端（测试不连真实 Redis）。
"""

import asyncio

import pytest
from django.conf import settings as django_settings

import netops.mcp_gateway as mcp_gateway
from core.models import Token, User
from netops.mcp_gateway import McpGatewayMiddleware, get_mcp_caller

pytestmark = pytest.mark.django_db(transaction=True)


class _ProbeApp:
    """下游探针：记录是否被放行、放行那一刻 contextvar 里的身份。"""

    def __init__(self):
        self.called = False
        self.caller = None

    async def __call__(self, scope, receive, send):
        self.called = True
        self.caller = get_mcp_caller()
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})


def _run_request(middleware, path: str, headers=()) -> list[dict]:
    scope = {"type": "http", "method": "GET", "path": path, "query_string": b"", "headers": list(headers)}
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    asyncio.run(middleware(scope, receive, send))
    return sent


def _status(sent: list[dict]) -> int:
    return sent[0]["status"]


def _make_token(username: str = "ops01") -> Token:
    user = User.objects.create_user(username=username, password="x")
    return Token.objects.create(user=user)


def test_missing_token_is_rejected():
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/mcp/sse")

    assert _status(sent) == 401
    assert probe.called is False


def test_invalid_token_is_rejected():
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/mcp/sse", [(b"authorization", b"Bearer nosuchtoken")])

    assert _status(sent) == 401
    assert probe.called is False


def test_valid_bearer_token_passes_and_sets_caller():
    token = _make_token()
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/mcp/sse", [(b"authorization", f"Bearer {token.key}".encode())])

    assert _status(sent) == 204
    assert probe.called is True
    assert probe.caller == {"user_id": token.user_id, "username": "ops01", "token_hint": token.key[:8]}


def test_x_api_key_header_is_accepted():
    token = _make_token()
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/mcp/messages/", [(b"x-api-key", token.key.encode())])

    assert _status(sent) == 204
    assert probe.called is True


def test_non_mcp_path_bypasses_auth():
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/api/assets/devices/")

    assert _status(sent) == 204
    assert probe.called is True
    assert probe.caller is None


def test_rate_limited_request_is_rejected(monkeypatch):
    token = _make_token()
    monkeypatch.setattr(mcp_gateway, "_rate_limited", lambda user_id: True)
    probe = _ProbeApp()
    sent = _run_request(McpGatewayMiddleware(probe), "/mcp/messages/", [(b"authorization", f"Bearer {token.key}".encode())])

    assert _status(sent) == 429
    assert probe.called is False


def test_rate_limiter_counts_per_user_window(monkeypatch):
    monkeypatch.setattr(django_settings, "MCP_RATE_LIMIT_PER_MINUTE", 3)

    class _FakeRedis:
        def __init__(self):
            self.counts = {}

        def incr(self, key):
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        def expire(self, key, ttl):
            pass

    fake = _FakeRedis()
    monkeypatch.setattr(mcp_gateway.redis, "from_url", lambda *args, **kwargs: fake)

    assert mcp_gateway._rate_limited(1) is False
    assert mcp_gateway._rate_limited(1) is False
    assert mcp_gateway._rate_limited(1) is False
    assert mcp_gateway._rate_limited(1) is True  # 第 4 次超限
    assert mcp_gateway._rate_limited(2) is False  # 另一用户独立计数


def test_rate_limiter_fail_open_on_redis_error(monkeypatch):
    monkeypatch.setattr(django_settings, "MCP_RATE_LIMIT_PER_MINUTE", 3)

    class _BrokenRedis:
        def incr(self, key):
            raise mcp_gateway.redis.RedisError("redis down")

    monkeypatch.setattr(mcp_gateway.redis, "from_url", lambda *args, **kwargs: _BrokenRedis())

    assert mcp_gateway._rate_limited(1) is False
