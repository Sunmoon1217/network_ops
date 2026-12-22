"""软资产全字段大表（/api/analysis/internet-analysis-soft/）测试。

覆盖：① 三级级联的 l1/l2/l3 同构列与终点语义（终点 = 路径最后一级的池成员）；
② 断链分支（GTM VS 未找到 / 无对应 LTM VS / 池缺失）；③ 后端保留、前端不展示的
字段（设备名 / is_active / mask / SNAT）；④ 负责人三列（含停用记录）；⑤ 端点分页。
"""

import pytest

from analysis.internet_soft import analyze_domain, build_soft_rows, rebuild_internet_soft
from assets.models import CIType, ConfigurationItem, Device, DeviceGroup, DeviceGroupMember, DomainAsset, ServerOwner
from configs.models import GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPool, LtmPoolMember, LtmVirtualServer


def _device(hostname: str, device_type: str = "gslb") -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _seed_domain(fqdn: str, rtype: str = "A", scope: str = DomainAsset.SCOPE_INTERNAL) -> None:
    """域名资产（CI + 扩展表）：端点走 DomainAsset 清单，必须有这一行；CI 名与归并键同口径"""
    ci = ConfigurationItem.objects.create(ci_type=CIType.DOMAIN, name=f"{fqdn}#{rtype}#{scope}")
    DomainAsset.objects.create(ci=ci, fqdn=fqdn, rtype=rtype, scope=scope)


def _soft_rows(fqdn: str) -> list[dict]:
    """按域名资产解析并扁平成软资产大表行"""
    _seed_domain(fqdn)
    domain = DomainAsset.objects.get(fqdn=fqdn)
    return build_soft_rows(analyze_domain(domain))


def _seed_one_level(fqdn: str = "www.example.com") -> None:
    """GTM → 一级 LTM → 服务器 的最小链路"""
    gslb = _device("soft-gslb")
    server = GtmServer.objects.create(device=gslb, name="s1", datacenter="dc1", monitor="gateway-icmp", server_type="f5")
    GtmVServer.objects.create(device=gslb, server=server, name="vs1", ip_address="10.1.1.1", port="80", monitor="tcp")
    GtmWideip.objects.create(device=gslb, name=fqdn, rtype="A", lb_mode="round-robin", pools=[{"name": "pool_web", "order": 2, "ratio": 5}])
    GtmPool.objects.create(
        device=gslb,
        name="pool_web",
        lb_mode="round-robin",
        alternate_mode="ratio",
        fallback_mode="return-to-dns",
        fallback_ip="10.9.9.9",
        ttl=60,
        monitor=["http"],
        members=[{"server": "s1", "vserver": "vs1", "order": 3, "ratio": 2, "member_status": "enabled", "member_monitor": "http"}],
    )

    ltm = _device("soft-ltm", "slb")
    LtmVirtualServer.objects.create(
        device=ltm,
        name="vs_web",
        vs_address="10.1.1.1",
        vs_port="80",
        protocol="tcp",
        mask="255.255.255.255",
        source="0.0.0.0/0",
        snat_type="automap",
        snat_pool="/Common/snat_pool",
        persist="source_addr",
        profiles=["/Common/http"],
        rules=["/Common/irule_1"],
        pool="pool_ltm",
    )
    LtmPool.objects.create(device=ltm, name="pool_ltm", mode="round-robin", monitors=["tcp", "http"])
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_ltm", name="node_a", address="10.2.2.2", port="8080")


@pytest.mark.django_db
def test_one_level_row_has_full_fields():
    """单级链路：GTM/LTM 全字段落列，终点是 L1 的池成员"""
    _seed_one_level()
    ServerOwner.objects.create(hostname="srv-a", ip="10.2.2.2", owner="张三")

    rows = _soft_rows("www.example.com")
    assert len(rows) == 1
    row = rows[0]

    # GTM 池段：wideip 池条目权重与池全字段
    assert row["pool_order"] == 2
    assert row["pool_ratio"] == 5
    assert row["pool_lb_mode"] == "round-robin"
    assert row["pool_alternate_mode"] == "ratio"
    assert row["pool_fallback_mode"] == "return-to-dns"
    assert row["pool_fallback_ip"] == "10.9.9.9"
    assert row["pool_ttl"] == 60
    assert row["pool_monitors"] == ["http"]
    # GTM 成员段 + 服务器 / 虚拟服务器
    assert row["member_order"] == 3
    assert row["member_ratio"] == 2
    assert row["member_status"] == "enabled"
    assert row["gtm_server_type"] == "f5"
    assert row["gtm_datacenter"] == "dc1"
    assert row["gtm_target"] == "10.1.1.1#80"
    assert row["gtm_vs_enabled"] is True
    # L1 段全字段（含后端保留、前端不展示的 mask / SNAT / 设备名 / is_active）
    assert row["l1_name"] == "vs_web"
    assert row["l1_target"] == "10.1.1.1#80"
    assert row["l1_protocol"] == "tcp"
    assert row["l1_mask"] == "255.255.255.255"
    assert row["l1_source"] == "0.0.0.0/0"
    assert row["l1_snat_type"] == "automap"
    assert row["l1_snat_pool"] == "/Common/snat_pool"
    assert row["l1_persist"] == "source_addr"
    assert row["l1_profiles"] == ["/Common/http"]
    assert row["l1_rules"] == ["/Common/irule_1"]
    assert row["l1_device_hostname"] == "soft-ltm"
    assert row["l1_is_active"] is True
    assert row["l1_pool_name"] == "pool_ltm"
    assert row["l1_pool_mode"] == "round-robin"
    assert row["l1_pool_monitors"] == ["tcp", "http"]
    assert row["l1_member_name"] == "node_a"
    assert row["l1_member_target"] == "10.2.2.2#8080"
    assert row["l1_matched"] is False
    # 更深层级空占位
    assert row["l2_name"] == ""
    assert row["l2_matched"] is False
    # 终点与负责人
    assert row["depth"] == 1
    assert row["final_target"] == "10.2.2.2#8080"
    assert row["final_type"] == "server"
    assert row["owner"] == "张三"
    assert row["owner_hostname"] == "srv-a"
    assert row["owner_status"] == "enabled"


def _seed_three_level(fqdn: str = "3lvl.example.com") -> None:
    """GTM → L1 → L2 → L3 → 服务器 的三级级联"""
    gslb = _device("soft3-gslb")
    GtmWideip.objects.create(device=gslb, name=fqdn, rtype="A", pools=["pool_web"])
    GtmPool.objects.create(device=gslb, name="pool_web", members=[{"server": "s1", "vserver": "vs1"}])
    server = GtmServer.objects.create(device=gslb, name="s1")
    GtmVServer.objects.create(device=gslb, server=server, name="vs1", ip_address="10.1.1.1", port="80")

    ltm1 = _device("soft3-ltm1", "slb")
    LtmVirtualServer.objects.create(device=ltm1, name="vs_l1", vs_address="10.1.1.1", vs_port="80", pool="p1")
    LtmPool.objects.create(device=ltm1, name="p1")
    LtmPoolMember.objects.create(device=ltm1, pool_name="p1", name="m1", address="10.2.2.2", port="8080")

    ltm2 = _device("soft3-ltm2", "slb")
    LtmVirtualServer.objects.create(device=ltm2, name="vs_l2", vs_address="10.2.2.2", vs_port="8080", pool="p2")
    LtmPool.objects.create(device=ltm2, name="p2")
    LtmPoolMember.objects.create(device=ltm2, pool_name="p2", name="m2", address="10.3.3.3", port="9090")

    ltm3 = _device("soft3-ltm3", "slb")
    LtmVirtualServer.objects.create(device=ltm3, name="vs_l3", vs_address="10.3.3.3", vs_port="9090", pool="p3")
    LtmPool.objects.create(device=ltm3, name="p3")
    LtmPoolMember.objects.create(device=ltm3, pool_name="p3", name="m3", address="10.4.4.4", port="7070")


@pytest.mark.django_db
def test_three_level_cascade_columns_and_final_target():
    """三级级联：l1/l2/l3 全部落列，终点是 L3 的池成员（不再取中间 VS 地址）"""
    _seed_three_level()

    row = _soft_rows("3lvl.example.com")[0]

    assert row["depth"] == 3
    assert row["l1_name"] == "vs_l1"
    assert row["l1_matched"] is True
    assert row["l2_name"] == "vs_l2"
    assert row["l2_target"] == "10.2.2.2#8080"
    assert row["l2_member_target"] == "10.3.3.3#9090"
    assert row["l2_matched"] is True
    assert row["l3_name"] == "vs_l3"
    assert row["l3_member_target"] == "10.4.4.4#7070"
    assert row["l3_matched"] is False
    assert row["final_target"] == "10.4.4.4#7070"
    assert row["final_type"] == "server"


@pytest.mark.django_db
def test_two_level_chain():
    """两级链路：终点是 L2 的池成员，l3 整段为空"""
    gslb = _device("soft2-gslb")
    GtmWideip.objects.create(device=gslb, name="2lvl.example.com", rtype="A", pools=["pool_web"])
    GtmPool.objects.create(device=gslb, name="pool_web", members=[{"server": "s1", "vserver": "vs1"}])
    server = GtmServer.objects.create(device=gslb, name="s1")
    GtmVServer.objects.create(device=gslb, server=server, name="vs1", ip_address="10.1.1.1", port="80")

    ltm1 = _device("soft2-ltm1", "slb")
    LtmVirtualServer.objects.create(device=ltm1, name="vs_l1", vs_address="10.1.1.1", vs_port="80", pool="p1")
    LtmPool.objects.create(device=ltm1, name="p1")
    LtmPoolMember.objects.create(device=ltm1, pool_name="p1", name="m1", address="10.2.2.2", port="8080")

    ltm2 = _device("soft2-ltm2", "slb")
    LtmVirtualServer.objects.create(device=ltm2, name="vs_l2", vs_address="10.2.2.2", vs_port="8080", pool="p2")
    LtmPool.objects.create(device=ltm2, name="p2")
    LtmPoolMember.objects.create(device=ltm2, pool_name="p2", name="m2", address="10.3.3.3", port="9090")

    row = _soft_rows("2lvl.example.com")[0]
    assert row["depth"] == 2
    assert row["final_target"] == "10.3.3.3#9090"
    assert row["l3_name"] == ""


# ---------- 断链分支 ----------


@pytest.mark.django_db
def test_vserver_not_found_row():
    """GTM 成员指向的虚拟服务器不存在：中断行保留，终点为空"""
    gslb = _device("softnf-gslb")
    GtmWideip.objects.create(device=gslb, name="nf.example.com", rtype="A", pools=["pool_web"])
    GtmPool.objects.create(device=gslb, name="pool_web", members=[{"server": "ghost", "vserver": "ghost_vs"}])

    row = _soft_rows("nf.example.com")[0]

    assert row["note"] == "GTM 虚拟服务器未找到"
    assert row["gtm_vs_found"] is False
    assert row["final_target"] == ""
    assert row["depth"] == 0


@pytest.mark.django_db
def test_ltm_not_found_falls_back_to_gtm_vip():
    """没有对应 LTM 虚拟服务器：终点回退到 GTM VIP，final_type 标明口径"""
    gslb = _device("softlg-gslb")
    GtmWideip.objects.create(device=gslb, name="lg.example.com", rtype="A", pools=["pool_web"])
    GtmPool.objects.create(device=gslb, name="pool_web", members=[{"server": "s1", "vserver": "vs1"}])
    server = GtmServer.objects.create(device=gslb, name="s1")
    GtmVServer.objects.create(device=gslb, server=server, name="vs1", ip_address="10.1.1.1", port="80")

    row = _soft_rows("lg.example.com")[0]

    assert row["note"].startswith("无对应 LTM 虚拟服务器")
    assert row["final_target"] == "10.1.1.1#80"
    assert row["final_type"] == "gtm_vip"


@pytest.mark.django_db
def test_pool_missing_and_empty_pool_keep_rows():
    """池缺失 / 池无成员都保留一行，note 区分两种形态"""
    gslb = _device("softpm-gslb")
    GtmWideip.objects.create(device=gslb, name="pm.example.com", rtype="A", pools=["pool_missing", "pool_empty"])
    GtmPool.objects.create(device=gslb, name="pool_empty")

    rows = _soft_rows("pm.example.com")

    assert {row["pool_name"]: row["note"] for row in rows} == {"pool_missing": "池未找到", "pool_empty": "该池没有成员"}
    missing = next(row for row in rows if row["pool_name"] == "pool_missing")
    assert missing["pool_found"] is False


# ---------- 负责人 ----------


@pytest.mark.django_db
def test_disabled_owner_record_is_kept_with_status():
    """停用的负责人记录也返回：owner 有值、owner_status=disabled，前端区分展示"""
    _seed_one_level()
    ServerOwner.objects.create(hostname="srv-a", ip="10.2.2.2", owner="李四", status="disabled")

    row = _soft_rows("www.example.com")[0]

    assert row["owner"] == "李四"
    assert row["owner_status"] == "disabled"


@pytest.mark.django_db
def test_unregistered_owner_is_empty():
    """没登记负责人：三列全空，与「停用」区分"""
    _seed_one_level()

    row = _soft_rows("www.example.com")[0]

    assert row["owner"] == ""
    assert row["owner_hostname"] == ""
    assert row["owner_status"] == ""


# ---------- 快照重建 ----------


@pytest.mark.django_db
def test_rebuild_snapshot_is_ordered_and_idempotent():
    """重建：fqdn 序落行、seq 连续、payload 带 fqdn；重复重建不翻倍；同行共享 generated_at"""
    from analysis.models import InternetSoftRow

    _seed_domain("3lvl.example.com")
    _seed_domain("www.example.com")
    _seed_three_level()
    _seed_one_level()

    assert rebuild_internet_soft() == 2
    rows = list(InternetSoftRow.objects.order_by("seq"))
    assert [row.fqdn for row in rows] == ["3lvl.example.com", "www.example.com"]
    assert rows[0].asset_key == "3lvl.example.com#A#internal"
    assert rows[0].payload["fqdn"] == "3lvl.example.com"
    assert rows[0].payload["asset_scope"] == "internal"
    assert rows[0].generated_at == rows[1].generated_at

    assert rebuild_internet_soft() == 2
    assert InternetSoftRow.objects.count() == 2


def test_command_rebuilds_snapshot():
    """``manage.py rebuild internet-soft`` 与函数入口同链路。"""
    from io import StringIO
    from unittest.mock import patch

    from django.core.management import call_command

    with patch("analysis.management.commands.rebuild.rebuild_internet_soft", return_value=7):
        out = StringIO()
        call_command("rebuild", "internet-soft", stdout=out)

    assert "7 行" in out.getvalue()


# ---------- 端点 ----------


@pytest.mark.django_db
def test_soft_endpoint_returns_paginated_rows(api_client):
    """端点：读快照表分页（不现算），未重建时为空；行里保留前端不展示的字段；search 过滤生效"""
    _seed_one_level()
    _seed_domain("www.example.com")

    # 快照未重建：接口不现算，直接返回空
    assert api_client.get("/api/analysis/internet-analysis-soft/").data["count"] == 0

    rebuild_internet_soft()
    payload = api_client.get("/api/analysis/internet-analysis-soft/").data
    assert payload["count"] == 1
    row = payload["results"][0]
    assert row["fqdn"] == "www.example.com"
    # 后端保留、前端不展示的字段仍在响应里
    assert row["device_hostname"] == "soft-gslb"
    assert row["wideip_is_active"] is True
    assert row["pool_is_active"] is True
    assert row["l1_mask"] == "255.255.255.255"
    assert row["l1_snat_pool"] == "/Common/snat_pool"

    miss = api_client.get("/api/analysis/internet-analysis-soft/", {"search": "no-such"}).data
    assert miss["count"] == 0


@pytest.mark.django_db
def test_soft_endpoint_filters_by_scope(api_client):
    """内外网过滤：同一 FQDN 的内外网资产各解析各的链路，读接口按 scope 精确过滤"""
    internal = _device("softscope-in")
    external = _device("softscope-ext")
    group, _ = DeviceGroup.objects.get_or_create(name="外网GTM", defaults={"group_type": "single"})
    DeviceGroupMember.objects.get_or_create(group=group, device=external, defaults={"device_role": "member"})
    for device in (internal, external):
        server = GtmServer.objects.create(device=device, name="s1")
        GtmVServer.objects.create(device=device, server=server, name="vs1", ip_address="10.1.1.1", port="80")
        GtmWideip.objects.create(device=device, name="sc.example.com", rtype="A", pools=["pool_web"])
        GtmPool.objects.create(device=device, name="pool_web", members=[{"server": "s1", "vserver": "vs1"}])
    _seed_domain("sc.example.com")
    _seed_domain("sc.example.com", scope=DomainAsset.SCOPE_EXTERNAL)
    rebuild_internet_soft()

    assert api_client.get("/api/analysis/internet-analysis-soft/").data["count"] == 2
    internal_rows = api_client.get("/api/analysis/internet-analysis-soft/", {"scope": "internal"}).data
    assert internal_rows["count"] == 1
    assert internal_rows["results"][0]["asset_scope"] == "internal"
    external_rows = api_client.get("/api/analysis/internet-analysis-soft/", {"scope": "external"}).data
    assert external_rows["count"] == 1
    assert external_rows["results"][0]["asset_scope"] == "external"


@pytest.mark.django_db
def test_soft_export_returns_full_field_xlsx(api_client):
    """导出：表头/行值/列宽同源 spec；列序与前端展示列一致；过滤参数生效"""
    from io import BytesIO

    from openpyxl import load_workbook

    from analysis.api.analysis import SOFT_EXPORT_HEADERS

    _seed_one_level()
    _seed_domain("www.example.com")
    rebuild_internet_soft()

    resp = api_client.get("/api/analysis/internet-analysis-soft/export/")
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    workbook = load_workbook(BytesIO(resp.content))
    sheet = workbook.active if workbook.active is not None else workbook.create_sheet()
    assert sheet.max_column == len(SOFT_EXPORT_HEADERS)
    header = [sheet.cell(1, col).value for col in range(1, sheet.max_column + 1)]
    assert header[0] == "域名" and header[1] == "记录类型" and header[2] == "内外网"
    assert "一级·VS名" in header and "三级·级联" in header

    # openpyxl 写入的空串读回是 None，统一归一成字符串再断言
    values = [sheet.cell(2, col).value or "" for col in range(1, sheet.max_column + 1)]
    by_header = dict(zip(header, values))
    assert by_header["域名"] == "www.example.com"
    assert by_header["记录类型"] == "A"
    assert by_header["内外网"] == "内网"
    assert by_header["池Order"] == "2"
    assert by_header["一级·VS名"] == "vs_web"
    assert by_header["一级·级联"] == ""
    assert by_header["终点地址#端口"] == "10.2.2.2#8080"
    assert by_header["终点类型"] == "真实服务器"
    assert by_header["负责人"] == ""
    # 展示口径之外的字段不进导出
    assert "L1掩码" not in " ".join(header) and not any("SNAT" in str(cell) for cell in header)

    empty = api_client.get("/api/analysis/internet-analysis-soft/export/", {"search": "no-such"})
    empty_sheet = load_workbook(BytesIO(empty.content)).active
    assert (empty_sheet.max_row if empty_sheet is not None else 0) == 1
