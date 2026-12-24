"""阿里云出站通道：产品 API 名称表 + ASAPI 网关调用。

配置来源：``core.IntegrationConfig`` 里 ``system=aliyun`` 的行——一朵云一个 ``instance``
（prod/test），云内每条 ``IntegrationCredential`` 是一条 AK/SK 凭证（见
``core/integrations/config.py``）。``AliyunASAPI`` 的 ``account`` 是复合键 ``云/凭证名``，
只传云名时回落该云的默认凭证。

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

from core.integrations.config import load_aliyun_config, resolve_aliyun_account
from core.integrations.errors import IntegrationConnectionError

from .response import unwrap_asapi_payload

#: 产品 SDK 各 Request 类的口径（多为 POST），只作名称表记录与对账；ASAPI 出站不显式设方法，
#: 用 AsapiRequest 的默认 GET（见 AliyunASAPI.call）
DEFAULT_METHOD = "POST"


@dataclass(frozen=True)
class ApiSpec:
    """一个产品 API 的名称：ASAPI 转发所需的全部定位信息（不含参数）。"""

    product: str
    version: str
    action: str
    #: 产品 SDK 的口径，仅作记录；不参与出站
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
        rules=ApiSpec("Slb", "2014-05-15", "DescribeRules"),
        health_status=ApiSpec("Slb", "2014-05-15", "DescribeHealthStatus"),
        vserver_groups=ApiSpec("Slb", "2014-05-15", "DescribeVServerGroups"),
        vserver_group_attribute=ApiSpec("Slb", "2014-05-15", "DescribeVServerGroupAttribute"),
        master_slave_server_groups=ApiSpec("Slb", "2014-05-15", "DescribeMasterSlaveServerGroups"),
        master_slave_server_group_attribute=ApiSpec("Slb", "2014-05-15", "DescribeMasterSlaveServerGroupAttribute"),
        acls=ApiSpec("Slb", "2014-05-15", "DescribeAccessControlLists"),
        acl_attribute=ApiSpec("Slb", "2014-05-15", "DescribeAccessControlListAttribute"),
        server_certificates=ApiSpec("Slb", "2014-05-15", "DescribeServerCertificates"),
    ),
)


def _config(account: str) -> dict:
    """解析出站配置：全局「已配置」门禁 + 账号级 AK/SK（``account`` 认复合键与云名回落）。"""
    cfg = load_aliyun_config()
    if not cfg["enabled"]:
        raise ImproperlyConfigured("阿里云未配置：请在后台「外部连接配置」中添加 system=aliyun 的账号行，并填写 region 与 AK/SK")
    try:
        acc = resolve_aliyun_account(account)
    except ImproperlyConfigured as exc:
        raise ImproperlyConfigured(f"阿里云 {account} 账号未配置访问密钥（后台「外部连接配置」中 system=aliyun 的实例行及凭证）") from exc
    return {
        "account": acc["key"],
        "access_key_id": acc["access_key_id"],
        "access_key_secret": acc["access_key_secret"],
        "region": acc["region"] or cfg["region"],
        "endpoints": {**cfg["endpoints"], **acc["endpoints"]},
        "timeout": acc["timeout"] or cfg["timeout"],
    }


#: ASClient 复用缓存：一次同步要发几十次请求，不能每次重建。key 带上 AK 与 region，
#: 后台改了凭据或区域就自然换 key，不需要额外的失效接口。
_clients: dict[tuple, ASClient] = {}


def _client_for(cfg: dict) -> ASClient:
    """取（或首建）该账号的 ASClient；``verify=False`` 沿用网关自签证书的现状。"""
    key = (cfg["account"], cfg["access_key_id"], cfg["region"], cfg["timeout"])
    client = _clients.get(key)
    if client is None:
        client = ASClient(
            accessKeyId=cfg["access_key_id"],
            accessKeySecret=cfg["access_key_secret"],
            regionId=cfg["region"],
            timeout=cfg["timeout"],
            verify=False,
        )
        client.setSdkSource("network_ops")
        # 不动 sign_with_asapi：默认 0 就是标准 RPC 签名口径（call() 不显式设方法、走 GET）。
        # 在这里手动置 1 会让探活命令的 --call 对比失去意义，也掩盖真实的出站口径。
        _clients[key] = client
    return client


#: 「没响应」在传输层分不清原因，排查顺序固定写进错误里，省得现场从头猜
TRIAGE = "按序排查：网关地址与端口可达、该 action 已在网关注册、进程 *_proxy 未劫持内网地址"

#: ASAPI 实际出站方法：不显式设方法，就是 AsapiRequest 的默认 GET（见 AliyunASAPI.call）
EFFECTIVE_METHOD = "GET"


def _call_error(spec: ApiSpec, endpoint: str, timeout: int, reason: str, triage: bool = False) -> IntegrationConnectionError:
    """出站失败统一成一条带上下文的错误：动作 / 方法 / 网关 / 超时都写进去。

    Args:
        spec: 名称表项（``aliyunapi.<产品>.<动作>``），取 action 拼进错误文案。
        endpoint: ASAPI 网关地址。
        timeout: 本次调用的超时秒数。
        reason: 失败原因（SDK 异常文本，或空应答的说明）。方法取 EFFECTIVE_METHOD（真实出站口径），
            不用 spec.method——那只是产品 SDK 的记录值，写进错误里会把排障带偏。
        triage: 是否追加 TRIAGE 排查方向；空应答分不清网关不可达还是 action 未注册。
    """
    message = f"阿里云 ASAPI 调用失败：{spec.action}（{EFFECTIVE_METHOD} {endpoint}，超时 {timeout}s）- {reason}"
    if triage or "timed out" in reason:
        message += f"。{TRIAGE}"
    return IntegrationConnectionError(message)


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
        self.client = _client_for(cfg)

    def call(self, spec: ApiSpec, **params: Any) -> dict[str, Any]:
        """调一个产品 API，返回解包后的业务 dict。

        Args:
            spec: 名称表项（``aliyunapi.<产品>.<动作>``），提供 product / version / action（method 只作记录）
            **params: 业务参数，值须是标量，或已按阿里云口径展平的键（``Tag.1.Key``）；
                ``RegionId`` 未传时按配置的 region 注入

        Returns:
            网关应答的业务字典（ASAPI 信封已校验）。

        Raises:
            RuntimeError: 传输异常，或网关业务失败（``asapiSuccess`` 为假）——不会静默返回空数据。
        """
        request = AsapiRequest(product=spec.product, version=spec.version, action_name=spec.action, asapi_gateway=self.endpoint)
        # 不显式设方法：AsapiRequest 默认 GET（RpcRequest 传 mt.GET），参数全进 query 并按标准 RPC
        # 签名，网关认这个。显式设 POST 会让 _make_http_response 改走 ASCM body 口径——body 里再塞
        # 一份 Product / Version / Action / Format 并加 x-ascm-sign-version，现场实测网关不认。
        params.setdefault("RegionId", self.region)
        for key, value in params.items():
            request.add_query_param(key, value)
        try:
            # 用 do_request 而不是 do_action_with_exception：它是 ASAPI 的既定入口，现场验证可用的就是它。
            # （do_request 内部会置 sign_with_asapi=1，但那个标志只在 POST 分支起作用；现在不显式设方法
            # 走 GET，两个入口在传输层等价，保留 do_request 只认现场结论。）
            response = self.client.do_request(request)
        except (ClientException, ServerException) as exc:
            raise _call_error(spec, self.endpoint, self.timeout, str(exc)) from exc
        # do_request 只取 body、不抛传输异常（超时与连接失败都落到这里）；ASClient 又把服务端异常
        # 检测注释掉了（_handle_single_request 里 _get_server_exception 那行），网关回 4xx/5xx 也只
        # 把应答原样返回。所以空应答必须当成错误，且只能从应答本身判错。
        if not response:
            raise _call_error(spec, self.endpoint, self.timeout, "网关无响应（do_request 不抛传输异常，超时与连接失败都表现为空应答）", triage=True)
        try:
            payload = json.loads(cast(str, response))
        except ValueError:
            raise IntegrationConnectionError(f"阿里云 ASAPI 调用失败：{spec.action}，网关 {self.endpoint} 的应答不是 JSON：{str(response)[:200]}") from None
        return unwrap_asapi_payload(payload, action=spec.action)
