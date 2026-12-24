"""分析域的 Celery 任务：访问流重建（core.Task 单阶段）与软资产大表快照重建（beat 周期）。

访问流重建是 ``core.Task`` 的单阶段任务（任务页可查），任务名与任务类型名的唯一定义处
分别是 ``settings.ACCESS_FLOW_TASK`` / ``settings.ACCESS_FLOW_TASK_TYPE``；
configs 侧只调 ``core.tasks.create_task``，不 import 本模块（依赖方向 analysis → ingest 单向）。
软资产大表重建不走 core.Task：成功不打扰、失败由 Celery 记 FAILURE（worker 日志可查）。
参数取舍与背压理由见 handbook/analysis.md
"""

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

    from analysis.access_stream import backlog, device_lock, publish
    from analysis.policy_expand import iter_device_flows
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

            try:
                published = publish(device, iter_device_flows(device))
            except Exception as exc:
                # redis 不可达等瞬时故障：转成重试，acks_late 兜底（进程死了也能重投）
                raise self.retry(exc=exc, countdown=retry_seconds)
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
