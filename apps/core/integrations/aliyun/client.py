"""阿里云出站通道：产品 API 名称表 + ASAPI 网关调用。

配置来源：``core.IntegrationConfig`` 里 ``system=aliyun`` 的行——每个 ``instance``
（prod/test）一套 AK/SK，region 与 ASAPI 网关 endpoint 由这些行共同提供（见
``core/integrations/config.py``）。

现场只有 ASAPI 网关、没有产品 openapi 直连，所以这里**不提供产品 endpoint 的 client**：
``aliyunapi`` 只是各产品 API 的名称清单（product / version / action / method），出站一律
``AliyunASAPI(account).call(spec, **params)``。见 handbook/integrations.md「阿里云通道」。
"""

import json
from dataclasses import dataclass
from types import SimpleNamespace as Ns
from typing import Any, cast

from aliyunsdkasapi.AsapiRequest import AsapiRequest
from aliyunsdkasapi.ASClient import ASClient
from aliyunsdkcore.acs_exception.exceptions import ClientException, ServerException
from django.core.exceptions import ImproperlyConfigured

from core.integrations.config import load_aliyun_config

from .response import unwrap_asapi_payload

#: 网关按产品 SDK 的口径收 POST；名称表未显式给出时统一按 POST
DEFAULT_METHOD = "POST"


@dataclass(frozen=True)
class ApiSpec:
    """一个产品 API 的名称：ASAPI 转发所需的全部定位信息（不含参数）。"""

    product: str
    version: str
    action: str
    method: str = DEFAULT_METHOD


# 产品 API 名称清单。逐项与产品 SDK 的 Request 类对齐，由 tests/core/test_aliyun_asapi.py 对账；
# 新增动作只改这里，采集器不 import 产品 SDK。
aliyunapi = Ns(
    ecs=Ns(
        list=ApiSpec("Ecs", "2014-05-26", "DescribeInstances"),
        info=ApiSpec("Ecs", "2014-05-26", "DescribeInstanceAttribute"),
    ),
    vpc=Ns(
        list=ApiSpec("Vpc", "2016-04-28", "DescribeVpcs"),
        info=ApiSpec("Vpc", "2016-04-28", "DescribeVpcAttribute"),
        route_tables=ApiSpec("Vpc", "2016-04-28", "DescribeRouteTables"),
    ),
    slb=Ns(
        list=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancers"),
        info=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerAttribute"),
        listeners=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerListeners"),
        tcp_listener=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerTCPListenerAttribute"),
        udp_listener=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerUDPListenerAttribute"),
        http_listener=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerHTTPListenerAttribute"),
        https_listener=ApiSpec("Slb", "2014-05-15", "DescribeLoadBalancerHTTPSListenerAttribute"),
        vserver_groups=ApiSpec("Slb", "2014-05-15", "DescribeVServerGroups"),
        vserver_group_attribute=ApiSpec("Slb", "2014-05-15", "DescribeVServerGroupAttribute"),
        master_slave_server_groups=ApiSpec("Slb", "2014-05-15", "DescribeMasterSlaveServerGroups"),
        acls=ApiSpec("Slb", "2014-05-15", "DescribeAccessControlLists"),
        server_certificates=ApiSpec("Slb", "2014-05-15", "DescribeServerCertificates"),
        tls_cipher_policies=ApiSpec("Slb", "2014-05-15", "ListTLSCipherPolicies"),
    ),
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


#: ASClient 复用缓存：一次同步要发几十次请求，不能每次重建。key 带上 AK 与 region，
#: 后台改了凭据或区域就自然换 key，不需要额外的失效接口。
_clients: dict[tuple, ASClient] = {}


def _client_for(cfg: dict, account: str) -> ASClient:
    """取（或首建）该账号的 ASClient；``verify=False`` 沿用网关自签证书的现状。"""
    acc = cfg["accounts"][account]
    key = (account, acc["access_key_id"], cfg["region"], cfg["timeout"])
    client = _clients.get(key)
    if client is None:
        client = ASClient(
            accessKeyId=acc["access_key_id"],
            accessKeySecret=acc["access_key_secret"],
            regionId=cfg["region"],
            timeout=cfg["timeout"],
            verify=False,
        )
        client.setSdkSource("network_ops")
        # ASCM 签名模式：body 按 JSON 发并带 x-ascm-sign-version: 1.0（aliyunsdkasapi/client.py
        # 的 _make_http_response 按这个标志分叉）。SDK 只在已废弃的 do_request() 里置位，而
        # do_request 会吞掉传输异常，所以这里手动置位、继续用 do_action_with_exception。
        # 不置位时 body 是 form 编码且没有签名头，网关不认——症状是请求无响应直到 read timed out。
        # 两种模式可用 manage.py probe_aliyun_api --sign ascm|rpc 现场对比。
        client.sign_with_asapi = 1
        _clients[key] = client
    return client


def _call_error(spec: ApiSpec, endpoint: str, timeout: int, exc: Exception) -> RuntimeError:
    """出站失败统一成一条带上下文的错误：动作 / 方法 / 网关 / 超时都写进去。

    网关不可达与 action 未注册在传输层都只表现为「没响应」，所以超时额外给排查方向。
    """
    message = f"阿里云 ASAPI 调用失败：{spec.action}（{spec.method} {endpoint}，超时 {timeout}s）- {exc}"
    if "timed out" in str(exc):
        message += "。网关无响应，按序排查：网关地址与端口可达、该 action 已在网关注册、进程 *_proxy 未劫持内网地址"
    return RuntimeError(message)


class AliyunASAPI:
    """ASAPI 网关通道。构造很轻（ASClient 走模块级缓存），可以按调用点直接 new。"""

    def __init__(self, account: str = "prod"):
        cfg = _config(account)
        self.account = account
        self.region = cfg["region"]
        self.timeout = cfg["timeout"]
        self.endpoint = (cfg["endpoints"].get("Asapi") or "").strip()
        if not self.endpoint:
            raise ImproperlyConfigured(f"阿里云 {account} 账号缺少 ASAPI 网关地址（后台「外部连接配置」system=aliyun 行的 endpoints 里填 Asapi）")
        self.client = _client_for(cfg, account)

    def call(self, spec: ApiSpec, **params: Any) -> dict[str, Any]:
        """调一个产品 API，返回解包后的业务 dict。

        Args:
            spec: 名称表项（``aliyunapi.<产品>.<动作>``），提供 product / version / action / method
            **params: 业务参数，值须是标量，或已按阿里云口径展平的键（``Tag.1.Key``）；
                ``RegionId`` 未传时按配置的 region 注入

        Returns:
            网关应答的业务字典（ASAPI 信封已校验）。

        Raises:
            RuntimeError: 传输异常，或网关业务失败（``asapiSuccess`` 为假）——不会静默返回空数据。
        """
        request = AsapiRequest(product=spec.product, version=spec.version, action_name=spec.action, asapi_gateway=self.endpoint)
        request.set_method(spec.method)
        params.setdefault("RegionId", self.region)
        for key, value in params.items():
            request.add_query_param(key, value)
        try:
            response = self.client.do_action_with_exception(request)
        except (ClientException, ServerException) as exc:
            raise _call_error(spec, self.endpoint, self.timeout, exc) from exc
        # ASClient 把服务端异常检测注释掉了（aliyunsdkasapi/client.py 的 _handle_single_request），
        # 网关回 4xx/5xx 不抛异常、只把应答原样返回，所以只能从应答本身判错。
        if not response:
            raise RuntimeError(f"阿里云 ASAPI 调用失败：{spec.action}，网关 {self.endpoint} 返回空响应")
        try:
            payload = json.loads(cast(str, response))
        except ValueError as exc:
            raise RuntimeError(f"阿里云 ASAPI 调用失败：{spec.action}，网关 {self.endpoint} 的应答不是 JSON：{str(response)[:200]}") from exc
        return unwrap_asapi_payload(payload, action=spec.action)
