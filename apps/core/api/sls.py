"""SLS 日志查询接口：登记项只读 + 按 Logstore 查询日志。

登记数据（Project / Logstore / 查询模板）由后台 admin 维护；前端查询页只读取。
"""

import logging

from django.core.exceptions import ImproperlyConfigured
from rest_framework import serializers, status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.integrations.aliyun.sls import MAX_LIMIT, query_histogram, query_logs
from core.models import SlsLogstore, SlsProject, SlsQueryTemplate

logger = logging.getLogger(__name__)


class SlsProjectSerializer(serializers.ModelSerializer):
    account_display = serializers.CharField(source="get_account_display", read_only=True)

    class Meta:
        model = SlsProject
        fields = ("id", "name", "account", "account_display", "endpoint", "description")
        read_only_fields = fields


class SlsLogstoreSerializer(serializers.ModelSerializer):
    project_name = serializers.CharField(source="project.name", read_only=True)

    class Meta:
        model = SlsLogstore
        fields = ("id", "project", "project_name", "name", "description")
        read_only_fields = fields


class SlsQueryTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = SlsQueryTemplate
        fields = ("id", "logstore", "name", "query", "time_range", "order")
        read_only_fields = fields


class SlsQueryInputSerializer(serializers.Serializer):
    """查询入参：时间均为 epoch 秒，`limit` 为返回条数（不设上限，内部按批翻页）。"""

    logstore = serializers.PrimaryKeyRelatedField(queryset=SlsLogstore.objects.select_related("project"))
    query = serializers.CharField(required=False, allow_blank=True, default="*")
    from_time = serializers.IntegerField(min_value=0)
    to_time = serializers.IntegerField(min_value=0)
    limit = serializers.IntegerField(default=MAX_LIMIT, min_value=1)
    topic = serializers.CharField(required=False, allow_blank=True, default="")
    reverse = serializers.BooleanField(default=True)

    def validate(self, attrs):
        """结束时间必须晚于起始时间。"""
        if attrs["to_time"] <= attrs["from_time"]:
            raise serializers.ValidationError({"to_time": "结束时间必须晚于起始时间"})
        return attrs


class SlsProjectViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SlsProject.objects.all()
    serializer_class = SlsProjectSerializer
    search_fields = ("name", "description")
    ordering_fields = ("name",)


class SlsLogstoreViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SlsLogstoreSerializer
    search_fields = ("name", "description", "project__name")
    ordering_fields = ("name",)

    def get_queryset(self):
        qs = SlsLogstore.objects.select_related("project").all()
        project = self.request.query_params.get("project")
        if project:
            qs = qs.filter(project_id=project)
        return qs


class SlsQueryTemplateViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SlsQueryTemplateSerializer
    search_fields = ("name", "query")
    ordering_fields = ("order", "name")

    def get_queryset(self):
        qs = SlsQueryTemplate.objects.select_related("logstore__project").all()
        logstore = self.request.query_params.get("logstore")
        if logstore:
            qs = qs.filter(logstore_id=logstore)
        return qs


class SlsQueryView(APIView):
    """按登记的 Logstore 查询日志：POST /api/core/sls/query/。

    查询是只读操作，但查询语句较长走 POST；因此只要求登录，不要求操作员。
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = SlsQueryInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        logstore: SlsLogstore = data["logstore"]
        project = logstore.project

        try:
            result = query_logs(
                account=project.account,
                endpoint=project.endpoint,
                project=project.name,
                logstore=logstore.name,
                from_time=data["from_time"],
                to_time=data["to_time"],
                query=data["query"],
                limit=data["limit"],
                topic=data["topic"] or None,
                reverse=data["reverse"],
            )
        except ImproperlyConfigured as exc:
            return Response({"error": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            logger.warning("SLS 查询失败：%s/%s：%s", project.name, logstore.name, exc)
            return Response({"error": f"SLS 查询失败：{exc}"}, status=status.HTTP_502_BAD_GATEWAY)

        try:
            histogram = query_histogram(
                account=project.account,
                endpoint=project.endpoint,
                project=project.name,
                logstore=logstore.name,
                from_time=data["from_time"],
                to_time=data["to_time"],
                query=data["query"],
                topic=data["topic"] or None,
            )
        except Exception as exc:
            logger.warning("SLS 直方图查询失败：%s/%s：%s", project.name, logstore.name, exc)
            histogram = None

        return Response(
            {
                **result,
                "histogram": histogram,
                "logstore": {
                    "id": logstore.pk,
                    "name": logstore.name,
                    "project": project.name,
                },
            }
        )
