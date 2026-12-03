from django.contrib import admin

from .models import (
    AccessFlow,
    InspectionConfig,
    InspectionMetricDaily,
    InspectionRun,
    InspectionSample,
    InspectionTarget,
    InternetAnalysis,
)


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
