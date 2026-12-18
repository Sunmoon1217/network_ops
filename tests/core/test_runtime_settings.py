"""运行时运营旋钮（core.RuntimeSetting / get_setting）的读取层契约。

守护三点：未建行回落代码默认值；DB 行优先生效（admin 改完下一轮调用即生效）；
值损坏回落默认并告警，不让一次坏配置打断业务链路。
"""

import pytest
from django.test import Client

from core.models import RuntimeSetting
from core.runtime import SETTING_DEFAULTS, SETTING_KEY_CHOICES, get_setting

CHANGE_URL = "/admin/core/runtimesetting/{pk}/change/"
ADD_URL = "/admin/core/runtimesetting/add/"


@pytest.fixture
def admin_client(db, django_user_model):
    user = django_user_model.objects.create_user("setting-admin", password="x", is_superuser=True, is_staff=True)
    client = Client()
    client.force_login(user)
    return client


def test_default_fallback_without_row(db):
    """未建 DB 行时回落代码默认值（与原 env 默认一致）。"""
    for key, default in SETTING_DEFAULTS.items():
        assert get_setting(key) == default


@pytest.mark.django_db
def test_db_row_overrides_default():
    """DB 行优先生效：admin 改完无需重启，下一轮调用即拿到新值。"""
    RuntimeSetting.objects.create(key="ACCESS_FLOW_MAX_QUEUE", value=800)
    assert get_setting("ACCESS_FLOW_MAX_QUEUE") == 800

    row = RuntimeSetting.objects.get(key="ACCESS_FLOW_MAX_QUEUE")
    row.value = 300
    row.save()
    assert get_setting("ACCESS_FLOW_MAX_QUEUE") == 300


@pytest.mark.django_db
def test_broken_value_falls_back_with_warning(caplog):
    """admin 误存非整数值（JSON 任意类型）：回落默认值并告警，不抛异常。"""
    RuntimeSetting.objects.create(key="DASHBOARD_LINK_CACHE_TTL", value="not-a-number")
    with caplog.at_level("WARNING", logger="core.runtime"):
        assert get_setting("DASHBOARD_LINK_CACHE_TTL") == SETTING_DEFAULTS["DASHBOARD_LINK_CACHE_TTL"]
    assert any("DASHBOARD_LINK_CACHE_TTL" in row.getMessage() for row in caplog.records)


def test_keys_are_whitelisted():
    """key 是白名单：choices 来自 SETTING_DEFAULTS，消费方传入的键必须都在其中。"""
    assert [key for key, _ in SETTING_KEY_CHOICES] == list(SETTING_DEFAULTS)


def test_admin_pages_render(admin_client):
    """admin 增改页可渲染；编辑页的 value 说明带该键的运维口径。"""
    assert admin_client.get(ADD_URL).status_code == 200
    row = RuntimeSetting.objects.create(key="ACCESS_FLOW_MAX_QUEUE", value=500)
    resp = admin_client.get(CHANGE_URL.format(pk=row.pk))
    assert resp.status_code == 200
    assert "背压阈值" in resp.content.decode("utf-8")


@pytest.mark.django_db
def test_every_consumer_key_is_int_typed():
    """已知键都是整数口径：get_setting 恒返回 int，消费方的比较 / 运算不用防御。"""
    for key in SETTING_DEFAULTS:
        assert isinstance(get_setting(key), int)
