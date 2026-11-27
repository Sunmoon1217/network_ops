"""云 SLB 配置行写入（写入权归 configs）：采集结果 → 实例 / 监听 / 服务器组 / 后端。

采集在 ``ingest/collectors/aliyun/slb.py``（只调 API 出 dict），本模块只落库。
单实例的子表按「先删后建」刷新；``prune=True`` 时删掉本次未出现的实例——默认关闭，
同一张表可能装着不同账号 / 地域的资源，按「没出现」删会跨账号误删。
字段映射见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils.dateparse import parse_datetime

from configs.models import AliyunLbBackendServer, AliyunLbListener, AliyunLbServerGroup, AliyunLoadBalancer

#: 实例级字段（其余键是子结构或未建模的原始字段，直接忽略）
_INSTANCE_FIELDS = (
    "load_balancer_name",
    "load_balancer_status",
    "business_status",
    "spec_type",
    "address_type",
    "region_id",
    "vpc_id",
    "vswitch_id",
    "network_type",
    "address",
    "address_ip_version",
    "internet_charge_type",
    "resource_group_id",
)


@dataclass
class CloudLbStats:
    """一次同步的增删统计。"""

    created: int = 0
    updated: int = 0
    deleted: int = 0

    def merge(self, other: CloudLbStats) -> None:
        self.created += other.created
        self.updated += other.updated
        self.deleted += other.deleted

    def as_dict(self) -> dict[str, int]:
        return {"created": self.created, "updated": self.updated, "deleted": self.deleted}


def _as_int(value):
    """云 API 的权重 / 带宽可能是字符串；空值保持 None（字段可空）。"""
    if value in (None, ""):
        return None
    return int(value)


def _as_datetime(value):
    """``createtime`` 兼容 API 的 ISO8601 字符串与已解析的 datetime。"""
    if not value:
        return None
    if hasattr(value, "year"):
        return value
    return parse_datetime(str(value).replace("Z", "+00:00"))


def _write_instance(instance: dict, stats: CloudLbStats) -> AliyunLoadBalancer:
    """写实例行；``load_balancer_id`` 是唯一键，同名多账号也不会撞。"""
    load_balancer_id = str(instance["load_balancer_id"])
    defaults: dict[str, Any] = {name: str(instance.get(name) or "") for name in _INSTANCE_FIELDS}
    # 数值字段单独处理：空值要保持 None，不能落成空串
    defaults["bandwidth"] = _as_int(instance.get("bandwidth"))
    createtime = _as_datetime(instance.get("createtime"))
    if createtime is not None:
        defaults["createtime"] = createtime
    row, created = AliyunLoadBalancer.objects.update_or_create(load_balancer_id=load_balancer_id, defaults=defaults)
    stats.created += 1 if created else 0
    stats.updated += 0 if created else 1
    return row


def _replace_listeners(load_balancer: AliyunLoadBalancer, instance: dict, group_names: dict[str, str]) -> None:
    """监听整体重建：(前端端口, 协议) 是监听的唯一身份。"""
    AliyunLbListener.objects.filter(load_balancer=load_balancer).delete()
    rows = []
    for listener in instance.get("listeners") or []:
        if not listener.get("port"):
            continue
        server_group_id = str(listener.get("server_group_id") or "")
        rows.append(
            AliyunLbListener(
                load_balancer=load_balancer,
                port=str(listener["port"]),
                protocol=str(listener.get("protocol") or ""),
                status=str(listener.get("status") or ""),
                backend_port=str(listener.get("backend_port") or ""),
                scheduler=str(listener.get("scheduler") or ""),
                health_check=listener.get("health_check") or {},
                certificate_id=str(listener.get("certificate_id") or ""),
                server_group_id=server_group_id,
                server_group_name=group_names.get(server_group_id, ""),
                description=str(listener.get("description") or ""),
            )
        )
    AliyunLbListener.objects.bulk_create(rows, batch_size=500)


def _replace_server_groups(load_balancer: AliyunLoadBalancer, instance: dict) -> dict[str, str]:
    """服务器组与后端重建；返回 ``组 ID → 组名``（监听行要用它填冗余字段）。

    主备组的两个后端靠 ``is_backup`` 标记主 / 备。
    """
    groups = [group for group in instance.get("server_groups") or [] if group.get("server_group_id")]
    AliyunLbServerGroup.objects.filter(load_balancer=load_balancer).delete()

    group_rows = {
        str(group["server_group_id"]): AliyunLbServerGroup(
            server_group_id=str(group["server_group_id"]),
            name=str(group.get("name") or ""),
            group_type=str(group.get("group_type") or AliyunLbServerGroup.VSERVER),
            load_balancer=load_balancer,
        )
        for group in groups
    }
    AliyunLbServerGroup.objects.bulk_create(list(group_rows.values()), batch_size=500)
    saved = {group.server_group_id: group for group in AliyunLbServerGroup.objects.filter(server_group_id__in=list(group_rows))}

    backends = []
    for group in groups:
        server_group = saved[str(group["server_group_id"])]
        for backend in group.get("backends") or []:
            server_id = str(backend.get("server_id") or backend.get("address") or "")
            if not server_id:
                continue
            backends.append(
                AliyunLbBackendServer(
                    server_group=server_group,
                    server_id=server_id,
                    address=str(backend.get("address") or ""),
                    port=str(backend.get("port") or ""),
                    weight=_as_int(backend.get("weight")),
                    server_type=str(backend.get("server_type") or ""),
                    is_backup=bool(backend.get("is_backup")),
                )
            )
    AliyunLbBackendServer.objects.bulk_create(backends, batch_size=500)
    return {group_id: row.name for group_id, row in saved.items() if row.name}


def apply_aliyun_slb(instances: list[dict], *, prune: bool = False) -> CloudLbStats:
    """把采集到的实例全量写进配置行；``prune`` 为真时删掉本次未出现的实例（含子表级联）。"""
    stats = CloudLbStats()
    with transaction.atomic():
        seen: set[str] = set()
        for instance in instances:
            if not instance.get("load_balancer_id"):
                continue
            load_balancer = _write_instance(instance, stats)
            group_names = _replace_server_groups(load_balancer, instance)
            _replace_listeners(load_balancer, instance, group_names)
            seen.add(load_balancer.load_balancer_id)

        if prune and seen:
            stale = AliyunLoadBalancer.objects.exclude(load_balancer_id__in=seen)
            stats.deleted = stale.count()
            stale.delete()
    return stats
