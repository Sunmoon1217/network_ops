import secrets
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import Group as DjangoGroup
from django.db import models
from rest_framework.authtoken.models import Token as DRFToken

from core import tasktypes


class User(AbstractUser):
    """扩展用户模型：``role`` 是业务角色（normal 只读 / operator 可写），与 is_staff 无关。

    写权限由 ``IsOperatorOrReadOnly`` 判定（``is_superuser`` 恒放行）；注册只建 normal。
    """

    ROLE_CHOICES = (
        ("normal", "普通用户"),
        ("operator", "操作员"),
    )

    phone = models.CharField(max_length=20, blank=True, default="", verbose_name="手机号")
    avatar = models.CharField(max_length=255, blank=True, default="", verbose_name="头像URL")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="normal", verbose_name="角色")

    class Meta:
        verbose_name = "用户"
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.username

    @property
    def is_operator(self) -> bool:
        """是否可写（操作员或超管）。"""
        return self.is_superuser or self.role == "operator"


class Token(models.Model):
    """API Token"""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tokens",
        verbose_name="用户",
    )
    key = models.CharField(max_length=64, unique=True, verbose_name="Token Key")
    created = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")

    class Meta:
        verbose_name = "Token"
        verbose_name_plural = verbose_name

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = secrets.token_hex(32)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.username} - {self.key[:8]}..."


class UserPreference(models.Model):
    """按用户保存的前端配置（表格列宽等），``(user, key)`` 唯一。

    key 是「页面/表」粒度的命名空间（如 ``table:devices.interfaces:column-widths``）。
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="preferences",
        verbose_name="用户",
    )
    key = models.CharField(max_length=100, verbose_name="偏好键")
    value = models.JSONField(default=dict, verbose_name="偏好值")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "用户偏好"
        verbose_name_plural = verbose_name
        unique_together = ("user", "key")

    def __str__(self):
        return f"{self.user.username} - {self.key}"


class Task(models.Model):
    """任务主记录。

    作用目标是软引用（``target_type`` + ``target_id`` + 建任务时记下的 ``target_label``），
    ``task_type`` 是自由字符串、词汇由注册表提供。字段语义见 ``handbook/tasks.md``。
    """

    STATUS_CHOICES = (
        ("pending", "等待中"),
        ("running", "运行中"),
        ("success", "成功"),
        ("failed", "失败"),
        ("cancelled", "已取消"),
    )

    celery_task_id = models.CharField(max_length=100, unique=True, blank=True, default=None, null=True, verbose_name="Celery任务ID")
    task_type = models.CharField(max_length=50, verbose_name="任务类型")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="状态")
    target_type = models.CharField(max_length=50, blank=True, default="", verbose_name="作用目标类型")
    target_id = models.BigIntegerField(null=True, blank=True, verbose_name="作用目标ID")
    target_label = models.CharField(max_length=255, blank=True, default="", verbose_name="作用目标名称")
    params = models.JSONField(default=dict, verbose_name="任务参数")
    result = models.JSONField(null=True, blank=True, verbose_name="任务结果")
    error_message = models.TextField(blank=True, default="", verbose_name="错误信息")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")

    if TYPE_CHECKING:
        stages: models.QuerySet["Stage"]

        def get_status_display(self) -> str: ...

    class Meta:
        verbose_name = "任务"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = (
            # 软引用没有外键索引；按目标查任务（列表过滤、purge 清理）走这个复合索引
            models.Index(fields=("target_type", "target_id"), name="task_target_idx"),
        )

    def __str__(self):
        return f"{self.get_task_type_display()} - {self.get_status_display()}"

    def get_task_type_display(self) -> str:
        """显示名按注册表反查（未登记的旧词回落 key），替代 ``choices`` 自动生成的方法。"""
        return tasktypes.label_for(self.task_type)

    @property
    def device(self) -> int | None:
        """**历史契约**：作用目标是设备时返回设备 ID，否则 ``None``。"""
        device_type = tasktypes.device_field_target_type()
        return self.target_id if device_type and self.target_type == device_type else None

    @property
    def device_hostname(self) -> str:
        """**历史契约**：作用目标是设备时返回建任务时记下的设备名，否则空串。"""
        device_type = tasktypes.device_field_target_type()
        return self.target_label if device_type and self.target_type == device_type else ""

    @property
    def current_stage(self):
        """最近创建的阶段。"""
        return self.stages.order_by("-created_at").first()

    @property
    def progress(self):
        """已完成阶段占比（0–100）；``skipped`` 也算完成。"""
        stages = self.stages.all()
        if not stages:
            return 0
        completed = stages.filter(status__in=["success", "failed", "skipped"]).count()
        return int(completed / stages.count() * 100)


class Stage(models.Model):
    """阶段记录：``stage_type`` 为自由字符串，词汇与 handler 由注册表提供。"""

    STATUS_CHOICES = (
        ("pending", "等待中"),
        ("running", "运行中"),
        ("success", "成功"),
        ("failed", "失败"),
        ("skipped", "已跳过"),
    )

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="stages", verbose_name="所属任务")
    stage_type = models.CharField(max_length=50, verbose_name="阶段类型")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="状态")
    input_data = models.JSONField(default=dict, verbose_name="输入数据")
    output_data = models.JSONField(null=True, blank=True, verbose_name="输出数据")
    error_message = models.TextField(blank=True, default="", verbose_name="错误信息")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")
    retry_count = models.PositiveIntegerField(default=0, verbose_name="重试次数")
    max_retries = models.PositiveIntegerField(default=3, verbose_name="最大重试次数")

    if TYPE_CHECKING:
        task_id: int

        def get_status_display(self) -> str: ...

    class Meta:
        verbose_name = "阶段"
        verbose_name_plural = verbose_name
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.task} - {self.get_stage_type_display()} - {self.get_status_display()}"

    def get_stage_type_display(self) -> str:
        """显示名按注册表反查（未登记的旧词回落 key）。"""
        return tasktypes.label_for(self.stage_type)


class SlsProject(models.Model):
    """SLS Project 登记：查询时按登记项取账号与 endpoint。"""

    ACCOUNT_CHOICES = (
        ("prod", "生产"),
        ("test", "测试"),
    )

    name = models.CharField(max_length=128, unique=True, verbose_name="Project 名称")
    account = models.CharField(max_length=16, choices=ACCOUNT_CHOICES, default="prod", verbose_name="阿里云账号")
    endpoint = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name="Endpoint",
        help_text="留空使用外部连接配置（system=aliyun）的 Sls endpoint，未配置时按 region 推导 <region>.log.aliyuncs.com",
    )
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="说明")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "SLS Project"
        verbose_name_plural = verbose_name
        ordering = ("name",)

    def __str__(self):
        return self.name


class SlsLogstore(models.Model):
    """SLS Logstore 登记，隶属一个 Project。"""

    project = models.ForeignKey(SlsProject, on_delete=models.CASCADE, related_name="logstores", verbose_name="Project")
    name = models.CharField(max_length=128, verbose_name="Logstore 名称")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="说明")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "SLS Logstore"
        verbose_name_plural = verbose_name
        ordering = ("project__name", "name")
        constraints = (models.UniqueConstraint(fields=("project", "name"), name="uni_sls_logstore_project_name"),)

    def __str__(self):
        return f"{self.project.name}/{self.name}"


class SlsQueryTemplate(models.Model):
    """Logstore 的常用查询模板；``time_range`` 是相对当前时间的秒数。"""

    logstore = models.ForeignKey(SlsLogstore, on_delete=models.CASCADE, related_name="templates", verbose_name="Logstore")
    name = models.CharField(max_length=128, verbose_name="模板名称")
    query = models.TextField(verbose_name="查询语句")
    time_range = models.PositiveIntegerField(default=3600, verbose_name="时间范围（秒）")
    order = models.PositiveIntegerField(default=0, verbose_name="排序")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "SLS 查询模板"
        verbose_name_plural = verbose_name
        ordering = ("order", "id")
        constraints = (models.UniqueConstraint(fields=("logstore", "name"), name="uni_sls_template_logstore_name"),)

    def __str__(self):
        return f"{self.logstore} - {self.name}"


class IntegrationConfig(models.Model):
    """外部连接的接入配置（Zabbix / 阿里云 / Autotask / Dify / 告警推送），由 admin 维护、消费侧读取。

    一行对应一个 ``(system, instance)``：Zabbix / Autotask / Dify / 告警推送用 ``default``，
    阿里云按账号拆成 ``prod`` / ``test``。凭证不在行上，统一放 :class:`IntegrationCredential`
    子表（一实例可挂多条不同权限的 token / 账号）。解析逻辑见 ``core/integrations/config.py``。
    """

    SYSTEM_CHOICES = (
        ("zabbix", "Zabbix"),
        ("aliyun", "阿里云"),
        ("autotask", "Autotask"),
        ("dify", "Dify"),
        ("alarm_push", "告警推送"),
        ("grafana", "Grafana"),
    )

    system = models.CharField(max_length=32, choices=SYSTEM_CHOICES, verbose_name="外部系统")
    instance = models.CharField(max_length=32, default="default", verbose_name="实例", help_text="Zabbix / Autotask / Dify / 告警推送 / Grafana 固定 default；阿里云用 prod / test")
    base_url = models.URLField(max_length=255, blank=True, default="", verbose_name="基础地址")
    region = models.CharField(max_length=64, blank=True, default="", verbose_name="Region")
    endpoints = models.JSONField(default=dict, blank=True, verbose_name="产品 Endpoint", help_text='如 {"Ecs": "...", "Vpc": "...", "Slb": "...", "Sls": "...", "Asapi": "..."}')
    params = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="扩展参数",
        help_text='域特有扩展参数，如 Dify：{"dataset_id": "...", "segment_max_tokens": 500}',
    )
    timeout = models.PositiveIntegerField(default=30, verbose_name="超时（秒）")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:

        def get_system_display(self) -> str: ...

    class Meta:
        verbose_name = "外部连接配置"
        verbose_name_plural = verbose_name
        ordering = ("system", "instance")
        constraints = (models.UniqueConstraint(fields=("system", "instance"), name="uni_integration_config_key"),)

    def __str__(self):
        return f"{self.get_system_display()}/{self.instance}"


class IntegrationCredential(models.Model):
    """外部连接实例的凭证子表：一实例可挂多条不同权限 / 用途的账号或 token。

    自动任务统一取「默认且启用」的那条（未标默认则取第一条启用的）；多条凭证用于
    留档与将来的按权限选用。``auth_type`` 说明这条凭证的认证形态，与实例无关。
    """

    AUTH_CHOICES = (
        ("none", "无需认证"),
        ("token", "Token"),
        ("password", "用户名密码"),
    )

    config = models.ForeignKey(IntegrationConfig, on_delete=models.CASCADE, related_name="credentials", verbose_name="所属实例")
    name = models.CharField(max_length=64, verbose_name="名称/用途", help_text="如「只读采集」「管理写入」，便于区分权限")
    resource_set = models.CharField(
        max_length=64,
        blank=True,
        default="",
        verbose_name="资源集",
        help_text="阿里云账号所属资源集（如「生产」「测试」）；名称含「测试」或为 test 判测试环境，其余判生产环境",
    )
    auth_type = models.CharField(max_length=16, choices=AUTH_CHOICES, default="none", verbose_name="认证方式")
    token = models.CharField(max_length=255, blank=True, default="", verbose_name="API Token")
    username = models.CharField(max_length=128, blank=True, default="", verbose_name="用户名")
    password = models.CharField(max_length=255, blank=True, default="", verbose_name="密码")
    access_key_id = models.CharField(max_length=255, blank=True, default="", verbose_name="AccessKey ID")
    access_key_secret = models.CharField(max_length=255, blank=True, default="", verbose_name="AccessKey Secret")
    is_default = models.BooleanField(default=False, verbose_name="默认", help_text="自动任务取默认且启用的那条；保存新默认会自动取消旧默认")
    enabled = models.BooleanField(default=True, verbose_name="启用")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "外部连接凭证"
        verbose_name_plural = verbose_name
        ordering = ("config", "name")
        constraints = (models.UniqueConstraint(fields=("config", "name"), name="uni_integration_credential_name"),)

    def __str__(self):
        return f"{self.config}/{self.name}"

    def save(self, *args, **kwargs):
        """默认凭证全局唯一：标记默认时先把同实例其它默认行取消。"""
        if self.is_default:
            IntegrationCredential.objects.filter(config=self.config, is_default=True).exclude(pk=self.pk).update(is_default=False)
        super().save(*args, **kwargs)


class IntegrationHealth(models.Model):
    """外部连接的健康快照（跨进程可见），由 beat 探活 upsert，API 只读。

    client 实例是进程内的，别的进程看不到；设计见 handbook/integrations.md。
    """

    STATUS_CHOICES = (
        ("ok", "正常"),
        ("degraded", "降级"),
        ("down", "不可用"),
        ("unknown", "未知"),
    )

    system = models.CharField(max_length=32, verbose_name="外部系统")
    instance = models.CharField(max_length=32, default="default", verbose_name="实例")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default="unknown", verbose_name="状态")
    checked_at = models.DateTimeField(verbose_name="最近检查时间")
    error = models.TextField(blank=True, default="", verbose_name="错误信息")

    if TYPE_CHECKING:

        def get_status_display(self) -> str: ...

    class Meta:
        verbose_name = "外部连接健康状态"
        verbose_name_plural = verbose_name
        ordering = ("system", "instance")
        constraints = (models.UniqueConstraint(fields=("system", "instance"), name="uni_integration_health_key"),)

    def __str__(self):
        return f"{self.system}/{self.instance}: {self.get_status_display()}"


class PeriodicTaskCatalog(models.Model):
    """周期任务目录：beat 调度条目与链内任务的运维台账（分组 / 显示名 / 说明）。

    行由播种命令按 ``core.taskcatalog`` 清单 upsert，admin 只读展示 + 开关动作；
    开关本体在 django_celery_beat 的 ``PeriodicTask.enabled``（调度以 DB 为准），
    本表不存 enabled，展示时实时反查。分组让大屏 / 巡检 / 探活的任务单独列出。
    """

    KIND_CHOICES = (("beat", "周期调度"), ("chain", "链内触发"))
    GROUP_CHOICES = (
        ("dashboard", "大屏供数"),
        ("inspection", "巡检"),
        ("integration", "外部探活"),
        ("cloud", "云资源同步"),
    )

    name = models.CharField(max_length=100, unique=True, verbose_name="条目标识", help_text="beat 型为调度条目名，chain 型为 Celery 任务全名")
    task = models.CharField(max_length=100, verbose_name="Celery 任务名")
    display_name = models.CharField(max_length=100, verbose_name="显示名")
    group = models.CharField(max_length=32, choices=GROUP_CHOICES, verbose_name="分组")
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default="beat", verbose_name="类型")
    description = models.CharField(max_length=255, blank=True, default="", verbose_name="说明")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    if TYPE_CHECKING:

        def get_group_display(self) -> str: ...

    class Meta:
        verbose_name = "周期任务目录"
        verbose_name_plural = verbose_name
        ordering = ("group", "kind", "name")

    def __str__(self):
        return f"{self.display_name}（{self.get_group_display()}）"

    @property
    def periodic_task(self):
        """关联的调度条目（beat 型才有）；链内任务或 DB 缺条目返回 ``None``。"""
        if self.kind != "beat":
            return None
        from django_celery_beat.models import PeriodicTask

        return PeriodicTask.objects.filter(name=self.name).first()

    @property
    def enabled(self) -> bool | None:
        """开关状态：beat 型反查 ``PeriodicTask.enabled``（DB 缺条目视为停用）；链内任务恒 ``None``。"""
        pt = self.periodic_task
        return pt.enabled if pt else None

    @property
    def schedule_display(self) -> str:
        """调度摘要：区间型「每 N 秒」、crontab 型五段表达式；链内任务为空串。"""
        pt = self.periodic_task
        if not pt:
            return ""
        if pt.interval:
            return f"每 {pt.interval.every} 秒"
        if pt.crontab:
            c = pt.crontab
            return f"cron({c.minute} {c.hour} {c.day_of_month} {c.month_of_year} {c.day_of_week})"
        return "—"


class ConfigSetting(models.Model):
    """系统配置：启动级（env 读取、DB 记录快照）与运行级（消费时读库）统一配置表。

    key 必须登记在 ``netops.config_schema``；startup 行的 value 只做启动快照、admin 只读；
    runtime 行由 ``core.config`` 消费时现读（短 TTL 缓存），admin 可改。secret 类 key
    的明文不落库：密文存 ``secret_value``（可空），``value`` 留空。
    """

    SCOPE_CHOICES = (("startup", "启动级"), ("runtime", "运行级"))
    SOURCE_CHOICES = (("default", "代码默认"), ("env", "环境变量"), ("admin", "后台维护"))

    key = models.CharField(max_length=128, unique=True, verbose_name="配置键")
    scope = models.CharField(max_length=16, choices=SCOPE_CHOICES, default="runtime", verbose_name="作用域")
    value = models.JSONField(null=True, blank=True, verbose_name="值")
    secret_value = models.TextField(null=True, blank=True, verbose_name="加密值")
    default_value = models.JSONField(null=True, blank=True, verbose_name="默认值")
    source = models.CharField(max_length=16, choices=SOURCE_CHOICES, default="default", verbose_name="来源")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "系统配置"
        verbose_name_plural = verbose_name
        ordering = ("scope", "key")

    def __str__(self):
        return f"{self.key} ({self.scope})"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from core import config

        config.clear_cache(self.key)


class Group(DjangoGroup):
    """auth.Group 的代理模型：让 admin 归属核心分组（同一张 auth_group 表，无 DDL）。

    Django 没有「覆盖其他 app 模型」的机制，代理是唯一改归属的手段；
    ``user.groups`` 与权限系统仍指向原模型，行为不变。
    """

    class Meta:
        proxy = True
        app_label = "core"
        verbose_name = "组"
        verbose_name_plural = "组"


class AuthToken(DRFToken):
    """DRF Token 的代理模型：让 admin 归属核心分组（同一张 authtoken_token 表）。"""

    class Meta:
        proxy = True
        app_label = "core"
        verbose_name = "令牌"
        verbose_name_plural = "令牌"
