"""阿里云 VPC 路由表采集：只调 API、归一成可 JSON 序列化的 dict，不碰数据库。

出站统一走 ``AliyunASAPI``（``VPC_ROUTE_TABLE_LIST``，API 注册表见 ``core.integrations.aliyun.apis``）。
落库在 ``assets.services.cloud_vpc.apply_aliyun_route_tables``（写入权归 assets）。
路由条目内嵌在路由表下、不单独立表，理由见 handbook/assets.md「云资源缓存」。
"""

from __future__ import annotations

from logging import getLogger

from core.integrations.aliyun.apis import VPC_ROUTE_TABLE_LIST
from core.integrations.aliyun.client import AliyunASAPI

logger = getLogger(__name__)

#: 每页条数（DescribeRouteTables 走 PageNumber / PageSize 分页）
PAGE_SIZE = 100


def collect_route_tables(account: str | None = None) -> list[dict]:
    """采集一个账号下所有 VPC 路由表（含条目与绑定交换机）。

    ``account`` 缺省时取配置里第一个可用账号（复合键 ``云/账号`` 或云名）。
    """
    if not account:
        from core.integrations.config import load_aliyun_accounts

        accounts = load_aliyun_accounts()
        if not accounts:
            raise RuntimeError("阿里云未配置：请在后台「外部连接配置」中填写 region 与至少一套 AK/SK")
        account = accounts[0]["key"]

    api = AliyunASAPI(account)
    tables = []
    page = 1
    while True:
        payload = api.call(VPC_ROUTE_TABLE_LIST, PageNumber=page, PageSize=PAGE_SIZE)
        batch = ((payload.get("RouteTables") or {}).get("RouteTable")) or []
        for entry in batch:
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
        if len(batch) < PAGE_SIZE:
            return tables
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
