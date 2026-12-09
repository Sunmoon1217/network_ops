"""任务工作流：投递、阶段推进、失败收尾、取消，以及批量导入的异步开关。"""

import pytest
from django.utils import timezone

from assets.models import Device, DeviceModel, Vendor
from configs.models import DeviceConfig, Vlan
from core.models import Stage, Task


def _switch(hostname: str) -> Device:
    """带型号的交换机：ParserFactory 按 vendor **名字**（H3C）找解析器。"""
    vendor, _ = Vendor.objects.get_or_create(name="H3C")
    model, _ = DeviceModel.objects.get_or_create(name=f"M-{hostname}", vendor=vendor)
    return Device.objects.create(hostname=hostname, device_type="switch", device_model=model)


# 阶段推进


@pytest.mark.django_db
def test_chain_from_parsing_to_storage_completes_task(eager_celery):
    """解析 → 存储 → 收尾：用一份真实 H3C 配置验证阶段推进与最终状态。

    采集阶段目前是占位实现（``tasks.py`` 里的 TODO，只会返回 ``# placeholder config``，
    解析出来是空 dict，存储阶段会以「无成功的解析阶段」拒绝），所以这里直接造一个成功的
    采集阶段，从解析阶段起跑——覆盖阶段推进与 storage 收尾这两段。
    """
    device = _switch("_t_wf_ok")
    task = Task.objects.create(
        task_type="collect_config",
        target_type="device",
        target_id=device.pk,
        target_label=device.hostname,
        status="running",
        started_at=timezone.now(),
    )
    # 用 update() 落状态：直接 create(status="success") 不经过阶段推进，这里要控制
    # 「已成功的采集阶段」这个前置条件，再显式投递 parsing。
    collection = Stage.objects.create(task=task, stage_type="collection")
    Stage.objects.filter(pk=collection.pk).update(
        status="success",
        output_data={"config": "sysname E2E\nvlan 10\nvlan 20\n"},
    )

    from core.tasks import dispatch

    dispatch(task, "parsing")

    task.refresh_from_db()
    assert task.status == "success", task.error_message
    assert task.completed_at is not None
    assert task.progress == 100
    assert sorted(stage.stage_type for stage in task.stages.all()) == ["collection", "parsing", "storage"]
    assert Vlan.objects.filter(device=device).count() == 2


@pytest.mark.django_db
def test_start_task_dispatches_collection_stage(eager_celery):
    """``create_task`` = 建 Task + 建并投递首个阶段（采集无可用连接 → 失败收尾）。

    首个阶段由 ``core.tasktypes`` 按 task_type 反查得到，core 不认识 ``collection``。
    """
    device = _switch("_t_wf_fail")  # 没有可用接入信息 → 采集阶段必然失败

    from core.tasks import create_task

    task = create_task("collect_config", target_type="device", target_id=device.pk, target_label=device.hostname)

    task.refresh_from_db()
    assert task.started_at is not None
    assert task.celery_task_id, "投递后要记下 celery 任务 id，方便排错与取消"
    assert task.status == "failed"
    assert "无可用接入信息" in task.error_message
    assert task.completed_at is not None
    assert task.stages.count() == 1, "失败之后不该继续推进阶段"


@pytest.mark.django_db
def test_cancelled_task_is_not_advanced():
    """任务取消后，阶段即使成功也不再推进。

    ``core.tasks.cancel`` 里的 revoke 只是尽力而为（需要 worker 在线），
    真正兜底的是 ``advance_stage`` 里的这个检查。
    """
    from core.tasks import advance_stage

    device = _switch("_t_wf_cancel")
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="cancelled")
    stage = Stage.objects.create(task=task, stage_type="collection")

    stage.status = "success"
    stage.save()
    advance_stage(stage)

    assert Stage.objects.filter(task=task).count() == 1, "已取消的任务还在推进阶段"
    task.refresh_from_db()
    assert task.status == "cancelled"


@pytest.mark.django_db
def test_dispatch_failure_fails_task(monkeypatch):
    """下一阶段投递失败：任务必须收尾为失败，不能永远挂在运行中。"""
    from core.tasks import advance_stage

    task = Task.objects.create(task_type="collect_config", status="running")
    stage = Stage.objects.create(task=task, stage_type="collection", status="success")

    def _boom(*args, **kwargs):
        raise RuntimeError("broker down")

    monkeypatch.setattr("core.tasks.dispatch", _boom)
    advance_stage(stage, "parsing")

    task.refresh_from_db()
    assert task.status == "failed"
    assert "broker down" in task.error_message


@pytest.mark.django_db
def test_cancel_task_marks_cancelled():
    from core.tasks import cancel

    device = _switch("_t_wf_cancel2")
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="running")

    cancel(task)

    task.refresh_from_db()
    assert task.status == "cancelled"
    assert task.completed_at is not None


# DeviceConfig：创建点显式同步 + 批量导入走任务


@pytest.mark.django_db
def test_orm_create_does_not_auto_ingest(monkeypatch):
    """创建 DeviceConfig 不再隐式解析：入口必须投任务（admin 走 configs.hooks）。"""
    calls = []
    monkeypatch.setattr("ingest.pipeline.run_config_pipeline", lambda device, config: calls.append(config.pk))

    device = _switch("_t_wf_manual")
    DeviceConfig.objects.create(device=device, git_commit_hash="c" * 40, config_json={})

    assert calls == [], "ORM 直写不该自动跑流水线"


@pytest.mark.django_db
def test_submit_config_job_runs_pipeline_as_task(eager_celery, monkeypatch):
    """导入投递：建一条「导入配置」任务，解析 → 入库两个短阶段顺序推进。"""
    raw = "sysname E2E\nvlan 10\nvlan 20\n"
    monkeypatch.setattr("core.repo.get_config", lambda hostname, commit=None: raw)
    soft_asset_syncs = []
    monkeypatch.setattr("configs.refresh.request_soft_asset_sync", lambda reason: soft_asset_syncs.append(reason))
    device = _switch("_t_wf_chain")

    config = DeviceConfig(device=device, git_commit_hash="f" * 40, config_json={})
    config.save()

    from ingest.workflow import submit_config_job

    task = submit_config_job(config.pk)

    config.refresh_from_db()
    task.refresh_from_db()
    assert task.task_type == "import_config"
    assert (task.target_type, task.target_id, task.target_label) == ("device", device.pk, device.hostname)
    assert task.status == "success", task.error_message
    assert task.progress == 100
    assert [stage.stage_type for stage in task.stages.all()] == ["config_parse", "config_storage"]

    parse_stage = task.stages.get(stage_type="config_parse")
    assert parse_stage.output_data["parsed"] is True
    storage_stage = task.stages.get(stage_type="config_storage")
    assert storage_stage.output_data["created"] >= 0

    assert "vlans" in (config.config_json or {})
    assert config.parse_duration is not None
    assert Vlan.objects.filter(device=device).count() == 2
    assert soft_asset_syncs, "入库后必须请求刷新软资产"


@pytest.mark.django_db
def test_new_config_hook_submits_task_after_commit(eager_celery, django_capture_on_commit_callbacks, monkeypatch):
    """后台新增：事务提交后经 configs.hooks 投「导入配置」任务（提交前投递读不到新行）。"""
    from configs.hooks import ingest_new_device_config

    monkeypatch.setattr("core.repo.get_config", lambda hostname, commit=None: "sysname E2E\nvlan 10\n")
    device = _switch("_t_wf_hook")
    config = DeviceConfig.objects.create(device=device, git_commit_hash="a" * 40, config_json={})

    with django_capture_on_commit_callbacks(execute=True):
        ingest_new_device_config(config)

    task = Task.objects.get(task_type="import_config")
    assert task.status == "success", task.error_message
    config.refresh_from_db()
    assert "vlans" in (config.config_json or {})
