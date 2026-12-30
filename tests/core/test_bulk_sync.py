"""``core.bulk.sync_rows``：分片 → 读旧 → 内存比对 → 只写差异。"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.bulk import sync_rows
from core.models import User, UserPreference


@pytest.mark.django_db
def test_creates_then_skips_unchanged_rows():
    user = User.objects.create(username="_t_bulk_a")
    rows = [{"key": "k1", "value": {"w": 1}}, {"key": "k2", "value": {"w": 2}}]

    assert sync_rows(UserPreference, rows, key_fields=("key",), scope={"user": user}, write_fields=("value",)) == (2, 0, 0)

    stamp = UserPreference.objects.get(user=user, key="k1").updated_at
    assert sync_rows(UserPreference, rows, key_fields=("key",), scope={"user": user}, write_fields=("value",)) == (0, 0, 2)
    assert UserPreference.objects.get(user=user, key="k1").updated_at == stamp


@pytest.mark.django_db
def test_only_changed_row_is_updated():
    user = User.objects.create(username="_t_bulk_b")
    sync_rows(
        UserPreference,
        [{"key": "k1", "value": {"w": 1}}, {"key": "k2", "value": {"w": 2}}],
        key_fields=("key",),
        scope={"user": user},
        write_fields=("value",),
    )

    with CaptureQueriesContext(connection) as ctx:
        result = sync_rows(
            UserPreference,
            [{"key": "k1", "value": {"w": 1}}, {"key": "k2", "value": {"w": 99}}],
            key_fields=("key",),
            scope={"user": user},
            write_fields=("value",),
        )

    assert result == (0, 1, 1)
    updates = [query["sql"] for query in ctx.captured_queries if query["sql"].lstrip().upper().startswith("UPDATE")]
    assert len(updates) == 1, updates
    assert "value" in updates[0]
    assert UserPreference.objects.get(user=user, key="k1").value == {"w": 1}
    assert UserPreference.objects.get(user=user, key="k2").value == {"w": 99}


@pytest.mark.django_db
def test_later_duplicate_key_wins_and_shards_work():
    user = User.objects.create(username="_t_bulk_c")
    rows = [{"key": "k1", "value": 1}, {"key": "k1", "value": 2}, {"key": "k2", "value": 3}]

    assert sync_rows(UserPreference, rows, key_fields=("key",), scope={"user": user}, write_fields=("value",), shard_size=1) == (2, 0, 0)
    assert UserPreference.objects.get(user=user, key="k1").value == 2
    assert UserPreference.objects.get(user=user, key="k2").value == 3


@pytest.mark.django_db
def test_scope_isolates_rows_and_strips_scope_keys_on_create():
    first = User.objects.create(username="_t_bulk_d1")
    second = User.objects.create(username="_t_bulk_d2")

    assert sync_rows(UserPreference, [{"key": "k", "value": 1}], key_fields=("key",), scope={"user": first}, write_fields=("value",)) == (1, 0, 0)
    assert sync_rows(UserPreference, [{"key": "k", "value": 2}], key_fields=("key",), scope={"user": second}, write_fields=("value",)) == (1, 0, 0)
    assert UserPreference.objects.filter(key="k").count() == 2
    assert UserPreference.objects.get(user=first, key="k").value == 1
    assert UserPreference.objects.get(user=second, key="k").value == 2


@pytest.mark.django_db
def test_on_change_reports_create_and_update_events():
    user = User.objects.create(username="_t_bulk_f")
    events: list[dict] = []

    sync_rows(UserPreference, [{"key": "k1", "value": {"w": 1}}], key_fields=("key",), scope={"user": user}, write_fields=("value",), on_change=events.extend)
    assert events == [{"action": "create", "key": ("k1",), "payload": {"key": "k1", "value": {"w": 1}}}]

    events.clear()
    sync_rows(UserPreference, [{"key": "k1", "value": {"w": 2}}], key_fields=("key",), scope={"user": user}, write_fields=("value",), on_change=events.extend)
    assert events == [{"action": "update", "key": ("k1",), "changed": {"value": {"w": 2}}, "old": {"value": {"w": 1}}}]

    events.clear()
    sync_rows(UserPreference, [{"key": "k1", "value": {"w": 2}}], key_fields=("key",), scope={"user": user}, write_fields=("value",), on_change=events.extend)
    assert events == []


@pytest.mark.django_db
def test_convert_transforms_before_compare_and_write():
    user = User.objects.create(username="_t_bulk_e")

    def double_value(row, instance):
        return {"key": row["key"], "value": row["value"] * 2}

    assert sync_rows(UserPreference, [{"key": "k", "value": 2}], key_fields=("key",), scope={"user": user}, write_fields=("value",), convert=double_value) == (1, 0, 0)
    assert UserPreference.objects.get(user=user, key="k").value == 4

    assert sync_rows(UserPreference, [{"key": "k", "value": 2}], key_fields=("key",), scope={"user": user}, write_fields=("value",), convert=double_value) == (0, 0, 1)
