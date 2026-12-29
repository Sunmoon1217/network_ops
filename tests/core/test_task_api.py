"""任务 / 阶段接口。

这两个资源此前只有模型与 celery 任务、没有任何接口，导致「采集→解析→存储」那条
工作流在产品里**不可达**（没人创建最初的 Task/Stage，信号也就永不触发）。
"""

import pytest
from rest_framework.test import APIClient

from assets.models import AssetAccess, Device, DeviceModel, Vendor
from assets.services.access import ensure_ci_for_device
from core.models import Stage, Task, User

TASKS_URL = "/api/core/tasks/"


@pytest.fixture
def client(db):
    """建任务 / 取消是写操作，用操作员身份。"""
    user = User.objects.create_user(username="_t_task_api", password="x", role="operator")
    api = APIClient()
    api.force_authenticate(user=user)
    return api


@pytest.fixture
def device(db):
    vendor, _ = Vendor.objects.get_or_create(name="H3C")
    model, _ = DeviceModel.objects.get_or_create(name="M-task", vendor=vendor)
    return Device.objects.create(hostname="_t_task_dev", device_type="switch", device_model=model)


def _no_dispatch(monkeypatch):
    """让投递失败：把注册表的解析点换成 ``.delay()`` 抛异常的桩（模拟 broker 不可达）。"""

    class _FailTask:
        @staticmethod
        def delay(stage_id):
            raise RuntimeError("broker down")

    monkeypatch.setattr("core.tasktypes.handler_for", lambda stage_type: _FailTask)


@pytest.mark.django_db
def test_requires_auth():
    """任务能触发设备采集，不能匿名访问（全局默认权限是 IsOperatorOrReadOnly）"""
    assert APIClient().get(TASKS_URL).status_code in (401, 403)


@pytest.mark.django_db
def test_normal_user_cannot_create_task(api_client, device):
    """普通用户只读：建任务（写操作）要被拒成 403"""
    resp = api_client.post(TASKS_URL, {"device": device.pk, "task_type": "collect_config"}, format="json")

    assert resp.status_code == 403
    assert Task.objects.count() == 0


@pytest.mark.django_db
def test_create_task_dispatches_collection_stage(client, device, eager_celery):
    """POST 建任务即投递采集阶段。

    响应里的 Task 是**投递前**建的那个实例，状态必然是 ``pending``——worker 领取后
    由阶段 handler 推进到 ``running`` 并写开始时间（真实链路的最终状态要看详情接口）。
    投递是否真的发生，用数据库里的阶段数验证。
    """
    AssetAccess.objects.create(ci=ensure_ci_for_device(device), access_type="ssh", purpose="default", address="10.0.0.1")

    resp = client.post(TASKS_URL, {"device": device.pk, "task_type": "collect_config"}, format="json")

    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["device"] == device.pk
    assert body["device_hostname"] == device.hostname
    assert body["task_type_display"] == "采集配置"
    assert body["status"] == "pending"
    assert sorted(stage["stage_type"] for stage in body["stages"]) == ["collection", "parsing", "storage"]

    assert Task.objects.count() == 1
    assert Stage.objects.filter(task_id=body["id"]).count() == 3
    assert Stage.objects.filter(task_id=body["id"], stage_type="collection").exists()


@pytest.mark.django_db
def test_create_task_returns_503_when_dispatch_fails(client, device, monkeypatch):
    """broker 不可达：返回 503，并且任务要落成 failed（不能挂在「运行中」）"""
    _no_dispatch(monkeypatch)

    resp = client.post(TASKS_URL, {"device": device.pk, "task_type": "collect_config"}, format="json")

    assert resp.status_code == 503
    assert "创建任务失败" in resp.json()["error"]

    task = Task.objects.get()
    assert task.status == "failed"
    assert "broker down" in task.error_message


@pytest.mark.django_db
def test_create_rejects_unregistered_task_type(client, device):
    """字段去掉 ``choices`` 之后模型不再兜底，未知词汇必须被序列化器拒成 400（不能变 503）。"""
    resp = client.post(TASKS_URL, {"device": device.pk, "task_type": "no_such_task"}, format="json")

    assert resp.status_code == 400
    assert "task_type" in resp.json()
    assert Task.objects.count() == 0


@pytest.mark.django_db
def test_create_rejects_non_creatable_task_type(client, device):
    """「导入配置」只由 Excel 导入按份投递：手工建必然缺 config_id，接口直接拒。"""
    resp = client.post(TASKS_URL, {"device": device.pk, "task_type": "import_config"}, format="json")

    assert resp.status_code == 400
    assert "task_type" in resp.json()
    assert Task.objects.count() == 0


@pytest.mark.django_db
def test_create_rejects_unknown_device(client, device):
    """作用目标是软引用，外键不再替我们校验存在性——注册表的 resolver 必须补上这一环。"""
    resp = client.post(TASKS_URL, {"device": device.pk + 999, "task_type": "collect_config"}, format="json")

    assert resp.status_code == 400
    assert "不存在" in str(resp.json()["device"])
    assert Task.objects.count() == 0


@pytest.mark.django_db
def test_create_without_device_leaves_target_empty(client, eager_celery):
    """无作用目标的任务（如批量采集）两个字段都留空，不是必须挂设备。"""
    resp = client.post(TASKS_URL, {"task_type": "batch_collect"}, format="json")

    assert resp.status_code == 201, resp.content
    task = Task.objects.get()
    assert (task.target_type, task.target_id, task.target_label) == ("", None, "")
    assert resp.json()["device"] is None
    assert resp.json()["device_hostname"] == ""


@pytest.mark.django_db
def test_list_filters_by_device_status_and_type(client, device):
    other = Device.objects.create(hostname="_t_task_dev2", device_type="switch")
    Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="running")
    Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="success")
    Task.objects.create(task_type="backup_config", target_type="device", target_id=other.pk, target_label=other.hostname, status="success")

    assert client.get(TASKS_URL, {"device": device.pk}).json()["count"] == 2
    assert client.get(TASKS_URL, {"status": "success"}).json()["count"] == 2
    assert client.get(TASKS_URL, {"device": device.pk, "status": "success"}).json()["count"] == 1
    assert client.get(TASKS_URL, {"task_type": "backup_config"}).json()["count"] == 1
    assert client.get(TASKS_URL, {"search": "_t_task_dev2"}).json()["count"] == 1


@pytest.mark.django_db
def test_detail_returns_stages(client, device):
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="failed")
    Stage.objects.create(task=task, stage_type="collection", status="failed", error_message="连接超时")

    body = client.get(f"{TASKS_URL}{task.pk}/").json()

    assert body["task_type_display"] == "采集配置"
    assert len(body["stages"]) == 1
    assert body["stages"][0]["error_message"] == "连接超时"


@pytest.mark.django_db
def test_cancel_running_task(client, device):
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status="running")

    resp = client.post(f"{TASKS_URL}{task.pk}/cancel/")

    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"
    task.refresh_from_db()
    assert task.completed_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["success", "failed", "cancelled"])
def test_cancel_rejects_finished_task(client, device, status):
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname, status=status)

    resp = client.post(f"{TASKS_URL}{task.pk}/cancel/")

    assert resp.status_code == 400
    assert "无法取消" in resp.json()["error"]


@pytest.mark.django_db
def test_stages_endpoint_is_read_only_and_filterable(client, device):
    task = Task.objects.create(task_type="collect_config", target_type="device", target_id=device.pk, target_label=device.hostname)
    # 用 update() 落状态：这里只想造数据，不需要经过阶段推进逻辑
    collection = Stage.objects.create(task=task, stage_type="collection")
    parsing = Stage.objects.create(task=task, stage_type="parsing")
    Stage.objects.filter(pk=collection.pk).update(status="success")
    Stage.objects.filter(pk=parsing.pk).update(status="running")

    assert client.get("/api/core/stages/", {"task": task.pk}).json()["count"] == 2
    assert client.get("/api/core/stages/", {"task": task.pk, "stage_type": "parsing"}).json()["count"] == 1
    assert client.get("/api/core/stages/", {"task": task.pk, "status": "success"}).json()["count"] == 1
    # 只读：不提供写方法
    assert client.post("/api/core/stages/", {"task": task.pk, "stage_type": "storage"}, format="json").status_code == 405


# ----------------------------- 失败聚合 failure_summary -----------------------------


def _failed_task(task_type, label, error, first, last):
    """造一条 failed Task；created_at 是 auto_now_add，用 update 落历史时间。"""
    task = Task.objects.create(task_type=task_type, target_label=label, status="failed", error_message=error)
    Task.objects.filter(pk=task.pk).update(created_at=first, started_at=first, completed_at=last)
    return task


@pytest.mark.django_db
def test_failure_summary_requires_auth():
    assert APIClient().get(f"{TASKS_URL}failure_summary/").status_code in (401, 403)


@pytest.mark.django_db
def test_failure_summary_groups_recurring_error(client):
    """同一「类型 + 目标 + 错误」的周期失败合并成一条：次数、首末时间、持续时长。"""
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(hours=6), now - timedelta(hours=5))
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(hours=2), now - timedelta(minutes=30))
    # 同类型不同错误、不同目标 → 各自成行
    _failed_task("dashboard_collect", "zabbix", "登录失败", now - timedelta(hours=1), now - timedelta(minutes=10))
    _failed_task("inspection_run", "巡检", "连接超时", now - timedelta(hours=3), now - timedelta(hours=2))
    # 成功任务不参与聚合
    Task.objects.create(task_type="dashboard_collect", target_label="zabbix", status="success")

    resp = client.get(f"{TASKS_URL}failure_summary/")
    assert resp.status_code == 200
    rows = resp.json()

    recurring = next(r for r in rows if r["error_message"] == "连接超时" and r["target_label"] == "zabbix")
    assert recurring["count"] == 2
    assert recurring["task_type_display"] == "大屏采集"
    assert 6 * 3600 - 60 <= (now - _parse(recurring["first_at"])).total_seconds() <= 6 * 3600 + 60
    # 首次 -6h → 最近 -30min，持续 5.5h
    assert recurring["duration_seconds"] == 19800
    assert len(rows) == 3


def _parse(value):
    from django.utils.dateparse import parse_datetime

    return parse_datetime(value)


@pytest.mark.django_db
def test_failure_summary_respects_days_window(client):
    """默认只聚合近 7 天；窗口外的旧错误不计入。"""
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    _failed_task("dashboard_collect", "zabbix", "旧错误", now - timedelta(days=30), now - timedelta(days=29))
    _failed_task("dashboard_collect", "zabbix", "新错误", now - timedelta(hours=1), now)

    assert {r["error_message"] for r in client.get(f"{TASKS_URL}failure_summary/").json()} == {"新错误"}
    # days=0 表示不限制窗口
    assert len(client.get(f"{TASKS_URL}failure_summary/", {"days": 0}).json()) == 2


@pytest.mark.django_db
def test_task_list_time_range_filter(client):
    """created_after / created_before 按创建时间过滤；非法值忽略（全量返回）。"""
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    old = Task.objects.create(task_type="dashboard_collect", target_label="old", status="failed")
    Task.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=10))
    Task.objects.create(task_type="dashboard_collect", target_label="new", status="success")

    iso = lambda d: d.isoformat()
    labels = lambda resp: {r["status"] for r in resp.json()["results"]}

    resp = client.get(TASKS_URL, {"created_after": iso(now - timedelta(days=5))})
    assert labels(resp) == {"success"}
    resp = client.get(TASKS_URL, {"created_before": iso(now - timedelta(days=5))})
    assert labels(resp) == {"failed"}
    resp = client.get(
        TASKS_URL,
        {"created_after": iso(now - timedelta(days=11)), "created_before": iso(now - timedelta(days=5))},
    )
    assert labels(resp) == {"failed"}
    # 非法时间串：忽略该参数，不报错
    assert client.get(TASKS_URL, {"created_after": "not-a-date"}).status_code == 200


@pytest.mark.django_db
def test_list_exclude_recurring_hides_repeated_failures(client):
    """exclude_recurring=1：同类错误近 7 天失败 ≥2 次的任务不进列表，单次失败与成功保留。"""
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(hours=3), now - timedelta(hours=2))
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(hours=1), now)
    single = _failed_task("dashboard_collect", "zabbix", "登录失败", now - timedelta(minutes=30), now - timedelta(minutes=20))
    ok = Task.objects.create(task_type="dashboard_collect", target_label="zabbix", status="success")

    # 不传参数：明细列表保持全量
    assert client.get(TASKS_URL).json()["count"] == 4

    body = client.get(TASKS_URL, {"exclude_recurring": 1}).json()
    assert body["count"] == 2
    assert {row["id"] for row in body["results"]} == {single.pk, ok.pk}

    # 与 status 过滤组合：failed 里只剩单次失败
    failed = client.get(TASKS_URL, {"exclude_recurring": "true", "status": "failed"}).json()
    assert [row["id"] for row in failed["results"]] == [single.pk]


@pytest.mark.django_db
def test_list_exclude_recurring_keeps_failures_outside_window(client):
    """窗口外（>7 天）的旧失败记录不被隐藏：持续失败的近期记录隐藏，历史明细仍可查。"""
    from datetime import timedelta

    from django.utils import timezone

    now = timezone.now()
    old = _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(days=10), now - timedelta(days=10))
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(hours=2), now - timedelta(hours=1))
    _failed_task("dashboard_collect", "zabbix", "连接超时", now - timedelta(minutes=30), now)

    body = client.get(TASKS_URL, {"exclude_recurring": 1}).json()
    assert [row["id"] for row in body["results"]] == [old.pk]
