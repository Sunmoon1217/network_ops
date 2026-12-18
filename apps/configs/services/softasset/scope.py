"""域名资产内外网判定的设备分组查询（configs → assets 的唯一依赖点）。

``build.py`` 保持零外部 import（AST 边界测试钉住），外网设备集合由调用方
查好注入；本模块只做「分组名 → 设备 id 集合」的一次只读查询。
"""

from django.conf import settings

from assets.models import DeviceGroupMember


def external_gtm_device_ids() -> set[int]:
    """外网 GTM 设备 id 集合：设备分组 ``settings.EXTERNAL_GTM_GROUP``（默认「外网GTM」）的成员。

    名单内 = 外网，其余 = 内网；分组未建时为空集（全部按内网）。
    """
    return set(DeviceGroupMember.objects.filter(group__name=settings.EXTERNAL_GTM_GROUP).values_list("device_id", flat=True))
