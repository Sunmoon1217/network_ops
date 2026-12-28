"""分析域的 Celery 任务：访问流重建（core.Task 单阶段）与软资产大表快照重建（beat 周期）。

访问流重建是 ``core.Task`` 的单阶段任务（任务页可查），任务名与任务类型名的唯一定义处
分别是 ``settings.ACCESS_FLOW_TASK`` / ``settings.ACCESS_FLOW_TASK_TYPE``；
worker 在设备锁内对比 configs 当前策略签名与 ``AccessFlowPolicy.signature``（已应用），
把变化策略按策略边界分组批量写库（worker 内线程池并发写各组）。
软资产大表重建不走 core.Task：成功不打扰、失败由 Celery 记 FAILURE（worker 日志可查）。
参数取舍与并发模型见 handbook/analysis.md
"""

import logging
import time

from celery import shared_task
from celery.exceptions import Retry
from django.conf import settings

from core import config

logger = logging.getLogger(__name__)

#: 写库线程数默认值（运行级配置 ACCESS_FLOW_WRITE_THREADS 可覆盖）
_DEFAULT_WRITE_THREADS = 4


class BackpressureWaitError(Exception):
    """背压让路（预期等待）：Celery retry 日志由 netops.celery 过滤器压掉。"""


class DeviceBusyWaitError(Exception):
    """同设备重建锁被占（预期等待）：同上。"""


def _write_threads() -> int:
    """写库并发线程数（配置非法回落默认）。"""
    try:
        value = config.get_int("ACCESS_FLOW_WRITE_THREADS")
    except Exception:
        return _DEFAULT_WRITE_THREADS
    return value if value > 0 else _DEFAULT_WRITE_THREADS


def _policy_diff(device) -> tuple[dict[int, str], list[int], list[int]]:
    """对比 configs 当前策略签名与已应用签名，返回 ``(current, changed, removed)``。

    ``ConfigSignature`` 为空（升级存量设备尚未配置收尾）时回退按当前模型现算，
    避免把「没有当前签名」误判成「策略全删」而误清访问流。
    """
    from analysis.models import AccessFlowPolicy
    from configs.signature import current_policy_signatures, device_policy_hashes

    device_id = device.pk
    current = current_policy_signatures(device_id)
    if not current:
        current = device_policy_hashes(device)
        if current:
            logger.warning("设备 %s 缺少 ConfigSignature，回退按当前模型计算策略签名（%d 条）", device.hostname, len(current))
    applied = {int(policy_pk): str(signature or "") for policy_pk, signature in AccessFlowPolicy.objects.filter(device_id=device_id).values_list("policy_pk", "signature")}
    changed = sorted(pk for pk, digest in current.items() if applied.get(pk, "") != digest)
    removed = sorted(pk for pk in applied if pk not in current)
    return current, changed, removed


def _apply_policies(device, current: dict[int, str], changed: list[int]):
    """按策略分组写库；返回 ``(flows, hits, 失败列表)``。

    同策略由设备锁保证串行；每组事务独立（删本组旧命中 → 写新命中 → 切签名），某组失败
    只影响该组（签名未切换，重试时 diff 仍会命中它们，重放幂等）。失败交给上层把阶段置失败。
    """
    from analysis.policy_expand import apply_policies
    from configs.signature import device_policies

    if not changed:
        return (0, 0, [])
    policies = list(device_policies(device).filter(pk__in=changed))
    missing = sorted(set(changed) - {policy.pk for policy in policies})
    if missing:
        from analysis.policy_expand import delete_policy_state

        delete_policy_state(device.pk, missing)
        logger.info("设备 %s 目标策略已不存在，清理旧状态: %s", device.hostname, missing)
    if not policies:
        return (0, 0, [])

    threads = _write_threads()
    started = time.perf_counter()
    errors: list[tuple[int, Exception]] = []
    result = None
    try:
        result = apply_policies(
            device,
            policies,
            {policy.pk: current[policy.pk] for policy in policies},
            check_current=True,
            threads=threads,
        )
    except Exception as exc:  # noqa: BLE001 - 收集后统一抛出
        errors.append((0, exc))

    total_flows = result.flows if result else 0
    total_hits = result.hits if result else 0
    logger.debug(
        "[访问流计时] 设备=%s 策略写库完成 变化策略=%d 线程=%d 流=%d 命中=%d 失败=%d 耗时=%dms",
        device.hostname,
        len(policies),
        threads,
        total_flows,
        total_hits,
        len(errors),
        round((time.perf_counter() - started) * 1000),
    )
    return (total_flows, total_hits, errors)


@shared_task(
    bind=True,
    name=settings.ACCESS_FLOW_TASK,
    # 执行完才 ack：worker 崩溃/被杀时任务重回队列自动重投（写库按策略幂等/版本切换）
    acks_late=True,
    reject_on_worker_lost=True,
    # 设备锁竞争走 retry；间隔由运行级配置 ACCESS_FLOW_RETRY_SECONDS（默认 2s）控制，
    # 150 次上限按间隔累加：持续堵塞必须以可见的 FAILURE 收场，而不是无限重试把问题埋掉。
    max_retries=150,
    default_retry_delay=10,
)
def rebuild_access_flows(self, stage_id):
    """访问流重建：worker 内直接写库（策略级并发，不再经过 Redis Stream/consumer）。

    由 ``core.Task`` 的单阶段 ``access_flow_rebuild`` 驱动：进度/失败原因在任务页可见；
    路由到独立的 ``access_flow`` 队列（settings 的 CELERY_TASK_ROUTES）。
    """
    from core.models import Stage
    from core.tasks import update_stage_status

    stage = Stage.objects.select_related("task").filter(pk=stage_id).first()
    if stage is None:
        logger.info("Stage %s 已不存在，跳过访问流重建", stage_id)
        return 0

    task = stage.task
    force = bool((task.params or {}).get("force"))
    if not force and not config.get_bool("ACCESS_FLOW_DISPATCH"):
        logger.info("ACCESS_FLOW_DISPATCH=false，跳过访问流重建: stage=%s", stage_id)
        update_stage_status(stage_id, "success", output_data={"skipped": "ACCESS_FLOW_DISPATCH=false"})
        return 0

    update_stage_status(stage_id, "running")
    device_id = task.target_id if task.target_type == "device" else None
    if not device_id:
        update_stage_status(stage_id, "failed", error_message="任务缺少设备目标")
        raise ValueError("访问流重建任务缺少设备目标")

    from analysis.flow_runtime import device_lock
    from analysis.policy_expand import delete_policy_state
    from assets.models import Device

    retry_seconds = max(1, config.get_int("ACCESS_FLOW_RETRY_SECONDS"))
    try:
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

            current, changed, removed = _policy_diff(device)
            if force:
                from configs.signature import device_policy_hashes

                for policy_pk, digest in device_policy_hashes(device).items():
                    current.setdefault(policy_pk, digest)
                changed = sorted(current.keys())
                logger.info("设备 %s 强制重建访问流（忽略签名 diff）: 策略=%d stage=%s", device.hostname, len(changed), stage_id)
            if not changed and not removed and not force:
                logger.info("设备 %s 策略未变化，跳过访问流重建: stage=%s", device.hostname, stage_id)
                update_stage_status(stage_id, "success", output_data={"skipped": "策略未变化"})
                return 0

            removed_hits = removed_policies = 0
            if removed:
                removed_hits, removed_policies = delete_policy_state(device_id, removed)
                logger.info("设备 %s 删除策略访问流状态: 策略=%d 命中=%d", device.hostname, removed_policies, removed_hits)

            flows, hits, errors = _apply_policies(device, current, changed)
            if errors:
                detail = "；".join(f"策略 {policy_pk}: {exc}" if policy_pk else str(exc) for policy_pk, exc in errors)
                update_stage_status(stage_id, "failed", error_message=detail[:2000])
                raise RuntimeError(f"访问流策略写库失败: {detail}")

            output = {
                "flows": flows,
                "hits": hits,
                "policies": len(changed),
                "removed": len(removed),
            }
            if force:
                output["forced"] = True
            update_stage_status(stage_id, "success", output_data=output)
            return flows
    except Retry:
        raise
    except DeviceBusyWaitError as exc:
        # 重试次数耗尽时 Celery 会把原异常抛出：把阶段明确收尾为 failed，别永久留在 running
        if self.request.retries >= self.max_retries:
            logger.error("访问流重建等待设备锁超时: stage=%s device=%s", stage_id, device_id)
            update_stage_status(stage_id, "failed", error_message=f"等待设备锁超时: {exc}")
        raise
    except Exception as exc:
        logger.exception("访问流重建失败: stage=%s device=%s", stage_id, device_id)
        update_stage_status(stage_id, "failed", error_message=str(exc))
        raise


@shared_task(name=settings.INTERNET_SOFT_REBUILD_TASK)
def refresh_internet_soft():
    """重建软资产大表快照：全量解析落 ``InternetSoftRow``。

    beat 周期条目 internet-soft-rebuild 与 ``manage.py rebuild internet-soft`` 共用此任务。

    走默认 celery 队列（重计算，不进 fast 心跳队列）；重复执行幂等（delete + bulk_create）。
    """
    from analysis.internet_soft import rebuild_internet_soft

    count = rebuild_internet_soft()
    return count


@shared_task(name=settings.ACCESS_FLOW_PRUNE_TASK)
def prune_access_flows():
    """空流回收：分批删除无命中且过冷却期的 ``AccessFlow``。

    beat 周期条目 accessflow-prune 与 ``manage.py prune access-flows`` 共用；纯 SQL 分批、
    自动提交，不建 core.Task。设计见 handbook/analysis.md「空流回收」。
    """
    from analysis.flow_prune import prune_orphan_flows

    return prune_orphan_flows()
