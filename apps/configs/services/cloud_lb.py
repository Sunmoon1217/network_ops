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

from configs.models import AliyunLbBackendServer, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol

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


#: 监听 → 协议参数块的字段映射（缺失键按空值 / None 落库）
_PROTOCOL_TEXT_FIELDS = (
    "scheduler",
    "sticky_session",
    "sticky_session_type",
    "cookie",
    "gzip",
    "x_forwarded_for",
    "enable_http2",
    "tls_cipher_policy_id",
    "certificate_id",
    "ca_certificate_id",
    "acl_id",
    "acl_type",
    "acl_status",
)
_PROTOCOL_INT_FIELDS = ("cookie_timeout", "idle_timeout", "request_timeout", "established_timeout")


def _replace_listeners(load_balancer: AliyunLoadBalancer, instance: dict, group_names: dict[str, str]) -> None:
    """监听与其协议参数整体重建：(前端端口, 协议) 是监听的唯一身份。

    监听只存身份与关联；调度 / 健康检查 / 超时 / TLS / ACL 写进 1:1 的 AliyunProtocol。
    """
    AliyunLbListener.objects.filter(load_balancer=load_balancer).delete()
    listeners = []
    protocol_payloads = []
    for listener in instance.get("listeners") or []:
        if not listener.get("port"):
            continue
        server_group_id = str(listener.get("server_group_id") or "")
        listeners.append(
            AliyunLbListener(
                load_balancer=load_balancer,
                port=str(listener["port"]),
                protocol=str(listener.get("protocol") or ""),
                status=str(listener.get("status") or ""),
                backend_port=str(listener.get("backend_port") or ""),
                server_group_id=server_group_id,
                server_group_name=group_names.get(server_group_id, ""),
                description=str(listener.get("description") or ""),
            )
        )
        protocol_payloads.append(listener)
    AliyunLbListener.objects.bulk_create(listeners, batch_size=500)

    saved = {(row.port, row.protocol): row for row in AliyunLbListener.objects.filter(load_balancer=load_balancer)}
    protocol_rows = []
    for listener in protocol_payloads:
        target = saved.get((str(listener["port"]), str(listener.get("protocol") or "")))
        if target is None:
            continue
        defaults: dict[str, Any] = {name: str(listener.get(name) or "") for name in _PROTOCOL_TEXT_FIELDS}
        for name in _PROTOCOL_INT_FIELDS:
            defaults[name] = _as_int(listener.get(name))
        protocol_rows.append(
            AliyunProtocol(
                listener=target,
                protocol=target.protocol,
                port=target.port,
                health_check=listener.get("health_check") or {},
                **defaults,
            )
        )
    AliyunProtocol.objects.bulk_create(protocol_rows, batch_size=500)


def _health_of(health: dict[str, str], server_id: str, address: str, port: str) -> str:
    """后端健康状态按「后端标识:后端端口」匹配；云侧只给 IP 时用地址兜底，匹配不到留空。"""
    return health.get(f"{server_id}:{port}") or health.get(f"{address}:{port}") or ""


def _replace_server_groups(load_balancer: AliyunLoadBalancer, instance: dict) -> dict[str, str]:
    """服务器组与后端重建；返回 ``组 ID → 组名``（监听行要用它填冗余字段）。

    主备组的两个后端靠 ``is_backup`` 标记主 / 备；``backend_health`` 是采集侧按监听探到的
    运行态，匹配得上才写，写空表示「没采到」而不是「不健康」。
    """
    groups = [group for group in instance.get("server_groups") or [] if group.get("server_group_id")]
    health = instance.get("backend_health") or {}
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
            address = str(backend.get("address") or "")
            port = str(backend.get("port") or "")
            backends.append(
                AliyunLbBackendServer(
                    server_group=server_group,
                    server_id=server_id,
                    address=address,
                    port=port,
                    weight=_as_int(backend.get("weight")),
                    server_type=str(backend.get("server_type") or ""),
                    is_backup=bool(backend.get("is_backup")),
                    health_status=_health_of(health, server_id, address, port),
                )
            )
    AliyunLbBackendServer.objects.bulk_create(backends, batch_size=500)
    return {group_id: row.name for group_id, row in saved.items() if row.name}


def _replace_rules(load_balancer: AliyunLoadBalancer, instance: dict) -> None:
    """转发规则整体重建：规则只属于一个实例，先删后建最简单。

    目标只存服务器组 ID，组名由前端用组列表关联，省得组改名后规则行跟着脏。
    """
    AliyunLbRule.objects.filter(load_balancer=load_balancer).delete()
    rows = [
        AliyunLbRule(
            load_balancer=load_balancer,
            rule_id=str(rule.get("rule_id") or ""),
            rule_name=str(rule.get("rule_name") or ""),
            listener_port=str(rule.get("listener_port") or ""),
            listener_protocol=str(rule.get("listener_protocol") or ""),
            domain=str(rule.get("domain") or ""),
            url=str(rule.get("url") or ""),
            server_group_id=str(rule.get("server_group_id") or ""),
        )
        for rule in instance.get("rules") or []
        if rule.get("rule_id")
    ]
    AliyunLbRule.objects.bulk_create(rows, batch_size=500)


def _replace_profiles(load_balancer: AliyunLoadBalancer, instance: dict) -> None:
    """实例级修饰对象（ACL / 证书）：以 profile_id 为自然键逐条 upsert。

    这些对象可被多个实例复用，所以不只按实例删：先按 profile_id 更新 / 新建，
    实例下已消失的修饰对象由 prune 统一清理。
    """
    profiles = instance.get("profiles") or []
    for profile in profiles:
        profile_id = str(profile.get("profile_id") or "")
        if not profile_id:
            continue
        AliyunProfile.objects.update_or_create(
            profile_id=profile_id,
            defaults={
                "load_balancer": load_balancer,
                "name": str(profile.get("name") or ""),
                "profile_type": str(profile.get("profile_type") or AliyunProfile.ACL),
                "payload": profile.get("payload") or {},
                "description": str(profile.get("description") or ""),
            },
        )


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
            _replace_rules(load_balancer, instance)
            _replace_profiles(load_balancer, instance)
            seen.add(load_balancer.load_balancer_id)

        if prune and seen:
            # 修饰对象可能被其他实例共享，只删「挂在将被删除实例上、且没有被保留实例引用」的
            stale = AliyunLoadBalancer.objects.exclude(load_balancer_id__in=seen)
            AliyunProfile.objects.filter(load_balancer__in=stale).delete()
            stats.deleted = stale.count()
            stale.delete()
    return stats
