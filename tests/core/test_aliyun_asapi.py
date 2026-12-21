"""阿里云 ASAPI 通道：名称表与产品 SDK 对账、请求组装、信封解包、client 复用。

出站请求不触网：`AsapiRequest` 与 ASClient 都被替换成记录用的假对象。
"""

import importlib
import importlib.util
import json
from types import SimpleNamespace

import pytest

from core.integrations.aliyun import aliyunapi
from core.integrations.aliyun.client import ApiSpec
from core.integrations.aliyun.response import unwrap_asapi_payload
from core.models import IntegrationConfig, IntegrationCredential

#: 名称表里的产品 → 产品 SDK 包名（SDK 只作名称来源，不参与请求）
PRODUCT_PACKAGE = {"Ecs": "aliyunsdkecs", "Vpc": "aliyunsdkvpc", "Slb": "aliyunsdkslb"}


def _all_specs() -> list[ApiSpec]:
    """名称表里的全部 API 项。"""
    return [spec for product in vars(aliyunapi).values() for spec in vars(product).values()]


def _sdk_names(spec: ApiSpec) -> tuple[str, str, str, str]:
    """从产品 SDK 的 Request 类提取 (product, version, action, method)。

    ``aliyunsdkslb.request.v20140515`` 的包 ``__init__`` 是空的，``from pkg import XxxRequest``
    拿到的是子模块，因此这里按「包 + 版本目录 + 动作名 + Request」的路径显式导入。
    """
    module_name = f"{spec.action}Request"
    version_dir = f"v{spec.version.replace('-', '')}"
    module = importlib.import_module(f"{PRODUCT_PACKAGE[spec.product]}.request.{version_dir}.{module_name}")
    request = getattr(module, module_name)()
    return request.get_product(), request.get_version(), request.get_action_name(), request.get_method()


@pytest.mark.parametrize("spec", _all_specs(), ids=lambda spec: spec.action)
def test_api_name_matches_product_sdk(spec):
    """名称表逐项与产品 SDK 对齐——手写名称表唯一的出错方式就是抄错，这里钉住。"""
    if importlib.util.find_spec(PRODUCT_PACKAGE[spec.product]) is None:
        pytest.skip("产品 SDK 已移除，名称表成为唯一来源")
    assert _sdk_names(spec) == (spec.product, spec.version, spec.action, spec.method)


def test_api_names_are_unique():
    """同一个动作名不在表里重复出现（重复会让按动作名分发的假响应失真）。"""
    actions = [spec.action for spec in _all_specs()]
    assert len(actions) == len(set(actions))


class _RecordingRequest:
    """替身 AsapiRequest：记下网关装配与参数，不发请求。"""

    def __init__(self, product, version, action_name, asapi_gateway):
        self.product = product
        self.version = version
        self.action = action_name
        self.gateway = asapi_gateway
        self.method = None
        self.query: dict = {}

    def set_method(self, method):
        self.method = method

    def add_query_param(self, key, value):
        self.query[key] = value


class _RecordingClient:
    """替身 ASClient：记下走的是哪个 SDK 入口、请求装成了什么，不发请求。"""

    def __init__(self, payload=None, body=None):
        self.payload = payload
        #: 优先用 raw body（真实 SDK 返回 bytes，网关出错时可能不是 JSON）
        self.body = body
        self.requests: list[_RecordingRequest] = []
        self.calls: list[str] = []

    def _send(self, entry: str, request):
        self.calls.append(entry)
        self.requests.append(request)
        return self.body if self.body is not None else json.dumps(self.payload)

    def do_request(self, request):
        return self._send("do_request", request)

    def do_action_with_exception(self, request):
        return self._send("do_action_with_exception", request)


@pytest.fixture
def aliyun_prod(db):
    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou", endpoints={"Asapi": "asapi.example.com"})
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)
    return row


@pytest.fixture(autouse=True)
def _clear_client_cache():
    """ASClient 缓存是模块级的，清干净避免用例互串。"""
    from core.integrations.aliyun import client as client_module

    client_module._clients.clear()
    yield
    client_module._clients.clear()


@pytest.fixture
def spy(monkeypatch):
    """把 AsapiRequest 与 ASClient 换成记录用的假对象，返回记录请求的假 client。"""
    from core.integrations.aliyun import client as client_module

    recorder = _RecordingClient({"asapiSuccess": True, "LoadBalancers": {"LoadBalancer": [{"LoadBalancerId": "lb-1"}]}})
    monkeypatch.setattr(client_module, "AsapiRequest", _RecordingRequest)
    monkeypatch.setattr(client_module, "_client_for", lambda cfg: recorder)
    return recorder


def test_call_uses_do_request_entry(aliyun_prod, spy):
    """SDK 入口钉在 do_request：现场只有它实测可用，别被 deprecated 提示劝退换回 do_action_with_exception。"""
    from core.integrations.aliyun import AliyunASAPI

    AliyunASAPI("prod").call(aliyunapi.slb.list)

    assert spy.calls == ["do_request"]


def test_call_routes_through_asapi_gateway(aliyun_prod, spy):
    from core.integrations.aliyun import AliyunASAPI

    payload = AliyunASAPI("prod").call(aliyunapi.slb.list, PageNumber=1, PageSize=100)

    request = spy.requests[0]
    assert (request.product, request.version, request.action) == ("Slb", "2014-05-15", "DescribeLoadBalancers")
    assert request.gateway == "asapi.example.com"
    # 不显式设方法：AsapiRequest 默认 GET，显式 POST 会让 SDK 改走网关不认的 ASCM body 口径
    assert request.method is None
    assert request.query == {"PageNumber": 1, "PageSize": 100, "RegionId": "cn-hangzhou"}
    assert payload["LoadBalancers"]["LoadBalancer"][0]["LoadBalancerId"] == "lb-1"


def test_call_keeps_explicit_region_id(aliyun_prod, spy):
    from core.integrations.aliyun import AliyunASAPI

    AliyunASAPI("prod").call(aliyunapi.vpc.route_tables, RegionId="cn-beijing")

    assert spy.requests[0].query == {"RegionId": "cn-beijing"}


def test_call_fails_loudly_on_envelope_error(aliyun_prod, monkeypatch):
    """网关业务失败也回 HTTP 200：必须抛错，不能让采集把它读成「没有数据」。"""
    from core.integrations.aliyun import AliyunASAPI
    from core.integrations.aliyun import client as client_module

    recorder = _RecordingClient({"asapiSuccess": False, "code": "Forbidden", "message": "no permission"})
    monkeypatch.setattr(client_module, "AsapiRequest", _RecordingRequest)
    monkeypatch.setattr(client_module, "_client_for", lambda cfg: recorder)

    with pytest.raises(RuntimeError, match="no permission"):
        AliyunASAPI("prod").call(aliyunapi.slb.list)


def test_call_fails_loudly_on_unparsable_gateway_reply(aliyun_prod, monkeypatch):
    """网关回 4xx/5xx 时 ASClient 不抛异常、只把应答原样返回——空应答与非 JSON 应答都要报错。"""
    from core.integrations.aliyun import AliyunASAPI
    from core.integrations.aliyun import client as client_module

    monkeypatch.setattr(client_module, "AsapiRequest", _RecordingRequest)

    def route(body):
        recorder = _RecordingClient(body=body)
        monkeypatch.setattr(client_module, "_client_for", lambda cfg: recorder)
        return AliyunASAPI("prod")

    with pytest.raises(RuntimeError, match="无响应"):
        route(b"").call(aliyunapi.slb.list)

    with pytest.raises(RuntimeError, match="不是 JSON"):
        route(b"<html>502 Bad Gateway</html>").call(aliyunapi.slb.list)


def test_product_wrapper_rejects_foreign_api_name(aliyun_prod):
    """slb_call 传了 Vpc 的名称表项属于用错表，直接拒掉。"""
    from core.integrations.aliyun import slb_call

    with pytest.raises(ValueError, match="不能传"):
        slb_call("prod", aliyunapi.vpc.route_tables)


def test_asclient_is_reused_and_rebuilt_on_credential_change(db, monkeypatch):
    from core.integrations.aliyun import AliyunASAPI
    from core.integrations.aliyun import client as client_module

    created: list = []

    def _fake_as_client(**kwargs):
        client = SimpleNamespace(**kwargs, setSdkSource=lambda source: None)
        created.append(client)
        return client

    monkeypatch.setattr(client_module, "ASClient", _fake_as_client)
    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou", endpoints={"Asapi": "asapi.example.com"})
    IntegrationCredential.objects.create(config=row, name="采集", access_key_id="ak", access_key_secret="sk", is_default=True)

    assert AliyunASAPI("prod").client is AliyunASAPI("prod").client
    assert len(created) == 1

    # 后台换 AK：旧 client 带着旧凭据，不能继续复用
    IntegrationCredential.objects.filter(config=row).update(access_key_id="ak2")
    AliyunASAPI("prod")
    assert len(created) == 2


def test_unwrap_passes_through_plain_payload():
    """没有信封字段的应答按产品原生结果放行（不同网关版本信封不一致）。"""
    payload = {"RequestId": "r-1", "TotalCount": 0}
    assert unwrap_asapi_payload(payload, action="DescribeVpcs") is payload


def test_unwrap_rejects_non_dict_payload():
    with pytest.raises(RuntimeError, match="不是字典"):
        unwrap_asapi_payload(["unexpected"], action="DescribeVpcs")


def test_composite_account_key_uses_matching_credential(db, monkeypatch):
    """复合键 ``云/凭证名`` 取对应凭证的 AK/SK（SLB 同步链传的就是这个键）。"""
    from core.integrations.aliyun import AliyunASAPI
    from core.integrations.aliyun import client as client_module

    created: list = []

    def _fake_as_client(**kwargs):
        client = SimpleNamespace(**kwargs, setSdkSource=lambda source: None)
        created.append(client)
        return client

    monkeypatch.setattr(client_module, "ASClient", _fake_as_client)
    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou", endpoints={"Asapi": "asapi.example.com"})
    IntegrationCredential.objects.create(config=row, name="主账号", access_key_id="ak-main", access_key_secret="sk-main", is_default=True)
    IntegrationCredential.objects.create(config=row, name="子公司", access_key_id="ak-sub", access_key_secret="sk-sub")

    api = AliyunASAPI("prod/子公司")

    assert vars(api.client)["accessKeyId"] == "ak-sub" and vars(api.client)["accessKeySecret"] == "sk-sub"
