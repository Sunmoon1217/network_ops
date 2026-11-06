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

from django.conf import settings

if settings.MCP_ENABLED:
    from django_mcp import mount_mcp_server

    import assets.mcp.tools  # noqa: F401 — import 即注册 MCP 工具
    from netops.mcp_gateway import McpGatewayMiddleware

    # /mcp（SSE）挂进同一个 ASGI 应用，外面包 Token 鉴权 + 限流网关；其余路径归 Django。
    application = McpGatewayMiddleware(mount_mcp_server(django_http_app=django_asgi_app, mcp_base_path="/mcp"), base_path="/mcp")
else:
    application = django_asgi_app
