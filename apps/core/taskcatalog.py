"""周期任务目录清单：beat 调度条目与链内任务的运维台账唯一定义处。

播种命令 ``seed periodic`` 按这份清单 get_or_create django_celery_beat 的
``PeriodicTask``（只在缺失时给周期，之后以 DB 为准，不覆盖页面改过的间隔与开关），
并 upsert 目录行；admin 的「周期任务目录」按 group 聚合展示。settings 不再存
``CELERY_BEAT_SCHEDULE`` 种子——调度完全由数据库管理。设计见 handbook/deploy.md。
"""

from dataclasses import dataclass, field

from django.conf import settings

GROUP_CHOICES = (
    ("dashboard", "大屏供数"),
    ("inspection", "巡检"),
    ("integration", "外部探活"),
    ("cloud", "云资源同步"),
    ("assets", "资产分析"),
)
KIND_CHOICES = (
    ("beat", "周期调度"),
    ("chain", "链内触发"),
)


@dataclass(frozen=True)
class CatalogEntry:
    """一个目录条目：beat 型带调度规格，chain 型仅做台账展示（不可开关）。

    ``name`` 是目录标识：beat 型等于调度条目名（改名等于换调度）；chain 型直接用
    Celery 任务全名。``interval_seconds`` / ``crontab`` 二选一，只在首次播种时生效。
    """

    name: str
    task: str
    display_name: str
    group: str
    description: str = ""
    kind: str = "beat"
    interval_seconds: int | None = None
    crontab: dict[str, str] = field(default_factory=dict)
    args: tuple[str, ...] = ()


def entry_disabled(name: str) -> bool:
    """调度条目被禁用（``PeriodicTask.enabled=False``）时返回 True；条目缺失不视为禁用。

    beat 启动钩子的补投 / 立即执行据此跳过，与周期调度遵守同一开关；排障用 ``--force`` 绕过。
    """
    from django_celery_beat.models import PeriodicTask

    row = PeriodicTask.objects.filter(name=name).first()
    return row is not None and not row.enabled


def entries() -> list[CatalogEntry]:
    """当前代码定义的全部目录条目（周期取 settings 旋钮，调用时求值）。"""
    return [
        CatalogEntry(
            name="dashboard-collect-zabbix",
            task=settings.DASHBOARD_COLLECT_TASK,
            display_name="大屏采集（Zabbix 设备状态）",
            group="dashboard",
            description="采集设备 CPU / 内存等指标，投递大屏写库任务",
            interval_seconds=settings.DASHBOARD_COLLECT_SECONDS,
            args=("zabbix",),
        ),
        CatalogEntry(
            name="dashboard-collect-autotask",
            task=settings.DASHBOARD_COLLECT_TASK,
            display_name="大屏采集（工单）",
            group="dashboard",
            description="采集 Autotask 工单，投递大屏写库任务",
            interval_seconds=settings.DASHBOARD_AUTOTASK_SECONDS,
            args=("autotask",),
        ),
        CatalogEntry(
            name="dashboard-link-cache",
            task=settings.DASHBOARD_LINK_CACHE_TASK,
            display_name="大屏链路带宽缓存",
            group="dashboard",
            description="Zabbix 直取链路带宽写 Redis（dashboard:link:series），不落库",
            interval_seconds=settings.DASHBOARD_LINK_REFRESH_SECONDS,
        ),
        CatalogEntry(
            name=settings.DASHBOARD_WRITE_TASK,
            task=settings.DASHBOARD_WRITE_TASK,
            display_name="大屏写库",
            group="dashboard",
            kind="chain",
            description="由大屏采集任务触发（无独立调度），唯一写库入口；要停就停采集侧",
        ),
        CatalogEntry(
            name="integration-health",
            task=settings.INTEGRATION_PROBE_TASK,
            display_name="外部连接探活",
            group="integration",
            description="周期探活外部连接，结果落 core.IntegrationHealth",
            interval_seconds=settings.INTEGRATION_PROBE_SECONDS,
        ),
        CatalogEntry(
            name="inspection-tick",
            task=settings.INSPECTION_TICK_TASK,
            display_name="巡检调度 tick",
            group="inspection",
            description="每分钟检查 DB 巡检配置并到点投递；具体巡检项由巡检配置页控制",
            crontab={"minute": "*"},
        ),
        CatalogEntry(
            name="inspection-prune",
            task=settings.INSPECTION_PRUNE_TASK,
            display_name="巡检日表滚存",
            group="inspection",
            description="按业务日期滚存巡检日表（INSPECTION_RETENTION_DAYS=0 时跳过）",
            crontab={"hour": settings.INSPECTION_PRUNE_HOUR, "minute": settings.INSPECTION_PRUNE_MINUTE},
        ),
        CatalogEntry(
            name="aliyun-slb-sync",
            task=settings.ALIYUN_SLB_SYNC_TASK,
            display_name="阿里云 SLB 同步",
            group="cloud",
            description="入口拆发：逐云逐账号投实例 / 监听 / 证书 / ACL 清单任务（无参数一次拉全），"
            "需要参数的再逐实例（组清单与默认后端）、逐组（后端）、逐监听（协议参数）采集，并刷新软资产",
            interval_seconds=settings.ALIYUN_SLB_SYNC_SECONDS,
        ),
        CatalogEntry(
            name="internet-soft-rebuild",
            task=settings.INTERNET_SOFT_REBUILD_TASK,
            display_name="软资产大表重建",
            group="assets",
            description="全量解析域名资产链路落 analysis.InternetSoftRow 快照，读接口只查库",
            interval_seconds=settings.INTERNET_SOFT_REBUILD_SECONDS,
        ),
        CatalogEntry(
            name="accessflow-prune",
            task=settings.ACCESS_FLOW_PRUNE_TASK,
            display_name="访问流空流回收",
            group="assets",
            description="每周清理 has_hit=False、无命中且过冷却期的旧访问流（分批纯 SQL 删除，不建 Task）",
            crontab={"day_of_week": "0", "hour": "3", "minute": "0"},
        ),
    ]
