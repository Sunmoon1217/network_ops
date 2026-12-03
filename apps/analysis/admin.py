from datetime import UTC

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.template.response import TemplateResponse
from django.utils import timezone

from analysis.monitor import celery as monitor_celery
from analysis.monitor import queue as monitor_queue
from analysis.monitor import redis as monitor_redis

from .models import (
    AccessFlow,
    InspectionConfig,
    InspectionMetricDaily,
    InspectionRun,
    InspectionSample,
    InspectionTarget,
    InternetAnalysis,
    RuntimeMonitor,
)


def _fmt_clock(value) -> str:
    """epoch 秒 → 本地时间 ``HH:MM:SS``；空值给 ``—``，非数值原样返回（如字符串 eta）。"""
    if value in (None, ""):
        return "—"
    try:
        return timezone.localtime(timezone.datetime.fromtimestamp(float(value), UTC)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return str(value)


def _fmt_duration(seconds) -> str:
    """秒数 → 「x天x小时 / x小时x分 / x分x秒 / x秒」的展示串；空给 ``—``。"""
    if seconds in (None, ""):
        return "—"
    total = int(float(seconds))
    if total < 60:
        return f"{total}秒"
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}天{hours}小时"
    if hours:
        return f"{hours}小时{minutes}分"
    return f"{minutes}分{sec}秒"


def _display_rows(rows: list[dict]) -> list[dict]:
    """任务行的时间字段（提交 / 开始 / 完成）转展示串，其余字段原样保留。"""
    return [{**row, "submitted": _fmt_clock(row.get("submitted")), "started": _fmt_clock(row.get("started")), "finished": _fmt_clock(row.get("finished"))} for row in rows]


@admin.register(RuntimeMonitor)
class RuntimeMonitorAdmin(admin.ModelAdmin):
    """运行监控页：无自有数据表，借 ``RuntimeMonitor`` 代理挂进 admin 侧栏。

    changelist 位置渲染三个监控采集模块（``monitor.queue`` / ``redis`` / ``celery``）
    的一轮只读快照，模板里 meta refresh 自动重读；采集自身有降级纪律（Redis /
    broker 不可达时 ok=False + error），页面如实展示不炸。与 ``/api/analysis/*-status/``
    同源，出口从 API 换成服务端渲染；指标口径与阈值见 handbook/analysis.md。
    """

    def changelist_view(self, request, extra_context=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        queue_stats = monitor_queue.collect()
        redis_stats = monitor_redis.collect()
        celery_stats = monitor_celery.collect()
        memory = redis_stats.get("memory") or {}
        rstats = redis_stats.get("stats") or {}
        ratio = memory.get("used_ratio")
        hit_rate = rstats.get("hit_rate")
        context = {
            **self.admin_site.each_context(request),
            "title": "运行监控",
            "refresh_seconds": 30,
            "queue": {**queue_stats, "checked_display": _fmt_clock(queue_stats.get("checked_at"))},
            "redis": {
                **redis_stats,
                "checked_display": _fmt_clock(redis_stats.get("checked_at")),
                "uptime_display": _fmt_duration((redis_stats.get("server") or {}).get("uptime_seconds")),
                "used_ratio_display": f"{ratio:.1%}" if ratio is not None else "不限制",
                "hit_rate_display": f"{hit_rate:.1%}" if hit_rate is not None else "—",
            },
            "celery": {
                **celery_stats,
                "checked_display": _fmt_clock(celery_stats.get("checked_at")),
                "active": _display_rows(celery_stats.get("active") or []),
                "reserved": _display_rows(celery_stats.get("reserved") or []),
                "scheduled": _display_rows(celery_stats.get("scheduled") or []),
                # 最近完成是 100 条的滚动列表，页面只展示头部一段
                "completed": _display_rows((celery_stats.get("completed") or [])[:15]),
            },
        }
        return TemplateResponse(request, "analysis/runtime_monitor.html", context)


@admin.register(InternetAnalysis)
class InternetAnalysisAdmin(admin.ModelAdmin):
    # result 是整份分析结果的大 JSON，不进列表；详情页查看
    list_display = ("id", "device", "duration_ms", "analyzed_at")
    list_filter = (("device", admin.RelatedOnlyFieldListFilter), "analyzed_at")
    search_fields = ("device__hostname",)
    autocomplete_fields = ("device",)
    list_select_related = ("device",)
    date_hierarchy = "analyzed_at"


@admin.register(AccessFlow)
class AccessFlowAdmin(admin.ModelAdmin):
    """访问流是策略展开的派生缓存（由 rebuild 任务幂等重建），这里只读。"""

    # contexts / device_ids / policy_ids 是大 JSON，不进列表；详情页只读查看
    list_display = (
        "id",
        "src_ip",
        "src_prefix",
        "src_range_end",
        "dst_ip",
        "dst_prefix",
        "dst_range_end",
        "protocol",
        "port",
        "port2",
        "action",
        "updated_at",
    )
    list_filter = ("action", "protocol", "created_at")
    search_fields = ("src_ip", "dst_ip")
    list_per_page = 50
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # 返回 False 不挡查看：GET 详情/列表照常，只是表单只读、不可保存
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InspectionConfig)
class InspectionConfigAdmin(admin.ModelAdmin):
    """巡检配置单例：时间点与采集时段，也可在「巡检」页修改。"""

    list_display = ("id", "schedule_hour", "schedule_minute", "window_start", "window_end", "retention_days", "last_dispatch_date")
    readonly_fields = ("last_dispatch_date", "updated_at")


@admin.register(InspectionTarget)
class InspectionTargetAdmin(admin.ModelAdmin):
    """统一巡检目标：主题 + 主机/监控项参数，hostid / itemids 由写库任务回写缓存。"""

    list_display = ("id", "topic", "host_param", "hostid", "item_param", "enabled", "updated_at")
    list_filter = ("enabled", "topic")
    search_fields = ("topic", "host_param", "item_param")
    list_editable = ("enabled",)


@admin.register(InspectionRun)
class InspectionRunAdmin(admin.ModelAdmin):
    """巡检批次：由每日任务写入，这里只读。"""

    list_display = ("id", "date", "status", "target_count", "sample_count", "finished_at")
    list_filter = ("status",)
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(InspectionSample)
class InspectionSampleAdmin(admin.ModelAdmin):
    """巡检历史明细：由采集任务写入，这里只读。"""

    list_display = ("id", "date", "target", "itemid", "clock", "value")
    search_fields = ("itemid", "target__topic", "target__host_param")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(InspectionMetricDaily)
class InspectionMetricDailyAdmin(admin.ModelAdmin):
    """巡检日统计：由采集任务写入，这里只读。"""

    list_display = ("id", "date", "target", "host", "avg", "max", "min", "samples")
    search_fields = ("host", "target__topic")
    date_hierarchy = "date"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
