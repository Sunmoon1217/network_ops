import secrets
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """扩展用户模型。

    ``role`` 是业务角色，与 Django 自带的 ``is_staff`` / ``is_superuser`` 无关：
    - ``normal``   普通用户：登录后只能读（查询）
    - ``operator`` 操作员：登录后可读 + 增删改

    写权限由 ``core.permissions.IsOperatorOrReadOnly`` 判定（``is_superuser`` 恒放行）。
    注册接口只创建 ``normal``；``operator`` 由管理员在 Django admin 里赋给。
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


class McpToolCall(models.Model):
    """MCP 工具调用审计（LLM 出口每次工具调用一行）。

    写入点是 ``netops.mcp_server.with_tool_lifecycle``（工具执行包装），调用者身份来自
    ``netops.mcp_gateway`` 的 Token 鉴权中间件（contextvar，SSE 会话建立时写入）；
    绕过网关直调（内存传输测试、未来的 stdio 入口）时 user 为空。
    """

    STATUS_OK = "ok"
    STATUS_ERROR = "error"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="mcp_tool_calls", verbose_name="调用用户")
    tool_name = models.CharField(max_length=100, db_index=True, verbose_name="工具名")
    arguments = models.JSONField(default=dict, verbose_name="调用参数")
    status = models.CharField(max_length=16, choices=(("ok", "成功"), ("error", "失败")), verbose_name="结果")
    error = models.TextField(blank=True, verbose_name="错误信息")
    duration_ms = models.PositiveIntegerField(default=0, verbose_name="耗时（毫秒）")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="调用时间")

    class Meta:
        verbose_name = "MCP 工具调用"
        verbose_name_plural = verbose_name
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.tool_name}({self.status}) @{self.created_at:%Y-%m-%d %H:%M:%S}"


class UserPreference(models.Model):
    """按用户保存的前端配置（表格列宽等界面偏好）。

    key 是「页面/表」粒度的命名空间（如 ``table:devices.interfaces:column-widths``），
    value 是任意 JSON（列宽存 ``{列key: 宽度}``）；同一用户的同一 key 只有一行，
    读写都限定在 ``request.user`` 上——偏好不跨用户共享。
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
    """任务主记录"""

    TASK_TYPES = (
        ("collect_config", "采集配置"),
        ("backup_config", "备份配置"),
        ("ansible_playbook", "Ansible执行"),
        ("batch_collect", "批量采集"),
        ("config_backup", "配置备份"),
    )
    STATUS_CHOICES = (
        ("pending", "等待中"),
        ("running", "运行中"),
        ("success", "成功"),
        ("failed", "失败"),
        ("cancelled", "已取消"),
    )

    celery_task_id = models.CharField(max_length=100, unique=True, blank=True, default=None, null=True, verbose_name="Celery任务ID")
    task_type = models.CharField(max_length=50, choices=TASK_TYPES, verbose_name="任务类型")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="状态")
    device = models.ForeignKey("assets.Device", on_delete=models.SET_NULL, null=True, blank=True, related_name="tasks", verbose_name="关联设备")
    params = models.JSONField(default=dict, verbose_name="任务参数")
    result = models.JSONField(null=True, blank=True, verbose_name="任务结果")
    error_message = models.TextField(blank=True, default="", verbose_name="错误信息")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="开始时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")

    if TYPE_CHECKING:
        stages: models.QuerySet["Stage"]

        def get_task_type_display(self) -> str: ...

        def get_status_display(self) -> str: ...

    class Meta:
        verbose_name = "任务"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)

    def __str__(self):
        return f"{self.get_task_type_display()} - {self.get_status_display()}"

    @property
    def current_stage(self):
        return self.stages.order_by("-created_at").first()

    @property
    def progress(self):
        stages = self.stages.all()
        if not stages:
            return 0
        completed = stages.filter(status__in=["success", "failed", "skipped"]).count()
        return int(completed / stages.count() * 100)


class Stage(models.Model):
    """阶段记录"""

    STAGE_TYPES = (
        ("collection", "数据采集"),
        ("parsing", "配置解析"),
        ("storage", "数据存储"),
    )
    STATUS_CHOICES = (
        ("pending", "等待中"),
        ("running", "运行中"),
        ("success", "成功"),
        ("failed", "失败"),
        ("skipped", "已跳过"),
    )

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="stages", verbose_name="所属任务")
    stage_type = models.CharField(max_length=50, choices=STAGE_TYPES, verbose_name="阶段类型")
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

        def get_stage_type_display(self) -> str: ...

        def get_status_display(self) -> str: ...

    class Meta:
        verbose_name = "阶段"
        verbose_name_plural = verbose_name
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.task} - {self.get_stage_type_display()} - {self.get_status_display()}"
