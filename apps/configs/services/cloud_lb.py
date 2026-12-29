"""云 SLB 配置行写入（写入权归 configs）：采集结果 → 实例 / 修饰对象 / 监听 / 服务器组 / 后端。

采集在 ``ingest/collectors/aliyun/slb.py``（只调 API 出 dict），本模块按采集类型分层落库，
与任务拆分一一对应：账号级列表（实例 / 监听清单 / 证书 / ACL）、逐实例的服务器组清单 /
默认后端 / 后端健康状态与转发规则、逐组的后端、逐监听的协议参数。``account`` 是采集来源账号（复合键 ``云/账号``），实例与
修饰对象的 prune 都以它为范围（同一张表装多朵云多账号的资源，按「没出现」删必须限定账号）。
字段映射见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils.dateparse import parse_datetime

from configs.models import AliyunLbBackendServer, AliyunLbDefaultBackend, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol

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


# 实例行（账号级列表）


def apply_aliyun_instances(items: list[dict], *, account: str, resource_set: str = "", environment: str = "prod", prune: bool = False) -> CloudLbStats:
    """实例行 upsert（account / 资源集 / 环境记采集来源）；``prune`` 删掉**该账号**下本次未出现的实例（子表级联）。

    prune 双重保险：空批不删（采集失败 ≠ 云上没有实例）；只删本轮出现过的**地域**——
    列表 API 按 RegionId 拉取，同一账号其它地域的资源不在本批里，按「没出现」删会误删。
    """
    stats = CloudLbStats()
    with transaction.atomic():
        seen: set[str] = set()
        for item in items:
            load_balancer_id = str(item.get("load_balancer_id") or "")
            if not load_balancer_id:
                continue
            defaults: dict[str, Any] = {name: str(item.get(name) or "") for name in _INSTANCE_FIELDS}
            defaults["resource_set"] = resource_set
            defaults["environment"] = environment
            # 数值字段单独处理：空值要保持 None，不能落成空串
            defaults["bandwidth"] = _as_int(item.get("bandwidth"))
            createtime = _as_datetime(item.get("createtime"))
            if createtime is not None:
                defaults["createtime"] = createtime
            _, created = AliyunLoadBalancer.objects.update_or_create(account=account, load_balancer_id=load_balancer_id, defaults=defaults)
            stats.created += 1 if created else 0
            stats.updated += 0 if created else 1
            seen.add(load_balancer_id)

        if prune and seen:
            regions = {str(item.get("region_id") or "") for item in items} - {""}
            stale = AliyunLoadBalancer.objects.filter(account=account).exclude(load_balancer_id__in=seen)
            if regions:
                stale = stale.filter(region_id__in=regions)
            stats.deleted = stale.count()
            stale.delete()
    return stats


# 修饰对象清单（账号级）：证书 / ACL


def apply_aliyun_profiles(items: list[dict], *, account: str, profile_type: str, prune: bool = False) -> CloudLbStats:
    """账号级修饰对象 upsert（``profile_type`` 限定本批类型）；prune 删该账号该类型下未出现的对象。

    这些对象可跨实例复用，不挂实例；证书 / ACL 清单是地域级资源，行上记 ``region``、
    prune 只圈本轮出现过的地域。空批不删（采集失败 ≠ 云上没有对象）。
    """
    stats = CloudLbStats()
    with transaction.atomic():
        seen: set[str] = set()
        for item in items:
            profile_id = str(item.get("profile_id") or "")
            if not profile_id:
                continue
            _, created = AliyunProfile.objects.update_or_create(
                account=account,
                profile_id=profile_id,
                defaults={
                    "name": str(item.get("name") or ""),
                    "profile_type": profile_type,
                    "region": str(item.get("region") or ""),
                    "payload": item.get("payload") or {},
                    "description": str(item.get("description") or ""),
                },
            )
            stats.created += 1 if created else 0
            stats.updated += 0 if created else 1
            seen.add(profile_id)

        if prune and seen:
            regions = {str(item.get("region") or "") for item in items} - {""}
            stale = AliyunProfile.objects.filter(account=account, profile_type=profile_type).exclude(profile_id__in=seen)
            if regions:
                stale = stale.filter(region__in=regions)
            stats.deleted = stale.count()
            stale.delete()
    return stats


# 实例级详情：服务器组清单、监听身份行、组后端


def apply_aliyun_server_groups(load_balancer_id: str, groups: list[dict]) -> int:
    """单实例的服务器组清单按「先删后建」重建（只落身份行；后端由逐组任务写）。

    实例行由列表任务先落；实例不存在（并发被删 / 列表任务未跑）抛 ``DoesNotExist`` 由调用方记录。

    Returns:
        落库的组数。
    """
    groups = [group for group in groups if group.get("server_group_id")]
    with transaction.atomic():
        load_balancer = AliyunLoadBalancer.objects.get(load_balancer_id=load_balancer_id)
        AliyunLbServerGroup.objects.filter(load_balancer=load_balancer).delete()
        AliyunLbServerGroup.objects.bulk_create(
            (
                AliyunLbServerGroup(
                    server_group_id=str(group["server_group_id"]),
                    name=str(group.get("name") or ""),
                    group_type=str(group.get("group_type") or AliyunLbServerGroup.VSERVER),
                    load_balancer=load_balancer,
                )
                for group in groups
            ),
            batch_size=500,
        )
    return len(groups)


def apply_aliyun_group_backends(server_group_id: str, backends: list[dict]) -> int:
    """单服务器组的后端成员按「先删后建」重建（逐组任务）；组不存在抛 ``DoesNotExist``。

    主备组的两个后端靠 ``is_backup`` 标记主 / 备。

    Returns:
        落库的后端数。
    """
    with transaction.atomic():
        server_group = AliyunLbServerGroup.objects.get(server_group_id=server_group_id)
        rows = []
        for backend in backends:
            server_id = str(backend.get("server_id") or backend.get("address") or "")
            if not server_id:
                continue
            rows.append(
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
        AliyunLbBackendServer.objects.filter(server_group=server_group).delete()
        AliyunLbBackendServer.objects.bulk_create(rows, batch_size=500)
    return len(rows)


def apply_aliyun_instance_backends(load_balancer_id: str, backends: list[dict]) -> int:
    """实例的默认后端服务器组按「先删后建」重建（逐实例任务）。

    数据源是 ``DescribeLoadBalancerAttribute`` 的 ``BackendServers``；实例不存在抛 ``DoesNotExist``。

    Returns:
        落库的后端数。
    """
    with transaction.atomic():
        load_balancer = AliyunLoadBalancer.objects.get(load_balancer_id=load_balancer_id)
        rows = []
        for backend in backends:
            server_id = str(backend.get("server_id") or backend.get("address") or "")
            if not server_id:
                continue
            rows.append(
                AliyunLbDefaultBackend(
                    load_balancer=load_balancer,
                    server_id=server_id,
                    address=str(backend.get("address") or ""),
                    port=str(backend.get("port") or ""),
                    weight=_as_int(backend.get("weight")),
                    server_type=str(backend.get("server_type") or ""),
                )
            )
        AliyunLbDefaultBackend.objects.filter(load_balancer=load_balancer).delete()
        AliyunLbDefaultBackend.objects.bulk_create(rows, batch_size=500)
    return len(rows)


def apply_aliyun_listeners(items: list[dict], *, account: str) -> dict[str, int]:
    """监听身份行落库（账号级清单，一次拉全）。

    按响应里的 ``LoadBalancerId`` 归到实例名下，每个实例按「先删后建」重建。

    实例行不存在（监听列表与实例列表并发、实例本轮已被删）的监听跳过并计数，下轮同步补齐；
    ``server_group_name`` 冗余组名从已落的组表回填（组清单任务晚到时由监听详情任务补）。

    Returns:
        ``{"stored": n, "skipped": m}``
    """
    by_instance: dict[str, list[dict]] = {}
    for listener in items:
        load_balancer_id = str(listener.get("load_balancer_id") or "")
        if listener.get("port") and load_balancer_id:
            by_instance.setdefault(load_balancer_id, []).append(listener)

    stored = 0
    skipped = 0
    with transaction.atomic():
        group_names = dict(AliyunLbServerGroup.objects.values_list("server_group_id", "name"))
        # load_balancer_id 已不是单列唯一（unique 键在 (account, load_balancer_id)），手工建映射
        instances = {row.load_balancer_id: row for row in AliyunLoadBalancer.objects.filter(account=account, load_balancer_id__in=list(by_instance))}
        for load_balancer_id, listeners in by_instance.items():
            load_balancer = instances.get(load_balancer_id)
            if load_balancer is None:
                skipped += len(listeners)
                continue
            AliyunLbListener.objects.filter(load_balancer=load_balancer).delete()
            AliyunLbListener.objects.bulk_create(
                (
                    AliyunLbListener(
                        load_balancer=load_balancer,
                        port=str(listener["port"]),
                        protocol=str(listener.get("protocol") or ""),
                        status=str(listener.get("status") or ""),
                        backend_port=str(listener.get("backend_port") or ""),
                        server_group_id=str(listener.get("server_group_id") or ""),
                        server_group_name=group_names.get(str(listener.get("server_group_id") or ""), ""),
                        description=str(listener.get("description") or ""),
                    )
                    for listener in listeners
                ),
                batch_size=500,
            )
            stored += len(listeners)
    return {"stored": stored, "skipped": skipped}


# 单监听详情：监听行更新 + 协议参数

#: 监听详情 → 协议参数块的字段映射（缺失键按空值 / None 落库）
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


def apply_aliyun_listener_detail(load_balancer_id: str, port: str, protocol: str, detail: dict) -> bool:
    """单监听详情落库：更新监听行（状态 / 后端端口 / 组关联 + 冗余组名）并 upsert 协议参数。

    Returns:
        ``False`` = 监听行不存在（实例列表尚未落库或已被重建），调用方记日志跳过。
    """
    with transaction.atomic():
        try:
            listener = AliyunLbListener.objects.get(load_balancer__load_balancer_id=load_balancer_id, port=str(port), protocol=protocol.upper())
        except AliyunLbListener.DoesNotExist:
            return False

        listener.status = detail.get("status") or listener.status
        listener.backend_port = detail.get("backend_port") or listener.backend_port
        listener.server_group_id = detail.get("server_group_id") or listener.server_group_id
        if listener.server_group_id:
            listener.server_group_name = AliyunLbServerGroup.objects.filter(server_group_id=listener.server_group_id).values_list("name", flat=True).first() or ""
        listener.save(update_fields=("status", "backend_port", "server_group_id", "server_group_name", "updated_at"))

        defaults: dict[str, Any] = {name: str(detail.get(name) or "") for name in _PROTOCOL_TEXT_FIELDS}
        for name in _PROTOCOL_INT_FIELDS:
            defaults[name] = _as_int(detail.get(name))
        AliyunProtocol.objects.update_or_create(
            listener=listener,
            defaults={"protocol": listener.protocol, "port": listener.port, "health_check": detail.get("health_check") or {}, **defaults},
        )
        return True


# 实例级运行态：后端健康状态与七层转发规则（逐实例任务）


def _health_of(health: dict[str, str], server_id: str, address: str, port: str) -> str:
    """后端健康状态按「后端标识:后端端口」匹配；云侧只给 IP 时用地址兜底，匹配不到留空。"""
    return health.get(f"{server_id}:{port}") or health.get(f"{address}:{port}") or ""


def apply_aliyun_instance_health_rules(load_balancer_id: str, health: dict[str, str], rules: list[dict]) -> dict[str, int]:
    """单实例的运行态落库：健康状态更新到**已存在的**后端行，转发规则先删后建。

    健康状态是 ``DescribeHealthStatus`` 的运行态（normal / abnormal / unavailable），按
    「后端标识:后端端口」匹配；后端行由逐组任务先删后建，本任务先到时匹配不到的记录
    丢弃（下轮同步补齐，与监听清单的 skipped 口径一致）。规则只属于一个实例，整体重建；
    目标只存服务器组 ID，组名由前端用组列表关联，省得组改名后规则行跟着脏。

    Returns:
        ``{"health_matched": n, "rules": n}``。
    """
    matched = 0
    with transaction.atomic():
        load_balancer = AliyunLoadBalancer.objects.get(load_balancer_id=load_balancer_id)
        backends = AliyunLbBackendServer.objects.filter(server_group__load_balancer=load_balancer)
        for backend in backends:
            status = _health_of(health, backend.server_id, backend.address, backend.port)
            if status and backend.health_status != status:
                backend.health_status = status
                backend.save(update_fields=["health_status", "updated_at"])
            matched += 1 if status else 0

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
            for rule in rules
            if rule.get("rule_id")
        ]
        AliyunLbRule.objects.bulk_create(rows, batch_size=500)
    return {"health_matched": matched, "rules": len(rows)}
