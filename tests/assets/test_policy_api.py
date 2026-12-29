"""访问策略列表接口的跨表展示测试。

`PolicySerializer` 把三个 M2M（源/目的 AddressBook、服务 Service）预格式化成
`*_display` 字符串数组，`PolicyViewSet` 用 `prefetch_related` 一次取回——
本文件同时守展示内容与「不逐行查询」（N+1）两件事。
"""

import pytest

from assets.models import Device
from configs.models import AddressBook, Policy, Service

URL = "/api/configs/policies/"


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="firewall")


def _policy_with_refs(device: Device) -> Policy:
    source = AddressBook.objects.create(device=device, name="office", address_type="subnet", ip_start="10.0.0.0", ip_end="10.0.0.255", ip_netmask="24")
    destination = AddressBook.objects.create(device=device, name="srv", address_type="subnet", ip_start="10.0.0.8", ip_end="10.0.0.8", ip_netmask="32")
    service = Service.objects.create(device=device, name="HTTP", protocol="tcp", port="80")
    policy = Policy.objects.create(device=device, policy_id="1", order=1, name="allow-office", action="allow", enabled=True, log=True)
    policy.source_addresses.set([source])
    policy.destination_addresses.set([destination])
    policy.services.set([service])
    return policy


@pytest.mark.django_db
def test_list_returns_display_strings_for_cross_table_fields(api_client):
    """源/目的地址与端口以格式化字符串返回，前端不必再解析地址簿结构"""
    device = _device("api-pol-a")
    _policy_with_refs(device)

    row = api_client.get(URL).json()["results"][0]

    assert row["device_hostname"] == "api-pol-a"
    assert row["policy_id"] == "1"
    assert row["action"] == "allow"
    assert row["enabled"] is True
    assert row["log"] is True
    assert row["source_addresses_display"] == ["office(10.0.0.0/24)"]
    # host 条目也带名字（M2M 按 AddressBook Meta 的 name 排序返回）
    assert row["destination_addresses_display"] == ["srv(10.0.0.8)"]
    assert row["services_display"] == ["tcp/80"]
    # M2M 主键字段仍在（编辑表单要写回）
    assert len(row["source_addresses"]) == 1


@pytest.mark.django_db
def test_placeholder_service_displays_name(api_client):
    """占位服务（服务表没有定义段的内置服务）展示服务名，不展示占位的 any。"""
    device = _device("api-pol-placeholder")
    service = Service.objects.create(device=device, name="HTTP", protocol="any", port="", port2="", placeholder=True)
    policy = Policy.objects.create(device=device, policy_id="3", order=1, name="builtin", action="allow")
    policy.services.set([service])

    row = api_client.get(URL).json()["results"][0]

    assert row["services_display"] == ["HTTP"]


@pytest.mark.django_db
def test_empty_match_conditions_display_as_any(api_client):
    """没有关联地址/服务时 display 为空数组（前端约定显示 any）"""
    device = _device("api-pol-empty")
    Policy.objects.create(device=device, policy_id="9", order=1, name="any-any", action="deny")

    row = api_client.get(URL).json()["results"][0]

    assert row["source_addresses_display"] == []
    assert row["destination_addresses_display"] == []
    assert row["services_display"] == []


@pytest.mark.django_db
def test_list_does_not_query_per_row(django_assert_num_queries, api_client):
    """5 条策略 × 各 3 个 M2M，查询数应与 1 条时相同（prefetch 而非 N+1）"""
    device = _device("api-pol-n1")
    for index in range(5):
        source = AddressBook.objects.create(device=device, name=f"src{index}", address_type="subnet", ip_start=f"10.0.{index}.1", ip_end=f"10.0.{index}.1", ip_netmask="32")
        policy = Policy.objects.create(device=device, policy_id=str(index), order=index, name=f"rule-{index}", action="allow")
        policy.source_addresses.set([source])

    with django_assert_num_queries(5):
        rows = api_client.get(URL).json()["results"]
    assert len(rows) == 5


@pytest.mark.django_db
def test_list_filters_by_src_dst_service(api_client):
    """源地址 / 目的地址 / 服务端口分开过滤（参数名 src / dst / service，与访问流接口一致）。"""
    device = _device("api-pol-filter")
    src = AddressBook.objects.create(device=device, name="office", address_type="subnet", ip_start="10.0.0.0", ip_end="10.0.0.255", ip_netmask="24")
    dst = AddressBook.objects.create(device=device, name="srv", address_type="subnet", ip_start="10.0.0.8", ip_end="10.0.0.8", ip_netmask="32")
    svc = Service.objects.create(device=device, name="HTTP", protocol="tcp", port="80")
    other = AddressBook.objects.create(device=device, name="guest", address_type="subnet", ip_start="192.168.1.0", ip_end="192.168.1.255", ip_netmask="24")
    other_svc = Service.objects.create(device=device, name="SSH", protocol="tcp", port="22")
    hit = Policy.objects.create(device=device, policy_id="1", order=1, name="allow-web", action="allow")
    hit.source_addresses.set([src])
    hit.destination_addresses.set([dst])
    hit.services.set([svc])
    miss = Policy.objects.create(device=device, policy_id="2", order=2, name="guest", action="allow")
    miss.source_addresses.set([other])
    miss.destination_addresses.set([other])
    miss.services.set([other_svc])

    def ids(**params):
        return {row["id"] for row in api_client.get(URL, params).json()["results"]}

    assert ids(src="office") == {hit.pk}
    assert ids(src="10.0.0.0/24") == {hit.pk}
    # 表格展示串 name(内容) 直接粘贴过滤也能命中
    assert ids(src="office(10.0.0.0/24)") == {hit.pk}
    assert ids(dst="srv") == {hit.pk}
    assert ids(dst="10.0.0.8") == {hit.pk}
    assert ids(service="HTTP") == {hit.pk}
    assert ids(service="80") == {hit.pk}
    assert ids(service="tcp/80") == {hit.pk}
    # 多个过滤条件是 AND 关系
    assert ids(src="office", dst="srv", service="tcp/80") == {hit.pk}
    assert ids(src="10.9.9.9") == set()


@pytest.mark.django_db
def test_list_filter_returns_policy_once_when_multiple_addresses_match(api_client):
    """一个策略挂多个都命中关键词的地址时去重（M2M join 不产生重复行）。"""
    device = _device("api-pol-distinct")
    a1 = AddressBook.objects.create(device=device, name="office-a", address_type="subnet", ip_start="10.0.0.1", ip_end="10.0.0.1", ip_netmask="32")
    a2 = AddressBook.objects.create(device=device, name="office-b", address_type="subnet", ip_start="10.0.0.2", ip_end="10.0.0.2", ip_netmask="32")
    policy = Policy.objects.create(device=device, policy_id="1", order=1, name="p", action="allow")
    policy.source_addresses.set([a1, a2])

    body = api_client.get(URL, {"src": "office"}).json()

    assert body["count"] == 1
    assert [row["id"] for row in body["results"]] == [policy.pk]


@pytest.mark.django_db
def test_range_and_subnet_entries_are_formatted_by_type(api_client):
    """range 起止、subnet 前缀、addressbook 引用各自的展示格式"""
    device = _device("api-pol-fmt")
    address = AddressBook.objects.create(device=device, name="pool", address_type="range", ip_start="10.1.1.10", ip_end="10.1.1.20")
    book = AddressBook.objects.create(device=device, name="office", address_type="addressbook")
    port_range = Service.objects.create(device=device, name="WEB", protocol="tcp", port="8000", port2="8010")
    policy = Policy.objects.create(device=device, policy_id="2", order=1, name="fmt", action="deny")
    policy.source_addresses.set([address, book])
    policy.services.set([port_range])

    row = api_client.get(URL).json()["results"][0]

    # M2M 按 AddressBook Meta 的 name 字母序返回：office 在 pool 之前
    assert row["source_addresses_display"] == ["office", "pool(10.1.1.10-10.1.1.20)"]
    assert row["services_display"] == ["tcp/8000-8010"]


@pytest.mark.django_db
def test_search_matches_address_ip_domain_and_service_port(api_client):
    """全局 search 覆盖地址（名称 / 域名 / 起始 IP）与服务（名称 / 协议 / 端口），与独立过滤参数同口径。"""
    device = _device("api-pol-search")
    src = AddressBook.objects.create(device=device, name="office", address_type="subnet", ip_start="10.0.0.0", ip_end="10.0.0.255", ip_netmask="24")
    dst = AddressBook.objects.create(device=device, name="srv", address_type="host", host="api.example.com")
    svc = Service.objects.create(device=device, name="HTTP", protocol="tcp", port="80")
    policy = Policy.objects.create(device=device, policy_id="1", order=1, name="allow-web", action="allow")
    policy.source_addresses.set([src])
    policy.destination_addresses.set([dst])
    policy.services.set([svc])

    for term in ("office", "10.0.0.0", "api.example.com", "HTTP", "tcp", "80"):
        body = api_client.get(URL, {"search": term}).json()
        assert body["count"] == 1, term
        assert body["results"][0]["id"] == policy.pk
    assert api_client.get(URL, {"search": "10.9.9.9"}).json()["count"] == 0


@pytest.mark.django_db
def test_search_with_multiple_matching_addresses_returns_policy_once(api_client):
    """一个策略挂多个都命中关键词的地址时 search 不产生重复行。"""
    device = _device("api-pol-search-dup")
    a1 = AddressBook.objects.create(device=device, name="office-a", address_type="subnet", ip_start="10.0.0.1", ip_end="10.0.0.1", ip_netmask="32")
    a2 = AddressBook.objects.create(device=device, name="office-b", address_type="subnet", ip_start="10.0.0.2", ip_end="10.0.0.2", ip_netmask="32")
    policy = Policy.objects.create(device=device, policy_id="1", order=1, name="p", action="allow")
    policy.source_addresses.set([a1, a2])

    body = api_client.get(URL, {"search": "office"}).json()

    assert body["count"] == 1
    assert [row["id"] for row in body["results"]] == [policy.pk]
