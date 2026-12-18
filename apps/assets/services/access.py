"""资产接入信息的读写入口：管理地址解析、连接器参数组装。

所有凭据读取都必须经过这里；HTTP 响应不得直接序列化本模块返回的凭据字段。
堆叠备机不持有接入信息，调用方先用 ``configs.config_owner.resolve_config_owner``
拿到配置属主，再把属主传进来（assets 不 import configs）。
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction
from django.db.models import CharField, OuterRef, QuerySet, Subquery, Value
from django.db.models.functions import Cast, Coalesce

from assets.models import AssetAccess, CIObjectLink, CIType, ConfigurationItem
from assets.models.access import DEFAULT_PORTS
from assets.models.ci import _new_ci_id

if TYPE_CHECKING:
    from assets.models import Device

#: 管理地址优先级：SSH 默认账号最常用，其次 SNMP / IPMI，最后任意启用项
_ADDRESS_PRIORITY = (("ssh", "default"), ("snmp", "default"), ("ipmi", "default"))
_PURPOSE_PRIORITY = ("default", "admin", "operator", "readonly")


def ensure_ci_for_device(device: "Device") -> ConfigurationItem:
    """返回设备对应的 CI；缺失时创建（幂等，并顺手同步 CI 名称）。

    设备与 CI 之间没有外键，靠 ``CIObjectLink`` 的 ``(source_type, source_id)`` 定位。
    """
    link = CIObjectLink.objects.select_related("ci").filter(source_type=CIType.DEVICE, source_id=device.pk).first()
    if link is not None:
        if link.ci.name != device.hostname:
            link.ci.name = device.hostname
            link.ci.save(update_fields=["name", "updated_at"])
        return link.ci

    ci = ConfigurationItem.objects.create(ci_id=_new_ci_id(), ci_type=CIType.DEVICE, name=device.hostname)
    try:
        with transaction.atomic():
            CIObjectLink.objects.create(ci=ci, source_type=CIType.DEVICE, source_id=device.pk)
    except IntegrityError:
        # 并发下另一个请求刚建好映射：丢弃本次 CI，按已有的走
        ci.delete()
        link = CIObjectLink.objects.select_related("ci").filter(source_type=CIType.DEVICE, source_id=device.pk).first()
        if link is None:  # pragma: no cover - 唯一约束冲突后必然能查到
            raise
        return link.ci
    return ci


def _resolve_ci(obj) -> ConfigurationItem:
    """接受 CI / ``_CIExtension``（有 ``ci``）/ ``Device``（走登记表）。"""
    if isinstance(obj, ConfigurationItem):
        return obj
    ci = getattr(obj, "ci", None)
    if ci is not None:
        return ci
    return ensure_ci_for_device(obj)


def get_access(obj, access_type: str = "ssh", purpose: str = "default") -> AssetAccess | None:
    """取一条启用的接入信息；``obj`` 可为 CI / Device / PhysicalServer / VirtualMachine。"""
    return AssetAccess.objects.filter(ci=_resolve_ci(obj), access_type=access_type, purpose=purpose, enabled=True).first()


def get_enabled_access(obj, access_type: str = "ssh") -> AssetAccess | None:
    """按用途优先级取第一条启用的接入信息（default → admin → operator → readonly）。"""
    for purpose in _PURPOSE_PRIORITY:
        access = get_access(obj, access_type=access_type, purpose=purpose)
        if access is not None:
            return access
    return None


def primary_address(obj) -> str:
    """管理地址：SSH/默认 → SNMP/默认 → IPMI/默认 → 任意启用项；没有返回空串。"""
    ci = _resolve_ci(obj)
    rows = list(AssetAccess.objects.filter(ci=ci, enabled=True).values("id", "access_type", "purpose", "address"))
    return _pick_address(rows)


def bulk_primary_addresses(devices) -> dict[int, str]:
    """批量版 ``primary_address``：只查两次库，返回 ``{device_id: address}``。"""
    device_ids = [device.pk for device in devices]
    if not device_ids:
        return {}

    ci_by_device = dict(CIObjectLink.objects.filter(source_type=CIType.DEVICE, source_id__in=device_ids).values_list("source_id", "ci_id"))
    rows_by_ci: dict[int, list[dict]] = defaultdict(list)
    rows = AssetAccess.objects.filter(ci_id__in=ci_by_device.values(), enabled=True).values("id", "ci_id", "access_type", "purpose", "address")
    for row in rows:
        rows_by_ci[row["ci_id"]].append(row)

    return {device_id: _pick_address(rows_by_ci.get(ci_id, [])) for device_id, ci_id in ci_by_device.items()}


def _pick_address(rows: list[dict]) -> str:
    """按统一优先级从候选行里挑地址；空地址也参与排序，最终没有就返回空串。"""
    if not rows:
        return ""
    rows = sorted(
        rows,
        key=lambda row: (
            _ADDRESS_PRIORITY.index((row["access_type"], row["purpose"])) if (row["access_type"], row["purpose"]) in _ADDRESS_PRIORITY else len(_ADDRESS_PRIORITY),
            row["access_type"],
            row["purpose"],
            row["id"],
        ),
    )
    return rows[0]["address"] or ""


def _address_subquery(access_type: str | None = None, purpose: str | None = None) -> Subquery:
    """设备 → CI → 接入行的地址子查询（Device 与 CI 无外键，走 ``object_link`` 反查）。"""
    criteria = {
        "enabled": True,
        "ci__object_link__source_type": CIType.DEVICE,
        "ci__object_link__source_id": OuterRef("pk"),
    }
    if access_type is not None:
        criteria["access_type"] = access_type
    if purpose is not None:
        criteria["purpose"] = purpose
    return Subquery(AssetAccess.objects.filter(**criteria).order_by("access_type", "purpose", "pk").values("address")[:1])


def with_management_address(qs: QuerySet) -> QuerySet:
    """给 Device queryset 标注 ``management_address``（口径与 ``primary_address`` 一致）。

    ``address`` 在 PostgreSQL 是 inet，必须先 Cast 成文本才能与空串 Coalesce。
    """
    return qs.annotate(
        management_address=Coalesce(
            Cast(_address_subquery("ssh", "default"), output_field=CharField()),
            Cast(_address_subquery("snmp", "default"), output_field=CharField()),
            Cast(_address_subquery("ipmi", "default"), output_field=CharField()),
            Cast(_address_subquery(), output_field=CharField()),
            Value(""),
            output_field=CharField(),
        )
    )


def to_connector_kwargs(access: AssetAccess) -> dict:
    """拼出 netmiko / napalm 等连接器所需的最小参数；凭据只在此处出库。"""
    return {
        "host": access.address or "",
        "port": access.port or DEFAULT_PORTS.get(access.access_type, 0),
        "username": access.username,
        "password": access.password,
        "secret": access.enable_password,
        "device_type": access.driver,
        "timeout": access.timeout,
        "access_type": access.access_type,
    }
