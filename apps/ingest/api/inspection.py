"""巡检接口：巡检域的只读查询与目标维护端点。

统一目标增删改查（``inspection-targets/``）、历史明细只读
（``inspection-samples/``）、日统计只读（``inspection-metrics/``）、批次只读
（``inspection-runs/``）、全局配置（``inspection-config/``）。

日指标写入只有两阶段任务的写库阶段（``ingest.run_inspection_write_stage``）一个入口；
大屏免认证的数据不在这里，而是由写库任务物化到 ``DashboardMetric(inspection/device/list)``。
``?date=`` 缺省取最新有数据的那天。2026-12 随域迁移挂到 ``/api/ingest/`` 下。
"""

from datetime import date
from statistics import fmean

from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter

from ingest.models import (
    InspectionConfig,
    InspectionMetricDaily,
    InspectionRun,
    InspectionSample,
    InspectionTarget,
)


class InspectionConfigSerializer(serializers.ModelSerializer):
    """巡检全局配置：时间点（时/分）、每天采集的时间范围与历史保留天数。"""

    class Meta:
        model = InspectionConfig
        fields = ("schedule_hour", "schedule_minute", "window_start", "window_end", "retention_days", "last_dispatch_date", "updated_at")
        read_only_fields = ("last_dispatch_date", "updated_at")

    def validate_schedule_hour(self, value):
        if not 0 <= value <= 23:
            raise serializers.ValidationError("小时必须在 0-23 之间")
        return value

    def validate_schedule_minute(self, value):
        if not 0 <= value <= 59:
            raise serializers.ValidationError("分钟必须在 0-59 之间")
        return value

    def validate(self, attrs):
        """时间范围必须在同一天内且结束晚于开始（跨天窗口不在此支持）。"""
        start = attrs.get("window_start", getattr(self.instance, "window_start", None))
        end = attrs.get("window_end", getattr(self.instance, "window_end", None))
        if start is not None and end is not None and start >= end:
            raise serializers.ValidationError("巡检时间范围的结束必须晚于开始")
        return attrs


@api_view(["GET", "PATCH"])
def inspection_config(request):
    """单例配置：GET 读取（不存在时用默认值创建），PATCH 局部更新。"""
    config = InspectionConfig.load()
    if request.method == "GET":
        return Response(InspectionConfigSerializer(config).data)
    serializer = InspectionConfigSerializer(config, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(serializer.data)


class InspectionTargetSerializer(serializers.ModelSerializer):
    """统一巡检目标：hostid / itemids 是解析结果缓存，留空时采集引擎按参数自动解析并回写。"""

    class Meta:
        model = InspectionTarget
        fields = ("id", "topic", "host_param", "hostid", "item_param", "itemids", "enabled", "updated_at")
        read_only_fields = ("updated_at",)

    def validate_itemids(self, value):
        """只接受字符串数组，去空白；其他类型直接报错。"""
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise serializers.ValidationError("必须是字符串数组")
        return [item.strip() for item in value if item.strip()]

    def validate(self, attrs):
        """主机参数必填；监控项参数与监控项 ID 缓存至少给一个，否则采集无从取数。"""
        host_param = attrs.get("host_param", getattr(self.instance, "host_param", ""))
        if not (host_param or "").strip():
            raise serializers.ValidationError({"host_param": "主机参数不能为空"})
        item_param = attrs.get("item_param", getattr(self.instance, "item_param", ""))
        itemids = attrs.get("itemids", getattr(self.instance, "itemids", []))
        if not (item_param or "").strip() and not (itemids or []):
            raise serializers.ValidationError("监控项参数与监控项 ID 缓存至少填一个")
        return attrs


class InspectionRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = InspectionRun
        fields = ("id", "date", "status", "target_count", "sample_count", "error", "started_at", "finished_at")


class InspectionSampleSerializer(serializers.ModelSerializer):
    topic = serializers.CharField(source="target.topic", read_only=True)
    host_param = serializers.CharField(source="target.host_param", read_only=True)

    class Meta:
        model = InspectionSample
        fields = ("id", "target", "topic", "host_param", "date", "itemid", "clock", "value")


class InspectionMetricDailySerializer(serializers.ModelSerializer):
    topic = serializers.CharField(source="target.topic", read_only=True)
    item_param = serializers.CharField(source="target.item_param", read_only=True)

    class Meta:
        model = InspectionMetricDaily
        fields = ("id", "target", "topic", "item_param", "host", "date", "avg", "max", "min", "samples")


def _parse_date(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({"date": "必须是 YYYY-MM-DD"}) from None


def _date_filter(queryset, model, raw: str | None):
    """给了 date 就按天过滤，否则只返回该模型最新有数据的一天。"""
    if raw:
        return queryset.filter(date=_parse_date(raw))
    latest = model.objects.order_by("-date").values_list("date", flat=True).first()
    return queryset.filter(date=latest) if latest else queryset.none()


class InspectionTargetViewSet(viewsets.ModelViewSet):
    """统一巡检目标：读开放给已认证用户，写限 operator 或超管（全局权限默认值）。"""

    queryset = InspectionTarget.objects.all()
    serializer_class = InspectionTargetSerializer
    search_fields = ("topic", "host_param", "item_param")
    ordering_fields = ("topic", "host_param", "item_param", "enabled", "updated_at")


class InspectionSampleViewSet(viewsets.ReadOnlyModelViewSet):
    """巡检历史明细（只读）：``?date=`` 缺省取最新有数据的一天，``?topic=`` / ``?host=`` 模糊。"""

    serializer_class = InspectionSampleSerializer
    ordering_fields = ("date", "target", "itemid", "clock", "value")

    def get_queryset(self):
        queryset = _date_filter(InspectionSample.objects.select_related("target"), InspectionSample, self.request.query_params.get("date"))
        topic = self.request.query_params.get("topic")
        if topic:
            queryset = queryset.filter(target__topic__icontains=topic)
        host = self.request.query_params.get("host")
        if host:
            queryset = queryset.filter(target__host_param__icontains=host)
        return queryset


class InspectionMetricDailyViewSet(viewsets.ReadOnlyModelViewSet):
    """巡检日统计（只读）：``?date=`` 缺省取最新有数据的一天，``?topic=`` / ``?host=`` 模糊。"""

    serializer_class = InspectionMetricDailySerializer
    ordering_fields = ("date", "target", "host", "avg", "max", "min", "samples")

    def get_queryset(self):
        queryset = _date_filter(InspectionMetricDaily.objects.select_related("target"), InspectionMetricDaily, self.request.query_params.get("date"))
        topic = self.request.query_params.get("topic")
        if topic:
            queryset = queryset.filter(target__topic__icontains=topic)
        host = self.request.query_params.get("host")
        if host:
            queryset = queryset.filter(host__icontains=host)
        return queryset

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """当天概览：目标数、整体日均与峰值 TOP5。"""
        queryset = self.get_queryset()
        day = queryset.order_by("-date").values_list("date", flat=True).first()
        rows = list(queryset.values("id", "host", "target__topic", "avg", "max", "samples"))
        avgs = [row["avg"] for row in rows if row["avg"] is not None]
        top = sorted(rows, key=lambda row: row["max"] if row["max"] is not None else -1.0, reverse=True)[:5]
        return Response(
            {
                "date": day.isoformat() if day else None,
                "target_count": len(rows),
                "avg": round(fmean(avgs), 2) if avgs else None,
                "top": [{"name": row["host"], "max": row["max"]} for row in top],
            }
        )


class InspectionRunViewSet(viewsets.ReadOnlyModelViewSet):
    """巡检批次：每日一条，记录成功 / 失败与采集条数，作为数据新鲜度来源。"""

    queryset = InspectionRun.objects.all()
    serializer_class = InspectionRunSerializer
    ordering_fields = ("date", "status", "target_count", "sample_count")

    def get_queryset(self):
        queryset = super().get_queryset()
        date = self.request.query_params.get("date")
        return queryset.filter(date=date) if date else queryset


router = SimpleRouter()
# 统一目标（可写）、历史明细 / 日统计 / 批次（只读，date 缺省取最新有数据的一天）
router.register("inspection-targets", InspectionTargetViewSet, basename="inspection-target")
router.register("inspection-samples", InspectionSampleViewSet, basename="inspection-sample")
router.register("inspection-metrics", InspectionMetricDailyViewSet, basename="inspection-metric")
router.register("inspection-runs", InspectionRunViewSet, basename="inspection-run")
