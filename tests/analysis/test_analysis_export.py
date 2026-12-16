"""互联网资产分析链路测试（2026-12 资产驱动）。

域名清单来自 ``assets.DomainAsset``，链路按 FQDN 跨设备实时解析；扁平列结构与
xlsx 导出不变。列结构固定为：GTM 四列（域名 / 类型 / GTM VS 的 IP / 端口）
+ LTM 两级各四列（LLB、SLB 的虚拟服务器与后端成员）+ 说明。

注意 LTM 的两级不是数据库外键关系：GTM 虚拟服务器的 ip:port 命中某个
LtmVirtualServer 即为 LLB，LLB 池成员的 address:port 再命中一个 LtmVirtualServer
即为 SLB。所以测试要造出能"命中"的地址。
"""

from io import BytesIO

import pytest
from openpyxl import load_workbook
from rest_framework.test import APIClient

from analysis.api.analysis import EXPORT_COLUMN_WIDTHS, EXPORT_HEADERS, analyze_domain, build_path_rows
from assets.models import CIType, ConfigurationItem, Device, DomainAsset, ServerOwner
from configs.models import GtmPool, GtmServer, GtmVServer, GtmWideip, LtmPool, LtmPoolMember, LtmVirtualServer
from core.models import User

CHAIN_URL = "/api/analysis/internet-analysis/domains/{pk}/chain/"
EXPORT_URL = "/api/analysis/internet-analysis/export/"


def cast_sheet(workbook):
    """openpyxl 的 active 可能是 None，测试里统一兜底"""
    sheet = workbook.active
    return sheet if sheet is not None else workbook.create_sheet()


def _api() -> APIClient:
    """分析接口要求登录"""
    user, _ = User.objects.get_or_create(username="_t_ia_operator", defaults={"role": "operator"})
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _device(hostname: str, device_type: str = "gslb") -> Device:
    return Device.objects.create(hostname=hostname, device_type=device_type)


def _domain(fqdn: str, rtypes: list[str] | None = None, devices: list[str] | None = None) -> DomainAsset:
    """一条域名资产：链路接口按它定位 FQDN"""
    ci = ConfigurationItem.objects.create(ci_type=CIType.DOMAIN, name=fqdn)
    return DomainAsset.objects.create(ci=ci, fqdn=fqdn, rtypes=rtypes or ["A"], devices=devices or [])


def _wideip(device: Device, name: str, pools: list[str]) -> GtmWideip:
    return GtmWideip.objects.create(device=device, name=name, rtype="A", lb_mode="round-robin", pools=pools)


def _gtm_pool(device: Device, name: str, members: list) -> GtmPool:
    return GtmPool.objects.create(device=device, name=name, members=members)


def _gtm_vserver(device: Device, server_name: str, vs_name: str, ip: str, port: str) -> GtmVServer:
    server, _ = GtmServer.objects.get_or_create(device=device, name=server_name)
    return GtmVServer.objects.create(device=device, server=server, name=vs_name, ip_address=ip, port=port)


def _ltm_virtual(device: Device, name: str, ip: str, port: str, pool: str = "", rules: list[str] | None = None) -> LtmVirtualServer:
    return LtmVirtualServer.objects.create(device=device, name=name, vs_address=ip, vs_port=port, pool=pool, rules=rules or [])


def _build_two_level_chain(hostname: str = "ia-exp") -> Device:
    """GTM VS → LLB → SLB 两级都能命中的链路。

    GTM VS 10.1.1.1:80  →  命中 LLB 虚拟服务器 vs_llb(10.1.1.1:80)
        LLB 池 pool_llb 的成员 10.2.2.2:8080
                            →  命中 SLB 虚拟服务器 vs_slb(10.2.2.2:8080)
                                SLB 池 pool_slb 的成员 10.9.9.9:9090
    """
    gslb = _device(hostname)
    _wideip(gslb, "www.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")

    ltm = _device(f"{hostname}-ltm", "slb")
    _ltm_virtual(ltm, "vs_llb", "10.1.1.1", "80", pool="pool_llb", rules=["irule_llb"])
    LtmPool.objects.create(device=ltm, name="pool_llb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_llb", name="m_llb", address="10.2.2.2", port="8080")

    _ltm_virtual(ltm, "vs_slb", "10.2.2.2", "8080", pool="pool_slb", rules=["irule_slb"])
    LtmPool.objects.create(device=ltm, name="pool_slb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_slb", name="m_slb", address="10.9.9.9", port="9090")
    return gslb


# ---------- 链路解析（analyze_domain + build_path_rows） ----------


def test_export_headers_shape():
    """7 列：LLB_VS / SLB_VS / 服务器 三段 + 各级规则 + 负责人。

    LLB 的池成员就是 SLB 的虚拟服务器（同一份地址:端口），所以不重复占列。
    """
    assert EXPORT_HEADERS == [
        "域名",
        "LLB_VS地址#端口",
        "LLB_Rule规则",
        "SLB_VS地址#端口",
        "SLB_Rule规则",
        "服务器地址#端口",
        "负责人",
    ]
    # 列宽数量必须与表头一致，否则导出会静默少设宽度
    assert len(EXPORT_COLUMN_WIDTHS) == len(EXPORT_HEADERS)


@pytest.mark.django_db
def test_two_level_chain_fills_all_twelve_columns():
    """两级都命中时，GTM 与 LLB / SLB 的列应全部填满"""
    _build_two_level_chain("ia-two")
    domain = _domain("www.example.com")
    rows = build_path_rows(analyze_domain(domain))

    assert len(rows) == 1
    row = rows[0]
    assert row["wideip"] == "www.example.com"
    assert row["rtype"] == "A"
    # GTM 侧
    assert (row["gtm_ip"], row["gtm_port"]) == ("10.1.1.1", "80")
    # LLB：GTM VS 的 ip:port 命中的那一级
    assert (row["llb_address"], row["llb_port"]) == ("10.1.1.1", "80")
    assert (row["llb_member_address"], row["llb_member_port"]) == ("10.2.2.2", "8080")
    # SLB：LLB 池成员的 address:port 再命中的那一级
    assert (row["slb_address"], row["slb_port"]) == ("10.2.2.2", "8080")
    assert (row["slb_member_address"], row["slb_member_port"]) == ("10.9.9.9", "9090")
    assert row["note"] == ""


@pytest.mark.django_db
def test_domain_matches_across_devices_and_fqdn_writing():
    """同一个 FQDN 在多台设备上的 WideIP 都要进链路，域名写法归一后匹配"""
    for hostname, name in (("ia-gtm-a", "www.example.com"), ("ia-gtm-c", "WWW.Example.com.")):
        gslb = _device(hostname)
        _wideip(gslb, name, ["pool_web"])
        _gtm_pool(gslb, "pool_web", [])

    rows = build_path_rows(analyze_domain(_domain("www.example.com")))

    assert [row["wideip"] for row in rows] == ["www.example.com", "WWW.Example.com."]
    assert all(row["note"] == "该池没有成员" for row in rows)


@pytest.mark.django_db
def test_single_level_chain_leaves_slb_columns_empty():
    """只有一级 LTM 时 SLB 四列为空，并在说明里标注"""
    gslb = _device("ia-one")
    _wideip(gslb, "one.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")

    ltm = _device("ia-one-ltm", "slb")
    _ltm_virtual(ltm, "vs_llb", "10.1.1.1", "80", pool="pool_llb")
    LtmPool.objects.create(device=ltm, name="pool_llb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_llb", name="m_llb", address="10.2.2.2", port="8080")

    row = build_path_rows(analyze_domain(_domain("one.example.com")))[0]

    assert (row["llb_address"], row["llb_port"]) == ("10.1.1.1", "80")
    assert (row["llb_member_address"], row["llb_member_port"]) == ("10.2.2.2", "8080")
    assert (row["slb_address"], row["slb_port"]) == ("", "")
    assert (row["slb_member_address"], row["slb_member_port"]) == ("", "")
    assert row["note"] == "仅一级 LTM"


@pytest.mark.django_db
def test_ltm_not_found_leaves_ltm_columns_empty():
    """GTM 有虚拟服务器但没有对应 LTM 时，LTM 两级的八列全空"""
    gslb = _device("ia-noltm")
    _wideip(gslb, "noltm.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")

    row = build_path_rows(analyze_domain(_domain("noltm.example.com")))[0]

    assert (row["gtm_ip"], row["gtm_port"]) == ("10.1.1.1", "80")
    assert row["llb_address"] == ""
    assert row["llb_member_address"] == ""
    assert row["slb_address"] == ""
    assert "无对应 LTM 虚拟服务器" in row["note"]


@pytest.mark.django_db
def test_vserver_not_found_leaves_everything_but_wideip_empty():
    """GTM 虚拟服务器都没找到时，只有域名与类型有值"""
    gslb = _device("ia-novs")
    _wideip(gslb, "novs.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])

    row = build_path_rows(analyze_domain(_domain("novs.example.com")))[0]

    assert row["wideip"] == "novs.example.com"
    assert row["rtype"] == "A"
    assert row["gtm_ip"] == ""
    assert row["llb_address"] == ""
    assert row["note"] == "GTM 虚拟服务器未找到"


@pytest.mark.django_db
def test_members_expand_into_multiple_rows():
    """同一池的多个成员各占一行"""
    gslb = _device("ia-multi")
    _wideip(gslb, "multi.example.com", ["pool_web"])
    _gtm_pool(
        gslb,
        "pool_web",
        [
            {"server_name": "s1", "vs_name": "vs1", "member_order": 0},
            {"server_name": "s2", "vs_name": "vs2", "member_order": 1},
        ],
    )
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")
    _gtm_vserver(gslb, "s2", "vs2", "10.1.1.2", "80")

    rows = build_path_rows(analyze_domain(_domain("multi.example.com")))

    assert [row["gtm_ip"] for row in rows] == ["10.1.1.1", "10.1.1.2"]


@pytest.mark.django_db
def test_empty_pool_still_produces_a_row():
    """池没有成员时也要留一行，否则这条记录会从表里消失"""
    gslb = _device("ia-empty")
    _wideip(gslb, "empty.example.com", ["pool_missing"])

    rows = build_path_rows(analyze_domain(_domain("empty.example.com")))

    assert len(rows) == 1
    assert rows[0]["wideip"] == "empty.example.com"
    assert rows[0]["note"] == "池未找到"


@pytest.mark.django_db
def test_same_named_pools_on_different_devices_do_not_mix():
    """域名跨设备时同名池不能互相串成员：池按「设备 + 池名」取"""
    for hostname, member_ip in (("ia-pool-a", "10.10.0.1"), ("ia-pool-b", "10.10.0.2")):
        gslb = _device(hostname)
        _wideip(gslb, "pool.example.com", ["pool_web"])
        _gtm_pool(gslb, "pool_web", [{"server_name": f"s_{hostname}", "vs_name": "vs1"}])
        _gtm_vserver(gslb, f"s_{hostname}", "vs1", member_ip, "80")

    rows = build_path_rows(analyze_domain(_domain("pool.example.com")))

    assert sorted(row["gtm_ip"] for row in rows) == ["10.10.0.1", "10.10.0.2"]


# ---------- 链路接口 ----------


@pytest.mark.django_db
def test_chain_endpoint_returns_flattened_rows():
    """链路接口返回资产元信息 + 扁平化链路行"""
    _build_two_level_chain("ia-api")
    domain = _domain("www.example.com", rtypes=["A", "AAAA"])

    res = _api().get(CHAIN_URL.format(pk=domain.pk))

    assert res.status_code == 200, res.content
    body = res.json()
    assert body["id"] == domain.pk
    assert body["fqdn"] == "www.example.com"
    assert body["rtypes"] == ["A", "AAAA"]
    assert body["wideip_count"] == 1
    assert len(body["rows"]) == 1
    row = body["rows"][0]
    assert row["wideip"] == "www.example.com"
    assert (row["llb_address"], row["llb_port"]) == ("10.1.1.1", "80")
    assert (row["slb_member_address"], row["slb_member_port"]) == ("10.9.9.9", "9090")


@pytest.mark.django_db
def test_chain_endpoint_unknown_domain_returns_404():
    assert _api().get(CHAIN_URL.format(pk=999999)).status_code == 404


@pytest.mark.django_db
def test_chain_rows_carry_owner_and_reflect_edits():
    """负责人随行返回且现查：改了 ServerOwner 不用任何缓存刷新就能看到"""
    _build_two_level_chain("ia-api-owner")
    domain = _domain("www.example.com")
    owner = ServerOwner.objects.create(ip="10.9.9.9", owner="张三")

    rows = _api().get(CHAIN_URL.format(pk=domain.pk)).json()["rows"]
    assert rows[0]["owner"] == "张三"

    owner.owner = "李四"
    owner.save(update_fields=["owner"])
    rows = _api().get(CHAIN_URL.format(pk=domain.pk)).json()["rows"]
    assert rows[0]["owner"] == "李四"


@pytest.mark.django_db
def test_chain_without_wideips_returns_empty_rows():
    """域名资产存在但配置行还没有 WideIP 时，链路行为空而不是报错"""
    domain = _domain("ghost.example.com")

    body = _api().get(CHAIN_URL.format(pk=domain.pk)).json()

    assert body["wideip_count"] == 0
    assert body["rows"] == []


# ---------- xlsx 导出 ----------


@pytest.mark.django_db
def test_export_returns_xlsx_workbook():
    _build_two_level_chain("ia-xlsx")
    # 链路最后的 IP 是 SLB 池成员 10.9.9.9，按它反查负责人
    ServerOwner.objects.create(hostname="srv-final", ip="10.9.9.9", owner="张三")
    _domain("www.example.com")

    res = _api().get(EXPORT_URL)

    assert res.status_code == 200
    assert res["Content-Type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert "attachment" in res["Content-Disposition"]

    wb = load_workbook(BytesIO(res.content))
    sheet = wb.active
    if sheet is None:
        sheet = wb.create_sheet()

    assert sheet.title == "互联网资产分析"
    assert [cell.value for cell in sheet[1]] == EXPORT_HEADERS
    assert sheet.max_row == 2

    # 导出列顺序要与字段一一对应（空说明单元格 openpyxl 写的是 None）
    values = [sheet.cell(row=2, column=index).value for index in range(1, 8)]
    assert values == [
        "www.example.com",
        "10.1.1.1#80",  # LLB_VS，地址与端口合并
        "irule_llb",
        "10.2.2.2#8080",  # SLB_VS（也就是 LLB 的池成员）
        "irule_slb",
        "10.9.9.9#9090",  # 服务器，即 SLB 的池成员
        "张三",
    ]


@pytest.mark.django_db
def test_export_filters_by_search_and_device():
    """导出支持与列表一致的过滤参数：search 按 FQDN，device 按部署设备"""
    _build_two_level_chain("ia-filter")
    _domain("www.example.com", devices=["ia-filter"])
    other = _device("ia-filter-other")
    _wideip(other, "api.example.com", ["pool_api"])
    _gtm_pool(other, "pool_api", [{"server_name": "s9", "vs_name": "vs9"}])
    _gtm_vserver(other, "s9", "vs9", "10.3.3.3", "80")
    _domain("api.example.com", devices=["ia-filter-other"])

    searched = load_workbook(BytesIO(_api().get(EXPORT_URL, {"search": "www."}).content))
    sheet = cast_sheet(searched)
    assert sheet.max_row == 2
    assert sheet.cell(row=2, column=1).value == "www.example.com"

    by_device = load_workbook(BytesIO(_api().get(EXPORT_URL, {"device": "ia-filter-other"}).content))
    sheet = cast_sheet(by_device)
    assert sheet.max_row == 2
    assert sheet.cell(row=2, column=1).value == "api.example.com"


@pytest.mark.django_db
def test_export_without_domains_only_has_headers():
    res = _api().get(EXPORT_URL, {"search": "nothing-matches"})

    wb = load_workbook(BytesIO(res.content))
    sheet = cast_sheet(wb)
    assert [cell.value for cell in sheet[1]] == EXPORT_HEADERS
    assert sheet.max_row == 1


# ---------- rules 列与负责人 ----------


@pytest.mark.django_db
def test_llb_and_slb_rules_columns():
    """两级虚拟服务器各自的 iRules 落在各自那一列"""
    _build_two_level_chain("ia-rules")
    row = build_path_rows(analyze_domain(_domain("www.example.com")))[0]

    assert row["llb_rules"] == "irule_llb"
    assert row["slb_rules"] == "irule_slb"


@pytest.mark.django_db
def test_owner_resolved_from_deepest_member_ip():
    """负责人按链路最后的 IP 反查：两级链路取 SLB 池成员地址"""
    _build_two_level_chain("ia-owner")
    ServerOwner.objects.create(ip="10.9.9.9", owner="最终负责人")
    # 干扰项：中间那一跳的地址也建一条，不能取它
    ServerOwner.objects.create(ip="10.2.2.2", owner="中间负责人")

    row = build_path_rows(analyze_domain(_domain("www.example.com")))[0]

    assert row["owner"] == "最终负责人"


@pytest.mark.django_db
def test_owner_falls_back_to_llb_member_when_single_level():
    """只有一级 LTM 时，最后的 IP 是 LLB 池成员地址"""
    gslb = _device("ia-owner-one")
    _wideip(gslb, "one.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")

    ltm = _device("ia-owner-one-ltm", "slb")
    _ltm_virtual(ltm, "vs_llb", "10.1.1.1", "80", pool="pool_llb")
    LtmPool.objects.create(device=ltm, name="pool_llb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_llb", name="m", address="10.5.5.5", port="8080")
    ServerOwner.objects.create(ip="10.5.5.5", owner="一级负责人")

    row = build_path_rows(analyze_domain(_domain("one.example.com")))[0]

    assert row["slb_member_address"] == ""
    assert row["owner"] == "一级负责人"


@pytest.mark.django_db
def test_owner_falls_back_to_gtm_ip_when_chain_breaks():
    """链路断在「无对应 LTM 虚拟服务器」时，用 GTM 虚拟服务器地址反查"""
    gslb = _device("ia-owner-break")
    _wideip(gslb, "break.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.7.7.7", "80")
    ServerOwner.objects.create(ip="10.7.7.7", owner="断链负责人")

    row = build_path_rows(analyze_domain(_domain("break.example.com")))[0]

    assert row["note"] == "无对应 LTM 虚拟服务器 · GTM 虚拟服务器地址即最终地址"
    assert row["owner"] == "断链负责人"


@pytest.mark.django_db
def test_disabled_owner_is_ignored():
    """status=disabled 的负责人记录不参与匹配"""
    _build_two_level_chain("ia-owner-off")
    ServerOwner.objects.create(ip="10.9.9.9", owner="已停用", status="disabled")

    assert build_path_rows(analyze_domain(_domain("www.example.com")))[0]["owner"] == ""


@pytest.mark.django_db
def test_owner_matches_ipv6_regardless_of_writing():
    """IPv6 写法不同（大小写 / 展开）也要能匹配上负责人"""
    gslb = _device("ia-owner-v6")
    _wideip(gslb, "v6.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "2001:db8::1", "80")

    ltm = _device("ia-owner-v6-ltm", "slb")
    _ltm_virtual(ltm, "vs_llb", "2001:0DB8:0000::1", "80", pool="pool_llb")
    LtmPool.objects.create(device=ltm, name="pool_llb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_llb", name="m", address="2001:DB8::99", port="80")
    ServerOwner.objects.create(ip="2001:0db8::99", owner="v6 负责人")

    row = build_path_rows(analyze_domain(_domain("v6.example.com")))[0]

    assert row["llb_member_address"] == "2001:DB8::99"
    assert row["owner"] == "v6 负责人"


# ---------- 列合并的依据 ----------


@pytest.mark.django_db
def test_llb_member_equals_slb_virtual_server():
    """合并列的依据：LLB 的池成员地址:端口 恰好就是 SLB 虚拟服务器的地址:端口。

    两者本来就是同一份数据（LLB 池成员指向下一级 SLB 的虚拟服务器），
    所以表格里不需要各占一列。
    """
    _build_two_level_chain("ia-merge")
    row = build_path_rows(analyze_domain(_domain("www.example.com")))[0]

    assert (row["llb_member_address"], row["llb_member_port"]) == (row["slb_address"], row["slb_port"])


@pytest.mark.django_db
def test_single_level_chain_leaves_slb_and_server_columns_empty():
    """只有一级 LTM 时，SLB 与「服务器」两段都空——服务器其实就是那个池成员"""
    gslb = _device("ia-merge-one")
    _wideip(gslb, "one.example.com", ["pool_web"])
    _gtm_pool(gslb, "pool_web", [{"server_name": "s1", "vs_name": "vs1"}])
    _gtm_vserver(gslb, "s1", "vs1", "10.1.1.1", "80")

    ltm = _device("ia-merge-one-ltm", "slb")
    _ltm_virtual(ltm, "vs_llb", "10.1.1.1", "80", pool="pool_llb")
    LtmPool.objects.create(device=ltm, name="pool_llb", mode="http")
    LtmPoolMember.objects.create(device=ltm, pool_name="pool_llb", name="m", address="10.5.5.5", port="8080")

    row = build_path_rows(analyze_domain(_domain("one.example.com")))[0]

    assert row["slb_address"] == ""
    # 一级链路的「服务器」就是 LLB 的池成员
    assert (row["llb_member_address"], row["llb_member_port"]) == ("10.5.5.5", "8080")


def test_target_separator_is_unambiguous_for_ipv6():
    """地址与端口之间不能用 ":"：IPv6 地址自带冒号，2001:db8::1:80 分不清端口从哪开始。

    换成分隔符之后必须能唯一地切回来，并且这个字符不可能出现在 IP 里。
    """
    from analysis.api.analysis import TARGET_SEPARATOR, _join_ip_port

    assert TARGET_SEPARATOR == "#"
    assert TARGET_SEPARATOR not in "2001:db8::1"  # IP 里不可能出现
    assert TARGET_SEPARATOR not in "10.0.0.1"

    joined = _join_ip_port("2001:db8::1", "80")
    assert joined == "2001:db8::1#80"

    address, _, port = joined.rpartition(TARGET_SEPARATOR)
    assert (address, port) == ("2001:db8::1", "80")

    # 端口缺失时只留地址
    assert _join_ip_port("2001:db8::1", "") == "2001:db8::1"
    assert _join_ip_port("", "80") == ""
