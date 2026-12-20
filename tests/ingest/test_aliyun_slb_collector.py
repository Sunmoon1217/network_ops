"""阿里云 SLB 采集器：按采集类型拆分的归一形状（分页 / 监听清单 / 组 / 默认后端 / 单监听详情）。

用假的 ``AliyunASAPI`` 驱动，不触网（真实调用需要云凭据，只在部署环境跑）；假对象的 ``call``
与通道同签名（``call(api_def, **params)`` + RegionId 注入 + 信封同层应答）。
"""

from ingest.collectors.aliyun import slb as collector

BALANCER = {
    "LoadBalancerId": "lb-xxxx",
    "LoadBalancerName": "prod-slb",
    "LoadBalancerStatus": "active",
    "BusinessStatus": "Normal",
    "LoadBalancerSpec": "slb.s2.small",
    "AddressType": "internet",
    "RegionId": "cn-hangzhou",
    "VpcId": "vpc-1",
    "VSwitchId": "vsw-1",
    "NetworkType": "vpc",
    "Address": "1.2.3.4",
    "AddressIPVersion": "ipv4",
    "InternetChargeType": "paybytraffic",
    "Bandwidth": 100,
    "ResourceGroupId": "rg-1",
    "CreateTime": "2026-01-02T03:04:05Z",
}

CERT = {"ServerCertificateId": "cert-1", "ServerCertificateName": "wild", "Fingerprint": "fp", "CommonName": "*.example.com", "Domain": "example.com", "ExpireTime": "2027-01-01"}
ACL = {"AclId": "acl-1", "AclName": "allow-office", "AddressIPVersion": "ipv4", "AclEntries": {"AclEntry": [{"entry": "10.0.0.0/8"}]}}

HTTP_LISTENER = {
    "LoadBalancerId": "lb-xxxx",
    "ListenerPort": 443,
    "ListenerProtocol": "https",
    "Status": "running",
    "BackendServerPort": 8080,
    "VServerGroupId": "rsp-1",
    "Description": "web",
}
TCP_LISTENER = {"LoadBalancerId": "lb-xxxx", "ListenerPort": 80, "ListenerProtocol": "tcp", "Status": "running"}

BACKEND = {"ServerId": "i-1", "ServerIp": "10.0.0.1", "Port": 8080, "Weight": 100, "Type": "ecs"}
MS_BACKENDS = [
    {"ServerId": "i-1", "ServerIp": "10.0.0.1", "Port": 8080, "Weight": 100, "IsBackup": False},
    {"ServerId": "i-3", "ServerIp": "10.0.0.3", "Port": 8080, "Weight": 100, "IsBackup": True},
]
DEFAULT_BACKENDS = [
    {"ServerId": "i-9", "ServerIp": "10.0.0.9", "Port": 9090, "Weight": 50, "Type": "ecs"},
    {"ServerId": "i-8", "ServerIp": "10.0.0.8", "Port": 9091, "Weight": 50, "Type": "eni"},
]

HTTPS_DETAIL = {
    "Status": "running",
    "BackendServerPort": 8080,
    "Scheduler": "wrr",
    "HealthCheck": "on",
    "HealthCheckType": "http",
    "HealthCheckUri": "/health",
    "ServerCertificateId": "cert-1",
    "TLSCipherPolicy": "tls-1",
    "VServerGroupId": "rsp-1",
    "AclId": "acl-1",
    "AclType": "white",
    "AclStatus": "on",
    "IdleTimeout": 15,
}


def _responses() -> dict:
    """API 短名称 → 应答体（信封外层由假对象补）。"""
    return {
        "slb_lb_list": {"LoadBalancers": {"LoadBalancer": [BALANCER]}},
        "slb_lb_attribute": {"BackendServers": {"BackendServer": DEFAULT_BACKENDS}},
        "slb_listener_list": {"Listeners": {"Listener": [HTTP_LISTENER, TCP_LISTENER]}},
        "slb_server_certificates": {"ServerCertificates": {"ServerCertificate": [CERT]}},
        "slb_acls": {"Acls": {"Acl": [ACL]}},
        "slb_group_list": {"VServerGroups": {"VServerGroup": [{"ServerGroupId": "rsp-1", "VServerGroupName": "web-group"}]}},
        "slb_master_slave_group_list": {
            "MasterSlaveServerGroups": {"MasterSlaveServerGroup": [{"MasterSlaveServerGroupId": "rsp-ms-1", "MasterSlaveServerGroupName": "ha-group"}]}
        },
        "slb_group_attribute": {"BackendServers": {"BackendServer": [BACKEND]}},
        "slb_master_slave_group_attribute": {"MasterSlaveBackendServers": {"MasterSlaveBackendServer": MS_BACKENDS}},
        "slb_listener_detail_https": HTTPS_DETAIL,
        "slb_listener_detail_tcp": {"Status": "running", "Scheduler": "wrr", "HealthCheck": "off", "VServerGroupId": "rsp-1"},
    }


def _patch_api(monkeypatch, overrides: dict | None = None):
    """把采集器里的 AliyunASAPI 换成假类：按 API 短名称分发，overrides 可替换单个响应或抛错。

    Returns:
        ``(calls, FakeASAPI)``——``calls`` 记录 ``(action, params)``，断言出站参数用。
    """
    responses = _responses()
    responses.update(overrides or {})
    calls: list[tuple[str, dict]] = []

    class FakeASAPI:
        region = "cn-hangzhou"

        def __init__(self, account: str):
            self.account = account

        def call(self, api_def, **params):
            # 与通道同约定：RegionId 注入、信封与产品字段同层
            params.setdefault("RegionId", self.region)
            calls.append((api_def.action, params))
            payload = responses[api_def.name]
            if isinstance(payload, Exception):
                raise payload
            return {"asapiSuccess": True, **payload}

    monkeypatch.setattr(collector, "AliyunASAPI", FakeASAPI)
    return calls, FakeASAPI


# 账号级清单（无参数，一次拉全）


def test_collect_instances_normalizes_fields(monkeypatch):
    calls, _ = _patch_api(monkeypatch)
    instances = collector.collect_instances("prod/主账号")

    assert len(instances) == 1
    instance = instances[0]
    assert (instance["load_balancer_id"], instance["address"], instance["spec_type"]) == ("lb-xxxx", "1.2.3.4", "slb.s2.small")
    assert instance["region_id"] == "cn-hangzhou"
    assert calls and calls[0][1]["RegionId"] == "cn-hangzhou"


def test_collect_instances_paginates_by_page_number(monkeypatch):
    # 每页 2 条：第一页满页、第二页不足即停
    monkeypatch.setattr(collector, "PAGE_SIZE", 2)

    class PagedAPI:
        region = "cn-hangzhou"

        def __init__(self, account):
            self.pages = [  # 第一页满 2 条，第二页 1 条
                {"asapiSuccess": True, "LoadBalancers": {"LoadBalancer": [BALANCER, dict(BALANCER, LoadBalancerId="lb-2")]}},
                {"asapiSuccess": True, "LoadBalancers": {"LoadBalancer": [dict(BALANCER, LoadBalancerId="lb-3")]}},
            ]
            self.cursor = 0

        def call(self, api_def, **params):
            assert api_def.action == "DescribeLoadBalancers"
            payload = self.pages[self.cursor]
            self.cursor += 1
            return payload

    monkeypatch.setattr(collector, "AliyunASAPI", PagedAPI)
    instances = collector.collect_instances("prod/主账号")
    assert [item["load_balancer_id"] for item in instances] == ["lb-xxxx", "lb-2", "lb-3"]


def test_collect_listeners_paginates_by_next_token(monkeypatch):
    class TokenAPI:
        region = "cn-hangzhou"

        def __init__(self, account):
            self.pages = [
                {"asapiSuccess": True, "Listeners": {"Listener": [HTTP_LISTENER]}, "NextToken": "tok"},
                {"asapiSuccess": True, "Listeners": {"Listener": [TCP_LISTENER]}},
            ]
            self.cursor = 0

        def call(self, api_def, **params):
            assert api_def.action == "DescribeLoadBalancerListeners"
            # 账号级无参数调用：不传 LoadBalancerId
            assert "LoadBalancerId" not in params
            payload = self.pages[self.cursor]
            self.cursor += 1
            # 第二次调用应带上 NextToken
            if self.cursor == 2:
                assert params.get("NextToken") == "tok"
            return payload

    monkeypatch.setattr(collector, "AliyunASAPI", TokenAPI)
    listeners = collector.collect_listeners("prod/主账号")
    assert [(item["load_balancer_id"], item["port"], item["protocol"], item["server_group_id"]) for item in listeners] == [
        ("lb-xxxx", "443", "HTTPS", "rsp-1"),
        ("lb-xxxx", "80", "TCP", ""),
    ]


def test_collect_certificates_and_acls_share_profile_shape(monkeypatch):
    _patch_api(monkeypatch)

    certs = collector.collect_certificates("prod/主账号")
    assert certs == [
        {
            "profile_id": "cert-1",
            "name": "wild",
            "profile_type": "server_certificate",
            "region": "cn-hangzhou",
            "payload": {"fingerprint": "fp", "common_name": "*.example.com", "domain": "example.com", "expire_time": "2027-01-01"},
            "description": "wild",
        }
    ]

    acls = collector.collect_acls("prod/主账号")
    assert acls[0]["profile_id"] == "acl-1" and acls[0]["profile_type"] == "acl" and acls[0]["region"] == "cn-hangzhou"
    assert acls[0]["payload"]["entries"] == {"AclEntry": [{"entry": "10.0.0.0/8"}]}


# 实例级清单（需要 LoadBalancerId）


def test_collect_server_groups_lists_identity_only(monkeypatch):
    calls, _ = _patch_api(monkeypatch)

    groups = collector.collect_server_groups("prod/主账号", "lb-xxxx")
    assert groups == [
        {"server_group_id": "rsp-1", "name": "web-group", "group_type": "vserver"},
        {"server_group_id": "rsp-ms-1", "name": "ha-group", "group_type": "master_slave"},
    ]
    # 列表调用带实例参数，后端不在这里采
    assert calls[0] == ("DescribeVServerGroups", {"LoadBalancerId": "lb-xxxx", "RegionId": "cn-hangzhou"})


def test_collect_instance_backends_reads_attribute(monkeypatch):
    _patch_api(monkeypatch)

    backends = collector.collect_instance_backends("prod/主账号", "lb-xxxx")
    assert [(item["server_id"], item["port"], item["weight"]) for item in backends] == [("i-9", "9090", 50), ("i-8", "9091", 50)]


# 逐个详情（需要组 ID / 实例 + 端口）


def test_collect_group_backends_covers_both_group_types(monkeypatch):
    _patch_api(monkeypatch)

    backends = collector.collect_group_backends("prod/主账号", "vserver", "rsp-1")
    assert backends == [{"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100, "server_type": "ecs", "is_backup": False}]

    ms_backends = collector.collect_group_backends("prod/主账号", "master_slave", "rsp-ms-1")
    assert [item["is_backup"] for item in ms_backends] == [False, True]


def test_collect_group_backends_failure_raises_for_task(monkeypatch):
    _patch_api(monkeypatch, {"slb_group_attribute": RuntimeError("denied")})

    try:
        collector.collect_group_backends("prod/主账号", "vserver", "rsp-1")
    except RuntimeError as exc:
        assert "denied" in str(exc)
    else:
        raise AssertionError("应上抛由任务侧补失败记录")


def test_collect_listener_detail_merges_listener_and_protocol_fields(monkeypatch):
    _patch_api(monkeypatch)

    detail = collector.collect_listener_detail("prod/主账号", "lb-xxxx", "443", "https")
    assert detail["status"] == "running"
    assert detail["server_group_id"] == "rsp-1"
    assert detail["scheduler"] == "wrr"
    assert detail["health_check"] == {"HealthCheck": "on", "HealthCheckType": "http", "HealthCheckUri": "/health"}
    assert detail["certificate_id"] == "cert-1" and detail["tls_cipher_policy_id"] == "tls-1"
    assert detail["acl_id"] == "acl-1" and detail["acl_status"] == "on"
    assert detail["idle_timeout"] == 15


def test_collect_listener_detail_unknown_protocol_and_failure(monkeypatch):
    _patch_api(monkeypatch, {"slb_listener_detail_tcp": RuntimeError("denied")})

    # 未知协议给空 dict；单监听失败也不上抛（身份行已落库，详情下轮再补）
    assert collector.collect_listener_detail("prod/主账号", "lb-xxxx", "8080", "SCTP") == {}
    assert collector.collect_listener_detail("prod/主账号", "lb-xxxx", "80", "tcp") == {}
