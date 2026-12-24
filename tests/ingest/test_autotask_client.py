"""autotask 采集器单接口契约：设备展示信息（常用命令）。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from ingest.collectors.autotask import client


def _http_client(status_code: int, body: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body
    http = MagicMock()
    http.__aenter__ = AsyncMock(return_value=http)
    http.__aexit__ = AsyncMock(return_value=False)
    http.post = AsyncMock(return_value=response)
    return http


def test_fetch_device_display_info_posts_ip_and_command_config():
    http = _http_client(200, {"message": "display interface brief"})
    with (
        patch.object(client, "_config", new=AsyncMock(return_value={"base_url": "http://at.example.com", "timeout": 30})),
        patch.object(client, "AsyncClient", return_value=http),
    ):
        result = asyncio.run(client.fetch_device_display_info("10.0.0.1"))

    assert result == {"message": "display interface brief"}
    http.post.assert_awaited_once_with(
        "http://at.example.com/devices/device-display-info/",
        json={"distination_ip": "10.0.0.1", "config": "command"},
    )
