from django import forms
from django.contrib import admin
from django.contrib.auth.models import Group as DjangoGroup
from rest_framework.authtoken.models import TokenProxy as DrfTokenProxy

from netops.config_schema import SETTINGS

from . import tasktypes
from .config import _INVALID, _coerce
from .models import (
    AuthToken,
    ConfigSetting,
    Group,
    IntegrationConfig,
    IntegrationCredential,
    IntegrationHealth,
    PeriodicTaskCatalog,
    SlsLogstore,
    SlsProject,
    SlsQueryTemplate,
    Stage,
    Task,
    Token,
    User,
    UserPreference,
)

admin.site.site_header = "网络运维管理平台"
admin.site.site_title = "网络运维管理平台"
admin.site.index_title = "后台管理"

# contrib.auth / authtoken 在各自 ready() 里自动注册原模型；admin 的 autodiscovery
# 跑在它们之前（INSTALLED_APPS 顺序），先探测再卸载，代理模型让两项归属核心分组。
for _legacy in (DjangoGroup, DrfTokenProxy):
    if _legacy in admin.site._registry:
        admin.site.unregister(_legacy)


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    """auth.Group 的代理 admin：条目展示在核心分组下，表与权限仍是 auth.Group。"""

    list_display = ("id", "name")
    search_fields = ("name",)
    filter_horizontal = ("permissions",)


@admin.register(AuthToken)
class AuthTokenAdmin(admin.ModelAdmin):
    """DRF Token 的代理 admin：完整 key 不进列表，与 core.TokenAdmin 同一口径。"""

    list_display = ("user", "masked_key", "created")
    list_filter = (("user", admin.RelatedOnlyFieldListFilter), "created")
    search_fields = ("key", "user__username")
    list_select_related = ("user",)

    @admin.display(description="Token Key")
    def masked_key(self, obj):
        return f"{obj.key[:8]}…"


class VocabularyListFilter(admin.SimpleListFilter):
    """按 ``core.tasktypes`` 注册表快照出过滤项（字段已无 ``choices``，直接写字段会退化）。"""

    def vocabulary(self) -> list[tuple[str, str]]:
        """子类返回 ``[(值, 显示名)]``，通常是某个 ``*_choices()`` 快照。"""
        raise NotImplementedError

    def lookups(self, request, model_admin):
        return list(self.vocabulary())

    def queryset(self, request, queryset):
        value = self.value()
        name = self.parameter_name
        # 只认注册表里的词；未登记的值（历史脏数据）不当作可选项，但也别让过滤静默失效
        if value and name and value in dict(self.vocabulary()):
            return queryset.filter(**{name: value})
        return queryset


class TaskTypeFilter(VocabularyListFilter):
    title = "任务类型"
    parameter_name = "task_type"

    def vocabulary(self):
        return tasktypes.task_type_choices()


class StageTypeFilter(VocabularyListFilter):
    title = "阶段类型"
    parameter_name = "stage_type"

    def vocabulary(self):
        return tasktypes.stage_type_choices()


class TargetTypeFilter(VocabularyListFilter):
    title = "作用目标类型"
    parameter_name = "target_type"

    def vocabulary(self):
        return tasktypes.target_type_choices()


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    # 密码哈希不进列表（无管理价值还平白暴露一列），改看 username / 联系方式
    list_display = (
        "id",
        "username",
        "first_name",
        "last_name",
        "email",
        "phone",
        "is_staff",
        "is_superuser",
        "is_active",
        "date_joined",
        "last_login",
    )
    list_filter = (
        "last_login",
        "is_superuser",
        "is_staff",
        "is_active",
        "date_joined",
    )
    search_fields = ("username", "first_name", "last_name", "email", "phone")
    # 组 / 权限是有限集合，双栏选择比手填 id 的 raw_id_fields 好用
    filter_horizontal = ("groups", "user_permissions")


@admin.register(Token)
class TokenAdmin(admin.ModelAdmin):
    # 完整 key 不进列表（等同口令），列表只露前 8 位，详情页可复制完整的
    list_display = ("id", "user", "masked_key", "created")
    list_filter = (("user", admin.RelatedOnlyFieldListFilter), "created")
    search_fields = ("key", "user__username")
    list_select_related = ("user",)

    @admin.display(description="Token Key")
    def masked_key(self, obj):
        return f"{obj.key[:8]}…"


@admin.register(UserPreference)
class UserPreferenceAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "key", "updated_at")
    list_filter = (("user", admin.RelatedOnlyFieldListFilter), "updated_at")
    search_fields = ("user__username", "key")
    autocomplete_fields = ("user",)
    list_select_related = ("user",)
    date_hierarchy = "updated_at"


class StageInline(admin.TabularInline):
    """阶段由 Celery 工作流写入，这里只读展示（且不渲染可能存着配置全文的输入/输出）。"""

    model = Stage
    extra = 0
    can_delete = False
    fields = (
        "stage_type",
        "status",
        "retry_count",
        "max_retries",
        "created_at",
        "started_at",
        "completed_at",
        "error_message",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    actions = ("cancel_tasks",)
    list_display = (
        "id",
        "task_type",
        "status",
        "target",
        "celery_task_id",
        "created_at",
        "started_at",
        "completed_at",
    )
    list_filter = (
        TaskTypeFilter,
        TargetTypeFilter,
        "status",
        "created_at",
    )
    # 作用目标是软引用，名字在 target_label 里（建任务时记下），不需要 join 业务表
    search_fields = ("target_label", "celery_task_id", "error_message")
    date_hierarchy = "created_at"
    inlines = (StageInline,)

    @admin.display(description="作用目标")
    def target(self, obj):
        """列表里的作用目标：``名字（type#id）``，无目标显示破折号。"""
        if not obj.target_id:
            return "—"
        return f"{obj.target_label or '?'}（{obj.target_type}#{obj.target_id}）"

    @admin.action(description="取消所选任务（标记 cancelled 并尽力 revoke）")
    def cancel_tasks(self, request, queryset):
        """批量取消：与 ``/api/core/tasks/<id>/cancel/`` 同一入口（core.tasks.cancel）。"""
        from django.contrib import messages

        from .tasks import cancel

        count = 0
        for task in queryset.exclude(status__in=("success", "failed", "cancelled")):
            cancel(task)
            count += 1
        if count:
            self.message_user(request, f"已取消 {count} 条任务。", messages.SUCCESS)
        else:
            self.message_user(request, "所选任务均已结束，未做取消。", messages.WARNING)


@admin.register(Stage)
class StageAdmin(admin.ModelAdmin):
    # 输入/输出数据可能存着配置全文，不进列表；详情页再看
    list_display = (
        "id",
        "task",
        "stage_type",
        "status",
        "retry_count",
        "max_retries",
        "created_at",
        "completed_at",
    )
    list_filter = (StageTypeFilter, "status", "created_at")
    search_fields = ("task__target_label", "task__celery_task_id", "error_message")
    autocomplete_fields = ("task",)
    list_select_related = ("task",)
    date_hierarchy = "created_at"


class IntegrationConfigForm(forms.ModelForm):
    """外部连接的 admin 表单：``params`` JSON 按系统展开成独立控件，保存时打包回去。

    ``param_*`` 字段只在 system=dify 的页面出现（fieldsets 按实例系统动态给）；
    非 Dify 系统保存时不触碰 params，行上已有的未知扩展键原样保留。
    """

    PARAM_KEYS = ("dataset_id", "indexing_technique", "process_mode", "segment_separator", "segment_max_tokens")
    PARAM_FIELDS = ("param_dataset_id", "param_indexing_technique", "param_process_mode", "param_segment_separator", "param_segment_max_tokens")

    param_dataset_id = forms.CharField(label="知识库 Dataset ID", required=False, max_length=128)
    param_indexing_technique = forms.ChoiceField(
        label="索引方式",
        choices=[("high_quality", "高质量（high_quality）"), ("economy", "经济（economy）")],
        initial="high_quality",
        required=False,
    )
    param_process_mode = forms.ChoiceField(
        label="分段模式",
        choices=[("automatic", "自动（automatic）"), ("custom", "自定义（custom）")],
        initial="automatic",
        required=False,
    )
    param_segment_separator = forms.CharField(
        label="分段分隔符",
        required=False,
        strip=False,
        help_text="仅 custom 模式生效；支持写 \\n / \\t 转义，客户端会还原，留空默认换行符",
    )
    param_segment_max_tokens = forms.IntegerField(label="分段 token 上限", required=False, min_value=1, initial=500)

    class Meta:
        model = IntegrationConfig
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        params = self.instance.params if self.instance.pk else {}
        self.fields["param_dataset_id"].initial = str(params.get("dataset_id") or "")
        self.fields["param_indexing_technique"].initial = str(params.get("indexing_technique") or "high_quality")
        self.fields["param_process_mode"].initial = str(params.get("process_mode") or "automatic")
        self.fields["param_segment_separator"].initial = str(params.get("segment_separator") or "")
        self.fields["param_segment_max_tokens"].initial = int(params.get("segment_max_tokens") or 500)

    def clean(self):
        cleaned = super().clean() or {}
        if cleaned.get("system") == "dify" and not cleaned.get("param_dataset_id"):
            self.add_error("param_dataset_id", "Dify 必填：目标知识库的 dataset_id")
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        if obj.system == "dify":
            params = dict(obj.params or {})
            max_tokens = self.cleaned_data.get("param_segment_max_tokens")
            params.update(
                {
                    "dataset_id": self.cleaned_data.get("param_dataset_id") or "",
                    "indexing_technique": self.cleaned_data.get("param_indexing_technique") or "high_quality",
                    "process_mode": self.cleaned_data.get("param_process_mode") or "automatic",
                    "segment_separator": self.cleaned_data.get("param_segment_separator") or "",
                    "segment_max_tokens": int(max_tokens or 500),
                }
            )
            obj.params = params
        if commit:
            obj.save()
        return obj


class IntegrationCredentialInline(admin.TabularInline):
    """凭证子表：一实例可挂多条不同权限 / 用途的账号或 token。

    自动任务取「默认且启用」的那条（未标默认则取第一条启用的）；按系统填对应列
    （Zabbix/Dify 填 Token，阿里云填 AK/SK），无关列留空即可。
    """

    model = IntegrationCredential
    # extra=0：Django 5 起 ModelForm 会把字段默认值当 initial，extra 空白行会被误判为
    # 「已修改」而触发 name/auth_type 的必填校验；加凭证走 admin 的「增加一行」按钮
    extra = 0
    fields = ("name", "resource_set", "auth_type", "token", "username", "password", "access_key_id", "access_key_secret", "is_default", "enabled")
    verbose_name = "凭证"
    verbose_name_plural = "凭证（自动任务取「默认且启用」的那条）"


@admin.register(IntegrationConfig)
class IntegrationConfigAdmin(admin.ModelAdmin):
    """外部连接接入配置：采集侧从这里读取地址 / 凭据 / 超时，连接参数按系统分区块展示。"""

    form = IntegrationConfigForm
    inlines = (IntegrationCredentialInline,)

    class Media:
        #: add 页按 system 下拉动态显隐连接 / 认证 / Dify 参数区块（映射在 JS 里，与 fieldsets 对应）
        js = ("core/admin_integration_config.js",)

    list_display = ("id", "system", "instance", "base_url", "region", "enabled", "timeout", "updated_at")
    list_filter = ("system", "enabled")
    search_fields = ("system", "instance", "base_url", "region")

    #: 各系统的 change 页区块；新增页（系统未定）用 ADD_FIELDSETS 全量展示。
    #: 凭证（token / 账号密码 / AK-SK）在凭证 inline 里编辑，不占主表单区块。
    DIFY_FIELDSETS = (
        (None, {"fields": ("system", "instance", "enabled", "timeout")}),
        ("连接", {"fields": ("base_url",), "description": "知识库 API 地址（含 /v1），如 https://dify.example.com/v1；API Key 在下方凭证里维护"}),
        ("Dify 参数", {"fields": IntegrationConfigForm.PARAM_FIELDS}),
    )
    ALIYUN_FIELDSETS = (
        (None, {"fields": ("system", "instance", "enabled", "timeout")}),
        ("连接", {"fields": ("base_url", "region", "endpoints"), "description": "每个实例是一套账号，AK/SK 在下方凭证里维护"}),
    )
    DEFAULT_FIELDSETS = (
        (None, {"fields": ("system", "instance", "enabled", "timeout")}),
        ("连接", {"fields": ("base_url",)}),
    )
    ADD_FIELDSETS = (
        (None, {"fields": ("system", "instance", "enabled", "timeout")}),
        ("连接", {"fields": ("base_url", "region", "endpoints")}),
        ("Dify 参数", {"fields": IntegrationConfigForm.PARAM_FIELDS}),
    )

    def get_fieldsets(self, request, obj=None):
        if obj is None:
            return self.ADD_FIELDSETS
        if obj.system == "dify":
            return self.DIFY_FIELDSETS
        if obj.system == "aliyun":
            return self.ALIYUN_FIELDSETS
        return self.DEFAULT_FIELDSETS

    def save_model(self, request, obj, form, change):
        """配置改完后清掉旧健康行：下轮任务重新尝试连接，不必等下一次探活。"""
        super().save_model(request, obj, form, change)
        IntegrationHealth.objects.filter(system=obj.system, instance=obj.instance).delete()


@admin.register(IntegrationHealth)
class IntegrationHealthAdmin(admin.ModelAdmin):
    """探活结果的只读视图：写入只走 ``core.integrations.probe_all``（beat 周期任务）。"""

    list_display = ("system", "instance", "status", "checked_at")
    list_filter = ("status", "system")
    search_fields = ("system", "instance", "error")
    readonly_fields = ("system", "instance", "status", "checked_at", "error")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class ConfigSettingForm(forms.ModelForm):
    """系统配置表单：value 的 help_text 随 key 给出运维口径说明；只允许改运行级非敏感值。"""

    class Meta:
        model = ConfigSetting
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        key = self.initial.get("key") or getattr(self.instance, "key", "")
        spec = SETTINGS.get(key)
        if spec is not None and "value" in self.fields:
            self.fields["value"].help_text = spec.help

    def clean(self):
        cleaned: dict = super().clean() or {}
        key = getattr(self.instance, "key", "") or cleaned.get("key", "")
        spec = SETTINGS.get(key)
        if spec is not None and cleaned.get("value") is not None:
            coerced = _coerce(spec, cleaned["value"])
            if coerced is _INVALID:
                self.add_error("value", f"值必须是 {spec.type} 类型")
            else:
                cleaned["value"] = coerced
        return cleaned


@admin.register(ConfigSetting)
class ConfigSettingAdmin(admin.ModelAdmin):
    """系统配置：启动级只读镜像（改 env 重启才生效），运行级可改（保存后短 TTL 生效）。"""

    form = ConfigSettingForm
    list_display = ("key", "scope", "group", "value_display", "default_display", "source", "updated_at")
    list_filter = ("scope", "source")
    search_fields = ("key",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return tuple(field.name for field in ConfigSetting._meta.fields)
        spec = SETTINGS.get(obj.key)
        if obj.scope != "runtime" or (spec is not None and spec.secret):
            return tuple(field.name for field in ConfigSetting._meta.fields)
        return ("key", "scope", "default_value", "source", "updated_at")

    @admin.display(description="分组")
    def group(self, obj):
        spec = SETTINGS.get(obj.key)
        return spec.group if spec is not None else "—"

    @admin.display(description="值")
    def value_display(self, obj):
        spec = SETTINGS.get(obj.key)
        if spec is not None and spec.secret:
            return "******（已加密）" if obj.secret_value else "（空）"
        return obj.value

    @admin.display(description="默认值")
    def default_display(self, obj):
        spec = SETTINGS.get(obj.key)
        if spec is not None and spec.secret:
            return "—"
        return obj.default_value

    def save_model(self, request, obj, form, change):
        if obj.scope == "runtime":
            obj.source = "admin"
        super().save_model(request, obj, form, change)


class CatalogEnabledFilter(admin.SimpleListFilter):
    """按调度条目的真实开关状态过滤（enabled 存在 PeriodicTask，不在目录行上）。"""

    title = "启用状态"
    parameter_name = "enabled"

    def lookups(self, request, model_admin):
        return [("true", "启用"), ("false", "停用"), ("missing", "无调度条目")]

    def queryset(self, request, queryset):
        from django_celery_beat.models import PeriodicTask

        beat = queryset.filter(kind="beat")
        value = self.value()
        if value == "true":
            return beat.filter(name__in=PeriodicTask.objects.filter(enabled=True).values("name"))
        if value == "false":
            return beat.filter(name__in=PeriodicTask.objects.filter(enabled=False).values("name"))
        if value == "missing":
            return beat.exclude(name__in=PeriodicTask.objects.values("name"))
        return queryset


@admin.register(PeriodicTaskCatalog)
class PeriodicTaskCatalogAdmin(admin.ModelAdmin):
    """周期任务目录：按分组聚合展示，开关动作写 ``PeriodicTask.enabled``（下一轮 beat 生效）。

    台账行由播种命令 upsert，这里不提供增删改；链内任务（kind=chain）没有调度条目，
    开关动作会跳过。条目缺失 = 播种没跑（beat 启动钩子 / 手动 ``manage.py seed periodic``）。
    """

    list_display = ("id", "display_name", "group", "kind", "task", "schedule_summary", "toggle", "description")
    list_filter = ("group", "kind", CatalogEnabledFilter)
    search_fields = ("name", "display_name", "task", "description")
    actions = ("enable_tasks", "disable_tasks")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="调度")
    def schedule_summary(self, obj):
        return obj.schedule_display or "—"

    @admin.display(description="启用", boolean=True)
    def toggle(self, obj):
        return obj.enabled

    def _set_enabled(self, request, queryset, value):
        from django.contrib import messages
        from django_celery_beat.models import PeriodicTask

        names = list(queryset.filter(kind="beat").values_list("name", flat=True))
        if not names:
            self.message_user(request, "所选条目均为链内任务，没有可开关的调度。", messages.WARNING)
            return
        updated = PeriodicTask.objects.filter(name__in=names).update(enabled=value)
        self.message_user(
            request,
            f"已{'启用' if value else '停用'} {updated} 条调度（下一轮 beat 生效）；目录行实时反查状态。",
            messages.SUCCESS,
        )

    @admin.action(description="启用所选任务的调度")
    def enable_tasks(self, request, queryset):
        self._set_enabled(request, queryset, True)

    @admin.action(description="停用所选任务的调度")
    def disable_tasks(self, request, queryset):
        self._set_enabled(request, queryset, False)


class SlsLogstoreInline(admin.TabularInline):
    model = SlsLogstore
    extra = 0
    fields = ("name", "description")


@admin.register(SlsProject)
class SlsProjectAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "account", "endpoint", "description", "updated_at")
    list_filter = ("account",)
    search_fields = ("name", "description", "endpoint")
    inlines = (SlsLogstoreInline,)


@admin.register(SlsLogstore)
class SlsLogstoreAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "project", "description", "updated_at")
    list_filter = (("project", admin.RelatedOnlyFieldListFilter),)
    search_fields = ("name", "description", "project__name")
    list_select_related = ("project",)
    autocomplete_fields = ("project",)


@admin.register(SlsQueryTemplate)
class SlsQueryTemplateAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "logstore", "time_range", "order", "updated_at")
    list_filter = (("logstore", admin.RelatedOnlyFieldListFilter),)
    search_fields = ("name", "query", "logstore__name", "logstore__project__name")
    list_select_related = ("logstore", "logstore__project")
    autocomplete_fields = ("logstore",)
