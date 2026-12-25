"""域名的纯工具归一：小写 / 去尾点 / 通配符统一 ``*.`` 前缀 / 合法性校验。

被 Saver 写库与访问流展开（``configs.signature``）共用，避免「同一域名两种写法」
在库里或流键上分裂。单标签串（不含点）不当域名，防止把非法地址当成域名收进来。
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$")
_MAX_LEN = 253


def canon_domain_or_none(value: Any) -> str | None:
    """域名规范化，合法返回归一文本（含 ``*.`` 通配），非法或空返回 None。

    规则：去首尾引号/空白 → 小写 → 去末尾点；``.example.com`` 与 ``*.example.com``
    统一成 ``*.example.com``；要求至少两段、末段不能全数字（挡掉像 IP 的脏值）；
    之后只允许出现在开头一个 ``*``。
    """
    text = str(value or "").strip().strip('"').strip("'").strip().lower().rstrip(".")
    if not text:
        return None
    wildcard = False
    if text.startswith("*."):
        wildcard = True
        text = text[2:]
    elif text.startswith("."):
        wildcard = True
        text = text[1:]
    if "*" in text:
        return None
    length = len(text) + (2 if wildcard else 0)
    if length > _MAX_LEN:
        return None
    labels = text.split(".")
    if len(labels) < 2 or labels[-1].isdigit():
        return None
    if any(not label or len(label) > 63 or not _LABEL_RE.match(label) for label in labels):
        return None
    try:
        ipaddress.ip_address(text)
        return None
    except ValueError:
        pass
    return f"*.{text}" if wildcard else text


__all__ = ["canon_domain_or_none"]
