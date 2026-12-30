"""边界可达链路大表（/api/analysis/internet-boundary/）生成逻辑测试。

只测解析模块（不测 HTTP 层），覆盖：
① 设备名关键字选边界设备、全零 VIP 排除、非边界设备不参与；
② VIP 反查关联域名（一 VIP 多域名 / 一域名多 VIP 都全量展开成多行、``vip_fqdn_count`` 标注）；
③ GTM→LTM→内网成员逐跳展开（精简口径 VIP / 域名 / 内网地址三列）；④ search 过滤。
"""

import pytest

from analysis.internet_boundary import _boundary_keywords, _filter_boundary_rows, build_boundary_rows
from assets.models import Device, DomainAsset, ServerOwner
from configs.models import GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPool, LtmPoolMember, LtmVirtualServer


def _device(hostname: str, device_type: str = "gslb") -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _seed_boundary_chain() -> None:
    """外网 GTM → LTM → 内网成员；两个 VIP 分属边界 BR 与一台非边界设备。

    - ``www.example.com`` 两条 A 记录：``10.10.10.10``（属于边界 BR 的接口）、``10.10.10.99``
      （属于非边界设备），外加一条 ``0.0.0.0`` 脏记录（应被排除）；
    - ``api.example.com`` 一条记录指向同一个边界 VIP ``10.10.10.10``（验证一 VIP 多域名）；
    - LTM ``vs_web`` 挂池（一个正常内网成员 + 一个 ``0.0.0.0`` 脏成员），``vs_api`` 未挂池（断链分支）。
    """
    br = _device("BJ-HX-INT-BR-01", "firewall")
    other = _device("SH-OTHER-SLB-01", "slb")
    ltm = _device("SH-F5-LTM-01", "slb")
    for device, addr in ((br, "10.10.10.10"), (other, "10.10.10.99")):
        LtmVirtualServer.objects.create(device=device, name=f"vip_{addr.replace('.', '_')}", vs_address=addr, vs_port="0", protocol="tcp", mask="255.255.255.255")

    gslb = _device("BJ-HX-GTM-01")
    server = GtmServer.objects.create(device=gslb, name="s1", datacenter="dc1", server_type="f5")
    # GTM 虚拟服务器 ip 即 DNS 记录值：www 指边界 VIP，api 指非边界 VIP，外加一条 0.0.0.0 脏记录
    GtmVServer.objects.create(device=gslb, server=server, name="vs_www", ip_address="10.10.10.10", port="0", monitor="tcp")
    GtmVServer.objects.create(device=gslb, server=server, name="vs_api", ip_address="10.10.10.99", port="0", monitor="tcp")
    GtmVServer.objects.create(device=gslb, server=server, name="vs_zero", ip_address="0.0.0.0", port="0", monitor="tcp")
    GtmWideip.objects.create(device=gslb, name="www.example.com", rtype="A", pools=[{"name": "pool_www", "order": 1, "ratio": 1}])
    GtmWideip.objects.create(device=gslb, name="api.example.com", rtype="A", pools=[{"name": "pool_api", "order": 1, "ratio": 1}])
    GtmPool.objects.create(
        device=gslb, name="pool_www", members=[{"server": "s1", "vserver": "vs_www", "order": 1, "ratio": 1}, {"server": "s1", "vserver": "vs_zero", "order": 2, "ratio": 1}]
    )
    GtmPool.objects.create(device=gslb, name="pool_api", members=[{"server": "s1", "vserver": "vs_api", "order": 1, "ratio": 1}])
    # 记录值端口为空，按地址退化匹配只命中 pk 最小的 vs_web（vs_api 同地址不同端口不参与）
    LtmVirtualServer.objects.create(device=ltm, name="vs_web", vs_address="10.10.10.10", vs_port="80", protocol="tcp", mask="255.255.255.255", pool="pool_ltm")
    LtmVirtualServer.objects.create(device=ltm, name="vs_api", vs_address="10.10.10.10", vs_port="443", protocol="tcp", mask="255.255.255.255")
    LtmPool.objects.create(device=ltm, name="pool_ltm", mode="round-robin", monitors=["tcp"])
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_ltm", name="node_a", address="192.168.10.10", port="8080")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_ltm", name="node_zero", address="0.0.0.0", port="80")
    ServerOwner.objects.create(hostname="srv-a", ip="192.168.10.10", owner="张三")


def _vip_rows(rows: list[dict], vip: str) -> list[dict]:
    return [row for row in rows if row["vip"] == vip]


@pytest.mark.django_db
def test_boundary_keyword_selection():
    """关键字默认 BR,LLB；只有关键字命中的设备才作为边界设备出现。"""
    _seed_boundary_chain()
    assert set(_boundary_keywords()) == {"BR", "LLB"}

    rows = build_boundary_rows()
    devices = {row["boundary_devices"] for row in rows if row["boundary_devices"]}
    assert devices == {"BJ-HX-INT-BR-01"}
    # 非边界设备上的 VIP 不出边界行
    assert not _vip_rows(rows, "10.10.10.99")


@pytest.mark.django_db
def test_boundary_vip_expands_all_fqdns():
    """一 VIP 多域名与一域名多 VIP 都全量展开成多行，并标注 VIP域名数。"""
    _seed_boundary_chain()
    rows = build_boundary_rows()

    matched = _vip_rows(rows, "10.10.10.10")
    assert matched
    assert {row["fqdn"] for row in matched} == {"www.example.com"}
    # 该 VIP 命中 1 个域名（api 只有非边界 VIP，不应出现在边界行里）
    assert {row["vip_fqdn_count"] for row in matched} == {1}
    assert all(row["fqdn"] != "api.example.com" for row in rows if row["boundary_devices"])
    # 脏记录不会产生任何边界行；命中该 VIP 的域名行里也不应有指向 0.0.0.0 的链路
    assert not _vip_rows(rows, "0.0.0.0")
    assert not any(row["final_target"].startswith("0.0.0.0") for row in rows if row["boundary_devices"])


@pytest.mark.django_db
def test_boundary_rows_walk_gtm_to_ltm_to_member():
    """沿 GTM→LTM→内网成员逐跳展开，行内含 LTM 全字段段与终点负责人。"""
    _seed_boundary_chain()
    www = [row for row in build_boundary_rows() if row["vip"] == "10.10.10.10" and row["fqdn"] == "www.example.com"]
    assert www
    # 记录值 10.10.10.10 退化匹配只命中 pk 最小的 vs_web（挂池），展开到内网成员（脏成员 0.0.0.0 被排除）
    targets = {row["final_target"] for row in www}
    assert "192.168.10.10#8080" in targets
    assert not any(target.startswith("0.0.0.0") for target in targets)
    row = next(r for r in www if r["final_target"] == "192.168.10.10#8080")
    # 精简口径只剩 VIP / 域名 / 内网地址三列，链路中间级与负责人列已去掉
    assert row["vip"] == "10.10.10.10"
    assert row["vip_target"] == "10.10.10.10#0"
    # 内部字段（boundary_devices / final_type / asset_scope）仍保留供排序与对账
    assert row["boundary_devices"] == "BJ-HX-INT-BR-01"
    assert row["final_type"] == "server"
    # 边界 VIP 行内外网按来源 GTM 设备分组判定（未配外网GTM 分组 → 内网）
    assert row["asset_scope"] == DomainAsset.SCOPE_INTERNAL


@pytest.mark.django_db
def test_boundary_filters():
    """精简口径只剩 search 过滤：按子串匹配 VIP / 域名 / 内网地址；scope 与边界设备不再过滤。"""
    _seed_boundary_chain()
    rows = build_boundary_rows()
    assert rows

    subset = _filter_boundary_rows(rows, {"search": "www.example.com"})
    assert subset and all("www.example.com" in row["fqdn"] for row in subset)

    assert _filter_boundary_rows(rows, {"search": "192.168.10.10"})
    assert _filter_boundary_rows(rows, {"search": "10.10.10.10#0"})
    assert not _filter_boundary_rows(rows, {"search": "不存在"})

    # 页面已去掉 scope / 边界设备过滤器：传入也不参与过滤
    assert len(_filter_boundary_rows(rows, {"scope": DomainAsset.SCOPE_EXTERNAL})) == len(rows)
    assert len(_filter_boundary_rows(rows, {"boundary_device": "不存在"})) == len(rows)
