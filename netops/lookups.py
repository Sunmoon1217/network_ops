"""collation 无关的 i-lookups：iexact / icontains / istartswith / iendswith。

背景：MySQL 把这四个 lookup 编译成 ``LIKE``，大小写不敏感依赖列 collation；
全库统一 ``utf8mb4_0900_as_cs``（configs.0007）后 ``LIKE`` 变敏感，登录
（``UsernameField`` 强制 iexact）、注册查重、各处 ``icontains`` 搜索静默失效。
PostgreSQL 的实现是两侧 ``UPPER``（见 postgresql/operations.py ``lookup_cast``），
与 collation 无关。

这里继承四个内置 lookup、只改两处：``UPPER(lhs)`` 包一层、rhs 参数在 Python
侧 ``.upper()``——SQL 与参数都归一成大写，行为与 collation 无关，PG / MySQL
一致。通配符转义（``%`` ``_``）沿用内置实现，``iexact`` 仍按字面值匹配。
rhs 为表达式（``F()`` / ``Value()`` 以外的引用）时不做大写化（项目内无此用法）。

注册见 ``core.apps.ready``（覆盖 Field / CharField / TextField 上的内置注册，
全部 CharField 系字段与 admin 搜索、``UsernameField`` 登录一并生效）。
collation 策略全貌见 handbook/deploy.md「跨库差异」表。
"""

from django.db.models import CharField, Field, TextField
from django.db.models.lookups import IContains, IEndsWith, IExact, IStartsWith


class _UpperLhsMixin:
    """lhs 包 ``UPPER()``、rhs 参数 Python 侧大写化的公共实现。"""

    def process_lhs(self, compiler, connection, lhs=None):
        lhs_sql, lhs_params = super().process_lhs(compiler, connection, lhs)
        return f"UPPER({lhs_sql})", lhs_params

    def process_rhs(self, compiler, connection):
        rhs_sql, params = super().process_rhs(compiler, connection)
        if params:
            params = [param.upper() if isinstance(param, str) else param for param in params]
        return rhs_sql, params


class CollationSafeIExact(_UpperLhsMixin, IExact):
    """UPPER(lhs) 与大写化 rhs 的相等匹配（通配符已转义、按字面值）。"""


class CollationSafeIContains(_UpperLhsMixin, IContains):
    """UPPER(lhs) LIKE '%大写化词%'。"""


class CollationSafeIStartsWith(_UpperLhsMixin, IStartsWith):
    """UPPER(lhs) LIKE '大写化词%'。"""


class CollationSafeIEndsWith(_UpperLhsMixin, IEndsWith):
    """UPPER(lhs) LIKE '%大写化词'。"""


def register_collation_safe_lookups() -> None:
    """覆盖内置 i-lookup 注册：让字典查找落在类自己的 MRO 上。

    Field 层管非 CharField 系（如 GenericIPAddressField），
    CharField / TextField 层管自己的字典（MRO 上子类字典优先于 Field）。
    """
    for field_cls in (Field, CharField, TextField):
        field_cls.register_lookup(CollationSafeIExact)
        field_cls.register_lookup(CollationSafeIContains)
        field_cls.register_lookup(CollationSafeIStartsWith)
        field_cls.register_lookup(CollationSafeIEndsWith)
