"""MCP 基建：django-mcp 根应用 + 工具执行包装（线程跳转 / 连接回收 / 调用审计）。

各域工具模块顶层导入 ``mcp`` 并用 ``@mcp.tool()`` + ``@with_tool_lifecycle`` 装饰，
**import 域模块即完成注册**；ASGI 入口在挂载 ``/mcp`` 前导入各域工具模块。

⚠ 防循环硬规矩（与 settings 的防循环规矩同性质）：**本模块禁止 import 任何域工具模块**
——叶子 import 本模块，本模块再 import 叶子即成环。注册清单只许出现在调用方。

**执行包装** ``with_tool_lifecycle`` 做三件事：

1. **线程跳转**：django-mcp 捆绑的 MCP SDK 1.9.x 在事件循环线程里**直接调用**同步工具
   （``func_metadata.call_fn_with_arg_validation`` 对同步 fn 就地执行，不像旧 SDK 2.x
   丢 AnyIO 工作线程），Django 检测到线程内有运行中的事件循环就拒 ORM
   （``SynchronousOnlyOperation``）。所以同步工具体统一经 ``sync_to_async`` 丢到工作
   线程执行——工具作者照旧写同步 ``def``。``thread_sensitive=True``（Django async 视图
   同款语义）：所有工具体串行在同一个工作线程跑，连接语义最稳；MCP 工具是低频 LLM
   查询，可接受。
2. **连接回收**：工具跑在工作线程，不像 Django 视图自带 request_finished 时的
   close_old_connections——调用前后各补一次：本项目 CONN_MAX_AGE 默认 0，调用结束即关。
3. **调用审计**：每次调用落一行 ``core.models.McpToolCall``（工具名 / 参数 / 结果 /
   耗时 / 调用者）；调用者身份来自 ``netops.mcp_gateway`` 的 contextvar（Token 鉴权
   在 SSE 会话建立时写入），内存传输直调时为空。审计失败只记日志，不影响工具本身。

``functools.wraps`` 必须保留——SDK 沿 __wrapped__ 链读签名生成入参 schema，去掉 wraps
工具就没有参数说明书了。本模块导入即建 server，不做任何网络监听；对外服务
（/mcp SSE 挂进 netops.asgi）属于传输层接线。
"""

import logging
import time
from functools import wraps

from asgiref.sync import sync_to_async
from django.db import close_old_connections
from django_mcp import mcp_app

from core.models import McpToolCall
from netops.mcp_gateway import get_mcp_caller

logger = logging.getLogger(__name__)

mcp = mcp_app

_MAX_ERROR_LEN = 2000


def _write_audit(tool_name: str, arguments: dict, status: str, error: str, duration_ms: int, caller: dict | None) -> None:
    """落一行审计；任何失败只记日志（审计是护栏，不该把工具本身搞挂）。"""
    try:
        McpToolCall.objects.create(
            user_id=caller["user_id"] if caller else None,
            tool_name=tool_name,
            arguments=arguments,
            status=status,
            error=error[:_MAX_ERROR_LEN],
            duration_ms=duration_ms,
        )
    except Exception:
        logger.warning("MCP 审计写入失败 tool=%s", tool_name, exc_info=True)


def with_tool_lifecycle(fn):
    """同步工具执行包装：工作线程执行 + 数据库连接回收 + McpToolCall 审计。"""

    def _run_sync(caller: dict | None, args: tuple, kwargs: dict):
        close_old_connections()
        started = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            _write_audit(fn.__name__, dict(kwargs), McpToolCall.STATUS_ERROR, str(exc), elapsed, caller)
            raise
        else:
            elapsed = int((time.monotonic() - started) * 1000)
            _write_audit(fn.__name__, dict(kwargs), McpToolCall.STATUS_OK, "", elapsed, caller)
            return result
        finally:
            close_old_connections()

    @wraps(fn)
    async def wrapper(*args, **kwargs):
        caller = get_mcp_caller()
        return await sync_to_async(_run_sync, thread_sensitive=True)(caller, args, kwargs)

    return wrapper
