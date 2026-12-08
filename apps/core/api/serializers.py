"""注册与任务相关的序列化器。

``Task`` 的写入只开放 ``device`` / ``task_type`` / ``params``——状态、结果、时间戳都由
任务机制（``core.tasks``）与阶段任务维护，客户端不该直接改。
"""

from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from core.models import Stage, Task, User


class RegisterSerializer(serializers.Serializer):
    """注册入参 → 新用户（只创建普通账号）；字段与校验约定见 handbook/api.md「认证约定」。"""

    username = serializers.CharField(
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        help_text="字母、数字与 @ . + - _ 组成的用户名",
    )
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    email = serializers.EmailField(required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")

    def validate_username(self, value: str) -> str:
        username = value.strip()
        if not username:
            raise serializers.ValidationError("用户名不能为空")
        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError("该用户名已被占用")
        return username

    def validate(self, attrs):
        """密码校验要带上候选用户，相似度校验才生效。"""
        candidate = User(username=attrs.get("username", ""), email=attrs.get("email", ""))
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)}) from exc
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(
        required=True,
        write_only=True,
        error_messages={
            "required": "请输入原密码",
            "blank": "原密码不能为空",
        },
    )
    new_password = serializers.CharField(
        required=True,
        write_only=True,
        min_length=8,
        error_messages={
            "required": "请输入新密码",
            "blank": "新密码不能为空",
            "min_length": "新密码长度不能少于 8 位",
        },
    )
    confirm_password = serializers.CharField(
        required=True,
        write_only=True,
        error_messages={
            "required": "请再次输入新密码",
            "blank": "确认密码不能为空",
        },
    )

    def validate_old_password(self, value):
        if self.instance and not self.instance.check_password(value):
            raise serializers.ValidationError("原密码不正确")
        return value

    def validate_new_password(self, value):
        user = self.instance
        try:
            validate_password(value, user)
        except DjangoValidationError as e:
            raise serializers.ValidationError(list(e.messages))
        return value

    def validate(self, attrs):
        old_password = attrs.get("old_password")
        new_password = attrs.get("new_password")
        confirm_password = attrs.get("confirm_password")

        if new_password != confirm_password:
            raise serializers.ValidationError({"confirm_password": "两次输入的新密码不一致"})

        if old_password == new_password:
            raise serializers.ValidationError({"new_password": "新密码不能与原密码相同"})

        return attrs

    def update(self, instance, validated_data):
        instance.set_password(validated_data["new_password"])
        instance.save(update_fields=["password"])
        return instance


class StageSerializer(serializers.ModelSerializer):
    stage_type_display = serializers.CharField(source="get_stage_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = Stage
        fields = (
            "id",
            "task",
            "stage_type",
            "stage_type_display",
            "status",
            "status_display",
            "input_data",
            "output_data",
            "error_message",
            "created_at",
            "started_at",
            "completed_at",
            "retry_count",
            "max_retries",
        )
        # 阶段记录由 celery 任务维护，接口只读
        read_only_fields = fields


class TaskSerializer(serializers.ModelSerializer):
    # 前端契约不变（``device`` 数字、``device_hostname`` 字符串）；底层软引用在 ``validate()`` 折算
    device = serializers.IntegerField(required=False, allow_null=True, help_text="作用目标是设备时的设备 ID")
    device_hostname = serializers.CharField(read_only=True)
    task_type_display = serializers.CharField(source="get_task_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    progress = serializers.IntegerField(read_only=True)
    stages = StageSerializer(many=True, read_only=True)

    class Meta:
        model = Task
        fields = (
            "id",
            "device",
            "device_hostname",
            "task_type",
            "task_type_display",
            "status",
            "status_display",
            "params",
            "result",
            "error_message",
            "progress",
            "created_at",
            "started_at",
            "completed_at",
            "stages",
        )
        read_only_fields = (
            "id",
            "device_hostname",
            "task_type_display",
            "status",
            "status_display",
            "result",
            "error_message",
            "progress",
            "created_at",
            "started_at",
            "completed_at",
            "stages",
        )

    def validate_task_type(self, value: str) -> str:
        """只接受已注册、且允许用户手工创建的类型——未知词当场 400，别让它被视图兜成 503。"""
        from core import tasktypes

        if not tasktypes.is_creatable_task_type(value):
            allowed = [key for key, _ in tasktypes.task_type_choices() if tasktypes.is_creatable_task_type(key)]
            raise serializers.ValidationError(f"未知或不可手工创建的任务类型 {value!r}，可选：{allowed}")
        return value

    def validate(self, attrs):
        """把 ``device`` 折算成软引用（类型与名字都来自注册表）；目标不存在在这里拒掉。"""
        from core import tasktypes

        device_id = attrs.get("device")
        if device_id is None:
            return attrs

        target_type = tasktypes.device_field_target_type()
        label = tasktypes.resolve_target_label(target_type, device_id) if target_type else None
        if label is None:
            raise serializers.ValidationError({"device": f"设备 {device_id} 不存在"})

        # 名字一并记下：列表展示不再回查业务表（也避免 N+1）
        attrs["target_type"] = target_type
        attrs["target_id"] = device_id
        attrs["target_label"] = label
        return attrs

    def create(self, validated_data):
        """建任务即投递第一个阶段（阶段名由注册表反查）。"""
        from core.tasks import create_task

        validated_data.pop("device", None)  # 已折算成 target_*
        return create_task(
            task_type=validated_data["task_type"],
            params=validated_data.pop("params", None) or {},
            target_type=validated_data.pop("target_type", ""),
            target_id=validated_data.pop("target_id", None),
            target_label=validated_data.pop("target_label", ""),
        )


class IntegrationHealthSerializer(serializers.Serializer):
    """外部连接实例与健康状态（只读聚合：provider 自描述 + 最近一次探活结果）。"""

    system = serializers.CharField()
    instance = serializers.CharField()
    description = serializers.DictField()
    status = serializers.CharField()
    checked_at = serializers.DateTimeField(allow_null=True)
    error = serializers.CharField()


class ScheduleTaskSerializer(serializers.ModelSerializer):
    """周期任务目录行（只读台账 + 开关）：调度细节实时反查 ``PeriodicTask``。

    ``enabled`` 仅 beat 型有值（链内任务恒 null）；``last_run_at`` / ``total_run_count``
    来自 django_celery_beat 的执行台账，DB 缺条目为 null。
    """

    group_display = serializers.CharField(source="get_group_display", read_only=True)
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    enabled = serializers.SerializerMethodField()
    schedule_display = serializers.CharField(read_only=True)
    last_run_at = serializers.SerializerMethodField()
    total_run_count = serializers.SerializerMethodField()

    class Meta:
        from core.models import PeriodicTaskCatalog

        model = PeriodicTaskCatalog
        fields = (
            "id",
            "name",
            "display_name",
            "description",
            "group",
            "group_display",
            "kind",
            "kind_display",
            "task",
            "schedule_display",
            "enabled",
            "last_run_at",
            "total_run_count",
            "updated_at",
        )

    def _periodic_task(self, obj):
        return obj.periodic_task

    def get_enabled(self, obj):
        return obj.enabled

    def get_last_run_at(self, obj):
        pt = self._periodic_task(obj)
        return pt.last_run_at if pt else None

    def get_total_run_count(self, obj):
        pt = self._periodic_task(obj)
        return pt.total_run_count if pt else None
