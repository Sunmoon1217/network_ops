"""Dashboard 大屏的只读接口（挂在 ``/api/dashboard/``）。

大屏是无人值守入口，不依赖登录态（显式 ``AllowAny``）。响应包装 ``{status, message,
result}`` 是前端既有契约，是全项目唯一例外。``group=linechart`` / ``name=bandwidth-*``
读本域刷进 Redis 的链路缓存（不落库）；``panel=lb`` 现算生产环境的云平台 SLB 配置行 +
负载均衡服务软资产，见 ``_lb_metric_row``。供数模型与写库任务也在本域
（``models/dashboard.py`` / ``tasks.write_dashboard``），完整链路见 handbook/dashboard.md。
"""

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from assets.models import ENV_PROD, Cabinet, Device, LoadBalancerService
from assets.services.access import with_management_address
from configs.models import AliyunLbListener, AliyunLoadBalancer
from ingest.collectors.link_cache import empty_link_payload, read_link_cache
from ingest.models import DashboardMetric

#: 负载均衡概览的虚拟面板：不走落库链，读接口按资产表现算
LB_PANEL = "lb"


def _envelope(result, meta=None):
    """包成 ``{status, message, result}``：大屏前端显式取 ``data.result``。

    ``meta`` 只给链路 linechart 分支（脱敏后的 target label），其它接口
    不带这个键，响应形状保持不变。
    """
    body = {"status": 200, "message": "ok", "result": result}
    if meta is not None:
        body["meta"] = meta
    return Response(body)


def _metric_row(metric):
    return {
        "id": metric.pk,
        "panel": metric.panel,
        "group": metric.group,
        "name": metric.name,
        "value": metric.value,
        "list_value": metric.list_value,
    }


def _lb_metric_row():
    """负载均衡概览行（生产环境）：云平台 SLB 实例 / 监听数 + 云下负载均衡服务数（读资产表，不落库）。

    只统计环境为生产（``ENV_PROD``）的行：云平台实例按采集账号资源集判定的环境过滤，云下服务
    按归并时设备安全区判定的环境过滤。云平台来自 ``configs`` 的阿里云 SLB 配置行；云下取
    ``LoadBalancerService`` 里带本地部署设备（``devices`` 非空）的服务行——与资产页
    「负载均衡资产」同一口径，云上实例不重复计入。
    """
    onprem_services = sum(1 for devices in LoadBalancerService.objects.filter(environment=ENV_PROD).values_list("devices", flat=True) if devices)
    return {
        "id": 0,
        "panel": LB_PANEL,
        "group": LB_PANEL,
        "name": LB_PANEL,
        "value": None,
        "list_value": [
            {
                "cloud_instances": AliyunLoadBalancer.objects.filter(environment=ENV_PROD).count(),
                "cloud_listeners": AliyunLbListener.objects.filter(load_balancer__environment=ENV_PROD).count(),
                "onprem_services": onprem_services,
            }
        ],
    }


def _link_points(payload, name=None):
    """缓存 payload → 旧 EAV 行视图 ``bandwidth-HH:MM``（前端数据形状零改动）。"""
    points = [
        {
            "id": index,
            "panel": "link",
            "group": "linechart",
            "name": f"bandwidth-{point.get('time', '')}",
            "value": None,
            "list_value": [point],
        }
        for index, point in enumerate(payload.get("points") or [])
    ]
    if name:
        points = [point for point in points if point["name"] == name]
    return points


def _link_meta(payload):
    """缓存里的展示字段（采集侧已脱敏，不含 host / ifname）；面板与 scope 分组由前端自有。

    ``health`` 是采集侧随缓存算好的健康度汇总（含 by_type 分组），原样透传。
    """
    return {
        "targets": payload.get("targets") or [],
        "window_hours": payload.get("window_hours"),
        "refreshed_at": payload.get("refreshed_at"),
        "health": payload.get("health"),
    }


@api_view(["GET"])
@permission_classes([AllowAny])
def dashboard(request):
    """``GET /api/dashboard/?panel=&group=&name=`` → ``DashboardData[]``（带旧包装）。

    ``panel=lb`` 是现算资产的分支（不查 ``DashboardMetric``）；其余过滤落库指标，
    linechart 再叠加 Redis 链路缓存的点。
    """
    panel = request.query_params.get("panel")
    group = request.query_params.get("group")
    name = request.query_params.get("name")

    if panel == LB_PANEL:
        rows = [_lb_metric_row()]
        if group and group != LB_PANEL:
            rows = []
        if name and name != LB_PANEL:
            rows = []
        return _envelope(rows)

    metrics = DashboardMetric.objects.all()
    if panel:
        metrics = metrics.filter(panel=panel)
    if group:
        metrics = metrics.filter(group=group)
    if name:
        metrics = metrics.filter(name=name)

    result = [_metric_row(metric) for metric in metrics]

    wants_linechart = (not panel or panel == "link") and (group == "linechart" or (name and name.startswith("bandwidth-")))
    if wants_linechart:
        payload = read_link_cache()
        if payload is None:
            # 缓存未生成 / Redis 不可用：下发静态 meta 空壳（不造数值），前端据此画空图框
            payload = empty_link_payload()
        result.extend(_link_points(payload, name))
        return _envelope(result, meta=_link_meta(payload))

    return _envelope(result)


@api_view(["GET"])
@permission_classes([AllowAny])
def dashboard_cabinets(request):
    """``GET /api/dashboard/cabinets/`` → 机柜 U 位视图所需字段（免认证只读）。

    大屏机柜面板原本读 ``/api/assets/cabinets/`` 与 ``/api/assets/devices/``，这两个
    ModelViewSet 走全局权限（GET 也要登录）。这里只投影画 U 位和标签必需的字段，
    不返回账号、SNMP/口令、备注等数据，让大屏在无人登录时也能完整展示。
    """
    cabinet_rows = Cabinet.objects.values("id", "name", "row", "total_u", "status", "room__name", "room__datacenter__name").order_by("room__datacenter__name", "room__name", "name")
    cabinets = [
        {
            "id": row["id"],
            "name": row["name"],
            "row": row["row"],
            "total_u": row["total_u"],
            "status": row["status"],
            "room_name": row["room__name"],
            "datacenter_name": row["room__datacenter__name"],
        }
        for row in cabinet_rows
    ]

    type_labels = dict(Device.DEVICE_TYPE_CHOICES)
    device_rows = (
        with_management_address(Device.objects.filter(cabinet__isnull=False, u_position__isnull=False))
        .values("id", "hostname", "cabinet_id", "u_position", "height", "management_address", "device_type")
        .order_by("hostname")
    )
    devices = [
        {
            "id": row["id"],
            "hostname": row["hostname"],
            "cabinet": row["cabinet_id"],
            "u_position": row["u_position"],
            "height": row["height"],
            "management_address": row["management_address"],
            "device_type": row["device_type"],
            "device_type_display": type_labels.get(row["device_type"], row["device_type"]),
        }
        for row in device_rows
    ]

    return _envelope({"cabinets": cabinets, "devices": devices})
