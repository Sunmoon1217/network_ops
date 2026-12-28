"""beat 调度播种清单对账：大屏三条链都必须由内置 beat 投递（不再依赖仓库外调度）。

settings 不再存 ``CELERY_BEAT_SCHEDULE``；调度条目清单在 ``core.taskcatalog``，由
``seed periodic`` 播种进 DB（只在缺失时创建，之后以 DB 为准）。这里对账：
条目指向的任务确实存在（任务名以装饰器 ``name=`` 为准）、周期为正、autotask 不比
zabbix 更快。
"""

from django.conf import settings

from analysis import tasks as analysis_tasks
from core.taskcatalog import GROUP_CHOICES, KIND_CHOICES, entries
from ingest import tasks as ingest_tasks


def _beat_entries():
    return {e.name: e for e in entries() if e.kind == "beat"}


def test_beat_manifest_covers_dashboard_chains():
    beat = _beat_entries()
    assert beat["dashboard-link-cache"].task == settings.DASHBOARD_LINK_CACHE_TASK
    assert beat["dashboard-link-cache"].task == getattr(ingest_tasks.refresh_link_cache_task, "name")
    assert beat["dashboard-collect-zabbix"].task == settings.DASHBOARD_COLLECT_TASK
    assert beat["dashboard-collect-zabbix"].task == getattr(ingest_tasks.collect_dashboard, "name")
    assert beat["dashboard-collect-autotask"].task == settings.DASHBOARD_COLLECT_TASK


def test_beat_manifest_passes_source_args():
    """collect_dashboard 靠 source 区分数据源；漏 args 会在任务里抛 TypeError。"""
    beat = _beat_entries()
    assert beat["dashboard-collect-zabbix"].args == ("zabbix",)
    assert beat["dashboard-collect-autotask"].args == ("autotask",)


def test_beat_manifest_periods_are_positive():
    """区间型条目周期必须 > 0（0 等于每轮重投）；crontab 型由表达式自身保证。"""
    for name, entry in _beat_entries().items():
        if entry.interval_seconds is not None:
            assert entry.interval_seconds > 0, f"{name} 的周期必须 > 0"


def test_beat_manifest_covers_inspection_chains():
    """巡检 tick（每分钟判断 DB 配置）与滚存清理由内置 beat 投递，任务名与 settings 一致。"""
    beat = _beat_entries()
    assert beat["inspection-tick"].task == settings.INSPECTION_TICK_TASK
    assert beat["inspection-tick"].task == getattr(ingest_tasks.inspection_tick, "name")
    assert beat["inspection-tick"].crontab == {"minute": "*"}
    assert beat["inspection-prune"].task == settings.INSPECTION_PRUNE_TASK
    assert beat["inspection-prune"].crontab["hour"] == settings.INSPECTION_PRUNE_HOUR
    assert beat["inspection-prune"].crontab["minute"] == settings.INSPECTION_PRUNE_MINUTE


def test_beat_manifest_covers_aliyun_slb_sync():
    """阿里云 SLB 同步由内置 beat 投递，任务名与 settings / ingest.tasks 一致。"""
    beat = _beat_entries()
    assert beat["aliyun-slb-sync"].task == settings.ALIYUN_SLB_SYNC_TASK
    assert beat["aliyun-slb-sync"].task == getattr(ingest_tasks.sync_aliyun_slb, "name")
    assert beat["aliyun-slb-sync"].interval_seconds > 0


def test_beat_manifest_covers_internet_soft_rebuild():
    """软资产大表重建由内置 beat 投递，任务名与 settings / analysis.tasks 一致。"""
    beat = _beat_entries()
    assert beat["internet-soft-rebuild"].task == settings.INTERNET_SOFT_REBUILD_TASK
    assert beat["internet-soft-rebuild"].task == getattr(analysis_tasks.refresh_internet_soft, "name")
    assert beat["internet-soft-rebuild"].interval_seconds > 0


def test_beat_manifest_covers_accessflow_prune():
    """访问流空流回收由内置 beat 每周投递，任务名与 settings / analysis.tasks 一致。"""
    beat = _beat_entries()
    assert beat["accessflow-prune"].task == settings.ACCESS_FLOW_PRUNE_TASK
    assert beat["accessflow-prune"].task == getattr(analysis_tasks.prune_access_flows, "name")
    assert beat["accessflow-prune"].crontab["day_of_week"] == "0"


def test_autotask_period_not_faster_than_zabbix():
    """外部工单系统比 Zabbix 慢，默认周期不能比设备状态链更短。"""
    beat = _beat_entries()
    assert beat["dashboard-collect-autotask"].interval_seconds >= beat["dashboard-collect-zabbix"].interval_seconds


def test_catalog_entries_are_grouped_and_typed():
    """目录条目必须有合法分组与类型；beat 型调度规格二选一，chain 型不带调度。"""
    for entry in entries():
        assert entry.group in dict(GROUP_CHOICES), f"{entry.name} 的分组不合法"
        assert entry.kind in dict(KIND_CHOICES), f"{entry.name} 的类型不合法"
        if entry.kind == "beat":
            assert (entry.interval_seconds is not None) != bool(entry.crontab), f"{entry.name} 的调度规格必须二选一"
        else:
            assert entry.interval_seconds is None and not entry.crontab, f"{entry.name} 是链内任务，不应带调度规格"


def test_chain_write_task_is_catalogued():
    """大屏写库是链内任务：目录里可见（大屏分组完整），但不该有调度条目。"""
    chain = {e.name: e for e in entries() if e.kind == "chain"}
    entry = chain[settings.DASHBOARD_WRITE_TASK]
    assert entry.task == settings.DASHBOARD_WRITE_TASK
    assert entry.task == getattr(ingest_tasks.write_dashboard, "name")
    assert entry.group == "dashboard"
