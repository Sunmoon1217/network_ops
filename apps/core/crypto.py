"""敏感配置值的对称加密 / 解密（Fernet，密钥由 Django SECRET_KEY 派生）。

只用于 ``core.ConfigSetting.secret_value``：数据库不保存明文，启动级凭据由 env / secret
文件解析后在同步时加密落库。空值一律存 NULL（``None``），不写空密文。
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

__all__ = ["InvalidToken", "decrypt_secret", "encrypt_secret"]


def _fernet() -> Fernet:
    """由当前 Django SECRET_KEY 派生 Fernet 密钥（进程启动后固定）。"""
    from django.conf import settings

    digest = hashlib.sha256(str(settings.SECRET_KEY).encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str | None) -> str | None:
    """加密明文；``None`` / 空串返回 ``None``（字段可空）。"""
    if value is None or value == "":
        return None
    return _fernet().encrypt(str(value).encode("utf-8")).decode("ascii")


def decrypt_secret(token: str | None) -> str | None:
    """解密密文；``None`` / 空串返回 ``None``；密钥不匹配或密文损坏抛 ``InvalidToken``。"""
    if not token:
        return None
    return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
