"""边界驱动大表（/api/analysis/internet-boundary/）测试。

覆盖：① 基准与过滤——只有边界设备（hostname 命中 BR / LLB）上的非全零 VIP 且被域名
引用才进表，非边界设备与全零 VIP 被排除；② 多对多——一个 VIP 命中多个域名各出一行、
`vip_fqdn_count` 统计命中域名数；③ VIP 段列（边界设备 / vip_target / asset_scope）与
链路列（复用软资产口径）同时到位；④ search / boundary_device 过滤。
"""

import pytest

from analysis.internet_boundary import build_boundary_rows
from assets.models import Device
from configs.models import GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPool, LtmPoolMember, LtmVirtualServer


def _device(hostname: str, device_type: str = "gslb") -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _seed_gtm_chain(gslb: Device, fqdn: str, vip: str, server: str = "s1", vserver: str = "vs1", pool: str | None = None) -> None:
    """GTM：WideIP → Pool → Server/VServer，VServer 地址 = 边界 VIP（DNS 记录值）

    ``pool`` 缺省用 ``pool_web``；需要同一设备上多域名共用同一 server/vserver 时传同一
    池名（``GtmServer`` 按 (device, name) 唯一，同 server 只建一次）。
    """
    pool = pool or "pool_web"
    GtmWideip.objects.create(device=gslb, name=fqdn, rtype="A", pools=[{"name": pool, "order": 1, "ratio": 1}])
    GtmPool.objects.create(device=gslb, name=pool, lb_mode="round-robin", members=[{"server": server, "vserver": vserver}])
    if not GtmServer.objects.filter(device=gslb, name=server).exists():
        srv = GtmServer.objects.create(device=gslb, name=server, datacenter="dc1", server_type="f5")
    else:
        srv = GtmServer.objects.get(device=gslb, name=server)
    if not GtmVServer.objects.filter(server=srv, name=vserver).exists():
        GtmVServer.objects.create(device=gslb, server=srv, name=vserver, ip_address=vip, port="80")


def _seed_boundary_ltm(boundary: Device, vip: str, member: str = "10.2.2.2") -> None:
    """边界设备上的 LTM VS（地址 = VIP）→ 池 → 内网成员"""
    LtmVirtualServer.objects.create(device=boundary, name=f"vs_{vip.replace('.', '_')}", vs_address=vip, vs_port="80", protocol="tcp", pool="pool_ltm")
    LtmPool.objects.create(device=boundary, name="pool_ltm", mode="round-robin", monitors=["http"])
    LtmPoolMember.objects.create(device=boundary, pool_name="pool_ltm", name="node_a", address=member, port="8080")


@pytest.mark.django_db
def test_boundary_only_includes_referenced_nonzero_vip():
    """边界设备上的非全零 VIP 且被域名引用才进表；非边界设备与非边界 VIP 排除"""
    br = _device("INT-BR-01", "gslb")
    _seed_gtm_chain(br, "www.example.com", "1.2.3.4")
    _seed_boundary_ltm(br, "1.2.3.4")
    # 非边界设备（hostname 不含 BR/LLB）上的 VIP 不应进表
    other = _device("core-slb", "slb")
    LtmVirtualServer.objects.create(device=other, name="vs_other", vs_address="9.9.9.9", vs_port="80", pool="p")
    LtmPool.objects.create(device=other, name="p")

    rows = build_boundary_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["vip"] == "1.2.3.4"
    assert row["vip_target"] == "1.2.3.4#80"
    assert row["boundary_devices"] == "INT-BR-01"
    assert row["vip_fqdn_count"] == 1
    assert row["wideip"] == "www.example.com"
    # 链路列复用软资产口径
    assert row["l1_target"] == "1.2.3.4#80"
    assert row["final_target"] == "10.2.2.2#8080"
    assert row["final_type"] == "server"


@pytest.mark.django_db
def test_zero_address_and_unreferenced_vip_excluded():
    """全零 VIP（0.0.0.0 / ::）与被排除；没被任何域名引用的边界 VIP 也不进表"""
    llb = _device("INT-LLB-01", "gslb")
    # 域名指向一个正常 VIP
    _seed_gtm_chain(llb, "ok.example.com", "5.6.7.8")
    _seed_boundary_ltm(llb, "5.6.7.8")
    # 全零地址的边界 VS（即使被引用也应排除）
    _seed_gtm_chain(llb, "zero.example.com", "0.0.0.0")
    LtmVirtualServer.objects.create(device=llb, name="vs_zero", vs_address="0.0.0.0", vs_port="80", pool="pz")
    LtmPool.objects.create(device=llb, name="pz")
    # 边界设备上但没有任何域名引用的 VIP
    LtmVirtualServer.objects.create(device=llb, name="vs_orphan", vs_address="7.7.7.7", vs_port="80", pool="po")
    LtmPool.objects.create(device=llb, name="po")

    vips = {row["vip"] for row in build_boundary_rows()}
    assert vips == {"5.6.7.8"}


@pytest.mark.django_db
def test_one_vip_multiple_fqdns_fanout():
    """一个 VIP 命中多个域名：全量笛卡尔展开成多行，vip_fqdn_count 统计命中域名数"""
    br = _device("INT-BR-A", "gslb")
    _seed_gtm_chain(br, "a.example.com", "2.3.4.5", server="s1", vserver="vs1")
    _seed_gtm_chain(br, "b.example.com", "2.3.4.5", server="s1", vserver="vs1")
    _seed_boundary_ltm(br, "2.3.4.5")

    rows = build_boundary_rows()
    assert len(rows) == 2
    assert {row["wideip"] for row in rows} == {"a.example.com", "b.example.com"}
    assert all(row["vip"] == "2.3.4.5" for row in rows)
    assert all(row["vip_fqdn_count"] == 2 for row in rows)


@pytest.mark.django_db
def test_multiple_boundary_devices_and_search_filter():
    """多台边界设备命中同址 VIP 合并进 boundary_devices；search / boundary_device 过滤生效"""
    br = _device("INT-BR-A", "gslb")
    llb = _device("INT-LLB-A", "slb")
    _seed_gtm_chain(br, "x.example.com", "3.4.5.6")
    _seed_boundary_ltm(br, "3.4.5.6")
    # 同址 VIP 在另一台边界设备上（不同端口）
    LtmVirtualServer.objects.create(device=llb, name="vs_x", vs_address="3.4.5.6", vs_port="443", pool="pool_ltm")
    LtmPool.objects.create(device=llb, name="pool_ltm")
    LtmPoolMember.objects.create(device=llb, pool_name="pool_ltm", name="node_b", address="10.3.3.3", port="9090")

    rows = build_boundary_rows()
    assert len(rows) == 1
    assert rows[0]["boundary_devices"] == "INT-BR-A、INT-LLB-A"
    assert "3.4.5.6#443" in rows[0]["vip_target"]

    # search 命中域名
    assert len(build_boundary_rows({"search": "x.example"})) == 1
    assert len(build_boundary_rows({"search": "nomatch"})) == 0
    # boundary_device 过滤
    assert len(build_boundary_rows({"boundary_device": "INT-LLB"})) == 1
    assert len(build_boundary_rows({"boundary_device": "BR"})) == 1
    assert len(build_boundary_rows({"boundary_device": "NOTEXIST"})) == 0
