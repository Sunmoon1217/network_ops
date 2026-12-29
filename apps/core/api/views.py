"""任务与阶段的 API：任务支持列表 / 详情 / 新建 / 取消，阶段只读。

状态由 celery 阶段任务与业务域推进信号维护，接口不开放改状态。见 ``handbook/tasks.md``。
"""

import logging

from rest_framework import mixins, viewsets
from rest_framework import status as http_status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from core import tasktypes
from core.models import Stage, Task

from .serializers import IntegrationHealthSerializer, ScheduleTaskSerializer, StageSerializer, TaskSerializer

logger = logging.getLogger(__name__)

# 持续失败判定窗口与阈值：与 failure_summary 默认窗口一致，同类错误近 7 天失败次数达到阈值即视为持续失败
_RECURRING_FAILURE_DAYS = 7
_RECURRING_FAILURE_MIN_COUNT = 2


def _failure_groups(days: int, min_count: int = 1):
    """按「类型 + 目标 + 错误」聚合 failed 任务；``days=0`` 表示不限时间窗口。"""
    from datetime import timedelta

    from django.db.models import Count, Max, Min
    from django.utils import timezone

    qs = Task.objects.filter(status="failed")
    if days > 0:
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    return (
        qs.values("task_type", "target_label", "error_message")
        .annotate(count=Count("id"), first_at=Min("created_at"), last_at=Max("completed_at"))
        .filter(count__gte=min_count)
        .order_by("-last_at")
    )


class TaskViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """任务：列表 / 详情 / 新建（即投递首个阶段） / 取消。"""

    queryset = Task.objects.prefetch_related("stages").all()
    serializer_class = TaskSerializer
    # 作用目标的名字在 target_label 里（建任务时记下），不必 join 业务表
    search_fields = ("target_label",)
    ordering_fields = ("created_at", "started_at", "completed_at", "status")

    def get_queryset(self):
        """手工做精确过滤：``device=<id>`` 折算成软引用查询，其余按字段直筛。"""
        qs = super().get_queryset()
        device = self.request.query_params.get("device")
        if device:
            device_type = tasktypes.device_field_target_type()
            if device_type:
                qs = qs.filter(target_type=device_type, target_id=device)
            else:
                qs = qs.none()  # 没有业务域声明设备类型，按设备过滤必然无结果
        target_type = self.request.query_params.get("target_type")
        if target_type:
            qs = qs.filter(target_type=target_type)
        task_status = self.request.query_params.get("status")
        if task_status:
            qs = qs.filter(status=task_status)
        task_type = self.request.query_params.get("task_type")
        if task_type:
            qs = qs.filter(task_type=task_type)
        # 时间范围（前端时间选择器传 ISO 字符串；非法值忽略而不是 500）
        from django.utils.dateparse import parse_datetime

        created_after = parse_datetime(self.request.query_params.get("created_after") or "")
        if created_after:
            qs = qs.filter(created_at__gte=created_after)
        created_before = parse_datetime(self.request.query_params.get("created_before") or "")
        if created_before:
            qs = qs.filter(created_at__lte=created_before)
        exclude_recurring = str(self.request.query_params.get("exclude_recurring") or "").lower()
        if exclude_recurring in ("1", "true"):
            qs = self._exclude_recurring_failures(qs)
        return qs

    @staticmethod
    def _exclude_recurring_failures(qs):
        """排除窗口内持续失败（同类错误重复失败 ≥2 次）的 failed 任务。

        这些任务由 failure_summary 聚合表按「类型 + 目标 + 错误」合并展示；只排除窗口内的
        失败记录，更早的历史仍留在列表里可按时间筛选查看。
        """
        from datetime import timedelta

        from django.db.models import Q
        from django.utils import timezone

        cutoff = timezone.now() - timedelta(days=_RECURRING_FAILURE_DAYS)
        groups = _failure_groups(_RECURRING_FAILURE_DAYS, _RECURRING_FAILURE_MIN_COUNT)
        recurring = Q()
        for group in groups:
            recurring |= Q(
                task_type=group["task_type"],
                target_label=group["target_label"],
                error_message=group["error_message"],
            )
        if not recurring.children:
            return qs
        return qs.exclude(recurring & Q(status="failed", created_at__gte=cutoff))

    def create(self, request, *args, **kwargs):
        """新建任务并投递异步执行；投递失败（broker 不可达）返回 503 而不是 500。"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            task = serializer.save()
        except Exception as e:
            logger.exception("创建任务失败")
            return Response(
                {"error": f"创建任务失败: {e}"},
                status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(self.get_serializer(task).data, status=http_status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        task = self.get_object()
        if task.status in ("success", "failed", "cancelled"):
            return Response(
                {"error": f"任务已{task.get_status_display()}，无法取消"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        from core.tasks import cancel

        cancel(task)
        task.refresh_from_db()
        return Response(self.get_serializer(task).data)

    @action(detail=False, methods=["get"])
    def failure_summary(self, request):
        """失败任务按「类型 + 目标 + 错误」聚合成一条，报次数与首末时间。

        周期任务（大屏采集 / 巡检 / 探活）失败时每个周期都会落一条 failed Task，
        列表页会被同一个错误刷屏；前端用本接口展示「首次失败 → 最近失败」的
        持续时间，一眼看出故障是否还在持续。``days`` 限聚合窗口（默认 7，最大 90）。
        """
        try:
            days = min(max(int(request.query_params.get("days", _RECURRING_FAILURE_DAYS)), 0), 90)
        except ValueError:
            days = _RECURRING_FAILURE_DAYS

        rows = _failure_groups(days)
        data = [
            {
                "task_type": row["task_type"],
                "task_type_display": tasktypes.label_for(row["task_type"]),
                "target_label": row["target_label"],
                "error_message": row["error_message"],
                "count": row["count"],
                "first_at": row["first_at"],
                "last_at": row["last_at"] or row["first_at"],
                "duration_seconds": int(((row["last_at"] or row["first_at"]) - row["first_at"]).total_seconds()),
            }
            for row in rows
        ]
        return Response(data)


class StageViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """阶段：只读。用于按任务/类型/状态排查某一步卡在哪里。"""

    queryset = Stage.objects.select_related("task").all()
    serializer_class = StageSerializer
    search_fields = ("task__target_label", "error_message")
    ordering_fields = ("created_at", "started_at", "completed_at", "status")

    def get_queryset(self):
        qs = super().get_queryset()
        task = self.request.query_params.get("task")
        if task:
            qs = qs.filter(task_id=task)
        stage_type = self.request.query_params.get("stage_type")
        if stage_type:
            qs = qs.filter(stage_type=stage_type)
        stage_status = self.request.query_params.get("status")
        if stage_status:
            qs = qs.filter(status=stage_status)
        return qs


class ScheduleTaskViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """周期任务目录：只读列表 + 开关（写 ``PeriodicTask.enabled``，下一轮 beat 生效）。

    开关动作与 admin「周期任务目录」一致用 ``update()``——不触发 change 信号，
    beat 下一轮 tick 才读到新状态；间隔调整仍走 admin / 播种命令，接口不开放。
    """

    serializer_class = ScheduleTaskSerializer
    ordering_fields = ("group", "name")

    def get_queryset(self):
        from core.models import PeriodicTaskCatalog

        qs = PeriodicTaskCatalog.objects.all()
        group = self.request.query_params.get("group")
        if group:
            qs = qs.filter(group=group)
        kind = self.request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return qs

    @action(detail=True, methods=["post"])
    def toggle(self, request, pk=None):
        """切换 beat 型条目的调度开关；链内任务没有开关，返回 400。"""
        from django_celery_beat.models import PeriodicTask

        entry = self.get_object()
        if entry.kind != "beat" or not entry.periodic_task:
            return Response(
                {"error": "链内触发的条目没有调度开关"},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        value = not entry.periodic_task.enabled
        updated = PeriodicTask.objects.filter(pk=entry.periodic_task.pk).update(enabled=value)
        if not updated:
            return Response({"error": "调度条目不存在"}, status=http_status.HTTP_404_NOT_FOUND)
        return Response(self.get_serializer(entry).data)


class IntegrationHealthView(APIView):
    """外部连接实例与健康状态（只读）：provider 自描述 + 最近一次探活，未探过为 ``unknown``。"""

    def get(self, request):
        from core.integrations.health import snapshot

        return Response(IntegrationHealthSerializer(snapshot(), many=True).data)
