"""admin 首页分组：组 / 令牌以代理模型归属核心分组，认证与授权分组不再单列。"""

import pytest


@pytest.mark.django_db
def test_group_and_token_registered_under_core(admin_client):
    resp = admin_client.get("/admin/")
    assert resp.status_code == 200
    app_list = resp.context["app_list"]
    core = next(app for app in app_list if app["app_label"] == "core")
    names = {entry["object_name"] for entry in core["models"]}
    assert {"Group", "AuthToken"} <= names
    assert "auth" not in {app["app_label"] for app in app_list}
    assert "authtoken" not in {app["app_label"] for app in app_list}


@pytest.mark.django_db
def test_proxy_shares_auth_group_table(db):
    from django.contrib.auth.models import Group as DjangoGroup

    from core.models import Group

    obj = Group.objects.create(name="netops")
    assert DjangoGroup.objects.get(pk=obj.pk).name == "netops"
