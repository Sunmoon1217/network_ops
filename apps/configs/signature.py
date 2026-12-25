"""配置对象的内容哈希与归一化（地址簿 / 服务 / 策略，后续 GTM/LTM 等对象可复用）。

三层对象各自有 hash：``address_book_hash`` / ``service_hash`` 算对象内容，
``policy_hash`` 引用被引用的地址/服务对象 hash（共享依赖变化自动传导）。
通用入口是 ``object_hash(kind, payload)``，新增对象域（GTM/LTM 等）直接调用即可。

为什么放 configs：Saver 写库后即可算每策略签名随重建任务下发；``analysis.policy_expand``
反向 import 本模块，保证 Saver 与展开使用同一套归一规则（地址组展开、服务四元组、
ICMP/占位服务、action 兜底），防漂移。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from typing import Any, Iterable

from django.db.models import Prefetch

#: 协议维度的「任意」哨兵（protocol 字段的合法取值之一）
ANY = "any"
#: 地址维度的「任意」哨兵三段：0.0.0.0/0
ANY_ADDR: tuple[str, int, str] = ("0.0.0.0", 0, "")

#: 归一化后的地址三段：(ip, 前缀长度, 范围结束地址)
AddrPart = tuple[str, int, str]
#: 唯一键十一元组（展开结果的流键）
ComboKey = tuple[str, int, str, str, int, str, str, str, str, str, str]


def canon_ip(value: Any) -> str | None:
    """IP 规范化：IPv6 大小写/压缩写法必须落到同一个键。委托给 ``netops.utils.ip``。"""
    from netops.utils.ip import canon_ip_or_none

    return canon_ip_or_none(value)


def host_part(ip: str) -> AddrPart:
    """单 IP → 三段（前缀长度按地址族取满：v4=32、v6=128）。"""
    return (ip, 32 if ipaddress.ip_address(ip).version == 4 else 128, "")


def addr_parts(book) -> list[AddrPart]:
    """一条 AddressBook 记录 → 归一化后的地址三段列表（组会展开成多个成员）。"""
    kind = book.address_type
    if kind == "host":
        ip = canon_ip(book.ip_address)
        return [host_part(ip)] if ip else [ANY_ADDR]
    if kind == "subnet":
        if book.ip_address and book.ip_netmask is not None:
            try:
                network = ipaddress.ip_network(f"{book.ip_address}/{book.ip_netmask}", strict=False)
                return [(str(network.network_address), network.prefixlen, "")]
            except ValueError:
                pass
        ip = canon_ip(book.ip_address)
        return [host_part(ip)] if ip else [ANY_ADDR]
    if kind == "range":
        start, end = canon_ip(book.ip_start), canon_ip(book.ip_end)
        return [(start, 0, end)] if start and end else [ANY_ADDR]
    if kind == "addressbook":
        parts: list[AddrPart] = []
        seen: set[AddrPart] = set()
        for child in book.children.all():
            for part in addr_parts(child):
                if part not in seen:
                    seen.add(part)
                    parts.append(part)
        return parts or [ANY_ADDR]
    return [ANY_ADDR]


def dim_parts(books: Iterable) -> list[AddrPart]:
    """一个地址维度（M2M 查询集）→ 去重后的三段列表；空维度回退 ``[ANY_ADDR]``。"""
    parts: list[AddrPart] = []
    seen: set[AddrPart] = set()
    for book in books:
        for part in addr_parts(book):
            if part not in seen:
                seen.add(part)
                parts.append(part)
    return parts or [ANY_ADDR]


def service_parts(service) -> tuple[str, str, str, str]:
    """一条 Service → ``(protocol, port, port2, service_name)``（与展开同源）。"""
    from netops.utils.ports import normalize_port

    if service.placeholder:
        return (ANY, "", "", str(service.name).strip().lower())

    protocol = str(service.protocol or "").strip().lower() or ANY
    if protocol == "icmp":
        return (protocol, "", "", "")
    port, port2 = normalize_port(service.port, service.port2)
    return (protocol, port, port2, "")


def policy_action(policy) -> str:
    """策略动作归一（小写 allow/deny 兜底，模型 choices 管不到手工数据）。"""
    action = str(policy.action or "allow").strip().lower() or "allow"
    return action if action in ("allow", "deny") else "allow"


def context_of(policy) -> dict[str, Any]:
    """一条策略 → 流上下文载荷（设备信息冗余进来，查询时免 join）。"""
    return {
        "device_id": policy.device_id,
        "hostname": policy.device.hostname,
        "policy_pk": policy.pk,
        "policy_id": policy.policy_id,
        "name": policy.name,
        "action": policy.action,
        "order": policy.order,
        "enabled": policy.enabled,
    }


def device_policies(device):
    """一台设备的策略查询集（prefetch 地址组与端口定义，按 order 排序）。"""
    from configs.models import AddressBook, Policy

    return (
        Policy.objects.filter(device=device)
        .select_related("device")
        .prefetch_related(
            Prefetch("source_addresses", queryset=AddressBook.objects.prefetch_related("children")),
            Prefetch("destination_addresses", queryset=AddressBook.objects.prefetch_related("children")),
            "services",
        )
        .order_by("order")
    )


def object_hash(kind: str, payload) -> str:
    """配置对象通用内容哈希（``kind`` 区分对象域，避免不同类同内容碰撞）。

    ``payload`` 必须是可 JSON 序列化的规范结构（调用方先归一/排序）；改算法或字段语义
    要提升版本号（例如 kind 前加 ``v2:``），否则旧基线会被当成新对象。
    """
    serialized = json.dumps({"kind": kind, "payload": payload}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.blake2b(serialized.encode(), digest_size=16).hexdigest()


def address_book_hash(book) -> str:
    """地址簿对象的哈希：归一展开后的地址三段集合（组递归展开，嵌套成员变化会传导）。

    两个内容展开一致的地址对象 hash 相同（改名不影响访问流键）；组改成员/类型/网段
    会改变 hash，进而通过策略的引用集合传导到引用它的策略签名。
    """
    return object_hash("address_book", sorted(set(addr_parts(book))))


def service_hash(service) -> str:
    """服务对象的哈希：归一后的 ``(protocol, port, port2, service_name)``。

    占位服务按名字、ICMP 清端口、端口范围归一都在 ``service_parts`` 里（与展开同源）。
    """
    return object_hash("service", list(service_parts(service)))


def policy_hash(policy) -> str:
    """单条策略的展开输入签名：引用地址对象/服务对象的 hash 集合 + action + context。

    policy 不直接对原始地址/端口算 hash，而是引用 ``address_book_hash`` / ``service_hash``：
    被引用的地址簿组或服务定义变了，引用它的策略 hash 自动跟着变（共享依赖自动传播）。
    """
    payload = {
        "policy_pk": policy.pk,
        "action": policy_action(policy),
        "sources": sorted({address_book_hash(book) for book in policy.source_addresses.all()}),
        "destinations": sorted({address_book_hash(book) for book in policy.destination_addresses.all()}),
        "services": sorted({service_hash(service) for service in policy.services.all()}),
        "context": context_of(policy),
    }
    return object_hash("policy", payload)


def device_policy_hashes(device) -> dict[int, str]:
    """设备每条策略的展开输入签名 ``{policy.pk: sig}``（策略增量的对比基线）。"""
    return {policy.pk: policy_hash(policy) for policy in device_policies(device)}
