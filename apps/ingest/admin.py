from django.contrib import admin

from .models import LinkPanel, LinkScope, LinkTarget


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
