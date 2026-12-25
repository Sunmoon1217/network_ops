"""系统配置（core.ConfigSetting / core.config / seed config）的读取与播种契约。

守护五点：未建行回落代码默认值；DB 行优先生效；类型非法回落并告警；短 TTL 缓存；
secret 加密存储（可空）与 env 首次播种覆盖语义。
"""

import pytest
from django.test import Client

from core import config
from core.crypto import decrypt_secret
from core.models import ConfigSetting
from netops.config_schema import RUNTIME_SPECS, SETTINGS, STARTUP_SPECS

CHANGE_URL = "/admin/core/configsetting/{pk}/change/"


@pytest.fixture
def admin_client(db, django_user_model):
    user = django_user_model.objects.create_user("setting-admin", password="x", is_superuser=True, is_staff=True)
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_default_fallback_without_row():
    """未建 DB 行时运行级配置回落代码默认值（按当前 DJANGO_ENV 档位）。"""
    for spec in RUNTIME_SPECS:
        assert config.get_value(spec.key) == spec.default_for("dev")


@pytest.mark.django_db
def test_db_row_overrides_default_cached_with_clear():
    """DB 行优先生效；queryset 直改不触发缓存失效时短 TTL 内仍读旧值，手动清缓存后立刻生效。"""
    ConfigSetting.objects.create(key="ACCESS_FLOW_WRITE_THREADS", scope="runtime", value=800, source="admin")
    assert config.get_int("ACCESS_FLOW_WRITE_THREADS") == 800

    ConfigSetting.objects.filter(key="ACCESS_FLOW_WRITE_THREADS").update(value=300)
    assert config.get_int("ACCESS_FLOW_WRITE_THREADS") == 800, "短 TTL 缓存内仍读旧值"

    config.clear_cache("ACCESS_FLOW_WRITE_THREADS")
    assert config.get_int("ACCESS_FLOW_WRITE_THREADS") == 300


@pytest.mark.django_db
def test_cache_ttl_expires(monkeypatch):
    """TTL 到期后重新查库（admin 改完最迟一个 TTL 生效）。"""
    monkeypatch.setattr(config, "CACHE_TTL_SECONDS", 0.0)
    ConfigSetting.objects.create(key="DASHBOARD_LINK_WINDOW_HOURS", scope="runtime", value=5, source="admin")
    assert config.get_int("DASHBOARD_LINK_WINDOW_HOURS") == 5

    ConfigSetting.objects.filter(key="DASHBOARD_LINK_WINDOW_HOURS").update(value=8)
    assert config.get_int("DASHBOARD_LINK_WINDOW_HOURS") == 8


@pytest.mark.django_db
def test_broken_value_falls_back_with_warning(caplog):
    """DB 值类型非法：回落默认值并告警，不抛异常。"""
    ConfigSetting.objects.create(key="DASHBOARD_LINK_CACHE_TTL", scope="runtime", value="not-a-number", source="admin")
    with caplog.at_level("WARNING", logger="core.config"):
        assert config.get_int("DASHBOARD_LINK_CACHE_TTL") == SETTINGS["DASHBOARD_LINK_CACHE_TTL"].default
    assert any("DASHBOARD_LINK_CACHE_TTL" in record.getMessage() for record in caplog.records)


@pytest.mark.django_db
def test_runtime_value_types_match_schema():
    """get_value 返回类型与 schema 声明一致（int / str / bool）。"""
    for spec in RUNTIME_SPECS:
        value = config.get_value(spec.key)
        if spec.type == "int":
            assert isinstance(value, int) and not isinstance(value, bool)
        elif spec.type == "bool":
            assert isinstance(value, bool)
        elif spec.type == "str":
            assert isinstance(value, str)


@pytest.mark.django_db
def test_admin_pages_runtime_editable_and_startup_readonly(admin_client):
    """runtime 可编辑且带运维口径说明；startup 只读（DB 行只是启动快照）。"""
    runtime_row = ConfigSetting.objects.create(key="ACCESS_FLOW_WRITE_THREADS", scope="runtime", value=4, source="default")
    resp = admin_client.get(CHANGE_URL.format(pk=runtime_row.pk))
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "并发写库" in html
    assert 'name="value"' in html

    startup_row = ConfigSetting.objects.create(key="DB_HOST", scope="startup", value="127.0.0.1", source="default")
    resp = admin_client.get(CHANGE_URL.format(pk=startup_row.pk))
    assert resp.status_code == 200
    assert 'name="value"' not in resp.content.decode("utf-8"), "startup 行必须有只读"


@pytest.mark.django_db
def test_seed_config_seeds_defaults_and_mirrors_startup(monkeypatch):
    """seed config：全量播种；startup 行每次刷新镜像，runtime 行首次播种。"""
    from django.core.management import call_command

    call_command("seed", "config")
    assert set(ConfigSetting.objects.values_list("key", flat=True)) == set(SETTINGS)
    assert ConfigSetting.objects.get(key="ACCESS_FLOW_WRITE_THREADS").value == 4
    assert ConfigSetting.objects.get(key="DB_HOST").scope == "startup"

    # startup 镜像随当前启动快照刷新（DB 只记录，不参与启动读取）
    from netops.settings import env as env_module

    monkeypatch.setitem(env_module.STARTUP_VALUES, "MCP_ENABLED", False)
    monkeypatch.setitem(env_module.STARTUP_SOURCES, "MCP_ENABLED", "env")
    call_command("seed", "config")
    row = ConfigSetting.objects.get(key="MCP_ENABLED")
    assert row.value is False
    assert row.source == "env"


@pytest.mark.django_db
def test_seed_config_first_seed_env_override_and_never_overwrite_admin(monkeypatch):
    """runtime：首次播种允许显式 env 覆盖默认；已有行（含 admin 修改）不被后续同步覆盖。"""
    from django.core.management import call_command

    monkeypatch.setenv("MCP_RATE_LIMIT_PER_MINUTE", "7")
    call_command("seed", "config")
    row = ConfigSetting.objects.get(key="MCP_RATE_LIMIT_PER_MINUTE")
    assert (row.value, row.source) == (7, "env")

    row.value = 11
    row.source = "admin"
    row.save()
    monkeypatch.setenv("MCP_RATE_LIMIT_PER_MINUTE", "99")
    call_command("seed", "config")
    assert ConfigSetting.objects.get(key="MCP_RATE_LIMIT_PER_MINUTE").value == 11


@pytest.mark.django_db
def test_seed_config_encrypts_secret_and_allows_null(monkeypatch):
    """secret 类启动配置加密落 secret_value（value 留空）；空值存 NULL。"""
    from django.core.management import call_command

    from netops.settings import env as env_module

    monkeypatch.setitem(env_module.STARTUP_VALUES, "DB_PASSWORD", "top-secret")
    monkeypatch.setitem(env_module.STARTUP_SOURCES, "DB_PASSWORD", "env")
    monkeypatch.setitem(env_module.STARTUP_VALUES, "REDIS_PASSWORD", "")
    monkeypatch.setitem(env_module.STARTUP_SOURCES, "REDIS_PASSWORD", "default")
    call_command("seed", "config")

    secret_row = ConfigSetting.objects.get(key="DB_PASSWORD")
    assert secret_row.value is None
    assert secret_row.secret_value
    assert "top-secret" not in secret_row.secret_value
    assert decrypt_secret(secret_row.secret_value) == "top-secret"

    empty_row = ConfigSetting.objects.get(key="REDIS_PASSWORD")
    assert empty_row.value is None
    assert empty_row.secret_value is None


@pytest.mark.django_db
def test_admin_save_marks_source_admin_and_invalidates_cache(admin_client):
    """admin 保存运行级配置：值落库、source=admin、当前进程缓存立即失效。"""
    row = ConfigSetting.objects.create(key="ACCESS_FLOW_WRITE_THREADS", scope="runtime", value=4, source="default")
    assert config.get_int("ACCESS_FLOW_WRITE_THREADS") == 4

    resp = admin_client.post(CHANGE_URL.format(pk=row.pk), {"value": "777"})
    assert resp.status_code == 302
    row.refresh_from_db()
    assert (row.value, row.source) == (777, "admin")
    assert config.get_int("ACCESS_FLOW_WRITE_THREADS") == 777


def test_schema_keys_cover_both_scopes():
    """schema 注册表完整性：startup / runtime 都有项，key 唯一。"""
    assert SETTINGS
    assert STARTUP_SPECS and RUNTIME_SPECS
    assert len(SETTINGS) == len(STARTUP_SPECS) + len(RUNTIME_SPECS)
