"""云 VPC 缓存写入（写入权归 assets）：采集结果 → 路由表。

VPC / VSwitch 的落库仍由各自的同步动作负责；本模块只补路由表这一层。
采集在 ``ingest/collectors/aliyun/vpc.py``，这里只写库、不发起网络请求。
约定见 handbook/assets.md「云资源缓存」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils.dateparse import parse_datetime

from assets.models import AliyunVRouterTable

#: 路由表级字段（路由条目与交换机列表单独处理）
_TABLE_FIELDS = ("route_table_name", "vrouter_id", "vpc_id", "route_table_type", "description", "resource_group_id")


@dataclass
class CloudVpcStats:
    """一次同步的增删统计。"""

    created: int = 0
    updated: int = 0
    deleted: int = 0

    def as_dict(self) -> dict[str, int]:
        return {"created": self.created, "updated": self.updated, "deleted": self.deleted}


def _as_datetime(value):
    """``CreationTime`` 兼容 ISO8601 字符串（阿里云此处为 UTC）。"""
    if not value:
        return None
    if hasattr(value, "year"):
        return value
    return parse_datetime(str(value).replace("Z", "+00:00"))


def apply_aliyun_route_tables(tables: list[dict], *, prune: bool = False) -> CloudVpcStats:
    """把采集到的路由表全量写进缓存表。

    ``prune`` 默认关闭：同一张表可能装着多账号 / 多地域资源，按「没出现」删会跨账号误删；
    空批（全部采集失败）同样不清库。
    """
    stats = CloudVpcStats()
    with transaction.atomic():
        seen: set[str] = set()
        for table in tables:
            route_table_id = str(table.get("route_table_id") or "")
            if not route_table_id:
                continue
            defaults: dict[str, Any] = {name: str(table.get(name) or "") for name in _TABLE_FIELDS}
            defaults["routes"] = table.get("routes") or []
            defaults["vswitch_ids"] = table.get("vswitch_ids") or []
            creation_time = _as_datetime(table.get("creation_time"))
            if creation_time is not None:
                defaults["creation_time"] = creation_time
            _, created = AliyunVRouterTable.objects.update_or_create(route_table_id=route_table_id, defaults=defaults)
            stats.created += 1 if created else 0
            stats.updated += 0 if created else 1
            seen.add(route_table_id)

        if prune and seen:
            stale = AliyunVRouterTable.objects.exclude(route_table_id__in=seen)
            stats.deleted = stale.count()
            stale.delete()
    return stats
