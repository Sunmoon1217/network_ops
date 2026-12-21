"""阿里云 SLB 同步链任务壳：按「要不要参数」拆任务，逐级链内续投。

账号级无参数列表（实例 / 监听清单 / 证书 / ACL）一次拉全存库；需要参数的再逐个采集——
服务器组清单逐实例（LoadBalancerId）、组后端逐组（GroupId）、实例默认后端逐实例
（LoadBalancerId）、监听协议参数逐监听（实例 + 端口）。监听清单虽无参数，但身份行挂在
实例行上，由实例列表任务落库后续投。业务在 ``ingest/services/slb_sync.py``；心跳口径：
链内任务成功不建 Task，失败才补失败记录（``record_failed_task``）。
"""

import logging
from typing import Any

from celery import shared_task
from django.conf import settings

from core.integrations.errors import is_integration_error
from core.tasks import record_failed_task

logger = logging.getLogger(__name__)


#: 修饰对象清单任务共用口径：task_type / 显示名
_PROFILE_TASK_SPECS = {
    "certificates": ("aliyun_slb_certificates", "服务器证书清单"),
    "acls": ("aliyun_slb_acls", "访问控制列表清单"),
}


def _record_aliyun_failure(task_type: str, error: Exception, params: dict, target_label: str) -> None:
    """链内任务失败补一条失败 Task（异常路径上不再投递）；记录失败本身只记日志。"""
    try:
        record_failed_task(task_type, task_type, str(error), params=params, target_label=target_label)
    except Exception:
        logger.exception("阿里云 SLB 失败任务记录失败")


def _handle_failure(exc: Exception, message: str, *args: Any, task_type: str, params: dict, target_label: str) -> dict | None:
    """外部连接缺失 / 失败只记一行 ERROR 并返回 failed；其它异常记 traceback 后由调用方上抛。"""
    _record_aliyun_failure(task_type, exc, params, target_label)
    if is_integration_error(exc):
        logger.error(message + "：%s", *args, exc)
        return {"status": "failed", "error": str(exc)}
    logger.exception(message, *args)
    return None


@shared_task(name=settings.ALIYUN_SLB_SYNC_TASK)
def sync_aliyun_slb(account=None, prune=False):
    """beat 周期 / manage.py 投递的阿里云 SLB 同步入口：只拆发，不在本任务里采集。

    逐账号投三个账号级无参数列表任务（实例 / 证书 / ACL）；监听清单与逐实例 / 逐组 / 逐监听
    详情在链内自行衔接。心跳口径：成功不建 core.Task，拆发失败（未配置 / broker 不可达）才补
    失败记录。
    """
    from ingest.services.slb_sync import resolve_accounts

    try:
        accounts = resolve_accounts(account)
        for acc in accounts:
            collect_aliyun_slb_instances.delay(acc["key"], prune)  # type: ignore[attr-defined]
            collect_aliyun_slb_certificates.delay(acc["key"], prune)  # type: ignore[attr-defined]
            collect_aliyun_slb_acls.delay(acc["key"], prune)  # type: ignore[attr-defined]
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 拆发失败: account=%s",
            account,
            task_type=settings.ALIYUN_SLB_SYNC_TASK_TYPE,
            params={"account": account or "", "prune": prune},
            target_label=f"阿里云SLB {account or '全部账号'}",
        )
        if failed is None:
            raise
        return failed

    logger.info("阿里云 SLB 拆发完成: %s 个账号（每账号 3 个列表任务）", len(accounts))
    return {"accounts": [acc["key"] for acc in accounts], "tasks": len(accounts) * 3}


@shared_task(name=settings.ALIYUN_SLB_INSTANCES_TASK)
def collect_aliyun_slb_instances(account: str, prune=False):
    """实例列表任务（账号级）：DescribeLoadBalancers 一次拉全落库（prune 限本账号）→
    投监听清单任务 + 逐实例投服务器组清单 / 默认后端 / 健康与规则任务。
    """
    from ingest.services.slb_sync import sync_instances

    try:
        result = sync_instances(account, prune=prune)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 实例列表采集失败: account=%s",
            account,
            task_type=settings.ALIYUN_SLB_INSTANCES_TASK_TYPE,
            params={"account": account, "prune": prune},
            target_label=f"阿里云SLB 实例列表 {account}",
        )
        if failed is None:
            raise
        return failed

    _trigger_soft_asset_sync()
    collect_aliyun_slb_listeners.delay(account, prune)  # type: ignore[attr-defined]
    for load_balancer_id in result["load_balancer_ids"]:
        collect_aliyun_slb_server_groups.delay(account, load_balancer_id)  # type: ignore[attr-defined]
        collect_aliyun_slb_instance_backends.delay(account, load_balancer_id)  # type: ignore[attr-defined]
        collect_aliyun_slb_instance_health_rules.delay(account, load_balancer_id)  # type: ignore[attr-defined]
    logger.info("阿里云 SLB 实例列表完成: account=%s 实例=%s", account, result["instances"])
    return {"account": account, **result}


@shared_task(name=settings.ALIYUN_SLB_LISTENERS_TASK)
def collect_aliyun_slb_listeners(account: str, prune=False):
    """监听清单任务（账号级、无参数）：DescribeLoadBalancerListeners 一次拉全 →
    按 LoadBalancerId 归到实例名下落库 → 逐监听投协议参数任务。
    """
    from ingest.services.slb_sync import sync_listeners

    try:
        result = sync_listeners(account)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 监听清单采集失败: account=%s",
            account,
            task_type=settings.ALIYUN_SLB_LISTENERS_TASK_TYPE,
            params={"account": account, "prune": prune},
            target_label=f"阿里云SLB 监听清单 {account}",
        )
        if failed is None:
            raise
        return failed

    if result["skipped"]:
        logger.warning("阿里云 SLB 监听清单有 %s 条因实例行未落库被跳过（下轮同步补齐）: account=%s", result["skipped"], account)

    # 监听身份行变化会影响软资产（VIP#port 汇流），刷新挂事务提交后
    _trigger_soft_asset_sync()
    # 只给已落库实例的监听投详情任务（实例缺失的等下轮清单补齐后再采）
    for load_balancer_id, port, protocol in result["listener_jobs"]:
        collect_aliyun_slb_listener_detail.delay(account, load_balancer_id, port, protocol)  # type: ignore[attr-defined]
    logger.info("阿里云 SLB 监听清单完成: account=%s stored=%s skipped=%s", account, result["stored"], result["skipped"])
    return {"account": account, "stored": result["stored"], "skipped": result["skipped"]}


@shared_task(name=settings.ALIYUN_SLB_SERVER_GROUPS_TASK)
def collect_aliyun_slb_server_groups(account: str, load_balancer_id: str):
    """服务器组清单任务（逐实例，需要 LoadBalancerId）：普通组 + 主备组两个列表接口 →
    组身份行落库 → 逐组投后端任务。
    """
    from ingest.services.slb_sync import sync_server_groups

    try:
        result = sync_server_groups(account, load_balancer_id)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 服务器组清单采集失败: account=%s 实例=%s",
            account,
            load_balancer_id,
            task_type=settings.ALIYUN_SLB_SERVER_GROUPS_TASK_TYPE,
            params={"account": account, "load_balancer_id": load_balancer_id},
            target_label=f"阿里云SLB 服务器组清单 {load_balancer_id}",
        )
        if failed is None:
            raise
        return failed

    for group_id, group_type in result["groups"]:
        collect_aliyun_slb_group_detail.delay(account, load_balancer_id, group_id, group_type)  # type: ignore[attr-defined]
    logger.info("阿里云 SLB 服务器组清单完成: %s 组=%s", load_balancer_id, result["server_groups"])
    return {"account": account, "load_balancer_id": load_balancer_id, "server_groups": result["server_groups"]}


@shared_task(name=settings.ALIYUN_SLB_GROUP_DETAIL_TASK)
def collect_aliyun_slb_group_detail(account: str, load_balancer_id: str, server_group_id: str, group_type: str):
    """组后端任务（逐服务器组，需要组 ID）：组属性接口 → 后端成员先删后建。"""
    from ingest.services.slb_sync import sync_group_backends

    try:
        result = sync_group_backends(account, group_type, server_group_id)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 组后端采集失败: 组=%s (%s)",
            server_group_id,
            group_type,
            task_type=settings.ALIYUN_SLB_GROUP_DETAIL_TASK_TYPE,
            params={"account": account, "load_balancer_id": load_balancer_id, "server_group_id": server_group_id, "group_type": group_type},
            target_label=f"阿里云SLB 组后端 {server_group_id}",
        )
        if failed is None:
            raise
        return failed

    logger.info("阿里云 SLB 组后端完成: %s 后端=%s", server_group_id, result["backends"])
    return {"account": account, "server_group_id": server_group_id, "backends": result["backends"]}


@shared_task(name=settings.ALIYUN_SLB_INSTANCE_BACKENDS_TASK)
def collect_aliyun_slb_instance_backends(account: str, load_balancer_id: str):
    """实例默认后端任务（逐实例，需要 LoadBalancerId）：DescribeLoadBalancerAttribute 的
    ``BackendServers``（没挂组的监听直接打这组成员）→ 先删后建。
    """
    from ingest.services.slb_sync import sync_instance_backends

    try:
        result = sync_instance_backends(account, load_balancer_id)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 实例默认后端采集失败: account=%s 实例=%s",
            account,
            load_balancer_id,
            task_type=settings.ALIYUN_SLB_INSTANCE_BACKENDS_TASK_TYPE,
            params={"account": account, "load_balancer_id": load_balancer_id},
            target_label=f"阿里云SLB 实例默认后端 {load_balancer_id}",
        )
        if failed is None:
            raise
        return failed

    logger.info("阿里云 SLB 实例默认后端完成: %s 后端=%s", load_balancer_id, result["default_backends"])
    return {"account": account, "load_balancer_id": load_balancer_id, "default_backends": result["default_backends"]}


@shared_task(name=settings.ALIYUN_SLB_INSTANCE_HEALTH_RULES_TASK)
def collect_aliyun_slb_instance_health_rules(account: str, load_balancer_id: str):
    """实例运行态任务（逐实例，需要 LoadBalancerId）：后端健康状态 + 七层转发规则。

    健康状态按「后端标识:后端端口」更新**已存在的**后端行（后端行由逐组任务先删后建，
    本任务先到时匹配不到的记录丢弃，下轮同步补齐）；规则先删后建。运行态不影响软资产，
    不触发刷新。
    """
    from ingest.services.slb_sync import sync_instance_health_rules

    try:
        result = sync_instance_health_rules(account, load_balancer_id)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 实例健康与规则采集失败: account=%s 实例=%s",
            account,
            load_balancer_id,
            task_type=settings.ALIYUN_SLB_INSTANCE_HEALTH_RULES_TASK_TYPE,
            params={"account": account, "load_balancer_id": load_balancer_id},
            target_label=f"阿里云SLB 健康与规则 {load_balancer_id}",
        )
        if failed is None:
            raise
        return failed

    logger.info("阿里云 SLB 实例健康与规则完成: %s 健康匹配=%s 规则=%s", load_balancer_id, result["health_matched"], result["rules"])
    return {"account": account, "load_balancer_id": load_balancer_id, **result}


@shared_task(name=settings.ALIYUN_SLB_LISTENER_DETAIL_TASK)
def collect_aliyun_slb_listener_detail(account: str, load_balancer_id: str, port: str, protocol: str):
    """监听详情任务（逐监听，需要实例 + 端口）：属性接口 → 更新监听行与协议参数。

    监听行不存在（实例被并发重建 / 清单任务未跑）只记日志跳过；协议参数不影响软资产，不触发刷新。
    """
    from ingest.services.slb_sync import sync_listener_detail

    try:
        result = sync_listener_detail(account, load_balancer_id, port, protocol)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB 监听详情采集失败: %s %s:%s",
            load_balancer_id,
            protocol,
            port,
            task_type=settings.ALIYUN_SLB_LISTENER_DETAIL_TASK_TYPE,
            params={"account": account, "load_balancer_id": load_balancer_id, "port": port, "protocol": protocol},
            target_label=f"阿里云SLB 监听详情 {load_balancer_id} {protocol}:{port}",
        )
        if failed is None:
            raise
        return failed

    return {"account": account, "load_balancer_id": load_balancer_id, "listener": f"{protocol}:{port}", **result}


@shared_task(name=settings.ALIYUN_SLB_CERTIFICATES_TASK)
def collect_aliyun_slb_certificates(account: str, prune=False):
    """服务器证书清单任务（账号级修饰对象）。"""
    return _profiles_task("certificates", account, prune)


@shared_task(name=settings.ALIYUN_SLB_ACLS_TASK)
def collect_aliyun_slb_acls(account: str, prune=False):
    """访问控制列表清单任务（账号级修饰对象）。"""
    return _profiles_task("acls", account, prune)


def _profiles_task(kind: str, account: str, prune=False) -> dict:
    """证书 / ACL 两类清单任务的共同壳：调业务步骤，失败按任务口径补失败记录。"""
    from ingest.services.slb_sync import sync_profiles

    task_type, label = _PROFILE_TASK_SPECS[kind]

    try:
        result = sync_profiles(kind, account, prune=prune)
    except Exception as exc:
        failed = _handle_failure(
            exc,
            "阿里云 SLB %s 采集失败: account=%s",
            label,
            account,
            task_type=task_type,
            params={"account": account, "prune": prune},
            target_label=f"阿里云SLB {label} {account}",
        )
        if failed is None:
            raise
        return failed

    logger.info("阿里云 SLB %s 完成: account=%s 对象=%s", label, account, result[kind])
    return {"account": account, **result}


def _trigger_soft_asset_sync() -> None:
    """配置行变化后的软资产刷新（事务提交后全量归并）；dry-run 的回滚事务里不会触发。"""
    from configs.refresh import request_soft_asset_sync

    request_soft_asset_sync("sync_aliyun_slb")
