"""
ASGI config for netops project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "netops.settings")

django_asgi_app = get_asgi_application()

from django_mcp import mount_mcp_server

import assets.mcp.tools  # noqa: F401 — import 即注册 MCP 工具

application = mount_mcp_server(django_http_app=django_asgi_app, mcp_base_path="/mcp")
