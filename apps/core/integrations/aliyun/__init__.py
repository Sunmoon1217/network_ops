"""阿里云 SDK 通道：账号装配、产品 API 名称表、ASAPI 出站调用与信封解包。

放在 core 是因为它提供的是「平台 ↔ 外部平台」的通道能力，多个域（采集 / 下发 / MCP）
都要用；它无状态，不注册 provider——调用方直接 ``from core.integrations.aliyun import ...``。
见 handbook/integrations.md「阿里云通道」。
"""

from .client import DEFAULT_METHOD, AliyunASAPI, ApiSpec, aliyunapi
from .products import ecs_call, slb_call, vpc_call
from .response import unwrap_asapi_payload
from .sls import MAX_LIMIT, query_histogram, query_logs

__all__ = [
    "DEFAULT_METHOD",
    "AliyunASAPI",
    "ApiSpec",
    "MAX_LIMIT",
    "aliyunapi",
    "ecs_call",
    "query_histogram",
    "query_logs",
    "slb_call",
    "unwrap_asapi_payload",
    "vpc_call",
]
