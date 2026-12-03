"""TaskAdmin 的取消 action：与 ``/api/core/tasks/<id>/cancel/`` 同一入口（core.tasks.cancel）。

只取消未结束的任务（pending / running），已结束的（success / failed / cancelled）
原样保留；celery_task_id 为空时不会触碰 broker。
"""

import pytest
from django.urls import reverse

from core.models import Task

CHANGE_URL = "admin:core_task_changelist"


@pytest.mark.django_db
def test_cancel_action_only_touches_unfinished(admin_client):
    pending = Task.objects.create(task_type="collect_config", status="pending", target_label="_t_task")
    running = Task.objects.create(task_type="collect_config", status="running", target_label="_t_task")
    failed = Task.objects.create(task_type="collect_config", status="failed", target_label="_t_task")

    resp = admin_client.post(
        reverse(CHANGE_URL),
        {"action": "cancel_tasks", "index": "0", "_selected_action": [pending.pk, running.pk, failed.pk]},
        follow=True,
    )

    assert resp.status_code == 200
    pending.refresh_from_db()
    running.refresh_from_db()
    failed.refresh_from_db()
    assert pending.status == "cancelled" and pending.completed_at is not None
    assert running.status == "cancelled" and running.completed_at is not None
    assert failed.status == "failed"


@pytest.mark.django_db
def test_cancel_action_without_eligible_rows_warns(admin_client):
    task = Task.objects.create(task_type="collect_config", status="success", target_label="_t_task")

    resp = admin_client.post(reverse(CHANGE_URL), {"action": "cancel_tasks", "index": "0", "_selected_action": [task.pk]}, follow=True)

    assert resp.status_code == 200
    task.refresh_from_db()
    assert task.status == "success"
