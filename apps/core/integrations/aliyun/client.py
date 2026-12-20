"""阿里云 ASAPI 通道：账号装配（复合键 ``云/账号``）+ 无状态出站调用与响应解包。

放在 core 是因为它提供的是「平台 ↔ 外部平台」的通道能力，多个域（采集 / 下发 / MCP）
都要用；它无状态，不注册 provider——调用方直接 ``from core.integrations.aliyun import ...``。
出站统一走 ASAPI 网关（现场没有产品 openapi 直连），API 的 product / version / action 在
``core.integrations.aliyun.apis`` 注册表里，不引用产品 SDK 的请求类。
"""

import json
from typing import cast

from aliyunsdkasapi.AsapiRequest import AsapiRequest
from aliyunsdkasapi.ASClient import ASClient
from aliyunsdkcore.acs_exception.exceptions import ClientException, ServerException
from django.core.exceptions import ImproperlyConfigured

from core.integrations.aliyun.apis import AliyunApi
from core.integrations.aliyun.response import asapi_payload
from core.integrations.config import resolve_aliyun_account


def _account_config(account: str) -> dict:
    """账号 → 凭据与 region / endpoints；支持复合键 ``云/账号`` 与旧云名（默认凭证）。"""
    from core.integrations.config import load_aliyun_config

    if not load_aliyun_config()["enabled"]:
        raise ImproperlyConfigured("阿里云未配置：请在后台「外部连接配置」中添加 system=aliyun 的云行，并填写 region 与 AK/SK")
    try:
        return resolve_aliyun_account(account)
    except ImproperlyConfigured:
        raise ImproperlyConfigured(f"阿里云账号 {account} 未配置访问密钥（后台「外部连接配置」中 system=aliyun 云行下的凭证）") from None


class AliyunASAPI:
    def __init__(self, account: str = "prod"):
        cfg = _account_config(account)
        self.account = account
        self.region = cfg["region"]
        self.client = ASClient(
            accessKeyId=cfg["access_key_id"],
            accessKeySecret=cfg["access_key_secret"],
            regionId=cfg["region"],
            timeout=cfg["timeout"],
            verify=False,
        )
        self.client.setSdkSource("network_ops")
        self.endpoint = cfg["endpoints"].get("Asapi")

    def call(self, api: AliyunApi, **params) -> dict:
        """调用一条已登记的 API，返回信封校验后的产品响应。

        Args:
            api: ``apis.APIS`` 里登记的 API 定义（product / version / action）
            **params: 业务参数；``RegionId`` 未传时注入账号 region

        Returns:
            产品响应 dict（含 RequestId 与业务字段，信封已校验）。

        Raises:
            django.core.exceptions.ImproperlyConfigured: 账号未配置
            RuntimeError: ASAPI 网关调用失败（签名 / 网络 / 服务端错误）
            ValueError: 应答缺信封或 ``asapiSuccess`` 为假（带回 message）
        """
        params.setdefault("RegionId", self.region)
        request = AsapiRequest(product=api.product, version=api.version, action_name=api.action, asapi_gateway=self.endpoint)
        for key, value in params.items():
            request.add_query_param(key, value)
        try:
            response = self.client.do_action_with_exception(request)
        except (ClientException, ServerException) as e:
            raise RuntimeError(f"阿里云 ASAPI 调用失败：{api.action}，错误信息：{e}") from e
        return asapi_payload(json.loads(cast(str, response)))
