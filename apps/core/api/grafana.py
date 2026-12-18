"""Grafana 代理接口：实例清单 + dashboard / 面板选项拉取（数据可视化页编辑器用）。

实例来自 ``core.IntegrationConfig``（system=grafana，admin 维护）；dashboard 与面板
经实例配置的地址实时调 Grafana API 拉取。未配置 / 未启用返回 503，Grafana 侧失败返回 502。
"""

import logging

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.integrations import grafana as grafana_client
from core.integrations.config import list_grafana_configs, load_grafana_config
from core.integrations.grafana import GrafanaError

logger = logging.getLogger(__name__)


def _instance_param(request) -> str:
    return (request.query_params.get("instance") or "").strip()


class GrafanaInstancesView(APIView):
    """GET /api/core/grafana/instances/ —— 启用的实例清单（前端选实例 + 拼 iframe 地址）。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        items = [{"instance": cfg["instance"], "base_url": cfg["base_url"]} for cfg in list_grafana_configs() if cfg["enabled"]]
        return Response(items)


class GrafanaDashboardsView(APIView):
    """GET /api/core/grafana/dashboards/?instance=<名> —— 实例下全部 dashboard。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        instance = _instance_param(request)
        if not instance:
            return Response({"error": "缺少 instance 参数"}, status=status.HTTP_400_BAD_REQUEST)
        cfg = load_grafana_config(instance)
        if not cfg["enabled"]:
            return Response({"error": f"Grafana 实例 {instance} 未配置或未启用"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            return Response(grafana_client.list_dashboards(cfg))
        except GrafanaError as exc:
            logger.warning("Grafana dashboard 列表拉取失败：%s：%s", instance, exc)
            return Response({"error": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)


class GrafanaPanelsView(APIView):
    """GET /api/core/grafana/panels/?instance=<名>&dashboard=<uid> —— dashboard 内全部面板。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        instance = _instance_param(request)
        uid = (request.query_params.get("dashboard") or "").strip()
        if not instance or not uid:
            return Response({"error": "缺少 instance 或 dashboard 参数"}, status=status.HTTP_400_BAD_REQUEST)
        cfg = load_grafana_config(instance)
        if not cfg["enabled"]:
            return Response({"error": f"Grafana 实例 {instance} 未配置或未启用"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        try:
            return Response(grafana_client.get_dashboard_panels(cfg, uid))
        except GrafanaError as exc:
            logger.warning("Grafana 面板拉取失败：%s/%s：%s", instance, uid, exc)
            return Response({"error": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
