"""外部连接配置 admin 表单：params 按系统展开成表单字段、凭证子表 inline、保存打包回 JSON、页面渲染。"""

import pytest
from django.test import Client

from core.admin import IntegrationConfigAdmin, IntegrationConfigForm
from core.models import IntegrationConfig, IntegrationCredential

CHANGE_URL = "/admin/core/integrationconfig/{pk}/change/"
ADD_URL = "/admin/core/integrationconfig/add/"


@pytest.fixture
def admin_client(db, django_user_model):
    user = django_user_model.objects.create_user("cfg-admin", password="x", is_superuser=True, is_staff=True)
    client = Client()
    client.force_login(user)
    return client


def add_credential(config, name="推送", **fields):
    """给实例行挂一条默认启用的凭证（测试辅助）。"""
    return IntegrationCredential.objects.create(config=config, name=name, is_default=True, **fields)


@pytest.fixture
def dify_row(db):
    row = IntegrationConfig.objects.create(
        system="dify",
        instance="default",
        base_url="https://dify.example.com/v1",
        params={"dataset_id": "ds-1", "indexing_technique": "high_quality", "legacy_key": "保留"},
    )
    add_credential(row, auth_type="token", token="sk-test")
    return row


@pytest.fixture
def zabbix_row(db):
    row = IntegrationConfig.objects.create(system="zabbix", instance="default", base_url="http://zbx.example.com")
    add_credential(row, name="采集", auth_type="token", token="tok")
    return row


def test_dify_change_page_renders_param_fields_and_credentials(admin_client, dify_row):
    resp = admin_client.get(CHANGE_URL.format(pk=dify_row.pk))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "知识库 Dataset ID" in body
    assert 'value="ds-1"' in body
    # 原始 params JSON 不再直接暴露；凭证在 inline 子表里编辑
    assert 'name="params"' not in body
    assert "credentials-0-token" in body
    assert 'value="sk-test"' in body


def test_add_page_renders_all_sections(admin_client):
    resp = admin_client.get(ADD_URL)
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "知识库 Dataset ID" in body
    # 凭证 inline（extra=0，无预置空行，加行走「增加一行」按钮）
    assert "凭证" in body


def test_aliyun_change_page_hides_dify_section(admin_client, db):
    row = IntegrationConfig.objects.create(system="aliyun", instance="prod", region="cn-hangzhou")
    resp = admin_client.get(CHANGE_URL.format(pk=row.pk))
    assert resp.status_code == 200
    assert "知识库 Dataset ID" not in resp.content.decode("utf-8")


def test_get_fieldsets_by_system(dify_row, zabbix_row):
    admin = IntegrationConfigAdmin(IntegrationConfig, None)
    dify_fields = [f for _, cfg in IntegrationConfigAdmin.get_fieldsets(admin, None, dify_row) for f in cfg["fields"]]
    assert "param_dataset_id" in dify_fields and "endpoints" not in dify_fields
    zabbix_fields = [f for _, cfg in IntegrationConfigAdmin.get_fieldsets(admin, None, zabbix_row) for f in cfg["fields"]]
    # 凭证字段已移到 inline，主表单区块不含 auth 字段
    assert "param_dataset_id" not in zabbix_fields and "base_url" in zabbix_fields
    assert not any(f in zabbix_fields for f in ("token", "username", "password", "access_key_id"))


def test_form_save_packs_params_and_keeps_unknown_keys(dify_row):
    form = IntegrationConfigForm(
        {
            "system": "dify",
            "instance": "default",
            "enabled": "on",
            "timeout": "20",
            "base_url": "https://dify.example.com/v1",
            "param_dataset_id": "ds-9",
            "param_indexing_technique": "high_quality",
            "param_process_mode": "custom",
            "param_segment_separator": "\\n- ",
            "param_segment_max_tokens": "200",
        },
        instance=dify_row,
    )
    assert form.is_valid(), form.errors
    obj = form.save()
    assert obj.pk == dify_row.pk
    assert obj.params["dataset_id"] == "ds-9"
    assert obj.params["process_mode"] == "custom"
    assert obj.params["segment_separator"] == "\\n- "
    assert obj.params["segment_max_tokens"] == 200
    # 行上已有、表单不认识的扩展键不丢
    assert obj.params["legacy_key"] == "保留"


def test_form_non_dify_keeps_params_untouched(zabbix_row):
    zabbix_row.params = {"legacy_key": "保留"}
    zabbix_row.save(update_fields=["params"])
    form = IntegrationConfigForm(
        {"system": "zabbix", "instance": "default", "enabled": "on", "timeout": "30", "base_url": "http://zbx.example.com"},
        instance=zabbix_row,
    )
    assert form.is_valid(), form.errors
    obj = form.save()
    assert obj.params == {"legacy_key": "保留"}


def test_dify_form_requires_dataset_id(dify_row):
    form = IntegrationConfigForm(
        {"system": "dify", "instance": "default", "enabled": "on", "timeout": "30", "base_url": "https://dify.example.com/v1"},
        instance=dify_row,
    )
    assert not form.is_valid()
    assert "param_dataset_id" in form.errors


def test_admin_change_post_persists_params_and_credentials(admin_client, dify_row):
    cred = dify_row.credentials.get()
    resp = admin_client.post(
        CHANGE_URL.format(pk=dify_row.pk),
        {
            "system": "dify",
            "instance": "default",
            "enabled": "on",
            "timeout": "30",
            "base_url": "https://dify.example.com/v1",
            "param_dataset_id": "ds-2",
            "param_indexing_technique": "high_quality",
            "param_process_mode": "automatic",
            "param_segment_separator": "",
            "param_segment_max_tokens": "500",
            # 凭证 inline 管理表单：既有行原样保存（extra=0，无空白行）
            "credentials-TOTAL_FORMS": "1",
            "credentials-INITIAL_FORMS": "1",
            "credentials-MIN_NUM_FORMS": "0",
            "credentials-MAX_NUM_FORMS": "1000",
            "credentials-0-id": str(cred.pk),
            "credentials-0-name": "推送",
            "credentials-0-auth_type": "token",
            "credentials-0-token": "sk-new",
            "credentials-0-is_default": "on",
            "credentials-0-enabled": "on",
        },
        follow=True,
    )
    assert resp.status_code == 200
    dify_row.refresh_from_db()
    assert dify_row.params["dataset_id"] == "ds-2"
    cred.refresh_from_db()
    assert cred.token == "sk-new" and cred.is_default is True


def test_credential_default_is_unique_per_config(db):
    """标记新默认会自动取消同实例的旧默认。"""
    row = IntegrationConfig.objects.create(system="dify", instance="default", base_url="https://dify.example.com/v1")
    first = add_credential(row, name="第一条")
    second = add_credential(row, name="第二条")
    first.refresh_from_db()
    assert first.is_default is False and second.is_default is True
