"""collation 无关 i-lookup 的回归测试。

全库 collation 统一为 ``utf8mb4_0900_as_cs`` 后，MySQL 的内置 i-lookups
（编译成 ``LIKE``）失去大小写不敏感——登录 / 注册查重 / 搜索会静默失效。
``netops.lookups`` 重写为 ``UPPER(lhs)`` + Python 侧大写化 rhs，本文件锁住
这个行为：任意大小写组合都能匹配。
"""

import pytest

from core.models import User

pytestmark = pytest.mark.django_db


def test_iexact_and_pattern_lookups_are_case_insensitive():
    User.objects.create_user("Alice-01", password="x")

    assert User.objects.filter(username__iexact="alice-01").exists()
    assert User.objects.filter(username__iexact="ALICE-01").exists()
    assert User.objects.filter(username__icontains="LICE").exists()
    assert User.objects.filter(username__icontains="lice").exists()
    assert User.objects.filter(username__istartswith="alice").exists()
    assert User.objects.filter(username__iendswith="-01").exists()
    # 字面值语义：iexact 的通配符不生效（转义沿用内置实现）
    assert not User.objects.filter(username__iexact="alice-0_").exists()


def test_iexact_none_still_does_not_match():
    User.objects.create_user("Bob-02", password="x")

    assert not User.objects.filter(username__iexact=None).exists()
    assert not User.objects.filter(username__icontains="carol").exists()
