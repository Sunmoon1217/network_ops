"""互联网资产分析读接口：软资产全字段大表（``/api/analysis/internet-analysis-soft/``）。

2026-12 起读侧不现算：解析与落库在 ``analysis.internet_soft``，快照由 beat 周期
条目 ``internet-soft-rebuild``（任务 ``analysis.refresh_internet_soft``）或手动
``manage.py rebuild internet-soft`` 重建；本模块只做快照查询与导出，过滤参数经
``soft_row_queryset`` 在域名资产层完成。旧的按域名链路 / 7 列导出端点已删
（原 7 列口径被全字段大表覆盖）。

导出与列口径见 handbook/analysis.md
"""

from datetime import date
from io import BytesIO
from typing import Callable, cast
from urllib.parse import quote

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from rest_framework.decorators import api_view

from analysis.internet_soft import soft_row_queryset
from analysis.services.internet_boundary import build_rows
from netops.pagination import StandardPagination

# 软资产大表导出：列序与前端 internet-asset-soft.vue 的展示列一致；表头 / 行值 /
# 列宽同出一份 spec，加列不会漏设宽度。CI / 设备名 / is_active / mask / SNAT 不进
# 导出（与页面展示口径一致，字段仍在接口响应里保留）。

#: LTM 每级导出的同构字段：(行字段名, 表头标签, 列宽)
_LEVEL_EXPORT_FIELDS = (
    ("name", "VS名", 18),
    ("target", "VS地址#端口", 22),
    ("protocol", "协议", 8),
    ("status", "VS状态", 10),
    ("source", "源地址", 14),
    ("persist", "会话保持", 14),
    ("profiles", "Profile", 26),
    ("rules", "iRule", 26),
    ("pool_name", "池名", 20),
    ("pool_mode", "池算法", 12),
    ("pool_monitors", "池监控", 18),
    ("member_name", "成员名", 18),
    ("member_target", "成员地址#端口", 22),
)

_LEVEL_LIST_KEYS = ("profiles", "rules", "pool_monitors")


def _fmt_int(value) -> str:
    """整数列格式化：None 输出空串"""
    return "" if value is None else str(value)


def _fmt_bool(value) -> str:
    """布尔位格式化：None 空、True 启用、False 停用"""
    return "" if value is None else ("启用" if value else "停用")


def _fmt_list(value) -> str:
    """列表字段顿号连接"""
    return "、".join(str(item) for item in (value or []))


def _fmt_matched(value) -> str:
    """级联标记：命中下一级输出「已级联」"""
    return "已级联" if value else ""


def _fmt_final_type(value) -> str:
    """终点类型 → 展示文案"""
    return {"server": "真实服务器", "vs": "中间 VS", "gtm_vip": "GTM VIP"}.get(str(value or ""), "")


def _fmt_scope(value) -> str:
    """资产内外网 → 展示文案"""
    return {"internal": "内网", "external": "外网"}.get(str(value or ""), "")


def _fmt_owner_status(value) -> str:
    """负责人记录状态 → 展示文案"""
    return {"enabled": "启用", "disabled": "停用"}.get(str(value or ""), "")


def _level_export_extractor(level: str, key: str) -> Callable[[dict], str]:
    """第 level 级字段的行值提取（工厂绑定行键，避免闭包串级）"""
    row_key = f"{level}_{key}"
    if key == "matched":
        return lambda row: _fmt_matched(row.get(row_key))
    if key in _LEVEL_LIST_KEYS:
        return lambda row: _fmt_list(row.get(row_key))
    return lambda row: str(row.get(row_key) or "")


def _build_soft_export_columns() -> list[tuple[str, Callable[[dict], str], int]]:
    """导出列 spec：(表头, 行值提取, 列宽)，按前端页面列序"""
    columns: list[tuple[str, Callable[[dict], str], int]] = [
        ("域名", lambda row: str(row.get("wideip") or ""), 26),
        ("记录类型", lambda row: str(row.get("rtype") or ""), 10),
        ("内外网", lambda row: _fmt_scope(row.get("asset_scope")), 8),
        ("WideIP算法", lambda row: str(row.get("wideip_lb_mode") or ""), 14),
        ("池Order", lambda row: _fmt_int(row.get("pool_order")), 8),
        ("池Ratio", lambda row: _fmt_int(row.get("pool_ratio")), 8),
        ("池名", lambda row: str(row.get("pool_name") or ""), 20),
        ("池算法", lambda row: str(row.get("pool_lb_mode") or ""), 14),
        ("池备选", lambda row: str(row.get("pool_alternate_mode") or ""), 14),
        ("池回退", lambda row: str(row.get("pool_fallback_mode") or ""), 14),
        ("回退IP", lambda row: str(row.get("pool_fallback_ip") or ""), 16),
        ("池TTL", lambda row: _fmt_int(row.get("pool_ttl")), 8),
        ("池监控", lambda row: _fmt_list(row.get("pool_monitors")), 16),
        ("成员Order", lambda row: _fmt_int(row.get("member_order")), 9),
        ("成员Ratio", lambda row: _fmt_int(row.get("member_ratio")), 9),
        ("成员状态", lambda row: str(row.get("member_status") or ""), 10),
        ("成员监控", lambda row: str(row.get("member_monitor") or ""), 12),
        ("GTM Server", lambda row: str(row.get("gtm_server") or ""), 16),
        ("数据中心", lambda row: str(row.get("gtm_datacenter") or ""), 12),
        ("Server监控", lambda row: str(row.get("gtm_server_monitor") or ""), 12),
        ("Server类型", lambda row: str(row.get("gtm_server_type") or ""), 12),
        ("GTM VS", lambda row: str(row.get("gtm_vs_name") or ""), 16),
        ("GTM VIP", lambda row: str(row.get("gtm_target") or ""), 18),
        ("GTM VS监控", lambda row: str(row.get("gtm_vs_monitor") or ""), 12),
        ("GTM VS启用", lambda row: _fmt_bool(row.get("gtm_vs_enabled")), 10),
    ]
    for prefix, level in (("一级", "l1"), ("二级", "l2"), ("三级", "l3")):
        for key, label, width in _LEVEL_EXPORT_FIELDS:
            columns.append((f"{prefix}·{label}", _level_export_extractor(level, key), width))
        columns.append((f"{prefix}·级联", _level_export_extractor(level, "matched"), 8))
    columns.extend(
        [
            ("终点地址#端口", lambda row: str(row.get("final_target") or ""), 20),
            ("终点类型", lambda row: _fmt_final_type(row.get("final_type")), 12),
            ("负责人", lambda row: str(row.get("owner") or ""), 12),
            ("负责人状态", lambda row: _fmt_owner_status(row.get("owner_status")), 10),
            ("负责人主机名", lambda row: str(row.get("owner_hostname") or ""), 16),
            ("匹配IP", lambda row: str(row.get("final_ip") or ""), 16),
            ("链路级数", lambda row: _fmt_int(row.get("depth")), 8),
            ("说明", lambda row: str(row.get("note") or ""), 24),
        ]
    )
    return columns


SOFT_EXPORT_COLUMNS = _build_soft_export_columns()
SOFT_EXPORT_HEADERS = [header for header, _, _ in SOFT_EXPORT_COLUMNS]
SOFT_EXPORT_COLUMN_WIDTHS = tuple(width for _, _, width in SOFT_EXPORT_COLUMNS)


@api_view(["GET"])
def internet_analysis_soft(request):
    """软资产全字段大表: GET /api/analysis/internet-analysis-soft/?search=&device=&inconsistent=

    读快照表 ``analysis.InternetSoftRow`` 分页返回；行是重建时刻的全量口径，
    过滤参数与域名资产列表同款（``_filter_domains``），行按资产归并键关联。
    """
    paginator = StandardPagination()
    # paginate_queryset 的类型标注带 None（实际只在非法分页抛 InvalidPage），窄化给推导式
    page = paginator.paginate_queryset(soft_row_queryset(request.query_params), request) or []
    return paginator.get_paginated_response([row.payload for row in page])


@api_view(["GET"])
def internet_analysis_soft_export(request):
    """导出软资产全字段大表: GET /api/analysis/internet-analysis-soft/export/?search=&device=&inconsistent=

    过滤参数与列表接口一致；列序与前端展示列一致，负责人 / 终点类型 / 级联标记
    在导出里落成文案。write_only 模式流式写出、queryset 逐块取——快照行数万级时
    整表进内存会把进程打挂（与访问流载荷同源的 OOM 模式）。
    """
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title="域名资产关联关系")
    # write_only 模式下列宽必须在写行之前设置（stub 未标注 WriteOnlyWorksheet 的该属性）
    for column, width in enumerate(SOFT_EXPORT_COLUMN_WIDTHS, start=1):
        cast(Worksheet, sheet).column_dimensions[get_column_letter(column)].width = width
    sheet.append(SOFT_EXPORT_HEADERS)
    for row in soft_row_queryset(request.query_params).iterator():
        sheet.append([extract(row.payload) for _, extract, _ in SOFT_EXPORT_COLUMNS])

    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    filename = f"domain-asset-relations-{date.today():%Y%m%d}.xlsx"
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


# 互联网资产统计导出列（与页面展示列一致；列表字段落逗号分隔文案）
BOUNDARY_EXPORT_COLUMNS: list[tuple[str, Callable[[dict], str], int]] = [
    ("环境", lambda row: str(row.get("group") or ""), 8),
    ("域名", lambda row: ", ".join(row.get("fqdns") or []), 30),
    ("域名VS端口", lambda row: ", ".join(row.get("vip_vs_ports") or []), 12),
    ("公网地址端口", lambda row: str(row.get("vip_target") or ""), 22),
    ("内网LTM VIP", lambda row: str(row.get("inner_vip") or ""), 22),
    ("内部SLB", lambda row: ", ".join(row.get("slb_targets") or []), 26),
    ("服务器地址端口", lambda row: ", ".join(row.get("server_targets") or []), 40),
    ("外部地址端口", lambda row: ", ".join(row.get("external_targets") or []), 26),
]


def _boundary_query_dict(request) -> dict:
    """查询参数取成普通 dict（保留 group 多选的 list 形态），供 build_rows 过滤。

    axios 默认把数组序列化成 ``group[]``，DRF 的 ``getlist`` 不认带方括号的 key，两种形态都收集。
    """
    params: dict = {}
    query = request.query_params
    groups = query.getlist("group") + query.getlist("group[]")
    if groups:
        params["group"] = groups
    search = request.query_params.get("search")
    if search:
        params["search"] = search
    return params


@api_view(["GET", "POST"])
def internet_boundary(request):
    """互联网资产统计：GET/POST /api/analysis/internet-boundary/?group=生产&group=测试&search=

    以分组边界设备（运行级配置 NETOPS_BOUNDARY_GROUP_KEYWORDS）的负载均衡 VIP 为基线，
    反查域名并三级级联展开（公网VIP -> 内网LTM VIP -> 内部SLB / 服务器地址端口）。
    整表缓存在 Redis（无缓存自动现算）；POST 强制重算（统计按钮）。
    响应附 computed_at（上次计算时间）与 groups（分组选项）。
    """
    recompute = request.method == "POST"
    payload = build_rows(_boundary_query_dict(request), recompute=recompute)
    paginator = StandardPagination()
    page = paginator.paginate_queryset(payload["rows"], request) or []
    response = paginator.get_paginated_response(page)
    data = cast(dict, response.data)
    data["computed_at"] = payload["computed_at"]
    data["groups"] = payload["groups"]
    return response


@api_view(["GET"])
def internet_boundary_export(request):
    """导出互联网资产统计：GET /api/analysis/internet-boundary/export/?group=&search=

    列 = 环境 / 域名 / 域名VS端口 / 公网地址端口 / 内网LTM VIP / 内部SLB / 服务器 /
    外部地址端口，与页面一致；
    读缓存全量后一次性写出（过滤条件与列表接口一致）。
    """
    columns = BOUNDARY_EXPORT_COLUMNS
    headers = [header for header, _, _ in columns]
    widths = tuple(width for _, _, width in columns)

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title="互联网资产统计")
    for column, width in enumerate(widths, start=1):
        cast(Worksheet, sheet).column_dimensions[get_column_letter(column)].width = width
    sheet.append(headers)
    for row in build_rows(_boundary_query_dict(request))["rows"]:
        sheet.append([extract(row) for _, extract, _ in columns])

    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    filename = f"internet-asset-stats-{date.today():%Y%m%d}.xlsx"
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
