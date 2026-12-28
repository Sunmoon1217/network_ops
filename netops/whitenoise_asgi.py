"""Whitenoise ASGI 适配：消除 "StreamingHttpResponse must consume synchronous iterators" 警告。

警告机制：Whitenoise 在 ASGI 下对静态文件返回 ``WhiteNoiseFileResponse``（同步迭代器流式
响应），Django 的 ``ASGIHandler.send_response`` 消费时发此警告并全量缓冲。物化（``streaming
= False`` + 预读 ``content``）后行为与原警告路径完全等价（本来就全量缓冲），只是不再告警；
静态文件体积小，无内存风险。背景见 handbook/deploy.md「静态资源与警告」。
"""

from __future__ import annotations

from django.http import HttpResponse
from whitenoise.middleware import WhiteNoiseFileResponse, WhiteNoiseMiddleware


class MaterializedFileResponse(HttpResponse, WhiteNoiseFileResponse):
    """物化版静态响应：一次读入，Django ASGI handler 不再发流式警告。

    基类同时取 ``HttpResponse``（可写 ``content``，``streaming`` 为 False）与
    ``WhiteNoiseFileResponse``（沿用其不写默认头的行为）；mixin 构造器只做属性赋值，
    两条 ``__init__`` 都跑不冲突。
    """

    def __init__(self, from_file, *args, **kwargs):
        HttpResponse.__init__(self, *args, **kwargs)
        WhiteNoiseFileResponse.__init__(self, (), *args, **kwargs)
        # 不走 FileResponse 的同步分块迭代器包装：直接读全文件设 content，句柄立刻
        # 关闭（否则会挂在本对象的资源回收上）。空内容（304 / 空文件）传 ()。
        if hasattr(from_file, "read"):
            with from_file:
                self.content = from_file.read()
        else:
            self.content = b""
        self._resource_closers.clear()


class NetopsWhiteNoiseMiddleware(WhiteNoiseMiddleware):
    """把 Whitenoise 的静态文件响应换成物化版；WSGI 路径不经过这条链，不受影响。"""

    @staticmethod
    def serve(static_file, request):
        response = static_file.get_response(request.method, request.META)
        status = int(response.status)
        http_response = MaterializedFileResponse(response.file or (), status=status)
        # Remove default content-type
        del http_response["content-type"]
        for key, value in response.headers:
            http_response[key] = value
        return http_response
