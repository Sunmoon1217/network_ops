"""分析域的 Celery 任务：访问流重建（core.Task 单阶段）与软资产大表快照重建（beat 周期）。

访问流重建是 ``core.Task`` 的单阶段任务（任务页可查），任务名与任务类型名的唯一定义处
分别是 ``settings.ACCESS_FLOW_TASK`` / ``settings.ACCESS_FLOW_TASK_TYPE``；
configs 侧只调 ``core.tasks.create_task``，不 import 本模块（依赖方向 analysis → ingest 单向）。
软资产大表重建不走 core.Task：成功不打扰、失败由 Celery 记 FAILURE（worker 日志可查）。
参数取舍与背压理由见 handbook/analysis.md
"""

import json
import logging

from celery import shared_task
from celery.exceptions import Retry
from django.conf import settings

from core import config

logger = logging.getLogger(__name__)


class BackpressureWaitError(Exception):
    """背压让路（预期等待）：Celery retry 日志由 netops.celery 过滤器压掉。"""


class DeviceBusyWaitError(Exception):
    """同设备重建锁被占（预期等待）：同上。"""


def _task_policy_hashes(task, device) -> dict[int, str]:
    """任务参数里的每策略签名（PolicySaver 写库后算好下发）；缺省回退按当前模型算。"""
    from configs.signature import device_policy_hashes

    params = getattr(task, "params", None) or {}
    raw = params.get("policy_hashes") if isinstance(params, dict) else None
    if isinstance(raw, dict) and raw:
        try:
            return {int(pk): str(sig) for pk, sig in raw.items()}
        except (TypeError, ValueError):
            pass
    return device_policy_hashes(device)


def _deliver_incremental(device, task, stage_id, retry_seconds: int, retry):
    """按每策略签名与基线 diff：未变跳过、变化策略只发增量；无基线回退整机全量。

    返回 ``(published, 是否已收尾)``：已收尾（跳过/增量）时调用方直接返回；False 时继续整机发布。
    """
    from analysis.access_stream import get_redis, publish, stored_signature
    from analysis.policy_expand import iter_device_flows, iter_selected_flows
    from core.tasks import update_stage_status

    current = _task_policy_hashes(task, device)
    signatures_json = json.dumps({str(pk): sig for pk, sig in sorted(current.items())}, sort_keys=True, separators=(",", ":"))
    try:
        stored = stored_signature(get_redis(), device.pk)
    except Exception:
        stored = None

    if stored is not None:
        added = sorted(pk for pk in current if pk not in stored)
        removed = sorted(pk for pk in stored if pk not in current)
        changed = sorted(pk for pk in current if pk in stored and current[pk] != stored[pk])
        if not added and not removed and not changed:
            logger.info("设备 %s 策略未变化，跳过访问流重建: stage=%s", device.hostname, stage_id)
            update_stage_status(stage_id, "success", output_data={"skipped": "策略未变化"})
            return (0, True)
        targets = sorted({*added, *changed})
        delta = {"changed": targets, "removed": removed}
        try:
            published = publish(device, iter_selected_flows(device, targets), signatures=signatures_json, mode="delta", delta=delta)
        except Exception as exc:
            raise retry(exc=exc, countdown=retry_seconds)
        logger.info("设备 %s 访问流增量已投递: 变化策略=%d 删除策略=%d 流=%s", device.hostname, len(targets), len(removed), published)
        update_stage_status(stage_id, "success", output_data={"flows": published, "delta": {"changed": len(targets), "removed": len(removed)}})
        return (published, True)

    try:
        published = publish(device, iter_device_flows(device), signatures=signatures_json)
    except Exception as exc:
        raise retry(exc=exc, countdown=retry_seconds)
    return (published, False)


@shared_task(
    bind=True,
    name=settings.ACCESS_FLOW_TASK,
    # 执行完才 ack：worker 崩溃/被杀时任务重回队列自动重投（展开是幂等投递）。
    acks_late=True,
    reject_on_worker_lost=True,
    # 背压与锁竞争都走 retry；间隔由运行级配置 ACCESS_FLOW_RETRY_SECONDS（默认 2s）控制，
    # 150 次上限按间隔累加：持续堵塞必须以可见的 FAILURE 收场，而不是无限重试把问题埋掉。
    max_retries=150,
    default_retry_delay=10,
)
def rebuild_access_flows(self, stage_id):
    """生产者阶段：展开一台设备的策略，结果投进 Redis Stream——**不写库**。

    由 ``core.Task`` 的单阶段 ``access_flow_rebuild`` 驱动：进度/失败原因在任务页可见；
    写库仍只有 ``access_flow_consumer`` 一个进程（单写者，见 ``analysis/access_stream.py``）。
    路由到独立的 ``access_flow`` 队列（settings 的 CELERY_TASK_ROUTES）。
    """
    from core.models import Stage
    from core.tasks import update_stage_status

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过访问流重建", stage_id)
        return 0

    if not config.get_bool("ACCESS_FLOW_DISPATCH"):
        logger.info("ACCESS_FLOW_DISPATCH=false，跳过访问流重建: stage=%s", stage_id)
        update_stage_status(stage_id, "success", output_data={"skipped": "ACCESS_FLOW_DISPATCH=false"})
        return 0

    update_stage_status(stage_id, "running")
    task = stage.task
    device_id = task.target_id if task.target_type == "device" else None
    if not device_id:
        update_stage_status(stage_id, "failed", error_message="任务缺少设备目标")
        raise ValueError("访问流重建任务缺少设备目标")

    from analysis.access_stream import backlog, device_lock
    from assets.models import Device

    retry_seconds = max(1, config.get_int("ACCESS_FLOW_RETRY_SECONDS"))
    try:
        # 1) 背压：下游积压就退出重试。绝不在任务里 sleep——那会占死 worker 进程。
        try:
            current_backlog = backlog()
            threshold = config.get_int("ACCESS_FLOW_MAX_QUEUE")
        except Exception as exc:
            raise self.retry(exc=exc, countdown=retry_seconds)
        waiting = current_backlog > threshold

        # 2) 同设备互斥：拿不到锁说明另一份任务（可能是重投的）正在跑，同样退出重试
        if waiting:
            if self.request.retries == 0:
                logger.info("访问流积压 %s 超过阈值 %s，任务进入背压等待: stage=%s", current_backlog, threshold, stage_id)
            raise self.retry(exc=BackpressureWaitError(f"访问流积压 {current_backlog} > {threshold}"), countdown=retry_seconds)

        with device_lock(device_id) as acquired:
            if not acquired:
                if self.request.retries == 0:
                    logger.info("设备 %s 访问流重建锁被占用，任务进入等待: stage=%s", device_id, stage_id)
                raise self.retry(exc=DeviceBusyWaitError(f"设备 {device_id} 访问流重建锁被占用"), countdown=retry_seconds)

            device = Device.objects.filter(pk=device_id).first()
            if device is None:
                logger.info("设备 %s 已删除，跳过访问流重建", device_id)
                update_stage_status(stage_id, "success", output_data={"skipped": "设备已删除"})
                return 0

            # 按策略签名 diff：未变跳过、变化策略只重建相关流；无基线回退整机全量
            published, finished = _deliver_incremental(device, task, stage_id, retry_seconds, self.retry)
            if finished:
                return published
    except (Retry, BackpressureWaitError, DeviceBusyWaitError):
        # 让路重试：阶段/任务都保持 running，由 Celery 重投同一阶段
        raise
    except Exception as exc:
        logger.exception("访问流重建失败: stage=%s device=%s", stage_id, device_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise

    logger.info("设备 %s 访问流展开已投递: %s 个流条目", device.hostname, published)
    update_stage_status(stage_id, "success", output_data={"flows": published})
    return published


@shared_task(name=settings.INTERNET_SOFT_REBUILD_TASK)
def refresh_internet_soft():
    """重建软资产大表快照：全量解析落 ``InternetSoftRow``。

    beat 周期条目 internet-soft-rebuild 与 ``manage.py rebuild internet-soft`` 共用此任务。

    走默认 celery 队列（重计算，不进 fast 心跳队列）；重复执行幂等（delete + bulk_create）。
    """
    from analysis.internet_soft import rebuild_internet_soft

    count = rebuild_internet_soft()
    return count
