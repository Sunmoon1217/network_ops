"""阿里云 API 清单：短名称 → product / version / action 的声明式注册表。

出站统一走 ASAPI 网关（``AliyunASAPI.call``），**不引用产品 SDK 的请求类**；新增采集面时在
``APIS`` 里登记一条（短名称跨代码引用），调用方只传业务参数。现场只有 ASAPI 网关、没有产品
openapi 直连，见 handbook/integrations.md「阿里云通道」。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class AliyunApi:
    """一条阿里云 API 的定义。

    Args:
        name: 短名称（``APIS`` 的键，跨代码引用）
        product: 产品代码（ASAPI 出站的 product 参数，如 "Slb"）
        version: API 版本（如 "2014-05-15"）
        action: Action 名（如 "DescribeLoadBalancers"）
    """

    name: str
    product: str
    version: str
    action: str


def _api(name: str, product: str, version: str, action: str) -> AliyunApi:
    """登记一条 API（name 与产品语义的缩写前缀，便于清单里按域扫读）。"""
    return AliyunApi(name=name, product=product, version=version, action=action)


# ECS（云服务器）
ECS_INSTANCE_LIST = _api("ecs_instance_list", "Ecs", "2014-05-26", "DescribeInstances")
ECS_INSTANCE_ATTRIBUTE = _api("ecs_instance_attribute", "Ecs", "2014-05-26", "DescribeInstanceAttribute")

# VPC（专有网络）
VPC_LIST = _api("vpc_list", "Vpc", "2016-04-28", "DescribeVpcs")
VPC_ATTRIBUTE = _api("vpc_attribute", "Vpc", "2016-04-28", "DescribeVpcAttribute")
VPC_ROUTE_TABLE_LIST = _api("vpc_route_table_list", "Vpc", "2016-04-28", "DescribeRouteTables")

# SLB（传统型负载均衡）
SLB_LB_LIST = _api("slb_lb_list", "Slb", "2014-05-15", "DescribeLoadBalancers")
SLB_LB_ATTRIBUTE = _api("slb_lb_attribute", "Slb", "2014-05-15", "DescribeLoadBalancerAttribute")
SLB_LISTENER_LIST = _api("slb_listener_list", "Slb", "2014-05-15", "DescribeLoadBalancerListeners")
SLB_LISTENER_DETAIL_TCP = _api("slb_listener_detail_tcp", "Slb", "2014-05-15", "DescribeLoadBalancerTCPListenerAttribute")
SLB_LISTENER_DETAIL_UDP = _api("slb_listener_detail_udp", "Slb", "2014-05-15", "DescribeLoadBalancerUDPListenerAttribute")
SLB_LISTENER_DETAIL_HTTP = _api("slb_listener_detail_http", "Slb", "2014-05-15", "DescribeLoadBalancerHTTPListenerAttribute")
SLB_LISTENER_DETAIL_HTTPS = _api("slb_listener_detail_https", "Slb", "2014-05-15", "DescribeLoadBalancerHTTPSListenerAttribute")
SLB_GROUP_LIST = _api("slb_group_list", "Slb", "2014-05-15", "DescribeVServerGroups")
SLB_MASTER_SLAVE_GROUP_LIST = _api("slb_master_slave_group_list", "Slb", "2014-05-15", "DescribeMasterSlaveServerGroups")
SLB_GROUP_ATTRIBUTE = _api("slb_group_attribute", "Slb", "2014-05-15", "DescribeVServerGroupAttribute")
SLB_MASTER_SLAVE_GROUP_ATTRIBUTE = _api("slb_master_slave_group_attribute", "Slb", "2014-05-15", "DescribeMasterSlaveServerGroupAttribute")
SLB_SERVER_CERTIFICATES = _api("slb_server_certificates", "Slb", "2014-05-15", "DescribeServerCertificates")
SLB_ACLS = _api("slb_acls", "Slb", "2014-05-15", "DescribeAccessControlLists")

#: 全部已登记 API（键 = 短名称）
APIS: dict[str, AliyunApi] = {
    api.name: api
    for api in (
        ECS_INSTANCE_LIST,
        ECS_INSTANCE_ATTRIBUTE,
        VPC_LIST,
        VPC_ATTRIBUTE,
        VPC_ROUTE_TABLE_LIST,
        SLB_LB_LIST,
        SLB_LB_ATTRIBUTE,
        SLB_LISTENER_LIST,
        SLB_LISTENER_DETAIL_TCP,
        SLB_LISTENER_DETAIL_UDP,
        SLB_LISTENER_DETAIL_HTTP,
        SLB_LISTENER_DETAIL_HTTPS,
        SLB_GROUP_LIST,
        SLB_MASTER_SLAVE_GROUP_LIST,
        SLB_GROUP_ATTRIBUTE,
        SLB_MASTER_SLAVE_GROUP_ATTRIBUTE,
        SLB_SERVER_CERTIFICATES,
        SLB_ACLS,
    )
}
