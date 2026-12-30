"""互联网资产统计（/api/analysis/internet-boundary/）计算逻辑测试。

只测 services 计算模块（不测 HTTP 层），覆盖：
① 设备分组（环境名 → 关键字）选边界设备、LB 资产按 devices 回挂分组、全零 VIP 排除；
② 三级级联：公网 VIP 成员命中 LB 资产 → 内网LTM VIP，其成员再命中 → 内部SLB，
   未命中的都落服务器地址端口；``#0`` 透明发布写法展示保留原样；
③ group 多选 / search 过滤；④ Redis 缓存命中与强制重算（Redis 全部打桩）。
"""

import pytest

from analysis.services import internet_boundary as svc
from analysis.services.internet_boundary import boundary_env_names, build_rows, compute_rows, filter_rows, get_rows
from assets.models import CIType, ConfigurationItem, Device, DomainAsset, LoadBalancerService


@pytest.fixture
def _no_redis(monkeypatch):
    """打桩 Redis：内存 dict 当缓存，锁永远可得（单测不依赖真实 Redis）。"""

    store: dict[str, str] = {}

    class _FakeLock:
        def acquire(self):
            return True

        def release(self):
            pass

    class _FakeRedis:
        def get(self, key):
            return store.get(key)

        def set(self, key, value, ex=None):
            store[key] = value

        def lock(self, key, timeout=None, blocking_timeout=None):
            return _FakeLock()

    monkeypatch.setattr(svc, "_redis", lambda: _FakeRedis())
    return store


def _lb(asset_key: str, members: list[str], devices: list[str] = ()) -> LoadBalancerService:
    vip, _, port = asset_key.rpartition("#")
    ci = ConfigurationItem.objects.create(ci_type=CIType.LOAD_BALANCER_SERVICE, name=asset_key)
    return LoadBalancerService.objects.create(ci=ci, asset_key=asset_key, vip=vip, port=port, members=members, devices=list(devices))


def _domain(fqdn: str, vips: list[str]) -> None:
    ci = ConfigurationItem.objects.create(ci_type=CIType.DOMAIN, name=f"{fqdn}#A#internal")
    DomainAsset.objects.create(ci=ci, fqdn=fqdn, rtype="A", scope=DomainAsset.SCOPE_INTERNAL, vips=vips)


def _seed() -> None:
    """三级链：INT-BR 公网 VIP → INT-LLB 内网 VIP → 内网 SLB VIP → 服务器。

    - ``8.150.1.10#443``（挂在 INT-BR01 上）两个域名、成员 = 一个 LTM VIP + 一个直连服务器；
      （样例 VIP 用公网可路由地址：文档示例段 ``203.0.113.x`` / ``198.51.100.x`` 在
      stdlib ``is_private`` 里算 reserved 私网，不能当公网样例）
    - LTM VIP ``10.11.65.11#80``（挂在 INT-LLB02 上）成员 = 一个 SLB VIP + 一个直连服务器；
    - ``203.0.113.20#0``（挂在 TEST-LLB01 上）无域名、成员直连服务器，验证 ``#0`` 保留与测试分组；
    - 主 VIP 另带公网直连成员（外部列）与段端口名成员（保守留服务器列）；LTM VIP 带
      公网回指成员（命中资产，展开进内网LTM VIP 列、不进外部列）；
      内层 SLB VIP 带全零成员（全零降为服务器）；
    - 干扰项：全零 VIP、非边界设备（名字不含关键字）的 VIP，都不应产生行。
    """
    Device.objects.create(hostname="ZG-A-INT-BR01", device_type="slb")
    Device.objects.create(hostname="ZG-B-INT-LLB02", device_type="slb")
    Device.objects.create(hostname="ZG-C-TEST-LLB01", device_type="slb")
    Device.objects.create(hostname="ZG-D-XX-SLB01", device_type="slb")

    # 8.150.1.10 另有一条 #8443 的 LB 资产（不挂边界设备、不产基线行），只为给
    # www.example.com 提供第二个 VS 端口，验证「域名VS端口」按域名各自记录
    _lb("8.150.1.10#8443", ["10.11.65.11#80"], ["ZG-D-XX-SLB01"])
    _lb("8.150.1.10#443", ["10.11.65.11#80", "192.168.1.10#8080", "61.49.52.107#80", "61.49.52.108#test-rangeport"], ["ZG-A-INT-BR01"])
    _lb("10.11.65.11#80", ["172.16.5.5#80", "192.168.2.20#3306", "8.150.9.9#443"], ["ZG-B-INT-LLB02"])
    _lb("8.150.9.9#443", ["10.99.1.1#80"], ["ZG-D-XX-SLB01"])
    _lb("172.16.5.5#80", ["10.20.30.40#8080", "0.0.0.0#80"], ["ZG-E-INT-SLB01"])
    _lb("203.0.113.20#0", ["192.168.3.30#80"], ["ZG-C-TEST-LLB01"])
    _lb("0.0.0.0#80", ["192.168.9.9#80"], ["ZG-A-INT-BR01"])
    _lb("203.0.113.99#80", ["192.168.9.99#80"], ["ZG-D-XX-SLB01"])

    _domain("www.example.com", ["8.150.1.10#443", "8.150.1.10#8443"])
    _domain("api.example.com", ["8.150.1.10#443", "203.0.113.99#80"])
    # 域名记录里的 #0 / 裸地址写法：VIP 203.0.113.20#0 应通过裸地址键兜底命中
    _domain("test.example.com", ["203.0.113.20#0"])


def _vip_rows(rows: list[dict], vip: str) -> list[dict]:
    return [row for row in rows if row["vip_target"] == vip]


def test_is_external_addr():
    """外部地址判定：IPv4/IPv6 私网（含 ULA / 文档示例段）为 False；解析失败与全零为 False。"""
    assert svc._is_external_addr("61.49.52.107#80")
    assert svc._is_external_addr("[2409:8700:8450:eb::]#0")
    # 段端口形态：地址段合法且公网即外部（端口名含字母不影响）
    assert svc._is_external_addr("61.49.52.107#test-rangeport")
    assert not svc._is_external_addr("192.168.1.10#8080")
    assert not svc._is_external_addr("fd00:10:3:603::b#443")
    # 文档示例段在 stdlib 算 reserved 私网，按口径不算外部
    assert not svc._is_external_addr("203.0.113.10#443")
    assert not svc._is_external_addr("0.0.0.0#80")
    # 地址段非法（裸主机名 / 空）解析失败，保守不算外部
    assert not svc._is_external_addr("web-server#80")
    assert not svc._is_external_addr("#80")


def test_vip_domain_index_ports():
    """反查索引：端口 0 / 缺失只进裸地址桶且端口集为空；精确键端口集含记录端口。"""

    class _FakeQS(list):
        def values_list(self, *args, **kwargs):
            return self

    data = [
        ("a.test", ["1.2.3.4#443", "1.2.3.4#8443"]),  # 同域名两个 VS 端口
        ("b.test", ["1.2.3.4#0"]),  # 透明发布：只进裸地址桶，端口集空
        ("c.test", ["1.2.3.4"]),  # 裸地址写法：同上
    ]
    monkey = pytest.MonkeyPatch()
    monkey.setattr(svc.DomainAsset, "objects", _FakeQS(data))
    try:
        table, by_addr = svc._vip_domain_index()
    finally:
        monkey.undo()
    assert table["1.2.3.4#443"] == {"a.test": {"443"}}
    assert table["1.2.3.4#8443"] == {"a.test": {"8443"}}
    assert by_addr["1.2.3.4"] == {"a.test": {"443", "8443"}, "b.test": {""}, "c.test": {""}}


@pytest.mark.django_db
def test_boundary_group_selection():
    """分组默认生产 / 测试两组；只有设备名命中关键字的负载设备上的 LB 资产产生边界行。"""
    _seed()
    assert boundary_env_names() == ["生产", "测试"]

    rows, _ = compute_rows()
    by_group: dict[str, set[str]] = {}
    for row in rows:
        by_group.setdefault(row["group"], set()).add(row["vip_target"])
    assert by_group == {"生产": {"8.150.1.10#443", "10.11.65.11#80"}, "测试": {"203.0.113.20#0"}}
    # 挂在边界设备上的内层 VIP 本身就是基线，也各产一行（与级联行并存）
    # 内层 VIP 的成员含公网回指 8.150.9.9（命中资产），按内网LTM VIP 展开成两行
    inner = _vip_rows(rows, "10.11.65.11#80")
    assert {row["inner_vip"] for row in inner} == {"172.16.5.5#80", "8.150.9.9#443"}
    # 边界设备上的内层 VIP 同样按完整三级展开（它自己算第一级）；第三级固定从
    # 内网LTM VIP 的成员取，内部SLB 自己的成员不再往下展开，落服务器列
    assert inner[0]["inner_vip"] == "172.16.5.5#80"
    assert inner[0]["slb_targets"] == []
    assert inner[0]["server_targets"] == ["0.0.0.0#80", "10.20.30.40#8080", "192.168.2.20#3306"]
    assert inner[0]["external_targets"] == []
    # 全零 VIP 与非边界设备的 VIP 都不产生行
    assert not _vip_rows(rows, "0.0.0.0#80")
    assert not _vip_rows(rows, "203.0.113.99#80")


@pytest.mark.django_db
def test_cascade_three_levels():
    """三级级联：内网LTM VIP / 内部SLB / 服务器地址端口；域名 × 内网VIP 全量展开；#0 保留。"""
    _seed()
    rows, _ = compute_rows()

    main = _vip_rows(rows, "8.150.1.10#443")
    # 2 个域名 × 1 个内网LTM VIP = 2 行
    assert {tuple(row["fqdns"]) for row in main} == {("api.example.com",), ("www.example.com",)}
    # 域名VS端口 = 该域名在域名资产里对应 VIP 记录的端口；按域名各自记录
    # （精确命中只取本 VIP#端口 记录的端口，裸地址回退行取同地址全部端口）
    by_fqdn = {row["fqdns"][0]: row for row in main}
    assert by_fqdn["www.example.com"]["vip_vs_ports"] == ["443"]
    assert by_fqdn["api.example.com"]["vip_vs_ports"] == ["443"]
    assert all(row["group"] == "生产" for row in main)
    assert all(row["boundary_device"] == "ZG-A-INT-BR01" for row in main)
    # 外部列 = 公网且未命中资产的直连成员（含段端口形态）；命中资产的成员（哪怕公网）
    # 按 LB 展开不进外部列
    assert {tuple(row["external_targets"]) for row in main} == {("61.49.52.107#80", "61.49.52.108#test-rangeport")}
    # 服务器列 = 公私分流后私网/解析失败的直连成员 + 内网LTM VIP 的未命中成员
    assert {row["inner_vip"] for row in main} == {"10.11.65.11#80"}
    assert {tuple(row["server_targets"]) for row in main} == {("192.168.1.10#8080", "192.168.2.20#3306")}
    # 二级命中资产的非全零 VIP 进内部SLB（含公网回指 8.150.9.9，不进外部列）
    assert {tuple(row["slb_targets"]) for row in main} == {("172.16.5.5#80", "8.150.9.9#443")}
    # 三列互斥：同一成员不会同时落两列
    for row in main:
        assert not set(row["slb_targets"]) & set(row["server_targets"])
        assert not set(row["slb_targets"]) & set(row["external_targets"])
        assert not set(row["server_targets"]) & set(row["external_targets"])

    # 测试组：无域名的 VIP 保留、域名留空；#0 展示保留；成员未命中 → 直接算服务器
    test_rows = _vip_rows(rows, "203.0.113.20#0")
    assert len(test_rows) == 1
    row = test_rows[0]
    assert row["group"] == "测试"
    assert row["fqdns"] == ["test.example.com"]  # 裸地址兜底命中 #0 写法
    assert row["vip_vs_ports"] == []  # #0 透明发布无端口可展示
    assert row["inner_vip"] == ""
    assert row["slb_targets"] == []
    assert row["server_targets"] == ["192.168.3.30#80"]
    assert row["external_targets"] == []


@pytest.mark.django_db
def test_fqdn_addr_fallback():
    """域名反查：精确 ``地址#端口`` 优先；未命中按裸地址回退（GTM 记录端口常与 VIP 端口不一致）。

    ``#0``（GTM VS 无端口写法）只进裸地址桶；裸地址也查不到的域名不许误挂到别的地址；
    精确命中即止，不并入同地址别的端口的域名。
    """
    Device.objects.create(hostname="ZG-F-INT-BR09", device_type="slb")
    _lb("198.51.100.5#443", [], ["ZG-F-INT-BR09"])
    _lb("198.51.100.5#8443", [], ["ZG-F-INT-BR09"])
    _lb("198.51.100.6#443", [], ["ZG-F-INT-BR09"])
    _lb("198.51.100.7#8443", [], ["ZG-F-INT-BR09"])
    _lb("198.51.100.8#443", [], ["ZG-F-INT-BR09"])
    _domain("exact.test", ["198.51.100.5#443"])  # 端口精确一致
    _domain("diffport.test", ["198.51.100.5#8443", "198.51.100.6#0"])  # 443 行靠裸地址回退拿到、8443 行精确命中
    _domain("unrelated.test", ["198.51.100.99#443"])

    rows, _ = compute_rows()
    by_vip: dict[str, set[str]] = {}
    for row in rows:
        by_vip.setdefault(row["vip_target"], set()).update(row["fqdns"])

    assert by_vip["198.51.100.5#443"] == {"exact.test"}  # 精确命中即止，不并入别的端口的域名
    assert by_vip["198.51.100.5#8443"] == {"diffport.test"}  # 端口精确命中（不回退、不掺同地址的 exact）
    assert by_vip["198.51.100.6#443"] == {"diffport.test"}  # #0 归裸地址桶，回退命中
    fallback_row = next(row for row in rows if row["vip_target"] == "198.51.100.6#443")
    assert fallback_row["vip_vs_ports"] == []  # 记录端口是 #0，回退命中也无端口可展示
    exact_row = next(row for row in rows if row["vip_target"] == "198.51.100.5#8443")
    assert exact_row["vip_vs_ports"] == ["8443"]  # 精确命中取本端口的记录端口
    assert by_vip["198.51.100.8#443"] == set()  # 只挂了别的地址的域名不许误命中


@pytest.mark.django_db
def test_group_and_search_filters():
    """group 多选（list / 逗号串）+ search 全列子串匹配。"""
    _seed()
    rows, _ = compute_rows()

    prod = filter_rows(rows, {"group": ["生产"]})
    assert prod and all(row["group"] == "生产" for row in prod)
    both = filter_rows(rows, {"group": "生产,测试"})
    assert len(both) == len(rows)
    assert filter_rows(rows, {"group": ["不存在"]}) == []

    assert filter_rows(rows, {"search": "www.example.com"})
    assert filter_rows(rows, {"search": "192.168.2.20"})  # 命中服务器列表列
    assert filter_rows(rows, {"search": "172.16.5.5"})  # 命中内部SLB列
    assert filter_rows(rows, {"search": "ZG-A-INT-BR01"})  # 命中边界设备列
    assert filter_rows(rows, {"search": "203.0.113.20", "group": ["测试"]})
    assert not filter_rows(rows, {"search": "不存在"})


@pytest.mark.django_db
def test_recompute_refreshes_cache(_no_redis):
    """get_rows：首次现算并写缓存；再读命中缓存；recompute=True 强制重算刷新 computed_at。"""
    _seed()
    first = get_rows()
    assert first["rows"]
    second = get_rows()
    assert second["computed_at"] == first["computed_at"]

    payload = build_rows({"group": ["生产"]}, recompute=True)
    assert payload["rows"] and all(row["group"] == "生产" for row in payload["rows"])
    assert payload["groups"] == ["生产", "测试"]
    assert payload["computed_at"]
