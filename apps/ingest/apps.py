from django.apps import AppConfig


class OperatorConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ingest"  # 2026-09 由 ingest 改名：作用域是「数据采集与解析入库」（采、解、存三段）
    # label 是**迁移历史的主键**（django_migrations.app 全是 'operator'），改它会让已有库的
    # 迁移记录对不上——目录与 name 可以改，label 永远不动。类名 OperatorConfig 同理保留。
    label = "operator"
    verbose_name = "数据摄入（采集与解析入库）"

    def ready(self):
        # Saver 注册点已随 Registry 迁到 configs.apps（本域不再负责触发）
        self._register_config_ingest_hook()
        self._register_integrations()
        self._register_task_vocabulary()

    def _register_config_ingest_hook(self):
        """configs 不许 import ingest：后台新建 DeviceConfig 后的任务投递由本域注册。"""
        from configs.hooks import register_device_config_ingestor
        from ingest.workflow import schedule_config_job

        register_device_config_ingestor(lambda config: schedule_config_job(config.pk))

    def _register_integrations(self):
        """把本域用到的外部系统 provider 登记进 core（方向：域 → core）。

        Zabbix 的 client 单例住在 ``core/integrations/providers/zabbix/``，但「本项目用不用
        Zabbix、用哪个实例」是采集域的决定，所以注册动作在这里——core 只提供注册表，
        自己不 import 任何具体系统（``tests/core/test_layering.py`` 守着这条）。
        """
        from core.integrations import register_provider
        from core.integrations.providers.zabbix import ZabbixProvider

        register_provider(ZabbixProvider())

    def _register_task_vocabulary(self):
        """把 ingest 的任务类型 / 阶段词汇登记进 core 注册表（方向：域 → core）。

        core 只按 key 反查，见 ``handbook/tasks.md``。
        """
        from django.conf import settings

        from core.tasktypes import register_stage, register_task_type
        from ingest.tasks import (
            collect_aliyun_slb_acls,
            collect_aliyun_slb_certificates,
            collect_aliyun_slb_group_detail,
            collect_aliyun_slb_instance_backends,
            collect_aliyun_slb_instance_health_rules,
            collect_aliyun_slb_instances,
            collect_aliyun_slb_listener_detail,
            collect_aliyun_slb_listeners,
            collect_aliyun_slb_server_groups,
            collect_dashboard,
            refresh_link_cache_task,
            run_collection_stage,
            run_config_parse_stage,
            run_config_storage_stage,
            run_inspection_collect_stage,
            run_inspection_prune_stage,
            run_inspection_write_stage,
            run_parsing_stage,
            run_storage_stage,
            sync_aliyun_slb,
            write_dashboard,
        )

        # 五个任务类型当前都从采集阶段起跑
        for task_type, label in (
            ("collect_config", "采集配置"),
            ("backup_config", "备份配置"),
            ("ansible_playbook", "Ansible执行"),
            ("batch_collect", "批量采集"),
            ("config_backup", "配置备份"),
        ):
            register_task_type(task_type, label, first_stage="collection")

        # 导入配置：解析（config_json 落库）→ 入库（Saver）两阶段，由 Excel 导入投递，不给用户手工建
        register_task_type("import_config", "导入配置", first_stage="config_parse", creatable=False)

        register_stage("collection", "数据采集", run_collection_stage)
        register_stage("parsing", "配置解析", run_parsing_stage)
        register_stage("storage", "数据存储", run_storage_stage)
        register_stage("config_parse", "配置解析", run_config_parse_stage)
        register_stage("config_storage", "配置入库", run_config_storage_stage)
        # 巡检采集阶段：任务类型由 analysis 注册（inspection_run），这里只登记 ingest 的实现
        register_stage("inspection_collect", "巡检采集", run_inspection_collect_stage)

        # 巡检：每日 tick 到点建一条 Task（采集 → 写库两阶段），tick 本身不建任务。
        # 采集阶段在本域注册（inspection_collect），这里登记任务类型与写库阶段。
        register_task_type(settings.INSPECTION_RUN_TASK_TYPE, "巡检", first_stage="inspection_collect", creatable=False)
        register_stage("inspection_write", "巡检写库", run_inspection_write_stage)

        # 巡检滚存：beat 每日建一条 Task，单阶段清理。
        register_task_type(settings.INSPECTION_PRUNE_TASK_TYPE, "巡检滚存", first_stage=settings.INSPECTION_PRUNE_TASK_TYPE, creatable=False)
        register_stage(settings.INSPECTION_PRUNE_TASK_TYPE, "巡检滚存", run_inspection_prune_stage)

        # 大屏写库：高频心跳，成功不入表，失败时由 record_failed_task 补记录
        register_task_type(settings.DASHBOARD_WRITE_TASK_TYPE, "大屏写库", first_stage=settings.DASHBOARD_WRITE_TASK_TYPE, creatable=False)
        register_stage(settings.DASHBOARD_WRITE_TASK_TYPE, "大屏写库", write_dashboard)

        # 大屏是高频心跳：成功不建 Task，失败由 core.tasks.record_failed_task 补一条记录。
        # 这些类型/阶段只用于失败记录展示，链路本体不通过 core 投递。
        for task_type, label, handler in (
            (settings.DASHBOARD_COLLECT_TASK_TYPE, "大屏采集", collect_dashboard),
            (settings.DASHBOARD_LINK_CACHE_TASK_TYPE, "大屏链路缓存", refresh_link_cache_task),
        ):
            register_task_type(task_type, label, first_stage=task_type, creatable=False)
            register_stage(task_type, label, handler)

        # 阿里云 SLB 拆分链（入口拆发 → 账号级无参数列表 → 逐实例 / 逐组 / 逐监听详情）：
        # 心跳口径，成功不建 Task，失败由 record_failed_task 补记录；这里只登记词汇让任务页能按类型显示。
        for task_type, label, handler in (
            (settings.ALIYUN_SLB_SYNC_TASK_TYPE, "阿里云SLB同步", sync_aliyun_slb),
            (settings.ALIYUN_SLB_INSTANCES_TASK_TYPE, "阿里云SLB实例列表", collect_aliyun_slb_instances),
            (settings.ALIYUN_SLB_LISTENERS_TASK_TYPE, "阿里云SLB监听清单", collect_aliyun_slb_listeners),
            (settings.ALIYUN_SLB_CERTIFICATES_TASK_TYPE, "阿里云SLB证书清单", collect_aliyun_slb_certificates),
            (settings.ALIYUN_SLB_ACLS_TASK_TYPE, "阿里云SLB ACL清单", collect_aliyun_slb_acls),
            (settings.ALIYUN_SLB_SERVER_GROUPS_TASK_TYPE, "阿里云SLB服务器组清单", collect_aliyun_slb_server_groups),
            (settings.ALIYUN_SLB_INSTANCE_BACKENDS_TASK_TYPE, "阿里云SLB实例默认后端", collect_aliyun_slb_instance_backends),
            (settings.ALIYUN_SLB_INSTANCE_HEALTH_RULES_TASK_TYPE, "阿里云SLB健康与规则", collect_aliyun_slb_instance_health_rules),
            (settings.ALIYUN_SLB_GROUP_DETAIL_TASK_TYPE, "阿里云SLB组后端", collect_aliyun_slb_group_detail),
            (settings.ALIYUN_SLB_LISTENER_DETAIL_TASK_TYPE, "阿里云SLB监听详情", collect_aliyun_slb_listener_detail),
        ):
            register_task_type(task_type, label, first_stage=task_type, creatable=False)
            register_stage(task_type, label, handler)
