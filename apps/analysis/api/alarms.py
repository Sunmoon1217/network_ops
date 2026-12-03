"""告警 webhook 接收端：阿里云 SLS / 云监控（SLB 等）推送入口。

免认证（推送方是阿里云平台，不持平台会话；签名校验随富化/转发需求一起做）。
来源由 URL 段区分（``sls`` / ``cloudmonitor``），接收即落一条 :class:`analysis.Alarm`：
报文整体存 ``payload``，归一字段只做最小提取，解析与富化是后续需求。
"""

from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view, authentication_classes, permission_classes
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
    if source not in dict(Alarm.SOURCE_CHOICES):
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
