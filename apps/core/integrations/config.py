"""外部连接配置的数据库解析层。

Zabbix / 阿里云 / Autotask / Dify 的地址与凭据统一存 ``core.IntegrationConfig``（admin 维护），
这里把它们还原成消费方已有的 CONFIG 字典形状，业务代码不用感知存储位置。

只做「读库 + 归一」，不做缓存：配置改完下一轮任务即生效。异步调用方用 ``aload_*``
包装（Django 禁止在事件循环里直接跑同步 ORM）。设计见 handbook/integrations.md。
"""

from __future__ import annotations

from typing import Any

DEFAULT_INSTANCE = "default"


def _credential_ref(system: str, instance: str, credential: str = "") -> str:
    """凭据来源的可读标识（探活 / 排障展示用，不是值）。"""
    return f"IntegrationConfig:{system}/{instance}/{credential or 'default'}"


def _default_credential(row):
    """实例的「默认且启用」凭证；未标默认则取第一条启用的，都没有返回 ``None``。"""
    creds = [c for c in row.credentials.all() if c.enabled]
    return next((c for c in creds if c.is_default), creds[0] if creds else None)


def load_zabbix_config() -> dict[str, Any]:
    """Zabbix 连接配置；未建行或凭证不全时 ``enabled=False``。

    凭证取实例下「默认且启用」的 :class:`IntegrationCredential`，``auth_type`` 按那条凭证
    解释：``none`` 走旧口径（Token 优先，其次用户名密码），``token`` / ``password`` 显式二选一。
    """
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="zabbix", instance=DEFAULT_INSTANCE).first()
    cred = _default_credential(row) if row else None
    if row is None or cred is None:
        return {"base_url": "", "credential_ref": "", "timeout": 30, "enabled": False, "token": "", "user": "", "password": ""}

    # auth_type 显式指定时按它取；none 走旧口径：Token 优先，其次用户名密码。
    token = cred.token if cred.auth_type in ("none", "token") else ""
    user = cred.username if cred.auth_type in ("none", "password") else ""
    password = cred.password if cred.auth_type in ("none", "password") else ""
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("zabbix", DEFAULT_INSTANCE, cred.name),
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url and (token or (user and password))),
        "token": token,
        "user": user,
        "password": password,
    }


def load_aliyun_config() -> dict[str, Any]:
    """阿里云连接配置：每个 ``instance`` 是一套账号（AK/SK 在该实例行的默认凭证上）。

    region / endpoints 沿用任一行。

    账号行被禁用、无凭证或 AK/SK 不全时，该账号视为未配置；全局 ``enabled`` 只表示
    「region 已配且至少一套账号可用」。
    """
    from core.models import IntegrationConfig

    rows = list(IntegrationConfig.objects.filter(system="aliyun").prefetch_related("credentials").order_by("instance"))
    creds = {row.instance: _default_credential(row) for row in rows}
    active = [row for row in rows if row.enabled and creds[row.instance]]

    accounts = {
        row.instance: {
            "access_key_id": cred.access_key_id if row.enabled else "",
            "access_key_secret": cred.access_key_secret if row.enabled else "",
        }
        for row in rows
        if (cred := creds[row.instance]) is not None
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


def load_aliyun_accounts() -> list[dict[str, Any]]:
    """阿里云多账号清单：一朵云 = 一个 ``system=aliyun`` 实例行，云内每条启用凭证是一个账号。

    凭证子表的 AK/SK 各覆盖一个资源集（主账号 / 子账号），region 与 endpoints 挂云行上；
    行被禁用、凭证被禁用或 AK/SK 不全的账号不进清单。返回项带复合键 ``key = "云/账号"``，
    SLB 采集链的任务参数与单账号解析都认它。
    """
    from core.models import IntegrationConfig, IntegrationCredential

    rows = list(IntegrationConfig.objects.filter(system="aliyun").order_by("instance"))
    accounts: list[dict[str, Any]] = []
    for row in rows:
        if not row.enabled:
            continue
        for cred in IntegrationCredential.objects.filter(config=row):
            if not cred.enabled or not cred.access_key_id or not cred.access_key_secret:
                continue
            accounts.append(
                {
                    "key": f"{row.instance}/{cred.name}",
                    "cloud": row.instance,
                    "account": cred.name,
                    "resource_set": cred.resource_set,
                    "access_key_id": cred.access_key_id,
                    "access_key_secret": cred.access_key_secret,
                    "region": row.region,
                    "endpoints": dict(row.endpoints or {}),
                    "timeout": row.timeout or 30,
                    "is_default": cred.is_default,
                }
            )
    return accounts


def resolve_aliyun_account(key: str) -> dict[str, Any]:
    """按复合键 ``"云/账号"`` 解析单个账号；只传云名时回落到该云「默认且启用」的凭证（旧口径）。

    账号不存在或凭据不全抛 ``ImproperlyConfigured``，让任务快速失败而不是采到空数据。
    """
    from django.core.exceptions import ImproperlyConfigured

    accounts = load_aliyun_accounts()
    if "/" in key:
        for acc in accounts:
            if acc["key"] == key:
                return acc
        raise ImproperlyConfigured(f"阿里云账号 {key} 不存在或凭据不全（后台「外部连接配置」中 system=aliyun 实例行下的凭证）")
    candidates = [acc for acc in accounts if acc["cloud"] == key]
    if not candidates:
        raise ImproperlyConfigured(f"阿里云 {key} 云没有可用账号（启用且 AK/SK 齐全的凭证）")
    return next((acc for acc in candidates if acc["is_default"]), candidates[0])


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
    """Dify 知识库连接配置：API Key 在实例「默认且启用」凭证的 ``token`` 上。

    dataset 与分段参数存实例行的 ``params``。

    ``params`` 缺项回落到与原 env 默认一致的值；base_url / API Key / dataset_id
    三项齐备（且行启用）时 ``enabled=True``。
    """
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="dify", instance=DEFAULT_INSTANCE).first()
    cred = _default_credential(row) if row else None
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
        "credential_ref": _credential_ref("dify", DEFAULT_INSTANCE, cred.name) if cred else "",
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url and cred and cred.token and params.get("dataset_id")),
        "api_key": cred.token if cred and cred.auth_type in ("none", "token") else "",
        "dataset_id": str(params.get("dataset_id") or ""),
        "indexing_technique": str(params.get("indexing_technique") or "high_quality"),
        "process_mode": str(params.get("process_mode") or "automatic"),
        "segment_separator": str(params.get("segment_separator") or "\n"),
        "segment_max_tokens": int(params.get("segment_max_tokens") or 500),
    }


def load_alarm_push_config() -> dict[str, Any]:
    """告警推送转发目标的连接配置：``base_url`` 是下游接收地址，可选 Token 取默认凭证。

    ``base_url`` 为空或行被禁用时 ``enabled=False``；行不存在返回同形状的空配置，
    消费方按 ``enabled`` 门禁（对齐 Dify 的 503 语义）。转发链路当前未实现，先提供读取层。
    """
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="alarm_push", instance=DEFAULT_INSTANCE).first()
    cred = _default_credential(row) if row else None
    if row is None:
        return {"base_url": "", "credential_ref": "", "timeout": 30, "enabled": False, "token": ""}
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("alarm_push", DEFAULT_INSTANCE, cred.name) if cred else "",
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url),
        "token": cred.token if cred and cred.auth_type in ("none", "token") else "",
    }


def load_grafana_config(instance: str = DEFAULT_INSTANCE) -> dict[str, Any]:
    """Grafana 连接配置：service account token 取实例「默认且启用」凭证的 ``token``。

    ``base_url`` 需是前端浏览器可直达的地址（iframe 嵌入用它拼 d-solo 地址）；
    行不存在返回同形状的空配置，消费方按 ``enabled`` 门禁。
    """
    from core.models import IntegrationConfig

    row = IntegrationConfig.objects.filter(system="grafana", instance=instance).first()
    cred = _default_credential(row) if row else None
    if row is None:
        return {"base_url": "", "credential_ref": "", "timeout": 30, "enabled": False, "token": ""}
    return {
        "base_url": row.base_url.rstrip("/"),
        "credential_ref": _credential_ref("grafana", instance, cred.name) if cred else "",
        "timeout": row.timeout or 30,
        "enabled": bool(row.enabled and row.base_url),
        "token": cred.token if cred and cred.auth_type in ("none", "token") else "",
    }


def list_grafana_configs() -> list[dict[str, Any]]:
    """全部 Grafana 实例的连接配置（含 ``instance`` 名，按实例名排序）。"""
    from core.models import IntegrationConfig

    rows = IntegrationConfig.objects.filter(system="grafana").order_by("instance")
    return [{**load_grafana_config(row.instance), "instance": row.instance} for row in rows]


async def aload_zabbix_config() -> dict[str, Any]:
    """``load_zabbix_config`` 的异步版本（在事件循环里读库要走线程）。"""
    from asgiref.sync import sync_to_async

    return await sync_to_async(load_zabbix_config)()


async def aload_autotask_config() -> dict[str, Any]:
    """``load_autotask_config`` 的异步版本。"""
    from asgiref.sync import sync_to_async

    return await sync_to_async(load_autotask_config)()


async def aload_alarm_push_config() -> dict[str, Any]:
    """``load_alarm_push_config`` 的异步版本。"""
    from asgiref.sync import sync_to_async

    return await sync_to_async(load_alarm_push_config)()
