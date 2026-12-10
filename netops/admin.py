"""admin 站点定制：把「组」「令牌」并进核心分组展示。

admin 首页按模型的 app_label 分组，Group / TokenProxy 的 app_label 是
auth / authtoken，模型归属改不动；这里在展示层把这两项并进 core 分组。
"""

from django.contrib import admin

CORE_APP_LABEL = "core"


class NetopsAdminSite(admin.AdminSite):
    """首页分组覆盖：把指定模型条目并入核心分组，原分组空了就整组隐藏。"""

    # 并进核心分组的模型（按 _meta.object_name 匹配）
    MERGE_OBJECT_NAMES = ("Group", "TokenProxy")

    def get_app_list(self, request, app_dict=None):
        app_list = super().get_app_list(request, app_dict)
        core_app = next((app for app in app_list if app.get("app_label") == CORE_APP_LABEL), None)
        if core_app is None:
            return app_list
        moved = []
        for app in list(app_list):
            if app is core_app:
                continue
            keep = [entry for entry in app["models"] if entry["object_name"] not in self.MERGE_OBJECT_NAMES]
            moved.extend(entry for entry in app["models"] if entry["object_name"] in self.MERGE_OBJECT_NAMES)
            if not keep:
                app_list.remove(app)
            elif len(keep) != len(app["models"]):
                app["models"] = keep
        core_app["models"].extend(moved)
        core_app["models"].sort(key=lambda entry: entry["name"])
        return app_list


# @admin.register 的默认 site 在装饰器导入时就绑定，换实例来不及；
# 直接换默认站点的类，注册表与 site_header 等实例属性全部保留。
admin.site.__class__ = NetopsAdminSite
