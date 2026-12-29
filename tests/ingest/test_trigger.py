"""访问流重建的投递触点（configs.trigger）与配置保存收尾：建 core.Task、开关语义、签名快照。

守护三点：

- **投递的是 core.Task**：按 ``settings.ACCESS_FLOW_TASK_TYPE`` 建任务、目标是设备，
  任务页因此能看到每次重建；configs 仍不 import analysis（类型由 analysis 注册）；
- **开关语义**：``ACCESS_FLOW_DISPATCH`` 关掉时是静默空操作（conftest 统一置 False）；
- **配置保存收尾**：Saver 跑完后写 ``ConfigSignature`` 当前签名并请求重建。
"""

from types import SimpleNamespace

import pytest

from assets.models import Device


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="firewall")


def _patch_create(monkeypatch) -> list:
    """把 ``core.tasks.create_task`` 换成记账桩，返回 ``(task_type, kwargs)`` 记录列表。"""
    calls: list[tuple[str, dict]] = []

    def _fake(task_type, **kwargs):
        calls.append((task_type, kwargs))

    monkeypatch.setattr("core.tasks.create_task", _fake)
    return calls


# 投递开关与任务类型


@pytest.mark.django_db
def test_request_rebuild_creates_task(settings, monkeypatch, django_capture_on_commit_callbacks):
    """投递物是 core.Task（类型 + 设备目标），不再是裸 Celery 消息。"""
    from configs.trigger import request_rebuild

    calls = _patch_create(monkeypatch)
    monkeypatch.setattr("core.config.get_bool", lambda key: True)
    device = _device("_t_as_target")

    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname)

    assert calls == [
        (
            settings.ACCESS_FLOW_TASK_TYPE,
            {"target_type": "device", "target_id": device.pk, "target_label": device.hostname},
        )
    ]


@pytest.mark.django_db
def test_request_rebuild_force_bypasses_switch_and_sets_param(settings, monkeypatch, django_capture_on_commit_callbacks):
    """强制重建：忽略投递开关，并把 force 写进任务参数。"""
    from configs.trigger import request_rebuild

    calls = _patch_create(monkeypatch)
    monkeypatch.setattr("core.config.get_bool", lambda key: False)
    device = _device("_t_as_force")

    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname, force=True)

    assert calls == [
        (
            settings.ACCESS_FLOW_TASK_TYPE,
            {"target_type": "device", "target_id": device.pk, "target_label": device.hostname, "params": {"force": True}},
        )
    ]


@pytest.mark.django_db
def test_request_rebuild_creates_visible_task_row(settings, monkeypatch, django_capture_on_commit_callbacks):
    """真实走 create_task：Task + Stage 落库，任务页能查到「排队中」的记录。"""
    from analysis.tasks import rebuild_access_flows
    from configs.trigger import request_rebuild
    from core.models import Task

    # 只验证记录，不真跑重建（eager worker 不在本用例范围内）
    monkeypatch.setattr(rebuild_access_flows, "delay", lambda stage_id: SimpleNamespace(id="fake-celery-id"))
    monkeypatch.setattr("core.config.get_bool", lambda key: True)
    device = _device("_t_as_task")

    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname)

    task = Task.objects.get(task_type=settings.ACCESS_FLOW_TASK_TYPE)
    assert task.target_type == "device"
    assert task.target_id == device.pk
    assert task.target_label == device.hostname
    assert task.status == "pending"
    assert task.celery_task_id == "fake-celery-id"
    assert task.stages.get().stage_type == settings.ACCESS_FLOW_TASK_TYPE


@pytest.mark.django_db
def test_request_rebuild_respects_settings_switch(settings, monkeypatch, django_capture_on_commit_callbacks):
    from configs.trigger import request_rebuild

    calls = _patch_create(monkeypatch)
    device = _device("_t_as_switch")

    monkeypatch.setattr("core.config.get_bool", lambda key: False)
    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname)
    assert calls == [], "开关关掉时是静默空操作"

    monkeypatch.setattr("core.config.get_bool", lambda key: True)
    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname)
    assert len(calls) == 1


@pytest.mark.django_db
def test_request_rebuild_skips_non_firewall(settings, monkeypatch, django_capture_on_commit_callbacks):
    """访问流只来自防火墙策略：非防火墙设备即使 force 也不投递。"""
    from configs.trigger import request_rebuild

    calls = _patch_create(monkeypatch)
    monkeypatch.setattr("core.config.get_bool", lambda key: True)
    device = Device.objects.create(hostname="_t_as_nonfw", device_type="switch")

    with django_capture_on_commit_callbacks(execute=True):
        request_rebuild(device.pk, device.hostname)
        request_rebuild(device.pk, device.hostname, force=True)

    assert calls == []


# PolicySaver 触发


@pytest.mark.django_db
def test_policy_saver_triggers_rebuild(settings, monkeypatch, django_capture_on_commit_callbacks):
    """PolicySaver 保存成功后要建重建任务——触发点本身（开关开时必须发出）"""
    from configs.savers.firewall import PolicySaver

    calls = _patch_create(monkeypatch)
    monkeypatch.setattr("core.config.get_bool", lambda key: True)

    device = _device("_t_as_trigger")
    with django_capture_on_commit_callbacks(execute=True):
        PolicySaver().save(
            device,
            {"rules": [{"rule_id": "1", "action": "permit", "src-ip": ["192.168.1.1"], "dst-host": ["10.0.0.1"]}]},
        )

    assert calls == [], "PolicySaver 自身不再触发重建（收尾统一触发，避免多次/漏触发）"

    from configs.models import ConfigSignature
    from ingest.pipeline import finalize_config_save

    with django_capture_on_commit_callbacks(execute=True):
        finalize_config_save(device)

    assert len(calls) == 1
    task_type, kwargs = calls[0]
    assert task_type == settings.ACCESS_FLOW_TASK_TYPE
    assert kwargs["target_type"] == "device"
    assert kwargs["target_id"] == device.pk
    assert kwargs["target_label"] == device.hostname
    assert "params" not in kwargs, "签名已落 ConfigSignature，不再随任务参数传递"
    signatures = list(ConfigSignature.objects.filter(device=device, kind="policy").values_list("hash", flat=True))
    assert len(signatures) == 1, "每策略当前签名落 ConfigSignature"
    assert len(signatures[0]) == 32


@pytest.mark.django_db
def test_policy_saver_dispatch_is_off_by_default_in_tests(monkeypatch, settings, django_capture_on_commit_callbacks):
    """conftest 的 autouse 开关必须拦掉真实投递（否则测试会建一堆真任务）"""
    from configs.savers.firewall import PolicySaver

    calls = _patch_create(monkeypatch)

    device = _device("_t_as_off")
    with django_capture_on_commit_callbacks(execute=True):
        PolicySaver().save(device, {"rules": [{"rule_id": "1", "action": "permit", "dst-host": ["10.0.0.1"]}]})

    assert calls == [], "默认开关是关的，PolicySaver 不该建任务"
