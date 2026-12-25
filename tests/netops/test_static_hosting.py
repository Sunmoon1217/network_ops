"""静态托管链路：whitenoise 中间件兜 /static/，生产（DEBUG=False）不再依赖 DEBUG 门控的路由。"""

from django.conf import settings


def test_whitenoise_middleware_sits_right_after_security():
    """whitenoise 必须紧跟 SecurityMiddleware（官方要求，也保证在会话/CSRF 之前拦截 /static/）。"""
    middleware = settings.MIDDLEWARE
    assert middleware.index("netops.whitenoise_asgi.NetopsWhiteNoiseMiddleware") == middleware.index("django.middleware.security.SecurityMiddleware") + 1


def test_static_storage_is_whitenoise_compressed():
    """collectstatic 产出预压缩文件，由 whitenoise 按客户端能力下发。"""
    assert settings.STORAGES["staticfiles"]["BACKEND"] == "whitenoise.storage.CompressedStaticFilesStorage"
