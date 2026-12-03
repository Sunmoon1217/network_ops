"""外部连接配置 admin 表单：params 按系统展开成表单字段、保存打包回 JSON、页面渲染。"""

import pytest
from django.test import Client

from core.admin import IntegrationConfigAdmin, IntegrationConfigForm
from core.models import IntegrationConfig

CHANGE_URL = "/admin/core/integrationconfig/{pk}/change/"
ADD_URL = "/admin/core/integrationconfig/add/"


@pytest.fixture
def admin_client(db, django_user_model):
    user = django_user_model.objects.create_user("cfg-admin", password="x", is_superuser=True, is_staff=True)
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def dify_row(db):
    return IntegrationConfig.objects.create(
        system="dify",
        instance="default",
        base_url="https://dify.example.com/v1",
        auth_type="token",
        token="sk-test",
        params={"dataset_id": "ds-1", "indexing_technique": "high_quality", "legacy_key": "保留"},
    )


@pytest.fixture
def zabbix_row(db):
    return IntegrationConfig.objects.create(system="zabbix", instance="default", base_url="http://zbx.example.com", auth_type="token", token="tok")


def test_dify_change_page_renders_param_fields(admin_client, dify_row):
    resp = admin_client.get(CHANGE_URL.format(pk=dify_row.pk))
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "知识库 Dataset ID" in body
    assert 'value="ds-1"' in body
    # 原始 params JSON 不再直接暴露
    assert 'name="params"' not in body


def test_add_page_renders_all_sections(admin_client):
    resp = admin_client.get(ADD_URL)
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert "知识库 Dataset ID" in body
    assert "AccessKey ID" in body


def test_add_page_includes_dynamic_toggle_script(admin_client):
    """add 页带按 system 动态显隐区块的 JS（映射在 JS 文件里，与 fieldsets 同步维护）。"""
    assert "core/admin_integration_config.js" in admin_client.get(ADD_URL).content.decode("utf-8")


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
    assert "param_dataset_id" not in zabbix_fields and "token" in zabbix_fields


def test_form_save_packs_params_and_keeps_unknown_keys(dify_row):
    form = IntegrationConfigForm(
        {
            "system": "dify",
            "instance": "default",
            "enabled": "on",
            "timeout": "20",
            "base_url": "https://dify.example.com/v1",
            "auth_type": "token",
            "token": "sk-test",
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
        {"system": "zabbix", "instance": "default", "enabled": "on", "timeout": "30", "base_url": "http://zbx.example.com", "auth_type": "token", "token": "tok"},
        instance=zabbix_row,
    )
    assert form.is_valid(), form.errors
    obj = form.save()
    assert obj.params == {"legacy_key": "保留"}


def test_dify_form_requires_dataset_id(dify_row):
    form = IntegrationConfigForm(
        {"system": "dify", "instance": "default", "enabled": "on", "timeout": "30", "base_url": "https://dify.example.com/v1", "auth_type": "token", "token": "sk-test"},
        instance=dify_row,
    )
    assert not form.is_valid()
    assert "param_dataset_id" in form.errors


def test_admin_change_post_persists_params(admin_client, dify_row):
    resp = admin_client.post(
        CHANGE_URL.format(pk=dify_row.pk),
        {
            "system": "dify",
            "instance": "default",
            "enabled": "on",
            "timeout": "30",
            "base_url": "https://dify.example.com/v1",
            "auth_type": "token",
            "token": "sk-test",
            "param_dataset_id": "ds-2",
            "param_indexing_technique": "high_quality",
            "param_process_mode": "automatic",
            "param_segment_separator": "",
            "param_segment_max_tokens": "500",
        },
        follow=True,
    )
    assert resp.status_code == 200
    dify_row.refresh_from_db()
    assert dify_row.params["dataset_id"] == "ds-2"
