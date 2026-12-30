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

from analysis.internet_boundary import build_boundary_rows
from analysis.internet_soft import soft_row_queryset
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


# 边界驱动大表导出列（精简口径：VIP / 域名 / 内网终点）
BOUNDARY_EXPORT_COLUMNS: list[tuple[str, Callable[[dict], str], int]] = [
    ("边界设备", lambda row: str(row.get("boundary_devices") or ""), 20),
    ("边界VIP", lambda row: str(row.get("vip_target") or ""), 22),
    ("VIP命中域名数", lambda row: _fmt_int(row.get("vip_fqdn_count")), 12),
    ("域名", lambda row: str(row.get("fqdn") or ""), 30),
    ("内外网", lambda row: str(row.get("asset_scope") or ""), 8),
    ("内网地址", lambda row: str(row.get("final_target") or ""), 20),
    ("终点类型", lambda row: _fmt_final_type(row.get("final_type")), 10),
]


@api_view(["GET"])
def internet_boundary(request):
    """边界驱动大表：GET /api/analysis/internet-boundary/?search=&scope=&boundary_device=

    以 ``Device.hostname`` 命中边界关键字（默认 BR / LLB）的设备上的非全零 VIP 为基准，
    反查关联域名并展开成「一行一条链路」的大表。全量现算 + 内存分页（不建快照表）。
    """
    rows = build_boundary_rows(request.query_params)
    paginator = StandardPagination()
    page = paginator.paginate_queryset(rows, request) or []
    return paginator.get_paginated_response(page)


@api_view(["GET"])
def internet_boundary_export(request):
    """导出边界驱动大表：GET /api/analysis/internet-boundary/export/?search=&scope=&boundary_device=

    列 = 边界设备 / VIP / 命中域名数 / 域名 / 内外网 / 内网地址 / 终点类型；全量现算后一次性写出。
    """
    columns = BOUNDARY_EXPORT_COLUMNS
    headers = [header for header, _, _ in columns]
    widths = tuple(width for _, _, width in columns)

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title="边界可达链路大表")
    for column, width in enumerate(widths, start=1):
        cast(Worksheet, sheet).column_dimensions[get_column_letter(column)].width = width
    sheet.append(headers)
    for row in build_boundary_rows(request.query_params):
        sheet.append([extract(row) for _, extract, _ in columns])

    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    filename = f"boundary-relations-{date.today():%Y%m%d}.xlsx"
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response
