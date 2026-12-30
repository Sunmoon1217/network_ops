"""边界可达链路大表（/api/analysis/internet-boundary/）生成逻辑测试。

只测解析模块（不测 HTTP 层），覆盖：
① 设备名关键字选边界设备、全零 VIP 排除、非边界设备不参与；
② VIP 反查关联域名（一 VIP 多域名 / 一域名多 VIP 都全量展开成多行、``vip_fqdn_count`` 标注）；
③ 从边界 VS 种子直解、内网地址取其自身池成员（精简口径 VIP / 域名 / 内网地址三列）；④ search 过滤。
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
    - LTM ``vs_web`` 挂池（一个正常内网成员 + 一个 ``0.0.0.0`` 脏成员）；BR 上另有 ``vip_orphan``
      裸发布 VIP（无域名引用、挂池），验证无域名 VIP 保留且域名留空。
    - BR 的发布条目 ``vip_`` / ``vip_orphan`` 端口写 ``0``（透明发布写法），大表按无端口处理、
      ``vip_target`` 省略 ``#0`` 后缀。
    """
    br = _device("BJ-HX-INT-BR01", "slb")
    other = _device("SH-OTHER-SLB-01", "slb")
    ltm = _device("SH-F5-LTM-01", "slb")
    # BR 上的发布条目不挂池（vip_）；同地址下游 LTM 的 vs_web 挂池。边界行直接从 BR 自己的 VS 展开，
    # 下游链路靠 BR VS 声明的池关联走（不经地址退化匹配，防同地址的公网备 VS 成为终点）
    for device, addr, bridged in ((br, "10.10.10.10", "pool_bridged"), (other, "10.10.10.99", None)):
        LtmVirtualServer.objects.create(device=device, name=f"vip_{addr.replace('.', '_')}", vs_address=addr, vs_port="0", protocol="tcp", mask="255.255.255.255", pool=bridged)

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
    # 记录值端口与 BR 发布条目一致（端口 0）；下游 vs_web 同地址不同端口，验证只沿边界 VS 自身链路展开
    LtmVirtualServer.objects.create(device=ltm, name="vs_web", vs_address="10.10.10.10", vs_port="80", protocol="tcp", mask="255.255.255.255", pool="pool_ltm")
    LtmVirtualServer.objects.create(device=ltm, name="vs_api", vs_address="10.10.10.10", vs_port="443", protocol="tcp", mask="255.255.255.255")
    # BR 的透明发布池：成员指向下游 LTM 的 vs_web（同地址不同端口，验证自带端口 VS 不串兄弟 VS 的成员）
    LtmPool.objects.create(device=br, name="pool_bridged", mode="round-robin", monitors=[])
    LtmPoolMember.objects.create(device=br, pool_name="pool_bridged", name="to_ltm", address="10.10.10.10", port="80")
    # BR 上同地址另挂一个带端口 VS（池成员端口不同）：验证 #443 行不会掺进 #80 的成员
    LtmPool.objects.create(device=br, name="pool_bridged_443", mode="round-robin", monitors=[])
    LtmPoolMember.objects.create(device=br, pool_name="pool_bridged_443", name="to_ltm443", address="10.10.10.10", port="443")
    LtmVirtualServer.objects.create(device=br, name="vip_10_10_10_10_443", vs_address="10.10.10.10", vs_port="443", protocol="tcp", mask="255.255.255.255", pool="pool_bridged_443")
    # 裸发布 VIP：无任何域名引用，挂池（验证无域名 VIP 保留、域名留空、下一跳照常展开）
    LtmPool.objects.create(device=br, name="pool_orphan", mode="round-robin", monitors=[])
    LtmPoolMember.objects.create(device=br, pool_name="pool_orphan", name="to_internal", address="172.16.5.5", port="8080")
    LtmVirtualServer.objects.create(device=br, name="vip_orphan", vs_address="10.10.10.20", vs_port="8080", protocol="tcp", mask="255.255.255.255", pool="pool_orphan")
    LtmPool.objects.create(device=ltm, name="pool_ltm", mode="round-robin", monitors=["tcp"])
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_ltm", name="node_a", address="192.168.10.10", port="8080")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_ltm", name="node_zero", address="0.0.0.0", port="80")
    ServerOwner.objects.create(hostname="srv-a", ip="192.168.10.10", owner="张三")


def _vip_rows(rows: list[dict], vip: str) -> list[dict]:
    return [row for row in rows if row["vip"] == vip]


@pytest.mark.django_db
def test_boundary_keyword_selection():
    """关键字默认 INT-BR,INT-LLB 且限负载类型；只有关键字命中的负载设备才作为边界设备出现。"""
    _seed_boundary_chain()
    assert set(_boundary_keywords()) == {"INT-BR", "INT-LLB"}

    # TEST-LLB01 含 LLB 子串但不含 INT-LLB 整段，不应入选（防测试环境混入）
    _device("BJ-HX-TEST-LLB01", "slb")
    rows = build_boundary_rows()
    devices = {row["boundary_devices"] for row in rows if row["boundary_devices"]}
    assert devices == {"BJ-HX-INT-BR01"}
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
    # 裸发布 VIP（无域名引用）保留：域名留空，下一跳照常展开
    orphans = _vip_rows(rows, "10.10.10.20")
    assert orphans
    assert {row["fqdn"] for row in orphans} == {""}
    assert {row["vip_target"] for row in orphans} == {"10.10.10.20#8080"}
    assert {row["final_target"] for row in orphans} == {"172.16.5.5#8080"}
    assert {row["vip_fqdn_count"] for row in orphans} == {0}


@pytest.mark.django_db
def test_boundary_rows_walk_gtm_to_ltm_to_member():
    """内网地址列直接取边界 VS 自己的池成员（下一跳），不沿链路展开到最终内网终点。"""
    _seed_boundary_chain()
    www = [row for row in build_boundary_rows() if row["vip"] == "10.10.10.10" and row["fqdn"] == "www.example.com"]
    assert www
    # 仅无端口 VS 借兄弟 VS 作种子：无端口行（vip_target 省略 #0）展开同地址候选 VS（vip_ 与
    # #443，兄弟不含非边界设备的 VS）；自带端口的 #443 VS 只展开自己的成员、不掺 #80，
    # 且其成员与无端口行重复，被 (vip, fqdn, final_target) 去重（键不含端口）合并到无端口行名下
    by_target: dict[str, set[str]] = {}
    for row in www:
        by_target.setdefault(row["vip_target"], set()).add(row["final_target"])
    assert by_target == {"10.10.10.10": {"10.10.10.10#80", "10.10.10.10#443"}}
    assert not any(target.startswith("0.0.0.0") for targets in by_target.values() for target in targets)
    row = next(r for r in www if r["vip_target"] == "10.10.10.10")
    # 精简口径只剩 VIP / 域名 / 内网地址三列，链路中间级与负责人列已去掉
    assert row["vip"] == "10.10.10.10"
    # 内部字段（boundary_devices / final_type / asset_scope）仍保留供排序与对账
    assert row["boundary_devices"] == "BJ-HX-INT-BR01"
    assert row["final_type"] == "member"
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

    assert _filter_boundary_rows(rows, {"search": "10.10.10.10"})
    assert not _filter_boundary_rows(rows, {"search": "不存在"})

    # 页面已去掉 scope / 边界设备过滤器：传入也不参与过滤
    assert len(_filter_boundary_rows(rows, {"scope": DomainAsset.SCOPE_EXTERNAL})) == len(rows)
    assert len(_filter_boundary_rows(rows, {"boundary_device": "不存在"})) == len(rows)
