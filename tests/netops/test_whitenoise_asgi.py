"""NetopsWhiteNoiseMiddleware：静态响应必须物化，且 ASGI handler 消费时不再告警。"""

import asyncio
import warnings
from io import BytesIO

from django.core.handlers.asgi import ASGIHandler
from django.test import RequestFactory
from whitenoise.base import StaticFile
from whitenoise.responders import Response as WNResponse

from netops.whitenoise_asgi import NetopsWhiteNoiseMiddleware

CONTENT = b"sourceMappingURL=hello" * 100


class _FakeFile(BytesIO):
    """模拟 whitenoise 的 StaticFile 包装（带 close 的文件对象）。"""


def _make_static_file(content: bytes = CONTENT) -> StaticFile:
    return StaticFile.__new__(StaticFile)


def _serve(content: bytes = CONTENT):
    """走一遍 serve()：伪造 StaticFile.get_response，返回中间件产出的响应。"""

    class _StaticFile:
        def get_response(self, method, environ):
            return WNResponse(status=200, headers=[("Content-Type", "application/octet-stream")], file=_FakeFile(content))

    request = RequestFactory().get("/static/x.map")
    return NetopsWhiteNoiseMiddleware.serve(_StaticFile(), request)


def test_serve_materializes_response():
    response = _serve()
    assert response.streaming is False
    assert response.content == CONTENT
    assert response.headers["Content-Type"] == "application/octet-stream"


def test_asgi_send_response_no_warning():
    response = _serve()
    sent = []

    async def send(message):
        sent.append(message)

    async def run():
        handler = ASGIHandler.__new__(ASGIHandler)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            await handler.send_response(response, send)
        return caught

    caught = asyncio.run(run())
    assert not [w for w in caught if "synchronous iterators" in str(w.message)]
    body = b"".join(m.get("body", b"") for m in sent)
    assert body == CONTENT
    assert sent[-1].get("more_body", False) is False


def test_empty_file_served_as_empty():
    class _StaticFile:
        def get_response(self, method, environ):
            return WNResponse(status=200, headers=[], file=())

    request = RequestFactory().get("/static/empty")
    response = NetopsWhiteNoiseMiddleware.serve(_StaticFile(), request)
    assert response.streaming is False
    assert response.content == b""
