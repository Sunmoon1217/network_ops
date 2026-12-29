"""外部连接配置：统一 schema 与「从数据库读取」的契约。

Zabbix / 阿里云 / Autotask / Dify 的连接信息已改由 ``core.IntegrationConfig`` 提供（admin 维护），
凭证在 :class:`core.IntegrationCredential` 子表（一实例多条，自动任务取「默认且启用」那条）。
这里锁住四件事：

1. 配置行 + 默认凭证能把地址 / 凭据 / region / endpoint / 扩展参数还原成消费方期望的 CONFIG 形状；
2. 未配置或必填项不全时，消费方仍抛 ``ImproperlyConfigured``（或 ``enabled=False``）；
3. settings 里不再保留这四套环境变量配置，避免「改库不生效、仍在读 env」的回退。
"""

import asyncio

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from core.models import IntegrationConfig, IntegrationCredential


def add_credential(config, name="采集", **fields):
    """给实例行挂一条默认启用的凭证（测试辅助）。"""
    return IntegrationCredential.objects.create(config=config, name=name, is_default=True, **fields)


@pytest.fixture
def zabbix_row(db):
    row = IntegrationConfig.objects.create(system="zabbix", instance="default", base_url="http://zbx.example.com")
    add_credential(row, auth_type="token", token="tok")
    return row


@pytest.fixture
def aliyun_rows(db):
    prod = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou", endpoints={"Asapi": "asapi.example.com"})
    add_credential(prod, name="prod 账号", resource_set="生产", access_key_id="ak-prod", access_key_secret="sk-prod")
    test = IntegrationConfig.objects.create(system="aliyun", instance="test", region="cn-hangzhou")
    add_credential(test, name="test 账号", resource_set="测试资源集", access_key_id="ak-test", access_key_secret="sk-test")
    return test


def test_settings_no_longer_define_env_backed_connections():
    """四套连接配置已迁到 DB，settings 里不该再有同名 CONFIG（防止悄悄回退到 env）。"""
    for name in ("ZABBIX_CONFIG", "ALIYUN_CONFIG", "AUTOTASK_CONFIG", "DIFY_CONFIG"):
        assert not hasattr(settings, name), f"{name} 仍从 settings 提供，与「改由数据库提供」冲突"


def test_load_dify_config_from_db(db):
    from core.integrations.config import load_dify_config

    row = IntegrationConfig.objects.create(
        system="dify",
        instance="default",
        base_url="https://dify.example.com/v1/",
        timeout=15,
        params={"dataset_id": "ds-1", "process_mode": "custom", "segment_separator": "\\n- ", "segment_max_tokens": 200},
    )
    add_credential(row, name="推送", auth_type="token", token="sk-test")
    cfg = load_dify_config()
    assert {"base_url", "credential_ref", "timeout", "enabled"} <= set(cfg)
    assert cfg["enabled"] is True
    assert cfg["base_url"] == "https://dify.example.com/v1"
    assert cfg["api_key"] == "sk-test"
    assert cfg["dataset_id"] == "ds-1"
    assert cfg["process_mode"] == "custom"
    assert cfg["segment_separator"] == "\\n- "
    assert cfg["segment_max_tokens"] == 200


def test_load_dify_config_defaults_without_row(db):
    from core.integrations.config import load_dify_config

    cfg = load_dify_config()
    assert cfg["enabled"] is False
    assert cfg["dataset_id"] == ""
    assert cfg["indexing_technique"] == "high_quality"
    assert cfg["segment_max_tokens"] == 500


def test_load_dify_config_needs_credential(db):
    """实例行在但没有（启用的）凭证时推送视为未配置。"""
    from core.integrations.config import load_dify_config

    IntegrationConfig.objects.create(system="dify", instance="default", base_url="https://dify.example.com/v1", params={"dataset_id": "ds-1"})
    assert load_dify_config()["enabled"] is False


def test_load_zabbix_config_from_db(zabbix_row):
    from core.integrations.config import load_zabbix_config

    cfg = load_zabbix_config()
    assert cfg["enabled"] is True
    assert cfg["base_url"] == "http://zbx.example.com"
    assert cfg["token"] == "tok"


def test_zabbix_credential_selection(db):
    """多条凭证：取「默认且启用」；未标默认取第一条启用；默认被禁用取其余启用条。"""
    from core.integrations.config import load_zabbix_config

    row = IntegrationConfig.objects.create(system="zabbix", instance="default", base_url="http://zbx.example.com")
    readonly = IntegrationCredential.objects.create(config=row, name="只读", auth_type="token", token="ro", enabled=True)
    admin_cred = IntegrationCredential.objects.create(config=row, name="管理", auth_type="token", token="admin", is_default=True)

    assert load_zabbix_config()["token"] == "admin"

    admin_cred.enabled = False
    admin_cred.save(update_fields=["enabled"])
    assert load_zabbix_config()["token"] == "ro"

    admin_cred.enabled = True
    admin_cred.is_default = False
    admin_cred.save(update_fields=["enabled", "is_default"])
    assert load_zabbix_config()["token"] == "ro"  # 未标默认 → 第一条启用

    IntegrationCredential.objects.filter(config=row).update(enabled=False)
    assert load_zabbix_config()["enabled"] is False
    assert readonly.pk  # 行本身还在，只是凭证全禁用


def test_zabbix_refuses_without_config_row(db, monkeypatch):
    from core.integrations.providers.zabbix import client as zabbix_client

    monkeypatch.setattr(zabbix_client, "_zapi", None)
    with pytest.raises(ImproperlyConfigured, match="Zabbix 未配置"):
        asyncio.run(zabbix_client.get_zapi())


def test_aliyun_config_builds_accounts_and_shared_items(aliyun_rows):
    from core.integrations.config import load_aliyun_config

    cfg = load_aliyun_config()
    assert cfg["enabled"] is True
    assert cfg["region"] == "cn-hangzhou"
    assert cfg["endpoints"] == {"Asapi": "asapi.example.com"}
    assert cfg["accounts"]["prod"] == {"access_key_id": "ak-prod", "access_key_secret": "sk-prod"}
    assert cfg["accounts"]["test"] == {"access_key_id": "ak-test", "access_key_secret": "sk-test"}


def test_aliyun_accounts_use_composite_key_and_cloud_fallback(db):
    """账号清单给复合键；resolve 认复合键，只传云名时回落该云默认凭证。"""
    from core.integrations.config import load_aliyun_accounts, resolve_aliyun_account

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou", endpoints={"Asapi": "asapi.example.com"})
    add_credential(row, name="主账号", access_key_id="ak-main", access_key_secret="sk-main")
    IntegrationCredential.objects.create(config=row, name="子公司", access_key_id="ak-sub", access_key_secret="sk-sub")

    accounts = load_aliyun_accounts()
    assert {acc["key"] for acc in accounts} == {"prod/主账号", "prod/子公司"}
    assert resolve_aliyun_account("prod/子公司")["access_key_id"] == "ak-sub"
    assert resolve_aliyun_account("prod")["access_key_id"] == "ak-main"


def test_aliyun_refuses_when_disabled(db):
    from core.integrations.aliyun.client import AliyunASAPI

    with pytest.raises(ImproperlyConfigured, match="阿里云未配置"):
        AliyunASAPI("prod")


def test_aliyun_refuses_incomplete_account(aliyun_rows):
    """全局 enabled 只表示「至少一套可用」，具体账号缺钥匙仍要单独拒掉。"""
    from core.integrations.aliyun.client import AliyunASAPI

    cred = aliyun_rows.credentials.get()
    cred.access_key_id = ""
    cred.access_key_secret = ""
    cred.save(update_fields=["access_key_id", "access_key_secret"])

    with pytest.raises(ImproperlyConfigured, match="test 账号"):
        AliyunASAPI("test")


def test_aliyun_refuses_without_asapi_endpoint(db):
    """只有 AK/SK 没有网关地址：出站无处可去，装配时就拒（不要让请求带着 None endpoint 跑）。"""
    from core.integrations.aliyun.client import AliyunASAPI

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    add_credential(row, access_key_id="ak", access_key_secret="sk")

    with pytest.raises(ImproperlyConfigured, match="ASAPI 网关地址"):
        AliyunASAPI("prod")


def test_autotask_refuses_without_config_row(db):
    from ingest.collectors.autotask.client import fetch_case

    with pytest.raises(ImproperlyConfigured, match="autotask 未配置"):
        asyncio.run(fetch_case())


def test_load_alarm_push_config_from_db(db):
    from core.integrations.config import load_alarm_push_config

    assert load_alarm_push_config()["enabled"] is False

    row = IntegrationConfig.objects.create(system="alarm_push", instance="default", base_url="https://hook.example.com/notify/")
    add_credential(row, name="转发", auth_type="token", token="tok-1")
    cfg = load_alarm_push_config()
    assert cfg["enabled"] is True
    assert cfg["base_url"] == "https://hook.example.com/notify"
    assert cfg["token"] == "tok-1"
    assert cfg["timeout"] == 30
    assert cfg["credential_ref"] == "IntegrationConfig:alarm_push/default/转发"

    row.enabled = False
    row.save(update_fields=["enabled"])
    assert load_alarm_push_config()["enabled"] is False


@pytest.mark.django_db(transaction=True)
def test_aload_alarm_push_config_reads_committed_row():
    """aload 走独立连接，只能看到已提交数据（事务型测试锁口径）。"""
    from core.integrations.config import aload_alarm_push_config

    row = IntegrationConfig.objects.create(system="alarm_push", instance="default", base_url="https://hook.example.com/notify/")
    add_credential(row, name="转发", auth_type="token", token="tok-1")
    cfg = asyncio.run(aload_alarm_push_config())
    assert cfg["enabled"] is True
    assert cfg["token"] == "tok-1"


def test_aliyun_accounts_expose_resource_set(db):
    """云账号凭证的资源集随账号清单下发（供采集落库与归并判定环境）。"""
    from core.integrations.config import load_aliyun_accounts, resolve_aliyun_account

    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    add_credential(row, name="生产账号", resource_set="生产", access_key_id="ak-p", access_key_secret="sk-p")
    IntegrationCredential.objects.create(config=row, name="测试账号", resource_set="测试资源集", access_key_id="ak-t", access_key_secret="sk-t")

    accounts = {account["key"]: account["resource_set"] for account in load_aliyun_accounts()}
    assert accounts == {"prod/生产账号": "生产", "prod/测试账号": "测试资源集"}
    assert resolve_aliyun_account("prod/测试账号")["resource_set"] == "测试资源集"
