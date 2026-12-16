"""双入口静态托管契约：Django 托管必须单独处理大屏。

`index.html` / `dashboard.html` 是 Vite 的两个入口，共用同一份 main chunk，靠页面里的
`#app` / `#dashboard` 决定挂载哪个应用。只要大屏请求被 SPA 兜底换成主站 index.html，
页面里就没有 `#dashboard`，大屏表现为空白（甚至被主站路由守卫弹回登录）。

Django 的 `vue_index` 兜底只回主站，谁都不能把大屏请求交给它；vite dev 由
dashboardEntryPlugin（frontend/vite.config.ts）做同一件事。
"""

import re

import pytest
from django.conf import settings
from django.test import Client
from django.urls import resolve

from netops import views


@pytest.mark.django_db
def test_django_serves_each_entry_from_its_own_html(tmp_path, monkeypatch):
    """两个入口各返回自己的 html；SPA 兜底仍然只回主站 index.html。"""
    (tmp_path / "index.html").write_text('<div id="app"></div>', encoding="utf-8")
    (tmp_path / "dashboard.html").write_text('<div id="dashboard"></div>', encoding="utf-8")
    monkeypatch.setattr(views, "FRONTEND", tmp_path)

    for path in ("/dashboard.html", "/dashboard", "/dashboard/"):
        assert resolve(path).func is views.vue_dashboard

    client = Client()
    for path in ("/dashboard.html", "/dashboard", "/dashboard/"):
        res = client.get(path)
        assert res.status_code == 200
        assert res.headers["Content-Type"].startswith("text/html")
        assert b'id="dashboard"' in res.content

    # 根路径专门留给免认证的大屏（302 到 /dashboard）；其余前端路由仍由 SPA 兜底回主站。
    root = client.get("/")
    assert root.status_code == 302
    assert root.headers["Location"] == "/dashboard"
    assert b'id="app"' in client.get("/devices").content


@pytest.mark.django_db
def test_django_dashboard_entry_missing_is_not_replaced_by_index(tmp_path, monkeypatch):
    """大屏 html 没构建时明确 404，不能悄悄回退到主站 index.html。"""
    (tmp_path / "index.html").write_text('<div id="app"></div>', encoding="utf-8")
    monkeypatch.setattr(views, "FRONTEND", tmp_path)

    res = Client().get("/dashboard.html")
    assert res.status_code == 404
    assert b'id="app"' not in res.content


@pytest.mark.parametrize("dockerfile_name", ["dockerfile", "dockerfile.code"])
def test_image_build_rejects_dist_without_dashboard_entry(dockerfile_name):
    """镜像构建要校验两个入口都在：只 COPY 了 index.html 的旧 dist 会让大屏 404。"""
    text = (settings.BASE_DIR / "docker" / dockerfile_name).read_text(encoding="utf-8")

    assert re.search(r"\[ ! -f \S*/dashboard\.html \]", text)
