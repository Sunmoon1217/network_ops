"""Django settings 基础层：所有可被环境变量影响的配置只在这里定义一遍。

宿主直跑时 load_dotenv 把 envs/*.env 兜底补进进程环境（容器由 compose 注入）。
本文件与三个环境文件禁止 `from netops.settings import ...` / `from . import ...`（半初始化时会炸）。
环境变量全表、守卫矩阵与分层理由：handbook/settings.md
"""

import os
from pathlib import Path

from dotenv import load_dotenv

from .defaults import ENV_DEFAULTS

BASE_DIR = Path(__file__).parent.parent.parent.resolve()
ENVS_DIR = BASE_DIR / "envs"

# env 文件两份：common.env（现场值 + 本机部署拓扑）、db.env（库名 / 账号 / 凭据路径，自包含）；
# 宿主 load_dotenv 与容器 env_file 共读，语义见 envs/README.md 与 handbook/settings.md。
if os.environ.get("NETOPS_SKIP_DOTENV") != "1":
    load_dotenv(ENVS_DIR / "common.env")
    load_dotenv(ENVS_DIR / "db.env")

# pymysql 是 mysql 可选项（pyproject 的 mysql extra），默认引擎就是 mysql（见下方 DB_ENGINE），
# 按 DB_ENGINE 按需导入；默认值必须与 DB_ENGINE 一致，否则全新 clone（无 envs 实例）会跳过
# 安装却在选择引擎时撞 MySQLdb 缺失。
if os.environ.get("DB_ENGINE", "mysql").strip().lower() == "mysql":
    import pymysql

    pymysql.install_as_MySQLdb()

# 环境默认值：只在代码里定义、按 DJANGO_ENV 选一套；必须在 load_dotenv 之后读。
_ENV_NAME = os.environ.get("DJANGO_ENV", "dev")
_ENV_DEFAULTS = ENV_DEFAULTS.get(_ENV_NAME, ENV_DEFAULTS["dev"])


def _env_bool(name: str, default: bool) -> bool:
    """布尔环境变量：1/true/yes/on 为真；未设置或空串时用 default。"""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str = "") -> list[str]:
    """逗号分隔的环境变量 → 列表（去空白、丢空项）；未设置时用 default。"""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def _env_or_file(name: str, default: str = "") -> str:
    """读配置值：`<NAME>_FILE` 文件 > 同名环境变量 > default。

    `*_FILE` 指到 /run/secrets/* 时做双位置解析：envs/secrets/<同名> 存在则**优先**
    （宿主直跑），否则用原路径（容器 secrets）；两处都读不到抛 ImproperlyConfigured
    （不静默回退默认值）。其余路径（含相对路径，按 BASE_DIR 解析）原样读。
    内容 strip()，与 postgres 官方 entrypoint 的 $(cat file) 行为一致。
    详见 handbook/settings.md「凭据链」。
    """
    from django.core.exceptions import ImproperlyConfigured

    path = os.environ.get(f"{name}_FILE")
    if path:
        file = Path(path)
        if not file.is_absolute():
            file = BASE_DIR / file
        searched = None
        if str(file) == f"/run/secrets/{file.name}":
            host_file = ENVS_DIR / "secrets" / file.name
            searched = f"/run/secrets/{file.name} 或 {host_file}"
            if host_file.is_file():
                file = host_file
        try:
            return file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            hint = f"（宿主应存在 envs/secrets/{file.name}，或 bash envs/secrets/generate.sh 生成）" if searched else ""
            raise ImproperlyConfigured(f"{name}_FILE={path} 读取失败{hint}：{exc}") from exc
    return os.environ.get(name, default)


# 密钥走统一凭据链（DJANGO_SECRET_KEY_FILE > 同名环境变量 > 开发兜底）；生产必须给出前两者之一（prod.py 查原始值）。
SECRET_KEY = _env_or_file("DJANGO_SECRET_KEY", "django-insecure-bua49zfleexo##5iy2q^dm@880a5kdvh5q6%1zss&p#xe1y13$")

# 默认开；prod.py 硬覆盖为 False。
DEBUG = _env_bool("DJANGO_DEBUG", True)

# 业务日志级别（见下方 LOGGING）；默认 INFO。
LOG_LEVEL = os.environ.get("DJANGO_LOG_LEVEL", "INFO").upper()

# 默认放开（无域名阶段）；Django 校验时剥端口再比对。
ALLOWED_HOSTS = _env_list("DJANGO_ALLOWED_HOSTS", "*")

# 正常拓扑留空；只有「浏览器看到的来源 ≠ 转给 Django 的 Host」时才需要声明（带 scheme，逗号分隔）。
CSRF_TRUSTED_ORIGINS = _env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# 数据库后端：mysql（默认）/ postgresql。连接参数统一 DB_*，镜像认的 POSTGRES_* / MYSQL_*
# 由 envs/db.env 嵌套。MySQL 驱动的两阶段构建与宿主依赖见 handbook/settings.md。
DB_ENGINE = os.environ.get("DB_ENGINE", "mysql").strip().lower()

_DB_BACKENDS = {
    "postgresql": "django.db.backends.postgresql",
    "mysql": "django.db.backends.mysql",
}
_DB_PORTS = {"postgresql": "5432", "mysql": "3306"}

if DB_ENGINE not in _DB_BACKENDS:
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured(f"DB_ENGINE 只支持 {sorted(_DB_BACKENDS)}，当前是 {DB_ENGINE!r}")


# 默认值是本机语义；容器注入 DB_HOST=db 与 *_FILE。写 127.0.0.1 而不是 localhost：
# Windows 上会先试 ::1，每次连接白等约 10s（见 handbook/settings.md）。
_DATABASE: dict[str, object] = {
    "ENGINE": _DB_BACKENDS[DB_ENGINE],
    "NAME": os.environ.get("DB_NAME", "netops"),
    "USER": _env_or_file("DB_USER", "netops"),
    "PASSWORD": _env_or_file("DB_PASSWORD", "netops_password"),
    "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
    "PORT": int(os.environ.get("DB_PORT", _DB_PORTS[DB_ENGINE])),
}
if DB_ENGINE == "mysql":
    # utf8mb4 才能存四字节字符；不显式给会取决于服务端默认值。
    _DATABASE["OPTIONS"] = {"charset": "utf8mb4"}

DATABASES = {"default": _DATABASE}

# 默认本机（理由同 DB_HOST）；容器注入 REDIS_HOST=redis。redis 官方镜像没有 *_FILE。
REDIS_HOST = os.environ.get("REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.environ.get("REDIS_PORT", 6379))
REDIS_DB = int(os.environ.get("REDIS_DB", 0))
REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD", "")

if REDIS_PASSWORD:
    REDIS_URL = f"redis://:{REDIS_PASSWORD}@{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"
else:
    REDIS_URL = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL

# MCP 工具出口（/mcp）：匿名，身份与配额只到客户端 IP（netops/mcp.py）。
# MCP_ENABLED=0 时不建子应用、/mcp 回 404；限流 0 = 不限流。默认值见 settings/defaults.py。
MCP_ENABLED = _env_bool("MCP_ENABLED", _ENV_DEFAULTS["MCP_ENABLED"])
MCP_RATE_LIMIT_PER_MINUTE = int(os.environ.get("MCP_RATE_LIMIT_PER_MINUTE", "60"))

# 访问流重建链路：任务名与任务类型名的唯一定义处，背压 / 判死阈值已迁
# core.RuntimeSetting（admin 可改，见 core/runtime.py）；口径见 handbook/analysis.md。
ACCESS_FLOW_DISPATCH = _env_bool("ACCESS_FLOW_DISPATCH", True)
# 配置保存后投递的是 core.Task（任务页可见），不是裸 Celery 消息：
# 任务类型名（core.tasktypes 注册键）与执行阶段任务名分开定义。
ACCESS_FLOW_TASK_TYPE = "access_flow_rebuild"
ACCESS_FLOW_TASK = "analysis.run_access_flow_rebuild_stage"

# 大屏采集 / 写库两段链路：DASHBOARD_WRITE_TASK 是任务名的唯一定义处，
# 与 ingest.tasks 的 name= 及测试对账。payload 方案见 handbook/dashboard.md。
DASHBOARD_WRITE_TASK = "ingest.write_dashboard"
# 大屏周期链的采集侧任务名（beat 调度与 CELERY_TASK_ROUTES 共用；与 ingest/tasks.py 对账）。
DASHBOARD_COLLECT_TASK = "ingest.collect_dashboard"
DASHBOARD_LINK_CACHE_TASK = "ingest.refresh_link_cache"

# 外部连接健康探活：beat 写 core.IntegrationHealth，API 只读。任务名与 core/tasks.py 对账。
INTEGRATION_PROBE_TASK = "core.integrations.probe_all"
INTEGRATION_PROBE_SECONDS = int(os.environ.get("INTEGRATION_PROBE_SECONDS", "300"))
# 探活是高频心跳：成功不建 Task，任务级异常才补失败记录（provider down 只进 IntegrationHealth）。
INTEGRATION_PROBE_TASK_TYPE = "integration_probe"

# 域名资产内外网判定：该设备分组（组名可配）内的 GTM 产生的域名归外网，其余归内网。
EXTERNAL_GTM_GROUP = os.environ.get("NETOPS_EXTERNAL_GTM_GROUP", "外网GTM")

# 大屏 payload 投递方案：False = 随消息直投；True = 暂存 Redis、只投 key（TTL 见下一项）。
DASHBOARD_PAYLOAD_VIA_REDIS = _env_bool("DASHBOARD_PAYLOAD_VIA_REDIS", False)
DASHBOARD_PAYLOAD_TTL = int(os.environ.get("DASHBOARD_PAYLOAD_TTL", "600"))

# 设备组（zabbix）与工单 / SLB / 巡检（autotask）的采集周期：beat 投递
# ingest.collect_dashboard(source)。单位秒，必须 > 0（0 等于每轮重投）。
DASHBOARD_COLLECT_SECONDS = int(os.environ.get("DASHBOARD_COLLECT_SECONDS", "180"))
DASHBOARD_AUTOTASK_SECONDS = int(os.environ.get("DASHBOARD_AUTOTASK_SECONDS", "600"))

# 链路带宽走 Zabbix 直取 + Redis 缓存，不落库：采集清单的唯一权威在数据库（ingest 链路采集目标表），
# conf/links.json 只是种子数据（不入库、可能不存在，migrate_links_to_db 缺失时跳过）与测试夹具，路径保留给这条链路。
# 窗口小时数与缓存 TTL 已迁 core.RuntimeSetting（admin 可改）。
DASHBOARD_LINKS_FILE = os.environ.get("DASHBOARD_LINKS_FILE", "conf/links.json")
DASHBOARD_LINK_CACHE_KEY = "dashboard:link:series"
DASHBOARD_LINK_REFRESH_SECONDS = int(os.environ.get("DASHBOARD_LINK_REFRESH_SECONDS", "180"))
# 大屏是高频心跳：成功不建 Task，只有异常才补一条失败记录（record_failed_task）。
DASHBOARD_COLLECT_TASK_TYPE = "dashboard_collect"
DASHBOARD_WRITE_TASK_TYPE = "dashboard_write"
DASHBOARD_LINK_CACHE_TASK_TYPE = "dashboard_link_cache"

# 巡检：按「巡检配置」的时间点采集配置时段内的 CPU / 内存 / 接口带宽，落 ingest 日表。
# beat 每分钟触发 tick，由 DB 里的 InspectionConfig 决定是否到点（可随时在页面调整）；
# 保留天数也在 InspectionConfig（页面可改）。任务名只在这里定义一遍（与 ingest/tasks.py
# 的装饰器 name= 及测试对账）。链路与口径见 handbook/ingest.md「巡检」。
INSPECTION_TICK_TASK = "ingest.inspection_tick"
INSPECTION_DISPATCH_TASK = "ingest.dispatch_inspection"
# 巡检一次采集 = 一条 core.Task（两阶段：采集 → 写库），beat 的每分钟 tick 不建任务。
INSPECTION_RUN_TASK_TYPE = "inspection_run"
INSPECTION_COLLECT_TASK = "ingest.run_inspection_collect_stage"
INSPECTION_WRITE_TASK = "ingest.run_inspection_write_stage"
INSPECTION_PRUNE_TASK = "ingest.prune_inspection"
# 每日滚存：beat 的 prune_inspection 只建 Task，真正的清理在单阶段 handler 里执行。
INSPECTION_PRUNE_TASK_TYPE = "inspection_prune"
INSPECTION_PRUNE_STAGE_TASK = "ingest.run_inspection_prune_stage"
INSPECTION_PRUNE_HOUR = os.environ.get("INSPECTION_PRUNE_HOUR", "6")
INSPECTION_PRUNE_MINUTE = os.environ.get("INSPECTION_PRUNE_MINUTE", "40")

# 阿里云 SLB 同步链：beat 周期条目 aliyun-slb-sync 投 ingest.sync_aliyun_slb（入口只拆发）。
# 按「要不要参数」拆任务：账号级无参数列表（实例 / 监听清单 / 证书 / ACL）一次拉全存库；
# 需要参数的再逐个采集——服务器组清单逐实例（LoadBalancerId）、组后端逐组（GroupId）、
# 实例默认后端逐实例（LoadBalancerId）、后端健康状态与转发规则逐实例（LoadBalancerId）、
# 监听协议参数逐监听（实例 + 端口）。任务名与 ingest/tasks/aliyun_slb.py、core/taskcatalog.py
# 对账；手动入口 manage.py sync_aliyun_slb 与调度条目共用同一开关。全链走默认 celery 队列
# （外部 API 逐个调用，是慢任务，不进 fast 心跳队列）。
ALIYUN_SLB_SYNC_TASK = "ingest.sync_aliyun_slb"
ALIYUN_SLB_SYNC_SECONDS = int(os.environ.get("ALIYUN_SLB_SYNC_SECONDS", "86400"))
# 高频心跳口径：链内任务成功不建 Task，失败才补一条失败记录（record_failed_task）。
ALIYUN_SLB_SYNC_TASK_TYPE = "aliyun_slb_sync"
ALIYUN_SLB_INSTANCES_TASK = "ingest.collect_aliyun_slb_instances"
ALIYUN_SLB_LISTENERS_TASK = "ingest.collect_aliyun_slb_listeners"
ALIYUN_SLB_CERTIFICATES_TASK = "ingest.collect_aliyun_slb_certificates"
ALIYUN_SLB_ACLS_TASK = "ingest.collect_aliyun_slb_acls"
ALIYUN_SLB_SERVER_GROUPS_TASK = "ingest.collect_aliyun_slb_server_groups"
ALIYUN_SLB_INSTANCE_BACKENDS_TASK = "ingest.collect_aliyun_slb_instance_backends"
ALIYUN_SLB_INSTANCE_HEALTH_RULES_TASK = "ingest.collect_aliyun_slb_instance_health_rules"
ALIYUN_SLB_GROUP_DETAIL_TASK = "ingest.collect_aliyun_slb_group_detail"
ALIYUN_SLB_LISTENER_DETAIL_TASK = "ingest.collect_aliyun_slb_listener_detail"
ALIYUN_SLB_INSTANCES_TASK_TYPE = "aliyun_slb_instances"
ALIYUN_SLB_LISTENERS_TASK_TYPE = "aliyun_slb_listeners"
ALIYUN_SLB_CERTIFICATES_TASK_TYPE = "aliyun_slb_certificates"
ALIYUN_SLB_ACLS_TASK_TYPE = "aliyun_slb_acls"
ALIYUN_SLB_SERVER_GROUPS_TASK_TYPE = "aliyun_slb_server_groups"
ALIYUN_SLB_INSTANCE_BACKENDS_TASK_TYPE = "aliyun_slb_instance_backends"
ALIYUN_SLB_INSTANCE_HEALTH_RULES_TASK_TYPE = "aliyun_slb_instance_health_rules"
ALIYUN_SLB_GROUP_DETAIL_TASK_TYPE = "aliyun_slb_group_detail"
ALIYUN_SLB_LISTENER_DETAIL_TASK_TYPE = "aliyun_slb_listener_detail"

# 软资产大表（域名资产关联关系）重建：beat 周期条目 internet-soft-rebuild 投
# analysis.refresh_internet_soft，全量解析落 analysis.InternetSoftRow，读接口只查库。
# 任务名与 analysis/tasks.py、core/taskcatalog.py 对账；手动入口 manage.py
# rebuild_internet_soft。走默认 celery 队列（全量解析是慢任务，不进 fast 心跳队列）。
INTERNET_SOFT_REBUILD_TASK = "analysis.refresh_internet_soft"
INTERNET_SOFT_REBUILD_SECONDS = int(os.environ.get("INTERNET_SOFT_REBUILD_SECONDS", "86400"))

# Zabbix / 阿里云 / autotask / Dify 的连接地址与凭据已改由数据库提供：
# 后台「外部连接配置」（core.IntegrationConfig）维护，解析见 core/integrations/config.py。
# 这里不再从环境变量读取这四套配置。


# Git 配置仓库：每台设备一个独立仓库 <CONFIG_REPO_PATH>/<hostname>/。
# 默认 <项目根>/data/config_repo；容器覆盖成命名卷挂载点。每次调用都重新读。
CONFIG_REPO_PATH = Path(os.environ.get("CONFIG_REPO_PATH", str(BASE_DIR / "data" / "config_repo")))


# 以下为环境无关的静态配置

# Logging：只给项目命名空间装 stderr handler，不动 root、propagate 保持 True。
# 级别取 DJANGO_LOG_LEVEL；理由见 handbook/settings.md。
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "netops_console": {
            "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "netops_console": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
            "formatter": "netops_console",
            "level": LOG_LEVEL,
        },
    },
    "loggers": {name: {"handlers": ["netops_console"], "level": LOG_LEVEL} for name in ("core", "ingest", "assets", "analysis", "docs", "llmtools", "netops")},
}

# 外层反代 → Django 走 HTTP；不信任该头会让 is_secure() 恒为 False（HTTPS 下重定向循环等）。
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "django_filters",
    # OpenAPI 3 文档：sidecar 把 Swagger UI / ReDoc 静态资源带进 collectstatic
    "drf_spectacular",
    "drf_spectacular_sidecar",
    # GinIndex（analysis.AccessFlow 的 device_ids / policy_ids）要求这个 app 在册
    "django.contrib.postgres",
    # beat 调度持久化（DatabaseScheduler）：条目由 seed_periodic_tasks 播种进 DB（只在缺失时
    # 创建），beat 运行中页面改动写 PeriodicTasks.last_update 触发增量同步，重启不被还原。
    "django_celery_beat",
    "core.apps.CoreConfig",
    "ingest.apps.OperatorConfig",
    "assets.apps.AssetsConfig",
    # 配置域：configs → assets（Device 外键），所以排在 assets 之后
    "configs.apps.ConfigsConfig",
    "analysis.apps.AnalysisConfig",
    "docs.apps.DocsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "netops.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "netops.wsgi.application"


AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


LANGUAGE_CODE = "zh-hans"

TIME_ZONE = "Asia/Shanghai"

USE_I18N = True

USE_TZ = True

STATIC_URL = "/static/"
FRONTEND = BASE_DIR / "frontend" / "dist"
STATIC_ROOT = BASE_DIR / "www"
# collectstatic 时预压缩（gzip/brotli），whitenoise 按客户端能力下发；不用 Manifest 存储（缺文件即炸）
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.console.EmailBackend",
    },
}
AUTH_USER_MODEL = "core.User"

# DRF
REST_FRAMEWORK = {
    # OpenAPI 3 schema 生成器
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    # 读对已认证用户开放，写限 operator 或超管（core.permissions.IsOperatorOrReadOnly）
    "DEFAULT_PERMISSION_CLASSES": [
        "core.permissions.IsOperatorOrReadOnly",
    ],
    # 列表接口统一搜索与排序（各 ViewSet 声明 search_fields / ordering_fields）
    "DEFAULT_FILTER_BACKENDS": [
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    # 默认每页 50 条，?page_size= 可覆盖（上限 500）
    "DEFAULT_PAGINATION_CLASS": "netops.pagination.StandardPagination",
    "PAGE_SIZE": 50,
}

# API 文档（OpenAPI 3）：是否登录按环境给默认，env 可覆盖；见 handbook/api.md。
_DOCS_REQUIRE_LOGIN = _env_bool("DJANGO_API_DOCS_REQUIRE_LOGIN", _ENV_DEFAULTS["DJANGO_API_DOCS_REQUIRE_LOGIN"])
API_DOCS_PERMISSION = "rest_framework.permissions.IsAuthenticated" if _DOCS_REQUIRE_LOGIN else "rest_framework.permissions.AllowAny"

SPECTACULAR_SETTINGS = {
    "TITLE": "网络运维管理平台 API",
    "DESCRIPTION": "认证：Authorization: Token <key>（/api/auth/login/ 获取）；写操作限 operator 或超管。",
    "VERSION": "2.0.0",
    # schema 端点自身不出现在文档里
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": [API_DOCS_PERMISSION],
    # 内网不通外网：UI 资源走本地 sidecar，collectstatic 后由 whitenoise 直出
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    "SWAGGER_UI_SETTINGS": {
        "persistAuthorization": True,
        "deepLinking": True,
        "displayRequestDuration": True,
        "docExpansion": "list",
        "defaultModelsExpandDepth": -1,
        "filter": True,
    },
}

# Celery 行为（与环境无关；broker / result backend 连接串见上方 Redis 段）
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Asia/Shanghai"
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 3600
CELERY_TASK_SOFT_TIME_LIMIT = 3000
# 访问流重建走独立队列（由 worker 以 -Q celery,access_flow 一并消费）；
# beat 周期心跳走 fast 队列（由 worker-fast 专门消费，避免被慢任务挤占）。
# 改路由等于换队列：滚动更新时旧消息可能滞留旧队列，需等旧实例排空再下线。
CELERY_TASK_ROUTES = {
    # 键必须等于 ACCESS_FLOW_TASK；改名/改 payload 要让旧消息消费完再滚
    # （旧任务名会 Unknown task；旧参数会把 device_id 当 stage_id）
    ACCESS_FLOW_TASK: {"queue": "access_flow"},
    # fast 队列：探活 / 大屏采集与写库 / 链路缓存 / 巡检 tick 与滚存
    INTEGRATION_PROBE_TASK: {"queue": "fast"},
    DASHBOARD_COLLECT_TASK: {"queue": "fast"},
    DASHBOARD_LINK_CACHE_TASK: {"queue": "fast"},
    DASHBOARD_WRITE_TASK: {"queue": "fast"},
    INSPECTION_TICK_TASK: {"queue": "fast"},
    INSPECTION_PRUNE_TASK: {"queue": "fast"},
}
# beat 周期条目不在 settings：清单在 core.taskcatalog，由 seed_periodic_tasks 播种进
# django_celery_beat 的 DB 表（只在缺失时创建，之后调度以 DB 为准，页面改动不被还原）。
