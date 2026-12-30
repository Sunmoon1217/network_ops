"""系统配置注册表：所有入库配置项的 schema、默认值与读取时机。

纯数据模块（不 import Django），供两侧共用：
- 启动前 ``netops.settings.env`` 按 scope=startup 的项解析 env / secret 文件；
- 启动后 ``apps.core.config`` 按 scope=runtime 的项从 ``core.ConfigSetting`` 现读；
- ``manage.py seed config`` 负责把全部配置的默认值与环境变量覆盖写入数据库。

key 同时是原环境变量名；所有配置项都登记在这里，settings / 消费方 / 播种命令不各自维护白名单。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Scope = Literal["startup", "runtime"]
ValueType = Literal["int", "str", "bool", "list"]


@dataclass(frozen=True)
class SettingSpec:
    """一项入库系统配置：键名即原环境变量名。"""

    key: str
    scope: Scope
    type: ValueType
    default: Any
    help: str
    group: str = "general"
    secret: bool = False
    file_fallback: bool = False
    env_defaults: dict[str, Any] = field(default_factory=dict)
    normalize: Literal["upper", "lower"] | None = None

    def default_for(self, env_name: str) -> Any:
        """按 DJANGO_ENV 档位取代码默认值（未配置档位回落 default）。"""
        return self.env_defaults.get(env_name, self.default)


SETTING_SPECS: tuple[SettingSpec, ...] = (
    # ── 启动前：进程启动时从 env / settings 读取，DB 行只做镜像 ──
    SettingSpec("DJANGO_ENV", "startup", "str", "dev", "运行环境档位：dev / prod", "core"),
    SettingSpec(
        "DJANGO_SECRET_KEY",
        "startup",
        "str",
        "django-insecure-bua49zfleexo##5iy2q^dm@880a5kdvh5q6%1zss&p#xe1y13$",
        "Django 密钥（*_FILE > 同名环境变量 > dev 兜底），prod 必填",
        "security",
        secret=True,
        file_fallback=True,
    ),
    SettingSpec("DJANGO_DEBUG", "startup", "bool", True, "Django DEBUG 开关（prod 硬覆盖为 False）", "security"),
    SettingSpec("DJANGO_LOG_LEVEL", "startup", "str", "INFO", "业务日志级别（INFO / WARNING / ERROR 等）", "logging", normalize="upper"),
    SettingSpec("DJANGO_ALLOWED_HOSTS", "startup", "list", ["*"], "允许的 Host 列表（逗号分隔）", "security"),
    SettingSpec("DJANGO_CSRF_TRUSTED_ORIGINS", "startup", "list", [], "CSRF 可信来源（逗号分隔，正常拓扑留空）", "security"),
    SettingSpec("DB_ENGINE", "startup", "str", "mysql", "数据库后端：mysql / postgresql（其它值拒绝启动）", "database", normalize="lower"),
    SettingSpec("DB_NAME", "startup", "str", "netops", "数据库名", "database"),
    SettingSpec("DB_USER", "startup", "str", "netops", "数据库账号（*_FILE > 环境变量 > 默认）", "database", file_fallback=True),
    SettingSpec("DB_PASSWORD", "startup", "str", "netops_password", "数据库密码（*_FILE > 环境变量 > 默认）", "database", secret=True, file_fallback=True),
    SettingSpec("DB_HOST", "startup", "str", "127.0.0.1", "数据库地址（生产不沿用默认）", "database"),
    SettingSpec("DB_PORT", "startup", "int", 3306, "数据库端口（未设置时按 DB_ENGINE 取默认：MySQL 3306 / PG 5432）", "database"),
    SettingSpec("REDIS_HOST", "startup", "str", "127.0.0.1", "Redis 地址（生产不沿用默认）", "redis"),
    SettingSpec("REDIS_PORT", "startup", "int", 6379, "Redis 端口", "redis"),
    SettingSpec("REDIS_DB", "startup", "int", 0, "Redis DB 编号", "redis"),
    SettingSpec("REDIS_PASSWORD", "startup", "str", "", "Redis 密码（留空 = 不启用）", "redis", secret=True),
    SettingSpec("MCP_ENABLED", "startup", "bool", True, "MCP 出口总开关（0 = /mcp 明确回 404）；dev 开 / prod 关", "mcp", env_defaults={"prod": False}),
    SettingSpec(
        "DJANGO_API_DOCS_REQUIRE_LOGIN",
        "startup",
        "bool",
        False,
        "OpenAPI 文档是否需要登录；dev 否 / prod 是",
        "api",
        env_defaults={"prod": True},
    ),
    SettingSpec("CONFIG_REPO_PATH", "startup", "str", "data/config_repo", "Git 配置仓库根目录", "paths"),
    SettingSpec("DASHBOARD_LINKS_FILE", "startup", "str", "conf/links.json", "链路种子文件路径（可选，缺失时命令跳过）", "paths"),
    SettingSpec("INSPECTION_SEED_FILE", "startup", "str", "conf/inspection.csv", "巡检目标种子文件路径（可选，缺失时命令跳过）", "paths"),
    # 周期任务的首次播种值（以 django_celery_beat 表为最终权威；DB 行仅做启动快照）
    SettingSpec("DASHBOARD_COLLECT_SECONDS", "startup", "int", 180, "大屏设备组采集周期（秒）", "schedule"),
    SettingSpec("DASHBOARD_AUTOTASK_SECONDS", "startup", "int", 600, "大屏工单采集周期（秒）", "schedule"),
    SettingSpec("DASHBOARD_LINK_REFRESH_SECONDS", "startup", "int", 180, "大屏链路缓存刷新周期（秒）", "schedule"),
    SettingSpec("INTEGRATION_PROBE_SECONDS", "startup", "int", 300, "外部连接探活周期（秒）", "schedule"),
    SettingSpec("ALIYUN_SLB_SYNC_SECONDS", "startup", "int", 86400, "阿里云 SLB 同步周期（秒）", "schedule"),
    SettingSpec("INTERNET_SOFT_REBUILD_SECONDS", "startup", "int", 86400, "软资产大表重建周期（秒）", "schedule"),
    SettingSpec("INSPECTION_PRUNE_HOUR", "startup", "str", "6", "巡检日表滚存-小时", "schedule"),
    SettingSpec("INSPECTION_PRUNE_MINUTE", "startup", "str", "40", "巡检日表滚存-分钟", "schedule"),
    # 进程 / 容器启动参数（shell / entrypoint 读取，DB 行做台账镜像）
    SettingSpec("MIGRATE_ON_START", "startup", "bool", True, "容器 app 启动是否自动 migrate（1/0）", "process"),
    SettingSpec("CELERY_LOGLEVEL", "startup", "str", "info", "Celery worker / beat 日志级别", "process"),
    SettingSpec("CELERY_MAX_TASKS_PER_CHILD", "startup", "int", 50, "Celery 子进程处理多少任务后重建（0 = 不轮换）", "process"),
    SettingSpec("CELERY_QUEUES", "startup", "str", "celery,access_flow", "worker 消费队列（-Q）", "process"),
    SettingSpec("GUNICORN_WORKERS", "startup", "int", 1, "gunicorn worker 进程数", "process"),
    SettingSpec("GUNICORN_TIMEOUT", "startup", "int", 30, "gunicorn 单请求超时（秒）", "process"),
    SettingSpec("GUNICORN_GRACEFUL_TIMEOUT", "startup", "int", 30, "gunicorn 平滑重启等待上限（秒）", "process"),
    SettingSpec("GUNICORN_KEEP_ALIVE", "startup", "int", 2, "gunicorn keep-alive 空闲秒数", "process"),
    SettingSpec("GUNICORN_MAX_REQUESTS", "startup", "int", 0, "gunicorn 处理多少请求后重启（0 = 不重启）", "process"),
    SettingSpec("GUNICORN_MAX_REQUESTS_JITTER", "startup", "int", 0, "gunicorn max-requests jitter", "process"),
    SettingSpec("GUNICORN_LOG_LEVEL", "startup", "str", "info", "gunicorn 日志级别", "process"),
    # ── 启动后：消费方从数据库现读，admin 可改（短 TTL 缓存） ──
    SettingSpec(
        "ACCESS_FLOW_DISPATCH",
        "runtime",
        "bool",
        True,
        "访问流重建投递总开关：关闭时配置保存不建任务，已排队任务执行时直接跳过",
        "access_flow",
    ),
    SettingSpec(
        "ACCESS_FLOW_RETRY_SECONDS",
        "runtime",
        "int",
        2,
        "访问流任务设备锁被占后的重试间隔（秒）；150 次上限按此间隔累加",
        "access_flow",
    ),
    SettingSpec(
        "ACCESS_FLOW_WRITE_THREADS",
        "runtime",
        "int",
        4,
        "访问流重建 worker 内写库分组并发写库的线程数（0/1 = 首组后也顺序写）",
        "access_flow",
    ),
    SettingSpec(
        "ACCESS_FLOW_SHARD_SIZE",
        "runtime",
        "int",
        5000,
        "访问流写库每组的流键数（按策略边界取整，一条策略不跨组）",
        "access_flow",
    ),
    SettingSpec("DASHBOARD_LINK_WINDOW_HOURS", "runtime", "int", 3, "大屏链路折线窗口（小时），改完下一轮缓存刷新生效", "dashboard"),
    SettingSpec("DASHBOARD_LINK_CACHE_TTL", "runtime", "int", 600, "大屏链路缓存 TTL（秒），应大于刷新周期，Zabbix 抖动时保留上一份", "dashboard"),
    SettingSpec(
        "DASHBOARD_PAYLOAD_VIA_REDIS",
        "runtime",
        "bool",
        False,
        "大屏 payload 投递方案：False = 随消息直投；True = 暂存 Redis、只投 key",
        "dashboard",
    ),
    SettingSpec("DASHBOARD_PAYLOAD_TTL", "runtime", "int", 600, "大屏 payload Redis 暂存 TTL（秒），仅 C 方案生效", "dashboard"),
    SettingSpec("MCP_RATE_LIMIT_PER_MINUTE", "runtime", "int", 60, "MCP 匿名出口按客户端 IP 的每分钟限流（0 = 不限流）", "mcp"),
    SettingSpec(
        "NETOPS_EXTERNAL_GTM_GROUP",
        "runtime",
        "str",
        "外网GTM",
        "域名资产内外网判定用的设备分组名：组内设备的 WideIP 归外网，其余归内网（下一轮软资产重建 / 解析生效）",
        "soft_asset",
    ),
    SettingSpec(
        "NETOPS_TEST_SECURITY_ZONE",
        "runtime",
        "str",
        "测试区",
        "设备环境判定用的安全区名称：安全区为该值的设备归测试环境，其余（含未设安全区）归生产环境（下一轮软资产重建 / 解析生效）",
        "soft_asset",
    ),
    SettingSpec(
        "NETOPS_BOUNDARY_GROUP_KEYWORDS",
        "runtime",
        "list",
        [{"生产": ["INT-BR", "INT-LLB"], "测试": ["TEST-LLB"]}],
        "互联网资产统计的设备分组：单元素列表包一个 dict，键=环境名，值=关键字数组；``Device.hostname`` 整段子串命中（大小写不敏感）即归该环境，建议用带连字符整段",
        "soft_asset",
    ),
)

SETTINGS: dict[str, SettingSpec] = {spec.key: spec for spec in SETTING_SPECS}
STARTUP_SPECS: tuple[SettingSpec, ...] = tuple(spec for spec in SETTING_SPECS if spec.scope == "startup")
RUNTIME_SPECS: tuple[SettingSpec, ...] = tuple(spec for spec in SETTING_SPECS if spec.scope == "runtime")
SETTING_KEY_CHOICES = [(spec.key, spec.key) for spec in SETTING_SPECS]
