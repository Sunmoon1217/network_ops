"""外部连接配置：统一 schema 与「从数据库读取」的契约。

Zabbix / 阿里云 / Autotask / Dify 的连接信息已改由 ``core.IntegrationConfig`` 提供（admin 维护），
这里锁住四件事：

1. 配置行能把地址 / 凭据 / region / endpoint / 扩展参数还原成消费方期望的 CONFIG 形状；
2. 未配置或必填项不全时，消费方仍抛 ``ImproperlyConfigured``（或 ``enabled=False``）；
3. settings 里不再保留这四套环境变量配置，避免「改库不生效、仍在读 env」的回退。
"""

import asyncio

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from core.models import IntegrationConfig


@pytest.fixture
def zabbix_row(db):
    return IntegrationConfig.objects.create(system="zabbix", instance="default", base_url="http://zbx.example.com", auth_type="token", token="tok")


@pytest.fixture
def aliyun_rows(db):
    IntegrationConfig.objects.create(
        system="aliyun",
        instance="prod",
        region="cn-hangzhou",
        endpoints={"Asapi": "asapi.example.com"},
        access_key_id="ak-prod",
        access_key_secret="sk-prod",
    )
    return IntegrationConfig.objects.create(system="aliyun", instance="test", region="cn-hangzhou", access_key_id="ak-test", access_key_secret="sk-test")


def test_settings_no_longer_define_env_backed_connections():
    """四套连接配置已迁到 DB，settings 里不该再有同名 CONFIG（防止悄悄回退到 env）。"""
    for name in ("ZABBIX_CONFIG", "ALIYUN_CONFIG", "AUTOTASK_CONFIG", "DIFY_CONFIG"):
        assert not hasattr(settings, name), f"{name} 仍从 settings 提供，与「改由数据库提供」冲突"


def test_load_dify_config_from_db(db):
    from core.integrations.config import load_dify_config

    IntegrationConfig.objects.create(
        system="dify",
        instance="default",
        base_url="https://dify.example.com/v1/",
        auth_type="token",
        token="sk-test",
        timeout=15,
        params={"dataset_id": "ds-1", "process_mode": "custom", "segment_separator": "\\n- ", "segment_max_tokens": 200},
    )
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


def test_load_zabbix_config_from_db(zabbix_row):
    from core.integrations.config import load_zabbix_config

    cfg = load_zabbix_config()
    assert cfg["enabled"] is True
    assert cfg["base_url"] == "http://zbx.example.com"
    assert cfg["token"] == "tok"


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


def test_aliyun_refuses_when_disabled(db):
    from core.integrations.aliyun.client import get_client

    with pytest.raises(ImproperlyConfigured, match="阿里云未配置"):
        get_client("prod")


def test_aliyun_refuses_incomplete_account(aliyun_rows):
    """全局 enabled 只表示「至少一套可用」，具体账号缺钥匙仍要单独拒掉。"""
    from core.integrations.aliyun.client import get_client

    aliyun_rows.access_key_id = ""
    aliyun_rows.access_key_secret = ""
    aliyun_rows.save(update_fields=["access_key_id", "access_key_secret"])

    with pytest.raises(ImproperlyConfigured, match="test 账号"):
        get_client("test")


def test_autotask_refuses_without_config_row(db):
    from ingest.collectors.autotask.client import fetch_case

    with pytest.raises(ImproperlyConfigured, match="autotask 未配置"):
        asyncio.run(fetch_case())
