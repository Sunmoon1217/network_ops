from django.apps import AppConfig


class AnalysisConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "analysis"
    verbose_name = "分析（路径追踪 / 资产分析）"

    # 本 app 无模型信号；Saver 注册在 configs.apps.ConfigsConfig.ready()。
    # 运行监控的任务时间埋点挂在 Celery 信号上，web / worker / beat 都要连。
    def ready(self) -> None:
        from analysis.monitor.task_clock import connect_signals

        connect_signals()
