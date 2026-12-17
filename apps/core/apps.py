from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "核心模块"

    def ready(self):
        """登记平台自身的任务词汇：集成探活只记异常，失败记录也要有中文类型/阶段名。"""
        from django.conf import settings

        from netops import lookups

        lookups.register_collation_safe_lookups()

        from core.tasks import probe_integration_health
        from core.tasktypes import register_stage, register_task_type

        register_task_type(settings.INTEGRATION_PROBE_TASK_TYPE, "集成探活", first_stage=settings.INTEGRATION_PROBE_TASK_TYPE, creatable=False)
        register_stage(settings.INTEGRATION_PROBE_TASK_TYPE, "集成探活", probe_integration_health)
