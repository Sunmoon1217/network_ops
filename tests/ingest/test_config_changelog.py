"""配置变更记录（ConfigChange）的写入口径。"""

import pytest

from assets.models import Device
from configs.models import ConfigChange, DeviceConfig, Vlan
from ingest.pipeline import apply_device_config, persist_parsed_config, run_config_pipeline


def _device(hostname: str) -> Device:
    return Device.objects.create(hostname=hostname, device_type="switch")


def _config(device: Device, config_json: dict) -> DeviceConfig:
    return DeviceConfig.objects.create(device=device, git_commit_hash="h1", config_json=config_json)


@pytest.mark.django_db
def test_first_ingest_does_not_record_changes():
    device = _device("cl-first")
    config = _config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "A"}]})

    apply_device_config(device, config)

    assert Vlan.objects.filter(device=device).count() == 1
    assert not ConfigChange.objects.exists()


@pytest.mark.django_db
def test_incremental_update_records_create_and_field_diff():
    device = _device("cl-old")
    config = _config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "A"}]})
    apply_device_config(device, config)
    assert not ConfigChange.objects.exists()

    config.config_json = {"vlans": [{"vlan_id": "10", "vlan_name": "B"}, {"vlan_id": "30", "vlan_name": "C"}]}
    config.save(update_fields=["config_json"])
    apply_device_config(device, config)

    changes = {change.action: change for change in ConfigChange.objects.filter(device=device, model="Vlan")}
    assert set(changes) == {"create", "update"}
    assert changes["update"].object_key == "vid=10"
    assert changes["update"].changes == {"name": {"old": "A", "new": "B"}}
    assert changes["create"].object_key == "vid=30"
    assert changes["create"].changes == {"name": {"old": None, "new": "C"}}


@pytest.mark.django_db
def test_removed_config_is_deleted_and_recorded():
    device = _device("cl-delete")
    config = _config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "A"}, {"vlan_id": "20", "vlan_name": "B"}]})
    apply_device_config(device, config)
    assert not ConfigChange.objects.exists()

    config.config_json = {"vlans": [{"vlan_id": "10", "vlan_name": "A"}]}
    config.save(update_fields=["config_json"])
    apply_device_config(device, config)

    assert list(Vlan.objects.filter(device=device).values_list("vid", flat=True)) == [10]
    change = ConfigChange.objects.get(device=device, model="Vlan")
    assert change.action == "delete"
    assert change.object_key == "vid=20"
    assert change.changes["name"] == {"old": "B", "new": None}


@pytest.mark.django_db
def test_reparse_full_rebuild_does_not_record_changes():
    device = _device("cl-reparse")
    config = _config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "A"}, {"vlan_id": "20", "vlan_name": "B"}]})
    apply_device_config(device, config)

    config.config_json = {"vlans": [{"vlan_id": "10", "vlan_name": "C"}]}
    config.save(update_fields=["config_json"])
    run_config_pipeline(device, config)

    assert Vlan.objects.get(device=device).name == "C"
    assert not Vlan.objects.filter(device=device, vid=20).exists()
    assert not ConfigChange.objects.exists()


@pytest.mark.django_db
def test_storage_stage_records_changes_for_old_device():
    device = _device("cl-stage")
    config = _config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "A"}]})
    apply_device_config(device, config)

    persist_parsed_config(device, {"vlans": [{"vlan_id": "10", "vlan_name": "B"}]})

    change = ConfigChange.objects.get(device=device, model="Vlan")
    assert change.action == "update"
    assert change.changes == {"name": {"old": "A", "new": "B"}}
