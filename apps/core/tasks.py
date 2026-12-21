"""通用任务机制：建任务、投递阶段、取消。

纯机制层：只认 ``task_type`` / ``stage_type`` 两个字符串与 ``core.tasktypes`` 注册表，
不认识任何业务词汇。「下一个阶段是什么」也不在这里。链路与不变量见 ``handbook/tasks.md``。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import tasktypes
from core.integrations.errors import is_integration_error
from core.models import Stage, Task
from netops.celery import app as celery_app

if TYPE_CHECKING:
    from celery.app.control import Control

logger = logging.getLogger(__name__)


def dispatch(task: Task, stage_type: str, input_data: dict[str, Any] | None = None) -> Stage:
    """创建下一阶段并投递 celery 任务，返回新建的 ``Stage``。

    阶段先落 ``pending``（已排队、未执行），由 handler 真正开始执行时改成 ``running`` 并记
    ``started_at``——否则「开始时间」会把 broker / worker 的排队时间也算进去。
    handler 在投递方进程内解析后 ``.delay()``——函数对象无法序列化过 broker。
    """
    stage = Stage.objects.create(
        task=task,
        stage_type=stage_type,
        status="pending",
        input_data=input_data or {},
    )
    handler = tasktypes.handler_for(stage_type)
    try:
        async_result = handler.delay(stage.pk)
    except Exception as e:
        # 投递失败不能留下一条永远 running 的孤儿阶段（Task 由 create_task 统一收尾）
        Stage.objects.filter(pk=stage.pk).update(
            status="failed",
            error_message=f"投递失败: {e}",
            completed_at=timezone.now(),
        )
        raise
    Task.objects.filter(pk=task.pk).update(celery_task_id=async_result.id)
    logger.info("已投递 %s 阶段 stage=%s celery=%s task=%s", stage_type, stage.pk, async_result.id, task.pk)
    return stage


def create_task(
    task_type: str,
    *,
    params: dict[str, Any] | None = None,
    target_type: str = "",
    target_id: int | None = None,
    target_label: str = "",
    first_stage: str | None = None,
) -> Task:
    """创建任务并投递第一个阶段——任务工作流的唯一入口。

    ``first_stage`` 缺省由注册表按 ``task_type`` 反查。``target_*`` 是软引用，core 只存不校验。
    建任务时是 ``pending``（等待 worker 领取），真正的 ``started_at`` 由第一个阶段 handler
    开始执行时写入（见 ``ingest.tasks.staging._update_stage_status``）。
    """
    stage_type = first_stage or tasktypes.first_stage_of(task_type)
    task = Task.objects.create(
        task_type=task_type,
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        params=params or {},
        status="pending",
    )
    try:
        dispatch(task, stage_type)
    except Exception as e:
        # 投递失败必须落成 failed，否则任务永远挂在「运行中」
        Task.objects.filter(pk=task.pk).update(
            status="failed",
            error_message=f"投递 {stage_type} 阶段失败: {e}",
            completed_at=timezone.now(),
        )
        logger.exception("投递 %s 阶段失败: task=%s", stage_type, task.pk)
        raise
    return task


def record_failed_task(
    task_type: str,
    stage_type: str,
    error: str,
    *,
    params: dict[str, Any] | None = None,
    target_type: str = "",
    target_id: int | None = None,
    target_label: str = "",
) -> Task:
    """只记异常：给「正常不入表」的高频任务补一条失败记录。

    调用点已经在异常路径上，所以这里**不投递消息、不重试**：直接落一条 ``failed`` 的
    Task + 单阶段，任务页只看到真正出事的执行；成功的心跳继续留在结果表 / Redis 里。
    """
    now = timezone.now()
    with transaction.atomic():
        task = Task.objects.create(
            task_type=task_type,
            status="failed",
            target_type=target_type,
            target_id=target_id,
            target_label=target_label[:255],
            params=params or {},
            error_message=error[:2000],
            started_at=now,
            completed_at=now,
        )
        Stage.objects.create(
            task=task,
            stage_type=stage_type,
            status="failed",
            error_message=error[:2000],
            started_at=now,
            completed_at=now,
        )
    return task


def update_stage_status(
    stage_id: int,
    status: str,
    *,
    output_data: dict[str, Any] | None = None,
    error_message: str = "",
    next_stages: dict[str, str] | None = None,
) -> None:
    """更新阶段状态；``success`` / ``failed`` 时收尾并按映射推进下一阶段。

    ``running``：记阶段开始时间，并把任务从 pending 推进到 running（排队时间不计入执行耗时）；
    已取消的任务不会被改回 running。

    ``next_stages`` 是业务域提供的「阶段 → 下一阶段」映射（终端阶段传 ``None``）——
    core 不认识链路，只按调用方给的映射推进。
    """
    stage = Stage.objects.get(id=stage_id)
    now = timezone.now()
    if status == "running":
        stage.status = "running"
        stage.started_at = now
        stage.save()
        # task_id 是外键 attname（隐式属性，pyrefly 不识别）；不走 stage.task.pk 以免多一次查库
        Task.objects.filter(pk=stage.task_id, started_at__isnull=True).exclude(status="cancelled").update(status="running", started_at=now)  # pyrefly: ignore
        return

    if status in ("success", "failed"):
        stage.completed_at = now
    stage.status = status
    if output_data is not None:
        stage.output_data = output_data
    if error_message:
        stage.error_message = error_message
    stage.save()
    if status in ("success", "failed"):
        advance_stage(stage, (next_stages or {}).get(stage.stage_type))


def advance_stage(stage: Stage, next_stage: str | None = None) -> None:
    """阶段结束（success / failed）后推进下一阶段，或收尾整个任务。

    异常只记日志：推进失败不影响当前阶段的结果。
    """
    try:
        task = stage.task

        # 已取消就不再推进：也避免最后阶段收尾时把 cancelled 改回 success
        if task.status == "cancelled":
            logger.info("任务 %s 已取消，停止推进 %s 阶段", task.pk, stage.stage_type)
            return

        if stage.status == "failed":
            # 阶段失败必须收尾 Task，否则任务永远挂在「运行中」
            type(task).objects.filter(id=task.pk).update(
                status="failed",
                error_message=f"{stage.get_stage_type_display()}阶段失败: {stage.error_message}",
                completed_at=timezone.now(),
            )
            return

        output_data = stage.output_data or {}
        if output_data.get("skipped"):
            # 阶段自报「无事可做」（设备已删 / Git 无配置 / 无解析器）：后续阶段没有输入，
            # 整个任务按成功收尾
            reason = output_data["skipped"]
            type(task).objects.filter(id=task.pk).update(
                status="success",
                result={"message": f"{stage.get_stage_type_display()}跳过: {reason}", "skipped": reason},
                completed_at=timezone.now(),
            )
            return

        if next_stage:
            try:
                dispatch(task, next_stage)
            except Exception as e:
                # 投递失败不能把任务留在 running：它已经没有后续执行者了
                type(task).objects.filter(id=task.pk).update(
                    status="failed",
                    error_message=f"投递 {next_stage} 阶段失败: {e}",
                    completed_at=timezone.now(),
                )
                raise
        else:
            # 最后一个阶段成功 = 整个任务完成
            type(task).objects.filter(id=task.pk).update(
                status="success",
                result={"message": "All stages completed successfully"},
                completed_at=timezone.now(),
            )
    except Exception as e:
        logger.error("Stage %s 联动失败: %s", stage.pk, e, exc_info=True)


def cancel(task: Task) -> None:
    """取消任务：尽力撤销当前投递，然后标记为已取消。

    撤销失败不影响结果——链条会在下一个阶段边界停住（业务域信号里检查 cancelled）。
    """
    if task.celery_task_id:
        try:
            # stubs 把 control 声明成方法、运行时却是 property，cast 才能拿到 .revoke
            control = cast("Control", celery_app.control)
            control.revoke(task.celery_task_id, terminate=True)
        except Exception:
            logger.exception("撤销 celery 任务失败（忽略，靠状态检查兜底）: %s", task.celery_task_id)

    Task.objects.filter(pk=task.pk).update(status="cancelled", completed_at=timezone.now())
    logger.info("任务 %s 已取消", task.pk)


@shared_task(name=settings.INTEGRATION_PROBE_TASK)
def probe_integration_health() -> int:
    """beat 周期任务：探活全部已注册 provider，结果写 ``core.IntegrationHealth``。

    只记异常：正常探活不建 Task（provider ``down`` 只进健康表，避免每 5 分钟一条噪音）；
    整个任务失败（DB / 未预期异常）才补一条失败记录。
    """
    from core.integrations.health import probe_all

    try:
        return probe_all()
    except Exception as exc:
        try:
            record_failed_task(
                settings.INTEGRATION_PROBE_TASK_TYPE,
                settings.INTEGRATION_PROBE_TASK_TYPE,
                f"集成探活失败: {exc}",
                target_label="集成探活",
            )
        except Exception:
            logger.exception("集成探活失败任务记录失败")
        if is_integration_error(exc):
            logger.error("集成探活失败: %s", exc)
            return 0
        raise
