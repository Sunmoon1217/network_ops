"""ASGI / MCP 入口的模块导入顺序契约：不得在 Django 初始化前 import apps 下的包。

``netops/asgi.py`` 在设置 DJANGO_SETTINGS_MODULE 与调用 get_asgi_application() 之前就
import ``netops.mcp``；而 ``apps/`` 要等 settings 包加载时才插入 sys.path。因此
``netops.mcp`` 顶层不能 import ``core``（或任何 apps 包），否则 gunicorn 启动会直接
ModuleNotFoundError。这里用独立子进程模拟“未启动 Django”的真实导入环境。
"""

import os
import subprocess
import sys

from django.conf import settings


def _import_in_fresh_process(module: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ}
    env.pop("DJANGO_SETTINGS_MODULE", None)
    return subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_mcp_imports_without_django_setup():
    proc = _import_in_fresh_process("netops.mcp")
    assert proc.returncode == 0, proc.stderr


def test_asgi_imports_from_scratch():
    proc = _import_in_fresh_process("netops.asgi")
    assert proc.returncode == 0, proc.stderr
