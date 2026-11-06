"""MCP 网关：Token 鉴权 + 限流 + 调用者身份传递（/mcp 传输层的 ASGI 中间件）。

只拦 ``/mcp`` 前缀的 HTTP 请求，其余（/api、/admin、静态）原样放行给 Django：

- **鉴权**：``Authorization: Bearer <key>`` 或 ``X-API-Key: <key>``，复用 ``core.Token``
  （与 REST 同一套 Token）。缺失 / 无效一律 401——MCP 出口**没有匿名开关**。
- **限流**：按用户固定窗口计数（Redis INCR + EXPIRE），超限 429；Redis 故障时放行
  （fail-open，只记日志——限流是护栏不是业务，不该把出口搞挂）。上限
  ``settings.MCP_RATE_LIMIT_PER_MINUTE``，0 = 不限。
- **身份传递**：鉴权通过后把调用者写进 ``mcp_caller`` contextvar。SSE 传输下工具实际
  执行在 **GET /mcp/sse 那条长连接的协程**里（POST /mcp/messages/ 只入队），所以
  contextvar 在 SSE 建立时写入、工具执行时（同一协程树）读到，正是审计要的身份。
  ``netops.mcp_server`` 的工具执行包装通过 ``get_mcp_caller()`` 读取。
"""

import json
import logging
import time
from contextvars import ContextVar

import redis
from asgiref.sync import sync_to_async
from django.conf import settings

logger = logging.getLogger(__name__)

mcp_caller: ContextVar[dict | None] = ContextVar("mcp_caller", default=None)


def get_mcp_caller() -> dict | None:
    """当前 MCP 调用者的身份（user_id / username / token_hint），无网关时为 None。"""
    return mcp_caller.get()


def _authenticate(token_key: str) -> dict | None:
    """按 Token key 查身份；查不到返回 None。"""
    from core.models import Token

    token = Token.objects.select_related("user").filter(key=token_key).first()
    if token is None:
        return None
    return {"user_id": token.user_id, "username": token.user.get_username(), "token_hint": token_key[:8]}


def _extract_token(scope: dict) -> str:
    headers = {}
    for name, value in scope.get("headers") or []:
        headers.setdefault(name.decode("latin-1").lower(), value.decode("latin-1"))
    auth = headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return headers.get("x-api-key", "").strip()


def _rate_limited(user_id) -> bool:
    """固定窗口限流：每用户每分钟 MCP_RATE_LIMIT_PER_MINUTE 次；Redis 故障放行。"""
    limit = getattr(settings, "MCP_RATE_LIMIT_PER_MINUTE", 0)
    if limit <= 0:
        return False
    window = int(time.time() // 60)
    key = f"mcp:ratelimit:{user_id}:{window}"
    client = redis.from_url(settings.REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    try:
        count = client.incr(key)
        if count == 1:
            client.expire(key, 120)
        return count > limit
    except redis.RedisError:
        logger.warning("MCP 限流计数失败，本次放行", exc_info=True)
        return False


async def _send_error(send, status: int, detail: str, extra_headers=()) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
    headers = [(b"content-type", b"application/json; charset=utf-8"), *extra_headers]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class McpGatewayMiddleware:
    """ASGI 中间件：/mcp 前缀走 Token 鉴权 + 限流，其余请求直接放行。"""

    def __init__(self, app, base_path: str = "/mcp"):
        self.app = app
        self.base_path = base_path

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == self.base_path or path.startswith(self.base_path + "/")):
            await self.app(scope, receive, send)
            return

        caller = await sync_to_async(self._resolve_caller, thread_sensitive=True)(scope)
        if caller is None:
            await _send_error(send, 401, "MCP 需要 Token：Authorization: Bearer <key> 或 X-API-Key 头", extra_headers=[(b"www-authenticate", b'Bearer realm="mcp"')])
            return
        if await sync_to_async(_rate_limited, thread_sensitive=True)(caller["user_id"]):
            await _send_error(send, 429, "MCP 调用频率超限，请稍后重试")
            return

        reset = mcp_caller.set(caller)
        try:
            await self.app(scope, receive, send)
        finally:
            mcp_caller.reset(reset)

    def _resolve_caller(self, scope) -> dict | None:
        token_key = _extract_token(scope)
        if not token_key:
            return None
        return _authenticate(token_key)
