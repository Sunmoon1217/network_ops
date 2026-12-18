from django.urls import include, path
from rest_framework.routers import SimpleRouter
from rest_framework.urls import app_name

from . import auth, grafana, preferences, sls, views

router = SimpleRouter(trailing_slash=True)
# 任务工作流：新建任务即投递采集阶段，阶段只读
router.register(r"tasks", views.TaskViewSet, basename="task")
router.register(r"stages", views.StageViewSet, basename="stage")
# 周期任务目录（只读台账 + 开关，开关写 PeriodicTask.enabled）
router.register(r"schedule-tasks", views.ScheduleTaskViewSet, basename="schedule-task")
# SLS 日志查询的登记项（只读，维护走 admin）
router.register(r"sls-projects", sls.SlsProjectViewSet, basename="sls-project")
router.register(r"sls-logstores", sls.SlsLogstoreViewSet, basename="sls-logstore")
router.register(r"sls-query-templates", sls.SlsQueryTemplateViewSet, basename="sls-query-template")

app_name = "core-api"  # noqa: F811
urlpatterns = [
    # auth / me 是横切入口，留在 /api/ 根下；域资源一律进 /api/core/
    path("auth/register/", auth.register, name="register"),
    path("auth/login/", auth.login, name="login"),
    path("auth/change-password/", auth.changepassword, name="change-password"),
    path("auth/logout/", auth.logout, name="logout"),
    path("me/", auth.me, name="me"),
    # 前端界面偏好（表格列宽等），按用户存取
    path("me/preferences/", preferences.preferences, name="preferences"),
    path("core/integrations/", views.IntegrationHealthView.as_view(), name="integration-health"),
    path("core/sls/query/", sls.SlsQueryView.as_view(), name="sls-query"),
    path("core/grafana/instances/", grafana.GrafanaInstancesView.as_view(), name="grafana-instances"),
    path("core/grafana/dashboards/", grafana.GrafanaDashboardsView.as_view(), name="grafana-dashboards"),
    path("core/grafana/panels/", grafana.GrafanaPanelsView.as_view(), name="grafana-panels"),
    path("core/", include(router.urls)),
]
