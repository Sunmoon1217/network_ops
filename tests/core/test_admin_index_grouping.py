"""admin 首页分组：「组」「令牌」并进核心分组，认证与授权分组不再单列。"""

import pytest


@pytest.mark.django_db
def test_group_and_token_merged_into_core_group(admin_client):
    resp = admin_client.get("/admin/")
    assert resp.status_code == 200
    app_list = resp.context["app_list"]
    core = next(app for app in app_list if app["app_label"] == "core")
    names = {entry["object_name"] for entry in core["models"]}
    assert {"Group", "TokenProxy"} <= names
    assert "auth" not in {app["app_label"] for app in app_list}
    assert "authtoken" not in {app["app_label"] for app in app_list}


@pytest.mark.django_db
def test_site_header_preserved(admin_client):
    resp = admin_client.get("/admin/")
    assert resp.context["site_header"] == "网络运维管理平台"
