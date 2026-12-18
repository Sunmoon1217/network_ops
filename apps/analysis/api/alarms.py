"""告警：webhook 接收端 + 只读查询。

接收（免认证）：阿里云 SLS / 云监控（SLB 等）推送入口，推送方不持平台会话（签名校验随
富化 / 转发需求一起做）。来源由 URL 段区分（``sls`` / ``cloudmonitor``），接收即落一条
:class:`analysis.Alarm`：报文整体存 ``payload``，归一字段只做最小提取，解析与富化是后续需求。

查询（全局权限，已认证可读）：``alarms/`` 列表不带 ``payload``、``alarms/<id>/`` 详情带原始
报文、``alarms/summary/`` 全局统计（告警页顶部卡片与筛选下拉）。
"""

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from analysis.models import Alarm

#: 推送报文里各归一字段的候选键（按命中顺序取第一个非空值）；解析细化随富化需求再做
_FIELD_KEYS = {
    "subject": ("subject", "title", "alert_name"),
    "severity": ("severity", "level"),
    "target": ("target", "instance_id", "ip"),
    "occurred_at": ("occurred_at", "time", "alert_time"),
}

_SOURCES = frozenset(source for source, _ in Alarm.SOURCE_CHOICES)
#: 级别为空（推送报文没带）时的展示文案
_UNRANKED = "未分级"


def _extract(payload: dict, field: str) -> str:
    """按候选键顺序取第一个非空值，统一转字符串。"""
    for key in _FIELD_KEYS[field]:
        value = payload.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def alarm_webhook(request, source: str):
    """接收告警推送：来源由 URL 段决定，报文原样入库，返回 ``{"id": ...}``。"""
    if source not in _SOURCES:
        return Response({"detail": "未知告警来源"}, status=404)
    payload = request.data if isinstance(request.data, dict) else {}
    occurred = _extract(payload, "occurred_at")
    alarm = Alarm.objects.create(
        source=source,
        subject=_extract(payload, "subject")[:255],
        severity=_extract(payload, "severity")[:32],
        target=_extract(payload, "target")[:255],
        occurred_at=parse_datetime(occurred) if occurred else None,
        payload=payload,
    )
    return Response({"id": alarm.pk}, status=201)


#: 告警列表行字段（详情在其后追加 ``payload``）
_LIST_FIELDS = ("id", "source", "source_display", "subject", "severity", "target", "occurred_at", "received_at")


class AlarmListSerializer(serializers.ModelSerializer):
    """告警列表行：不带 ``payload``（原始报文可能很大，不随翻页携带）。"""

    source_display = serializers.CharField(source="get_source_display", read_only=True)

    class Meta:
        model = Alarm
        fields = _LIST_FIELDS


class AlarmDetailSerializer(AlarmListSerializer):
    """告警详情：列表字段 + 原始报文 ``payload``（Meta 独立声明，不覆写父类 Meta 的字段类型）。"""

    class Meta:
        model = Alarm
        fields = _LIST_FIELDS + ("payload",)


class AlarmViewSet(viewsets.ReadOnlyModelViewSet):
    """告警记录只读查询（列表 / 详情 / 统计）；唯一写入口是 webhook。"""

    serializer_class = AlarmListSerializer
    search_fields = ("subject", "target", "severity")
    ordering_fields = ("occurred_at", "received_at", "severity", "source", "subject")

    def get_serializer_class(self):
        return AlarmDetailSerializer if self.action == "retrieve" else AlarmListSerializer

    def get_queryset(self):
        """``?source=`` / ``?severity=`` 精确匹配；``?start=`` / ``?end=`` 是接收时间的闭区间（ISO 8601）。"""
        queryset = Alarm.objects.filter(**self._received_window())
        source = self.request.query_params.get("source")
        if source:
            if source not in _SOURCES:
                raise ValidationError({"source": "未知告警来源"})
            queryset = queryset.filter(source=source)
        severity = self.request.query_params.get("severity")
        if severity:
            queryset = queryset.filter(severity=severity)
        return queryset

    def _received_window(self) -> dict:
        """``?start=`` / ``?end=`` 转成 ``received_at`` 的区间过滤；没给的那一端不加约束。"""
        window = {}
        for param, lookup in (("start", "gte"), ("end", "lte")):
            raw = self.request.query_params.get(param)
            if not raw:
                continue
            parsed = parse_datetime(raw)
            if parsed is None:
                raise ValidationError({param: "必须是 ISO 8601 时间"})
            window[f"received_at__{lookup}"] = timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
        return window

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """全局统计（不随列表过滤条件变化）：总数、今日（服务器时区）接收数、按来源 / 级别计数。"""
        day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        # 显式 order_by：不压掉模型 Meta 的 ordering，分组会细到每条记录
        rows = Alarm.objects.values("source", "severity").annotate(count=Count("id"), today=Count("id", filter=Q(received_at__gte=day_start))).order_by("source", "severity")
        by_source = dict.fromkeys(_SOURCES, 0)
        by_severity: dict[str, int] = {}
        total = today = 0
        for row in rows:
            total += row["count"]
            today += row["today"]
            by_source[row["source"]] += row["count"]
            by_severity[row["severity"]] = by_severity.get(row["severity"], 0) + row["count"]
        return Response(
            {
                "total": total,
                "today": today,
                "by_source": [{"value": value, "label": label, "count": by_source[value]} for value, label in Alarm.SOURCE_CHOICES],
                "by_severity": [
                    {"value": value, "label": value or _UNRANKED, "count": count} for value, count in sorted(by_severity.items(), key=lambda item: (-item[1], item[0]))
                ],
            }
        )
