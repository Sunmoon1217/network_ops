"""云 SLB 配置行写入（写入权归 configs）：采集结果 → 实例 / 监听 / 服务器组 / 后端。

采集在 ``ingest/collectors/aliyun/slb.py``（只调 API 出 dict），本模块只落库，按采集的
两层形状分两个入口：``apply_aliyun_lb_inventory``（实例 + 监听身份）与
``apply_aliyun_slb_detail``（单实例的组 / 后端 / 协议参数 / 转发规则）；
``apply_aliyun_profiles`` 写账号级的 ACL 与证书。老的全量形状走 ``apply_aliyun_slb``（二者组合）。

单实例的子表按「先删后建」刷新；``prune=True`` 时删掉本次未出现的实例——默认关闭，
同一张表可能装着不同账号 / 地域的资源，按「没出现」删会跨账号误删。
字段映射见 handbook/assets.md「云平台 SLB」。
"""

from __future__ import annotations

from dataclasses import dataclass
from logging import getLogger
from typing import Any

from django.db import transaction
from django.utils.dateparse import parse_datetime

from configs.models import AliyunLbBackendServer, AliyunLbListener, AliyunLbRule, AliyunLbServerGroup, AliyunLoadBalancer, AliyunProfile, AliyunProtocol

logger = getLogger(__name__)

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


def _write_listener_rows(load_balancer: AliyunLoadBalancer, listeners: list[dict]) -> None:
    """监听身份行整体重建：(前端端口, 协议) 是监听的唯一身份。

    只写身份与描述；关联服务器组与协议参数由详情层的 ``_write_protocol_rows`` 补——清单层
    拿不到 ``VServerGroupId``（它在监听属性接口里）。
    """
    AliyunLbListener.objects.filter(load_balancer=load_balancer).delete()
    rows = [
        AliyunLbListener(
            load_balancer=load_balancer,
            port=str(listener["port"]),
            protocol=str(listener.get("protocol") or ""),
            status=str(listener.get("status") or ""),
            backend_port=str(listener.get("backend_port") or ""),
            server_group_id=str(listener.get("server_group_id") or ""),
            server_group_name="",
            description=str(listener.get("description") or ""),
        )
        for listener in listeners
        if listener.get("port")
    ]
    AliyunLbListener.objects.bulk_create(rows, batch_size=500)


def _write_protocol_rows(load_balancer: AliyunLoadBalancer, listeners: list[dict], group_names: dict[str, str]) -> None:
    """协议参数块重建（1:1），并回填监听行的关联服务器组。

    只处理库里已存在的监听行：详情任务可能跑在清单之后，实例期间被 prune 掉的监听不该复活。
    """
    saved = {(row.port, row.protocol): row for row in AliyunLbListener.objects.filter(load_balancer=load_balancer)}
    AliyunProtocol.objects.filter(listener__in=list(saved.values())).delete()

    protocol_rows = []
    touched = []
    for listener in listeners:
        target = saved.get((str(listener.get("port") or ""), str(listener.get("protocol") or "")))
        if target is None:
            continue
        server_group_id = str(listener.get("server_group_id") or "")
        target.server_group_id = server_group_id
        target.server_group_name = group_names.get(server_group_id, "")
        touched.append(target)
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
    AliyunLbListener.objects.bulk_update(touched, ["server_group_id", "server_group_name"], batch_size=500)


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


def apply_aliyun_profiles(profiles: list[dict], *, prune: bool = False) -> CloudLbStats:
    """账号级修饰对象（ACL / 服务器证书）：按 ``profile_id`` upsert，**不挂实例**。

    这些是账号级资源、可被多实例复用，所以不再由实例逐个写入（旧实现每个实例都写一遍全量
    清单，还会把 ``load_balancer`` 外键改成最后处理到的那个实例）。FK 留空即「账号级、跨实例
    共享」，删实例不会带走它们。

    ``prune`` 只清「本次覆盖到的类型里、本次没出现的」旧行，且空批不清空——与实例侧同口径。
    """
    stats = CloudLbStats()
    with transaction.atomic():
        seen: set[str] = set()
        kinds: set[str] = set()
        for profile in profiles:
            profile_id = str(profile.get("profile_id") or "")
            if not profile_id:
                continue
            profile_type = str(profile.get("profile_type") or AliyunProfile.ACL)
            payload = profile.get("payload") or {}
            _, created = AliyunProfile.objects.update_or_create(
                profile_id=profile_id,
                defaults={
                    "name": str(profile.get("name") or ""),
                    "profile_type": profile_type,
                    "payload": payload,
                    "description": str(profile.get("description") or ""),
                },
            )
            stats.created += 1 if created else 0
            stats.updated += 0 if created else 1
            seen.add(profile_id)
            kinds.add(profile_type)

        if prune and seen:
            stale = AliyunProfile.objects.filter(profile_type__in=kinds).exclude(profile_id__in=seen)
            stats.deleted = stale.count()
            stale.delete()
    return stats


def apply_aliyun_lb_inventory(instances: list[dict], listeners: list[dict] | None = None, *, prune: bool = False) -> CloudLbStats:
    """清单层落库：实例行 + 监听身份行。

    Args:
        instances: 账号级实例清单（``collect_load_balancers`` 的产出）。
        listeners: 账号级监听清单（``collect_listeners`` 的产出），按 ``load_balancer_id`` 归到各实例。
            实例清单里没有的监听直接丢弃——实例行无处可挂，下一轮清单会带上。
        prune: 删掉本次未出现的实例（含子表级联）。默认关闭，同一张表可能装着不同账号 / 地域的资源。

    Returns:
        统计只计实例行的增 / 改 / 删（监听与子表随实例重建，计数没有意义）。
    """
    stats = CloudLbStats()
    by_lb: dict[str, list[dict]] = {}
    for listener in listeners or []:
        by_lb.setdefault(str(listener.get("load_balancer_id") or ""), []).append(listener)

    with transaction.atomic():
        seen: set[str] = set()
        for instance in instances:
            load_balancer_id = str(instance.get("load_balancer_id") or "")
            if not load_balancer_id:
                continue
            load_balancer = _write_instance(instance, stats)
            _write_listener_rows(load_balancer, by_lb.get(load_balancer_id) or [])
            seen.add(load_balancer_id)

        if prune and seen:
            stale = AliyunLoadBalancer.objects.exclude(load_balancer_id__in=seen)
            stats.deleted = stale.count()
            stale.delete()
    return stats


def apply_aliyun_slb_detail(load_balancer_id: str, detail: dict) -> None:
    """详情层落库（单实例）：服务器组与后端、协议参数块、转发规则。

    实例行不存在就静默跳过：详情任务在清单落库之后才投递，中间实例可能已被 prune 或本就不属于
    本账号；为它重建一行反而会绕过清单层的 prune 语义。
    """
    load_balancer = AliyunLoadBalancer.objects.filter(load_balancer_id=load_balancer_id).first()
    if load_balancer is None:
        logger.warning("云 SLB 实例不存在，跳过详情落库 %s", load_balancer_id)
        return
    listeners = detail.get("listeners") or []
    with transaction.atomic():
        group_names = _replace_server_groups(load_balancer, detail)
        # 监听属性整块失败（空列表）时不动协议行：属性接口挂了不该清掉上一轮的好数据
        if listeners:
            _write_protocol_rows(load_balancer, listeners, group_names)
        _replace_rules(load_balancer, detail)


def apply_aliyun_slb(instances: list[dict], *, prune: bool = False) -> CloudLbStats:
    """把「一份实例 dict 带全部子结构」的老形状一次落库 = 清单层 + 逐实例详情层。

    扇出路径（``ingest.tasks`` 的阿里云 SLB 任务）直接调那两个分步入口，不走这里；保留它是为了
    本进程一次跑完的调用方与老形状测试。
    """
    listeners = [dict(listener, load_balancer_id=instance["load_balancer_id"]) for instance in instances for listener in instance.get("listeners") or []]
    stats = apply_aliyun_lb_inventory(instances, listeners, prune=prune)
    for instance in instances:
        if instance.get("load_balancer_id"):
            apply_aliyun_slb_detail(instance["load_balancer_id"], instance)
            apply_aliyun_profiles(instance.get("profiles") or [])
    return stats
