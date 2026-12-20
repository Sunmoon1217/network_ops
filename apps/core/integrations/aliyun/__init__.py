"""阿里云通道：API 清单、ASAPI 账号装配与出站调用、响应解包、SLS 日志查询。

放在 core 是因为它提供的是「平台 ↔ 外部平台」的通道能力，多个域（采集 / 下发 / MCP）
都要用；它无状态，不注册 provider——调用方直接 ``from core.integrations.aliyun import ...``。
见 handbook/integrations.md「阿里云通道」。
"""

from .apis import APIS, AliyunApi
from .client import AliyunASAPI
from .response import AsapiResponse, asapi_payload
from .sls import MAX_LIMIT, query_logs

__all__ = [
    "APIS",
    "AliyunASAPI",
    "AliyunApi",
    "AsapiResponse",
    "MAX_LIMIT",
    "asapi_payload",
    "query_logs",
]
