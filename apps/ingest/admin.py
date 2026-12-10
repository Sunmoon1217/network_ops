from django.contrib import admin

from .models import (
    InspectionConfig,
    InspectionMetricDaily,
    InspectionRun,
    InspectionSample,
    InspectionTarget,
    LinkPanel,
    LinkScope,
    LinkTarget,
)


@admin.register(LinkScope)
class LinkScopeAdmin(admin.ModelAdmin):
    """链路分组：scope slug → 中文名。"""

    list_display = ("group", "label")
    search_fields = ("group", "label")


@admin.register(LinkPanel)
class LinkPanelAdmin(admin.ModelAdmin):
    """链路面板：图题与包含的分组（JSON 列表，顺序即展示顺序）。"""

    list_display = ("panel_id", "label")
    search_fields = ("panel_id", "label")


@admin.register(LinkTarget)
class LinkTargetAdmin(admin.ModelAdmin):
    """链路采集目标：采集清单的唯一权威源。"""

    list_display = ("link_group", "link_name", "label", "host", "ifname", "enabled", "updated_at")
    list_filter = ("link_group", "enabled")
    search_fields = ("link_name", "label", "host")


# 大屏供数与巡检（2026-12 从 analysis 迁入）：数据全由任务写入，页面只读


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
