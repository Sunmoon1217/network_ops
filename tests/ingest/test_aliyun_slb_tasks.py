"""阿里云 SLB 任务拓扑：编排只投递、清单层扇出、详情层不抛异常、收尾统一刷软资产。

外部接口与落库都在这一层被换掉——采集与落库各自的形状由
tests/ingest/test_aliyun_slb_collector.py 与 tests/configs/test_cloud_lb.py 覆盖。
"""

from types import SimpleNamespace

import pytest
from django.conf import settings

from configs.models import AliyunLbListener, AliyunLbRule, AliyunLoadBalancer, AliyunProfile, AliyunProtocol
from configs.services import cloud_lb
from configs.services.cloud_lb import CloudLbStats
from core.models import Task
from ingest import tasks as ingest_tasks
from ingest.collectors.aliyun import slb as slb_collector

pytestmark = pytest.mark.django_db

INSTANCES = [
    {"load_balancer_id": "lb-1", "load_balancer_name": "one", "address": "1.2.3.4"},
    {"load_balancer_id": "lb-2", "load_balancer_name": "two", "address": "5.6.7.8"},
]
LISTENERS = [{"load_balancer_id": "lb-1", "port": "443", "protocol": "HTTPS"}]
DETAIL = {
    "listeners": [{"port": "443", "protocol": "HTTPS", "server_group_id": "rsp-1", "scheduler": "wrr"}],
    "server_groups": [
        {"server_group_id": "rsp-1", "name": "web-group", "group_type": "vserver", "backends": [{"server_id": "i-1", "address": "10.0.0.1", "port": "8080", "weight": 100}]}
    ],
    "backend_health": {"i-1:8080": "normal"},
    "rules": [{"rule_id": "rule-1", "listener_port": "443", "listener_protocol": "https", "server_group_id": "rsp-1"}],
}


def _stub_delay(monkeypatch, task, name: str, sink: list) -> None:
    """把任务的 ``delay`` 换成记录调用、返回假 AsyncResult 的桩。"""

    def delay(*args, **kwargs):
        sink.append((name, args, kwargs))
        return SimpleNamespace(id=f"{name}-id")

    monkeypatch.setattr(task, "delay", delay)


def _forbidden(name: str):
    def boom(*args, **kwargs):
        raise AssertionError(f"{name} 不该在本任务里被调用")

    return boom


def _fake_chord(sink: list):
    """记录 header 与 body 的假 chord：扇出拓扑要可断言，但不真的连 broker。"""

    class FakeChord:
        def __init__(self, header):
            self.header = list(header)

        def apply_async(self, body=None, **kwargs):
            sink.append((self.header, body))

    return FakeChord


def _failures(stage: str = "") -> list[Task]:
    qs = Task.objects.filter(task_type=settings.ALIYUN_SLB_TASK_TYPE)
    if stage:
        qs = qs.filter(stages__stage_type=stage)
    return list(qs)


# ── 编排入口 ─────────────────────────────────────────────────────────


def test_orchestrator_only_posts_inventory_layer(monkeypatch):
    """编排任务只投清单层三个任务：自己不碰外部接口，也不建 core.Task。"""
    posted: list = []
    _stub_delay(monkeypatch, ingest_tasks.sync_aliyun_slb_acls, "acls", posted)
    _stub_delay(monkeypatch, ingest_tasks.sync_aliyun_slb_certificates, "certificates", posted)
    _stub_delay(monkeypatch, ingest_tasks.sync_aliyun_slb_inventory, "inventory", posted)
    for name in ("collect_load_balancers", "collect_listeners", "collect_acls", "collect_server_certificates", "collect_instance_detail"):
        monkeypatch.setattr(slb_collector, name, _forbidden(name))

    result = ingest_tasks.sync_aliyun_slb("test", True)

    assert posted == [("acls", ("test",), {}), ("certificates", ("test",), {}), ("inventory", ("test", True), {})]
    assert result == {"inventory_task": "inventory-id"}
    assert not _failures()


def test_orchestrator_records_failure_when_dispatch_fails(monkeypatch):
    """broker 投不出去属于「同步没跑成」：按心跳口径补一条失败记录并抛出。"""
    posted: list = []
    _stub_delay(monkeypatch, ingest_tasks.sync_aliyun_slb_acls, "acls", posted)
    _stub_delay(monkeypatch, ingest_tasks.sync_aliyun_slb_certificates, "certificates", posted)

    def boom(*args, **kwargs):
        raise RuntimeError("broker 不可达")

    monkeypatch.setattr(ingest_tasks.sync_aliyun_slb_inventory, "delay", boom)

    with pytest.raises(RuntimeError, match="broker 不可达"):
        ingest_tasks.sync_aliyun_slb("test")

    failures = _failures("aliyun_slb_sync")
    assert len(failures) == 1
    assert failures[0].params["prune"] is False


# ── 清单层：落库 + 扇出 ───────────────────────────────────────────────


def test_inventory_applies_then_fans_out_per_instance(monkeypatch):
    """清单落库后按**本轮采集到的实例**扇出详情任务，收尾挂 finalize。"""
    monkeypatch.setattr(slb_collector, "collect_load_balancers", lambda account=None: INSTANCES)
    monkeypatch.setattr(slb_collector, "collect_listeners", lambda account=None: LISTENERS)
    applied: list = []
    monkeypatch.setattr(cloud_lb, "apply_aliyun_lb_inventory", lambda instances, listeners=None, *, prune=False: applied.append((instances, listeners, prune)) or CloudLbStats())
    chords: list = []
    monkeypatch.setattr("celery.chord", _fake_chord(chords))

    result = ingest_tasks.sync_aliyun_slb_inventory("test", True)

    assert applied == [(INSTANCES, LISTENERS, True)]
    assert result["dispatched"] == 2
    header, body = chords[0]
    assert [tuple(sig["args"]) for sig in header] == [("test", "lb-1"), ("test", "lb-2")]
    assert {sig["task"] for sig in header} == {settings.ALIYUN_SLB_DETAIL_TASK}
    assert body["task"] == settings.ALIYUN_SLB_FINALIZE_TASK


def test_inventory_does_not_fan_out_instances_it_did_not_collect(monkeypatch):
    """表里可能装着别的账号 / 地域的实例：扇出只用本轮清单里的 ID。"""
    cloud_lb.apply_aliyun_lb_inventory([{"load_balancer_id": "lb-other", "load_balancer_name": "别人的实例"}])
    monkeypatch.setattr(slb_collector, "collect_load_balancers", lambda account=None: INSTANCES[:1])
    monkeypatch.setattr(slb_collector, "collect_listeners", lambda account=None: [])
    chords: list = []
    monkeypatch.setattr("celery.chord", _fake_chord(chords))

    ingest_tasks.sync_aliyun_slb_inventory("test")

    assert [tuple(sig["args"]) for sig in chords[0][0]] == [("test", "lb-1")]
    assert AliyunLoadBalancer.objects.filter(load_balancer_id="lb-other").exists()  # 没带 prune 就不该删


def test_inventory_without_instances_finalizes_directly(monkeypatch):
    """一个实例都没有：不建 chord，直接收尾刷一次软资产。"""
    monkeypatch.setattr(slb_collector, "collect_load_balancers", lambda account=None: [])
    monkeypatch.setattr(slb_collector, "collect_listeners", lambda account=None: [])
    chords: list = []
    monkeypatch.setattr("celery.chord", _fake_chord(chords))
    posted: list = []
    _stub_delay(monkeypatch, ingest_tasks.finalize_aliyun_slb, "finalize", posted)

    result = ingest_tasks.sync_aliyun_slb_inventory()

    assert chords == []
    assert posted == [("finalize", ([],), {})]
    assert result["dispatched"] == 0


def test_inventory_records_failure_when_collect_fails(monkeypatch):
    monkeypatch.setattr(slb_collector, "collect_load_balancers", _raise_cloud_error)

    with pytest.raises(RuntimeError, match="云不可达"):
        ingest_tasks.sync_aliyun_slb_inventory("test", True)

    failures = _failures("aliyun_slb_inventory")
    assert len(failures) == 1
    assert failures[0].params == {"account": "test", "prune": True}


def _raise_cloud_error(*args, **kwargs):
    raise RuntimeError("云不可达")


# ── 详情层 ───────────────────────────────────────────────────────────


def test_detail_task_applies_and_reports_counts(monkeypatch):
    monkeypatch.setattr(slb_collector, "collect_instance_detail", lambda *args, **kwargs: DETAIL)
    applied: list = []
    monkeypatch.setattr(cloud_lb, "apply_aliyun_slb_detail", lambda load_balancer_id, detail: applied.append((load_balancer_id, detail)))

    result = ingest_tasks.sync_aliyun_slb_detail("test", "lb-1")

    assert applied == [("lb-1", DETAIL)]
    assert result == {"load_balancer_id": "lb-1", "ok": True, "listeners": 1, "server_groups": 1, "rules": 1}
    assert not _failures()


def test_detail_task_swallows_failure_and_records_it(monkeypatch):
    """chord 的子任务抛异常会让收尾整体不执行：失败只记日志 + 失败记录，返回 ok=False。"""
    monkeypatch.setattr(slb_collector, "collect_instance_detail", _raise_cloud_error)

    result = ingest_tasks.sync_aliyun_slb_detail("test", "lb-1")

    assert result == {"load_balancer_id": "lb-1", "ok": False, "error": "云不可达"}
    failures = _failures("aliyun_slb_detail")
    assert len(failures) == 1
    assert failures[0].params["load_balancer_id"] == "lb-1"


# ── 收尾 ─────────────────────────────────────────────────────────────


def test_finalize_refreshes_soft_assets_once(monkeypatch):
    """详情任务各自不刷软资产（全量归并），收尾统一刷一次。"""
    reasons: list = []
    monkeypatch.setattr("configs.refresh.request_soft_asset_sync", lambda reason="": reasons.append(reason))

    summary = ingest_tasks.finalize_aliyun_slb([{"load_balancer_id": "lb-1", "ok": True}, {"load_balancer_id": "lb-2", "ok": False, "error": "云不可达"}])

    assert reasons == ["sync_aliyun_slb"]
    assert summary == {"total": 2, "failed": 1}
    # 部分失败已经在各自任务里记过，收尾不再重复记
    assert not _failures()


def test_finalize_records_aggregate_failure_when_every_detail_failed(monkeypatch):
    monkeypatch.setattr("configs.refresh.request_soft_asset_sync", lambda reason="": None)

    summary = ingest_tasks.finalize_aliyun_slb([{"load_balancer_id": "lb-1", "ok": False, "error": "云不可达"}, {"load_balancer_id": "lb-2", "ok": False, "error": "云超时"}])

    assert summary == {"total": 2, "failed": 2}
    failures = _failures("aliyun_slb_detail")
    assert len(failures) == 1
    assert "全部 2 个实例" in failures[0].error_message


# ── 本进程串行（manage.py --sync / --dry-run）────────────────────────


def _stub_collectors(monkeypatch) -> None:
    """把五个采集入口都换成固定产出，只留下库与事务行为可验证。"""
    monkeypatch.setattr(slb_collector, "collect_load_balancers", lambda account=None: INSTANCES[:1])
    monkeypatch.setattr(slb_collector, "collect_listeners", lambda account=None: LISTENERS)
    monkeypatch.setattr(slb_collector, "collect_instance_detail", lambda account=None, load_balancer_id="", listeners=None: DETAIL)
    monkeypatch.setattr(
        slb_collector, "collect_acls", lambda account=None: [{"profile_id": "acl-1", "name": "white-list", "profile_type": "acl", "payload": {"entries": ["1.1.1.1/32"]}}]
    )
    monkeypatch.setattr(slb_collector, "collect_server_certificates", lambda account=None: [])


def test_inline_sync_writes_everything_and_refreshes_once(monkeypatch):
    _stub_collectors(monkeypatch)
    reasons: list = []
    monkeypatch.setattr("configs.refresh.request_soft_asset_sync", lambda reason="": reasons.append(reason))

    stats = ingest_tasks.run_aliyun_slb_sync()

    assert stats == {"instances": 1, "created": 1, "updated": 0, "deleted": 0}
    assert reasons == ["sync_aliyun_slb"]
    # 清单层写身份行，详情层补协议参数与关联组名
    listener = AliyunLbListener.objects.get()
    assert (listener.port, listener.server_group_id, listener.server_group_name) == ("443", "rsp-1", "web-group")
    assert AliyunProtocol.objects.get().scheduler == "wrr"
    assert AliyunLbRule.objects.count() == 1
    assert AliyunProfile.objects.count() == 1


def test_inline_dry_run_rolls_back_and_refreshes_nothing(monkeypatch):
    """试算：事务回滚、不刷软资产、也不投递任何子任务。"""
    _stub_collectors(monkeypatch)
    reasons: list = []
    monkeypatch.setattr("configs.refresh.request_soft_asset_sync", lambda reason="": reasons.append(reason))
    for task in (ingest_tasks.sync_aliyun_slb_acls, ingest_tasks.sync_aliyun_slb_certificates, ingest_tasks.sync_aliyun_slb_inventory, ingest_tasks.finalize_aliyun_slb):
        monkeypatch.setattr(task, "delay", _forbidden("delay"))

    stats = ingest_tasks.run_aliyun_slb_sync(dry_run=True)

    assert stats == {"instances": 1, "dry_run": True}
    assert reasons == []
    assert not AliyunLoadBalancer.objects.exists()
    assert not AliyunProfile.objects.exists()
