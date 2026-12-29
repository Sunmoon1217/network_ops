"""阿里云 VPC 路由表采集：只调 API、归一成可 JSON 序列化的 dict，不碰数据库。

调用的 API 只引用 core 的名称表（``aliyunapi.vpc.*``），本模块不 import 产品 SDK；
出站通道与名称表见 handbook/integrations.md「阿里云通道」。
落库在 ``assets.services.cloud_vpc.apply_aliyun_route_tables``（写入权归 assets）。
路由条目内嵌在路由表下、不单独立表，理由见 handbook/assets.md「云资源缓存」。
"""

from __future__ import annotations

from logging import getLogger

from core.integrations.aliyun import aliyunapi, vpc_call
from netops.observability import collect_stage

logger = getLogger(__name__)

#: 每页条数（DescribeRouteTables 走 PageNumber / PageSize 分页）
PAGE_SIZE = 100


def _pages(account: str) -> list[dict]:
    """按 PageNumber 翻页取全部路由表。"""
    items: list[dict] = []
    page = 1
    while True:
        payload = vpc_call(account, aliyunapi.vpc.route_tables, PageNumber=page, PageSize=PAGE_SIZE)
        batch = (payload.get("RouteTables") or {}).get("RouteTable") or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


def _routes(entry: dict) -> list[dict]:
    """路由条目归一：目标网段 / 条目类型 / 下一跳（类型 + ID + 地址）/ 状态。

    阿里云的 ``NextHopType`` 取值（Instance / VRouter / NatGateway / VpnGateway …）原样保留。
    """
    routes = []
    for route in (entry.get("RouteEntrys") or {}).get("RouteEntry") or []:
        routes.append(
            {
                "destination_cidr_block": str(route.get("DestinationCidrBlock") or ""),
                "type": str(route.get("Type") or ""),
                "next_hop_type": str(route.get("NextHopType") or ""),
                "next_hop_id": str(route.get("NextHopId") or ""),
                "next_hop_ip": str(route.get("NextHopIp") or route.get("NextHop") or ""),
                "status": str(route.get("Status") or ""),
                "description": str(route.get("Description") or ""),
            }
        )
    return routes


def _vswitch_ids(entry: dict) -> list[str]:
    """绑定的交换机 ID 列表（应答结构是 ``{"VSwitchId": [...]}``）。"""
    raw = entry.get("VSwitchIds")
    if isinstance(raw, dict):
        return [str(value) for value in raw.get("VSwitchId") or []]
    return [str(value) for value in raw or []]


def collect_route_tables(account: str | None = None) -> list[dict]:
    """采集一个账号下所有 VPC 路由表（含条目与绑定交换机）。

    ``account`` 未给时取配置里第一个凭据齐全的账号。
    """
    from core.integrations.config import load_aliyun_config
    from core.integrations.errors import IntegrationConnectionError

    cfg = load_aliyun_config()
    if not cfg["enabled"]:
        raise IntegrationConnectionError("阿里云未配置：请在后台「外部连接配置」中填写 region 与至少一套 AK/SK")
    if not account:
        account = next((name for name, cred in cfg["accounts"].items() if cred["access_key_id"] and cred["access_key_secret"]), "")
    target = str(account)

    with collect_stage("阿里云 VPC 路由表采集", account=target) as stage:
        tables = []
        for entry in _pages(target):
            route_table_id = str(entry.get("RouteTableId") or "")
            if not route_table_id:
                continue
            tables.append(
                {
                    "route_table_id": route_table_id,
                    "route_table_name": str(entry.get("RouteTableName") or ""),
                    "vrouter_id": str(entry.get("VRouterId") or entry.get("RouterId") or ""),
                    "vpc_id": str(entry.get("VpcId") or ""),
                    "route_table_type": str(entry.get("RouteTableType") or ""),
                    "description": str(entry.get("Description") or ""),
                    "resource_group_id": str(entry.get("ResourceGroupId") or ""),
                    "creation_time": entry.get("CreationTime") or "",
                    "vswitch_ids": _vswitch_ids(entry),
                    "routes": _routes(entry),
                }
            )
        stage.extra["route_tables"] = len(tables)
        stage.ok += 1
        return tables
