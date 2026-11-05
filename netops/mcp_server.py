"""MCP 基建：django-mcp 根应用 + 工具执行包装。

各域工具模块顶层导入 ``mcp`` 并用 ``@mcp.tool()`` 注册工具；ASGI 入口在挂载
``/mcp`` 前导入各域工具模块，确保生产服务也完成注册。

同步工具在 AnyIO 工作线程中执行，数据库连接需在调用前后回收，以对齐一次 Web
请求的连接生命周期。``functools.wraps`` 保留原函数签名供 MCP SDK 生成工具 schema。
"""

from functools import wraps

from django.db import close_old_connections
from django_mcp import mcp_app

mcp = mcp_app


def with_db_lifecycle(fn):
    """工具函数的执行包一层数据库连接回收（调用前清坏连接、调用后必关）。"""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        close_old_connections()
        try:
            return fn(*args, **kwargs)
        finally:
            close_old_connections()

    return wrapper
