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
        from analysis.tasks import rebuild_access_flows, run_inspection_prune_stage, run_inspection_write_stage, write_dashboard
        from core.tasktypes import register_stage, register_task_type

        connect_signals()

        # 访问流重建：配置保存后由 configs.trigger 建 Task，单阶段执行；
        # 不给用户手工建（creatable=False），只能由配置链路或管理命令触发。
        register_task_type(settings.ACCESS_FLOW_TASK_TYPE, "访问流重建", first_stage=settings.ACCESS_FLOW_TASK_TYPE, creatable=False)
        register_stage(settings.ACCESS_FLOW_TASK_TYPE, "访问流重建", rebuild_access_flows)

        # 巡检：每日 tick 到点建一条 Task（采集 → 写库两阶段），tick 本身不建任务。
        # 采集阶段由 ingest 注册（inspection_collect），这里注册任务类型与写库阶段。
        register_task_type(settings.INSPECTION_RUN_TASK_TYPE, "巡检", first_stage="inspection_collect", creatable=False)
        register_stage("inspection_write", "巡检写库", run_inspection_write_stage)

        # 巡检滚存：beat 每日建一条 Task，单阶段清理。
        register_task_type(settings.INSPECTION_PRUNE_TASK_TYPE, "巡检滚存", first_stage=settings.INSPECTION_PRUNE_TASK_TYPE, creatable=False)
        register_stage(settings.INSPECTION_PRUNE_TASK_TYPE, "巡检滚存", run_inspection_prune_stage)

        # 大屏写库：高频心跳，成功不入表，失败时由 record_failed_task 补记录
        register_task_type(settings.DASHBOARD_WRITE_TASK_TYPE, "大屏写库", first_stage=settings.DASHBOARD_WRITE_TASK_TYPE, creatable=False)
        register_stage(settings.DASHBOARD_WRITE_TASK_TYPE, "大屏写库", write_dashboard)
