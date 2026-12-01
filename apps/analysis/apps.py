from django.apps import AppConfig
from django.conf import settings


class AnalysisConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "analysis"
    verbose_name = "分析（路径追踪 / 资产分析）"

    # 本 app 无模型信号；Saver 注册在 configs.apps.ConfigsConfig.ready()。
    # 运行监控的任务时间埋点挂在 Celery 信号上，web / worker / beat 都要连。
    def ready(self) -> None:
        from analysis.monitor.task_clock import connect_signals
        from analysis.tasks import rebuild_access_flows
        from core.tasktypes import register_stage, register_task_type

        connect_signals()

        # 访问流重建：配置保存后由 configs.trigger 建 Task，单阶段执行；
        # 不给用户手工建（creatable=False），只能由配置链路或管理命令触发。
        register_task_type(settings.ACCESS_FLOW_TASK_TYPE, "访问流重建", first_stage=settings.ACCESS_FLOW_TASK_TYPE, creatable=False)
        register_stage(settings.ACCESS_FLOW_TASK_TYPE, "访问流重建", rebuild_access_flows)
