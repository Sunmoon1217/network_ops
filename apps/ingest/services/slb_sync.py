"""阿里云 SLB 同步的业务步骤：采集 → 落库的组合函数，任务链与本进程全链共用。

（健康状态与转发规则的运行态步骤也在这里：``sync_instance_health_rules``。）

只做「调采集器 + 落库 + 返回统计」：不 import celery、不投递、异常直接上抛——投递拓扑与
失败记录口径（``record_failed_task``）在 ``ingest.tasks``。采集器按模块属性调用
（``slb.collect_*``），测试替换采集器实现才生效。步骤与任务拆分一一对应；
``run_sync`` 是本进程全链（``manage.py sync_aliyun slb --sync`` / ``--dry-run``）。
"""

from __future__ import annotations

from logging import getLogger

from django.db import transaction

from configs.models import AliyunLbListener, AliyunLoadBalancer
from configs.refresh import request_soft_asset_sync
from configs.services import cloud_lb
from core.integrations.errors import IntegrationConnectionError
from ingest.collectors.aliyun import slb
from netops.observability import collect_stage, collect_stage_log

logger = getLogger(__name__)

#: 修饰对象 kind → ``AliyunProfile.profile_type``
PROFILE_KINDS = {"certificates": "server_certificate", "acls": "acl"}


def _profile_count(result: dict) -> dict:
    """修饰对象清单完成计数：结果键按 ``kind`` 区分（certificates / acls）。"""
    return {"objects": next((result[key] for key in PROFILE_KINDS if key in result), 0)}


def _account_resource_set(account: str) -> str:
    """账号配置里的资源集名；账号配置缺失 / 解析失败回落空串（按生产环境），不中断同步。"""
    from core.integrations.config import resolve_aliyun_account

    try:
        return str(resolve_aliyun_account(account).get("resource_set") or "")
    except Exception:
        logger.warning("阿里云账号 %s 配置解析失败，实例按默认生产环境落库", account, exc_info=True)
        return ""


def resolve_accounts(account: str | None) -> list[dict]:
    """要采集的账号集合：``account`` 给复合键（云/账号）或云名则解析单个，缺省取全部可用账号。"""
    from core.integrations.config import load_aliyun_accounts, resolve_aliyun_account

    if account:
        return [resolve_aliyun_account(account)]
    accounts = load_aliyun_accounts()
    if not accounts:
        raise IntegrationConnectionError("阿里云没有可用账号：一朵云（system=aliyun 实例行）下至少要有一条启用且 AK/SK 齐全的凭证")
    return accounts


@collect_stage_log("阿里云 SLB 实例清单", ctx=("account",), summary=lambda result: {"instances": result["instances"]})
def sync_instances(account: str, prune: bool = False) -> dict:
    """实例清单采集落库（prune 限本账号本轮地域）。

    Returns:
        ``instances`` 数量、``load_balancer_ids``（续投逐实例任务用）与增删改统计。
    """
    from assets.services.environment import environment_for_resource_set

    items = slb.collect_instances(account)
    resource_set = _account_resource_set(account)
    stats = cloud_lb.apply_aliyun_instances(
        items,
        account=account,
        resource_set=resource_set,
        environment=environment_for_resource_set(resource_set),
        prune=prune,
    )
    return {"instances": len(items), "load_balancer_ids": [item["load_balancer_id"] for item in items], **stats.as_dict()}


@collect_stage_log("阿里云 SLB 修饰对象清单", ctx=("account", "kind"), summary=_profile_count)
def sync_profiles(kind: str, account: str, prune: bool = False) -> dict:
    """账号级修饰对象（证书 / ACL）采集落库，按 (账号, 类型) upsert 与 prune。

    Args:
        kind: ``PROFILE_KINDS`` 的键（``certificates`` / ``acls``）。
        account: 阿里云账号实例名。
        prune: 是否删除本轮未采到的存量行。
    """
    collector = {"certificates": slb.collect_certificates, "acls": slb.collect_acls}[kind]
    items = collector(account)
    stats = cloud_lb.apply_aliyun_profiles(items, account=account, profile_type=PROFILE_KINDS[kind], prune=prune)
    return {kind: len(items), **stats.as_dict()}


@collect_stage_log("阿里云 SLB 监听清单", ctx=("account",), summary=lambda result: {"stored": result["stored"], "skipped": result["skipped"]})
def sync_listeners(account: str) -> dict:
    """监听清单采集落库（身份行挂在实例行上，按 ``LoadBalancerId`` 归属）。

    Returns:
        ``stored`` / ``skipped`` 计数与 ``listener_jobs``——需要投详情任务的
        (load_balancer_id, port, protocol) 清单，只含实例行已落库的监听（实例缺失的
        下轮清单补齐后再采）。
    """
    items = slb.collect_listeners(account)
    written = cloud_lb.apply_aliyun_listeners(items, account=account)
    existing = set(AliyunLoadBalancer.objects.filter(account=account, load_balancer_id__in={item["load_balancer_id"] for item in items}).values_list("load_balancer_id", flat=True))
    jobs = [(item["load_balancer_id"], item["port"], item["protocol"]) for item in items if item["load_balancer_id"] in existing]
    return {**written, "listener_jobs": jobs}


@collect_stage_log("阿里云 SLB 服务器组清单", ctx=("account", "load_balancer_id"), summary=lambda result: {"server_groups": result["server_groups"]})
def sync_server_groups(account: str, load_balancer_id: str) -> dict:
    """单实例的服务器组清单采集落库（先删后建，只落身份行；后端由逐组任务写）。

    Returns:
        ``server_groups`` 数量与 ``groups``——(server_group_id, group_type) 清单，
        续投逐组任务用。
    """
    groups = slb.collect_server_groups(account, load_balancer_id)
    written = cloud_lb.apply_aliyun_server_groups(load_balancer_id, groups)
    return {"server_groups": written, "groups": [(group["server_group_id"], group["group_type"]) for group in groups]}


@collect_stage_log("阿里云 SLB 组后端", ctx=("account", "group_type", "group_id"), summary=lambda result: {"backends": result["backends"]})
def sync_group_backends(account: str, group_type: str, group_id: str) -> dict:
    """单服务器组的后端成员采集落库（先删后建；组不存在抛 ``DoesNotExist``）。"""
    backends = slb.collect_group_backends(account, group_type, group_id)
    written = cloud_lb.apply_aliyun_group_backends(group_id, backends)
    return {"backends": written}


@collect_stage_log("阿里云 SLB 实例默认后端", ctx=("account", "load_balancer_id"), summary=lambda result: {"default_backends": result["default_backends"]})
def sync_instance_backends(account: str, load_balancer_id: str) -> dict:
    """单实例的默认后端采集落库（``DescribeLoadBalancerAttribute`` 的 ``BackendServers``）。"""
    backends = slb.collect_instance_backends(account, load_balancer_id)
    written = cloud_lb.apply_aliyun_instance_backends(load_balancer_id, backends)
    return {"default_backends": written}


@collect_stage_log("阿里云 SLB 实例健康与规则", ctx=("account", "load_balancer_id"), summary=lambda result: {"health_matched": result["health_matched"], "rules": result["rules"]})
def sync_instance_health_rules(account: str, load_balancer_id: str) -> dict:
    """单实例的运行态（后端健康状态 + 七层转发规则）采集落库：监听清单从库里读。

    健康状态按「后端标识:后端端口」更新**已存在的**后端行（后端行由逐组任务写，本步骤
    先到时匹配不到的记录丢弃，下轮同步补齐）；规则先删后建，只存目标组 ID。
    """
    from configs.services.cloud_lb import apply_aliyun_instance_health_rules

    listeners = list(AliyunLbListener.objects.filter(load_balancer__load_balancer_id=load_balancer_id).values("port", "protocol"))
    detail = slb.collect_instance_health_rules(account, load_balancer_id, listeners)
    return apply_aliyun_instance_health_rules(load_balancer_id, detail["backend_health"], detail["rules"])


@collect_stage_log("阿里云 SLB 监听详情", ctx=("account", "load_balancer_id", "port", "protocol"), summary=lambda result: {"applied": result["applied"]})
def sync_listener_detail(account: str, load_balancer_id: str, port: str, protocol: str) -> dict:
    """单监听详情采集落库（监听行更新 + 协议参数 upsert）。

    详情为空（未知协议 / 接口失败）或监听行不存在（实例被并发重建 / 清单任务未跑）时
    只记日志、返回 ``applied=False``；协议参数不影响软资产，不触发刷新。
    """
    detail = slb.collect_listener_detail(account, load_balancer_id, port, protocol)
    if not detail:
        logger.warning("阿里云 SLB 监听详情为空（未知协议或采集失败）: %s %s:%s", load_balancer_id, protocol, port)
        return {"applied": False}
    applied = cloud_lb.apply_aliyun_listener_detail(load_balancer_id, port, protocol, detail)
    if not applied:
        logger.info("阿里云 SLB 监听行不存在，跳过详情落库: %s %s:%s", load_balancer_id, protocol, port)
    return {"applied": applied}


def run_sync(account: str | None = None, prune: bool = False, dry_run: bool = False) -> dict:
    """全链同步：逐账号顺序执行全部步骤，与拆分任务链共用同一批 ``sync_*`` 函数。

    ``manage.py sync_aliyun slb --sync`` / ``--dry-run`` 用。

    ``dry_run`` 整体事务回滚（软资产刷新挂在事务提交后，回滚不会触发）；``account`` 语义同入口任务。
    """
    totals: dict[str, int] = {"accounts": 0, "instances": 0, "created": 0, "updated": 0, "deleted": 0, "listeners": 0, "server_groups": 0, "backends": 0, "default_backends": 0}
    with collect_stage("阿里云 SLB 全链同步", account=account or "全部", prune=prune, dry_run=dry_run) as sync_stage:
        with transaction.atomic():
            accounts = resolve_accounts(account)
            totals["accounts"] = len(accounts)
            for acc in accounts:
                key = acc["key"]
                with collect_stage("阿里云 SLB 账号同步", account=key) as account_stage:
                    instances = sync_instances(key, prune=prune)
                    totals["instances"] += instances["instances"]
                    for name in ("created", "updated", "deleted"):
                        totals[name] += instances[name]
                    for kind in PROFILE_KINDS:
                        sync_profiles(kind, key, prune=prune)

                    listeners = sync_listeners(key)
                    totals["listeners"] += listeners["stored"]

                    for load_balancer_id in instances["load_balancer_ids"]:
                        groups = sync_server_groups(key, load_balancer_id)
                        totals["server_groups"] += groups["server_groups"]
                        for group_id, group_type in groups["groups"]:
                            totals["backends"] += sync_group_backends(key, group_type, group_id)["backends"]
                        totals["default_backends"] += sync_instance_backends(key, load_balancer_id)["default_backends"]
                        sync_instance_health_rules(key, load_balancer_id)

                    for load_balancer_id, port, protocol in listeners["listener_jobs"]:
                        sync_listener_detail(key, load_balancer_id, port, protocol)
                    account_stage.ok += 1

            if dry_run:
                transaction.set_rollback(True)
            else:
                request_soft_asset_sync("sync_aliyun_slb")

        sync_stage.extra.update({"accounts": totals["accounts"], "instances": totals["instances"], "listeners": totals["listeners"]})
        if dry_run:
            return {"accounts": totals["accounts"], "instances": totals["instances"], "listeners": totals["listeners"], "dry_run": True}
        return totals
