"""外部连接配置的数据库解析层。

Zabbix / 阿里云 / Autotask / Dify 的地址与凭据统一存 ``core.IntegrationConfig``（admin 维护），
这里把它们还原成消费方已有的 CONFIG 字典形状，业务代码不用感知存储位置。

只做「读库 + 归一」，不做缓存：配置改完下一轮任务即生效。异步调用方用 ``aload_*``
包装（Django 禁止在事件循环里直接跑同步 ORM）。设计见 handbook/integrations.md。
"""

from __future__ import annotations

from typing import Any

DEFAULT_INSTANCE = "default"


def _credential_ref(system: str, instance: str) -> str:
    """凭据来源的可读标识（探活 / 排障展示用，不是值）。"""
    return f"IntegrationConfig:{system}/{instance}"


def load_zabbix_config() -> dict[str, Any]:
    """Zabbix 连接配置；未建行或必填项不全时 ``enabled=False``。"""
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="zabbix", instance=DEFAULT_INSTANCE).first()
    if row is None:
        return {"base_url": "", "credential_ref": "", "timeout": 30, "enabled": False, "token": "", "user": "", "password": ""}

    # auth_type 显式指定时按它取；none 走旧口径：Token 优先，其次用户名密码。
    token = row.token if row.auth_type in ("none", "token") else ""
    user = row.username if row.auth_type in ("none", "password") else ""
    password = row.password if row.auth_type in ("none", "password") else ""
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("zabbix", DEFAULT_INSTANCE),
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url and (token or (user and password))),
        "token": token,
        "user": user,
        "password": password,
    }


def load_aliyun_config() -> dict[str, Any]:
    """阿里云连接配置：每个 ``instance`` 是一套账号，region / endpoints 沿用任一行。

    账号行被禁用或 AK/SK 不全时，该账号视为未配置；全局 ``enabled`` 只表示
    「region 已配且至少一套账号可用」。
    """
    from core.models import IntegrationConfig

    rows = list(IntegrationConfig.objects.filter(system="aliyun").order_by("instance"))
    active = [row for row in rows if row.enabled]
    accounts = {
        row.instance: {
            "access_key_id": row.access_key_id if row.enabled else "",
            "access_key_secret": row.access_key_secret if row.enabled else "",
        }
        for row in rows
    }

    # region / endpoints / timeout 是多账号共用项：优先取启用行里的非空值
    region = next((row.region for row in active if row.region), "") or next((row.region for row in rows if row.region), "")
    endpoints: dict[str, str] = {}
    for row in rows:
        for product, endpoint in (row.endpoints or {}).items():
            if endpoint:
                endpoints[product] = endpoint
    timeout = next((row.timeout for row in active if row.timeout), 30)

    return {
        "base_url": "",
        "credential_ref": _credential_ref("aliyun", "prod/test"),
        "timeout": timeout,
        "region": region,
        "endpoints": endpoints,
        "accounts": accounts,
        "enabled": bool(region) and any(acc["access_key_id"] and acc["access_key_secret"] for acc in accounts.values()),
    }


def load_autotask_config() -> dict[str, Any]:
    """Autotask 连接配置：内网 HTTP 服务，无凭据。"""
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="autotask", instance=DEFAULT_INSTANCE).first()
    if row is None:
        return {"base_url": "", "credential_ref": "", "timeout": 30, "enabled": False}
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("autotask", DEFAULT_INSTANCE),
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url),
    }


def load_dify_config() -> dict[str, Any]:
    """Dify 知识库连接配置：API Key 存 ``token``，dataset 与分段参数存 ``params``。

    ``params`` 缺项回落到与原 env 默认一致的值；base_url / API Key / dataset_id
    三项齐备（且行启用）时 ``enabled=True``。
    """
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="dify", instance=DEFAULT_INSTANCE).first()
    if row is None:
        return {
            "base_url": "",
            "credential_ref": "",
            "timeout": 30,
            "enabled": False,
            "api_key": "",
            "dataset_id": "",
            "indexing_technique": "high_quality",
            "process_mode": "automatic",
            "segment_separator": "\n",
            "segment_max_tokens": 500,
        }

    params = row.params or {}
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("dify", DEFAULT_INSTANCE),
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url and row.token and params.get("dataset_id")),
        "api_key": row.token if row.auth_type in ("none", "token") else "",
        "dataset_id": str(params.get("dataset_id") or ""),
        "indexing_technique": str(params.get("indexing_technique") or "high_quality"),
        "process_mode": str(params.get("process_mode") or "automatic"),
        "segment_separator": str(params.get("segment_separator") or "\n"),
        "segment_max_tokens": int(params.get("segment_max_tokens") or 500),
    }


async def aload_zabbix_config() -> dict[str, Any]:
    """``load_zabbix_config`` 的异步版本（在事件循环里读库要走线程）。"""
    from asgiref.sync import sync_to_async

    return await sync_to_async(load_zabbix_config)()


async def aload_autotask_config() -> dict[str, Any]:
    """``load_autotask_config`` 的异步版本。"""
    from asgiref.sync import sync_to_async

    return await sync_to_async(load_autotask_config)()
