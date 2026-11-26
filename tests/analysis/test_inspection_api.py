"""巡检 API：明细 / 统计 / 批次只读，统一目标可写，权限走全局 IsOperatorOrReadOnly。"""

import pytest
from django.utils import timezone

from analysis.models import InspectionConfig, InspectionMetricDaily, InspectionRun, InspectionSample, InspectionTarget

CONFIG_URL = "/api/analysis/inspection-config/"
TARGETS_URL = "/api/analysis/inspection-targets/"
SAMPLES_URL = "/api/analysis/inspection-samples/"
METRICS_URL = "/api/analysis/inspection-metrics/"
RUNS_URL = "/api/analysis/inspection-runs/"


@pytest.mark.django_db
def test_operator_can_create_update_and_delete_target(operator_client):
    resp = operator_client.post(
        TARGETS_URL,
        {"topic": "设备巡检", "host_param": "SW-1", "item_param": "cpu", "itemids": [" 10 ", ""], "enabled": True},
        format="json",
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["itemids"] == ["10"]
    assert data["enabled"] is True

    patch = operator_client.patch(f"{TARGETS_URL}{data['id']}/", {"enabled": False}, format="json")
    assert patch.status_code == 200
    assert patch.json()["enabled"] is False

    assert operator_client.delete(f"{TARGETS_URL}{data['id']}/").status_code == 204
    assert not InspectionTarget.objects.exists()


@pytest.mark.django_db
def test_target_rejects_duplicate_and_non_string_itemids(operator_client):
    InspectionTarget.objects.create(topic="设备巡检", host_param="SW-1", item_param="cpu")

    duplicate = operator_client.post(TARGETS_URL, {"topic": "设备巡检", "host_param": "SW-1", "item_param": "cpu"}, format="json")
    assert duplicate.status_code == 400

    invalid = operator_client.post(TARGETS_URL, {"topic": "设备巡检", "host_param": "SW-2", "item_param": "cpu", "itemids": [1]}, format="json")
    assert invalid.status_code == 400
    assert "itemids" in invalid.json()


@pytest.mark.django_db
def test_target_requires_item_param_or_cached_ids(operator_client):
    """监控项参数与 ID 缓存至少给一个，否则采集无从取数。"""
    invalid = operator_client.post(TARGETS_URL, {"topic": "设备巡检", "host_param": "SW-1"}, format="json")
    assert invalid.status_code == 400


@pytest.mark.django_db
def test_normal_user_can_read_targets_but_not_write(api_client):
    InspectionTarget.objects.create(topic="设备巡检", host_param="SW-1", item_param="cpu")

    assert api_client.get(TARGETS_URL).status_code == 200
    assert api_client.post(TARGETS_URL, {"topic": "设备巡检", "host_param": "SW-2", "item_param": "cpu"}, format="json").status_code == 403


@pytest.mark.django_db
def test_metrics_default_to_latest_day_and_date_filter(api_client):
    target_new = InspectionTarget.objects.create(topic="设备巡检", host_param="SW-NEW", item_param="cpu")
    target_old = InspectionTarget.objects.create(topic="设备巡检", host_param="SW-OLD", item_param="cpu")
    InspectionMetricDaily.objects.create(target=target_old, date="2026-11-23", host="SW-OLD", avg=1.0)
    InspectionMetricDaily.objects.create(target=target_new, date="2026-11-24", host="SW-NEW", avg=2.0)

    latest = api_client.get(METRICS_URL).json()
    assert latest["count"] == 1
    assert latest["results"][0]["host"] == "SW-NEW"
    assert latest["results"][0]["topic"] == "设备巡检"

    pinned = api_client.get(METRICS_URL, {"date": "2026-11-23"}).json()
    assert pinned["results"][0]["host"] == "SW-OLD"


@pytest.mark.django_db
def test_metrics_summary_and_topic_filter(api_client):
    target = InspectionTarget.objects.create(topic="专线巡检", host_param="RT-1", item_param="带宽")
    InspectionMetricDaily.objects.create(target=target, date="2026-11-24", host="RT-1", avg=10.0, max=20.0, samples=3)

    latest = api_client.get(METRICS_URL, {"topic": "专线"}).json()
    assert latest["count"] == 1

    summary = api_client.get(f"{METRICS_URL}summary/").json()
    assert summary["target_count"] == 1
    assert summary["avg"] == 10.0
    assert summary["top"][0] == {"name": "RT-1", "max": 20.0}


@pytest.mark.django_db
def test_samples_default_to_latest_day(api_client):
    target = InspectionTarget.objects.create(topic="设备巡检", host_param="SW-1", item_param="cpu")
    InspectionSample.objects.create(target=target, date="2026-11-23", itemid="cpu-1", clock=1, value=1.0)
    InspectionSample.objects.create(target=target, date="2026-11-24", itemid="cpu-1", clock=2, value=2.0)

    latest = api_client.get(SAMPLES_URL).json()
    assert latest["count"] == 1
    row = latest["results"][0]
    assert row["date"] == "2026-11-24"
    assert row["value"] == 2.0
    assert row["topic"] == "设备巡检"

    pinned = api_client.get(SAMPLES_URL, {"date": "2026-11-23"}).json()
    assert pinned["results"][0]["clock"] == 1


@pytest.mark.django_db
def test_config_get_defaults_and_patch_validation(operator_client):
    fetched = operator_client.get(CONFIG_URL)
    assert fetched.status_code == 200
    assert fetched.json()["schedule_hour"] == 23

    updated = operator_client.patch(CONFIG_URL, {"schedule_hour": 6, "schedule_minute": 0}, format="json")
    assert updated.status_code == 200
    assert updated.json()["schedule_hour"] == 6
    assert InspectionConfig.load().schedule_minute == 0

    invalid_time = operator_client.patch(CONFIG_URL, {"schedule_hour": 24}, format="json")
    assert invalid_time.status_code == 400

    reversed_window = operator_client.patch(CONFIG_URL, {"window_start": "08:00:00", "window_end": "06:00:00"}, format="json")
    assert reversed_window.status_code == 400


@pytest.mark.django_db
def test_runs_support_date_filter(operator_client):
    InspectionRun.objects.create(date="2026-11-23", status="success", started_at=timezone.now())
    InspectionRun.objects.create(date="2026-11-24", status="failed", started_at=timezone.now())

    filtered = operator_client.get(RUNS_URL, {"date": "2026-11-24"}).json()
    assert filtered["count"] == 1
    assert filtered["results"][0]["status"] == "failed"


@pytest.mark.django_db
def test_runs_are_read_only(operator_client):
    InspectionRun.objects.create(date=timezone.localdate(), status="success", started_at=timezone.now())

    listed = operator_client.get(RUNS_URL).json()
    assert listed["count"] == 1
    assert listed["results"][0]["status"] == "success"
    assert operator_client.post(RUNS_URL, {"status": "success"}, format="json").status_code == 405
