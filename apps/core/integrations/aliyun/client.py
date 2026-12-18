"""阿里云 SDK 客户端：按账户（生产/测试）+ 产品获取预配置的 AcsClient。

配置来源：``core.IntegrationConfig`` 里 ``system=aliyun`` 的行——每个 ``instance``
（prod/test）一套 AK/SK，region 与各产品 endpoint 由这些行共同提供（见
``core/integrations/config.py``）。
"""

import json
from types import SimpleNamespace as Ns
from typing import cast

from aliyunsdkasapi.AsapiRequest import AsapiRequest
from aliyunsdkasapi.ASClient import ASClient
from aliyunsdkcore.acs_exception.exceptions import ClientException, ServerException
from aliyunsdkcore.client import AcsClient
from django.core.exceptions import ImproperlyConfigured

from core.integrations.config import load_aliyun_config

aliyunapi_ecs = Ns(
    list=Ns(product="Ecs", version="2014-05-26", action="DescribeInstances"),
    info=Ns(product="Ecs", version="2014-05-26", action="DescribeInstanceAttribute"),
)

aliyunapi_vpc = Ns(
    list=Ns(product="Vpc", version="2016-04-28", action="DescribeVpcs"),
    info=Ns(product="Vpc", version="2016-04-28", action="DescribeVpcAttribute"),
)

aliyunapi_slb = Ns(
    list=Ns(product="Slb", version="2014-05-15", action="DescribeLoadBalancers"),
    info=Ns(product="Slb", version="2014-05-15", action="DescribeLoadBalancerAttribute"),
)


aliyunapi = Ns(
    ecs=aliyunapi_ecs,
    vpc=aliyunapi_vpc,
    slb=aliyunapi_slb,
)


def _config(account: str) -> dict:
    """统一「是否已配置」：配置层算好全局 enabled，账号级再校验一次。"""
    cfg = load_aliyun_config()
    if not cfg["enabled"]:
        raise ImproperlyConfigured("阿里云未配置：请在后台「外部连接配置」中添加 system=aliyun 的账号行，并填写 region 与 AK/SK")
    acc = cfg["accounts"].get(account)
    if not acc or not acc["access_key_id"] or not acc["access_key_secret"]:
        raise ImproperlyConfigured(f"阿里云 {account} 账号未配置访问密钥（后台「外部连接配置」中 system=aliyun, instance={account}）")
    return cfg


def get_client(account: str = "prod", product: str = "") -> AcsClient:
    """按账户名 + 产品代码获取预配置的 AcsClient。

    Args:
        account: "prod" | "test"
        product: 产品代码 "Ecs" / "Vpc" / "Slb" / "Sls"；为空则不绑定产品 endpoint

    Note:
        直连产品 endpoint 的路径，现场只有 ASAPI 网关时不可用——出站请求一律走
        ``AliyunASAPI``。见 handbook/integrations.md「阿里云通道」。
    """
    cfg = _config(account)
    acc = cfg["accounts"][account]
    client = AcsClient(
        acc["access_key_id"],
        acc["access_key_secret"],
        cfg["region"],
    )
    if product:
        ep = cfg["endpoints"].get(product)
        if ep:
            client.add_endpoint(cfg["region"], product, ep)
    return client


class AliyunASAPI:
    def __init__(self, account: str = "prod"):
        cfg = _config(account)
        self.account = account
        self.client = ASClient(
            accessKeyId=cfg["accounts"][account]["access_key_id"],
            accessKeySecret=cfg["accounts"][account]["access_key_secret"],
            regionId=cfg["region"],
            timeout=cfg["timeout"],
            verify=False,
        )
        self.client.setSdkSource("network_ops")
        self.endpoint = cfg["endpoints"].get("Asapi")

    def call(self, product: str, version: str, action: str, params: dict, method: str = "GET") -> dict:
        request = AsapiRequest(product=product, version=version, action_name=action, asapi_gateway=self.endpoint)
        request.set_method(method)
        for key, value in params.items():
            request.add_query_param(key, value)
        try:
            response = self.client.do_action_with_exception(request)
            return json.loads(cast(str, response))
        except (ClientException, ServerException) as e:
            raise RuntimeError(f"阿里云 ASAPI 调用失败：{action}，错误信息：{e}") from e
