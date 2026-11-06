"""工具执行包装（with_tool_lifecycle）的审计行为测试。

调用走 MCP SDK 内存传输（与 test_device_tools 同款约定），断言每次工具调用落一行
``core.models.McpToolCall``——成功与失败都留痕；调用者身份取自 ``netops.mcp_gateway``
的 contextvar（经网关时有值，内存直调为空）。
"""

import asyncio

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

import assets.mcp.tools  # noqa: F401 — import 即注册（工具挂到 netops.mcp_server.mcp 上）
from assets.models import Device
from core.models import McpToolCall, User
from netops.mcp_gateway import mcp_caller
from netops.mcp_server import mcp as netops_mcp

pytestmark = pytest.mark.django_db(transaction=True)


def _call_tool(name: str, arguments: dict):
    async def _run():
        async with create_connected_server_and_client_session(netops_mcp._mcp_server) as client:
            return await client.call_tool(name, arguments)

    return asyncio.run(_run())


def test_successful_tool_call_is_audited():
    Device.objects.create(hostname="NET-FW01", device_type="firewall")

    result = _call_tool("search_devices", {"keyword": "FW"})

    assert result.isError is False
    call = McpToolCall.objects.get(tool_name="search_devices")
    assert call.status == McpToolCall.STATUS_OK
    assert call.arguments["keyword"] == "FW"
    assert call.error == ""
    assert call.user is None  # 内存传输直调没有网关身份
    assert call.duration_ms >= 0


def test_failed_tool_call_is_audited():
    result = _call_tool("get_device", {"hostname": "NOT-EXIST"})

    assert result.isError is True
    call = McpToolCall.objects.get(tool_name="get_device")
    assert call.status == McpToolCall.STATUS_ERROR
    assert "设备不存在" in call.error


def test_audit_records_caller_from_contextvar():
    """网关在 SSE 会话建立时写入的 contextvar，审计要能读到（工具执行在同一协程树）。"""
    user = User.objects.create_user(username="ops01", password="x")
    reset = mcp_caller.set({"user_id": user.id, "username": "ops01", "token_hint": "abcd1234"})
    try:
        result = _call_tool("search_devices", {})
        assert result.isError is False
    finally:
        mcp_caller.reset(reset)

    call = McpToolCall.objects.get(tool_name="search_devices")
    assert call.user_id == user.id
