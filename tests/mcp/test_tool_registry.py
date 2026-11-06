"""工具清单对账：注册到根 server 的工具清单与文档快照一致。

工具是**全局平面命名空间**，改名 / 漏注册（忘了 import 域模块）/ 撞名都会静默改变
LLM 可见的能力面——这里把清单钉死，变动必须显式改快照（review 时看得见）。
"""

import asyncio

import assets.mcp.tools  # noqa: F401 — import 即注册（与 netops/asgi.py 的组合方式一致）
from netops.mcp_server import mcp as netops_mcp

# 当前全部 MCP 工具（按域前缀防撞名；新增域工具时更新本清单）
EXPECTED_TOOLS = {"search_devices", "get_device", "list_device_groups"}


def test_registered_tools_match_manifest():
    tools = asyncio.run(netops_mcp.list_tools())
    names = {tool.name for tool in tools}
    assert names == EXPECTED_TOOLS


def test_tool_names_unique_and_documented():
    tools = asyncio.run(netops_mcp.list_tools())
    names = [tool.name for tool in tools]
    assert len(names) == len(set(names))
    for tool in tools:
        assert tool.description, f"{tool.name} 缺 docstring（LLM 靠它理解工具）"
        assert tool.inputSchema.get("properties"), f"{tool.name} 入参 schema 为空（检查 functools.wraps 是否保留签名）"
