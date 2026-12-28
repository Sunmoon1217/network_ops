"""Django settings 基础层：只放启动级配置与静态框架配置。

启动级配置由 ``netops.settings.env`` 在进程启动时按 ``netops.config_schema`` 从 env /
secret 文件解析——启动阶段不能查库；运行级配置存数据库，消费方启动后经
``core.config`` 现读。环境变量全表、守卫矩阵与配置分层见 handbook/settings.md。
"""

from pathlib import Path

from .env import BASE_DIR, ENVS_DIR, STARTUP_VALUES, _env_bool, _env_list, _env_or_file  # noqa: F401

# 启动级配置快照（唯一来源：netops.settings.env / netops.config_schema）
DJANGO_ENV = STARTUP_VALUES["DJANGO_ENV"]
SECRET_KEY = STARTUP_VALUES["DJANGO_SECRET_KEY"]
DEBUG = STARTUP_VALUES["DJANGO_DEBUG"]
LOG_LEVEL = STARTUP_VALUES["DJANGO_LOG_LEVEL"]
ALLOWED_HOSTS = STARTUP_VALUES["DJANGO_ALLOWED_HOSTS"]
CSRF_TRUSTED_ORIGINS = STARTUP_VALUES["DJANGO_CSRF_TRUSTED_ORIGINS"]

# 数据库后端：mysql（默认）/ postgresql。连接参数统一 DB_*，镜像认的 POSTGRES_* / MYSQL_*
# 由 envs/db.env 嵌套。MySQL 驱动的两阶段构建与宿主依赖见 handbook/settings.md。
DB_ENGINE = STARTUP_VALUES["DB_ENGINE"]
_DB_BACKENDS = {
    "postgresql": "django.db.backends.postgresql",
    "mysql": "django.db.backends.mysql",
}
if DB_ENGINE not in _DB_BACKENDS:
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured(f"DB_ENGINE 只支持 {sorted(_DB_BACKENDS)}，当前是 {DB_ENGINE!r}")

# pymysql 按 DB_ENGINE 按需导入（默认 mysql，匹配 schema 默认值）。
if DB_ENGINE == "mysql":
    import pymysql

    pymysql.install_as_MySQLdb()

# 默认值是本机语义；容器注入 DB_HOST=db 与 *_FILE。写 127.0.0.1 而不是 localhost：
# Windows 上会先试 ::1，每次连接白等约 10s（见 handbook/settings.md）。
_DATABASE: dict[str, object] = {
    "ENGINE": _DB_BACKENDS[DB_ENGINE],
    "NAME": STARTUP_VALUES["DB_NAME"],
    "USER": STARTUP_VALUES["DB_USER"],
    "PASSWORD": STARTUP_VALUES["DB_PASSWORD"],
    "HOST": STARTUP_VALUES["DB_HOST"],
    "PORT": STARTUP_VALUES["DB_PORT"],
}
if DB_ENGINE == "mysql":
    # utf8mb4 才能存四字节字符；不显式给会取决于服务端默认值。
    _DATABASE["OPTIONS"] = {"charset": "utf8mb4"}

DATABASES = {"default": _DATABASE}

# 默认本机（理由同 DB_HOST）；容器注入 REDIS_HOST=redis。redis 官方镜像没有 *_FILE。
REDIS_HOST = STARTUP_VALUES["REDIS_HOST"]
REDIS_PORT = STARTUP_VALUES["REDIS_PORT"]
REDIS_DB = STARTUP_VALUES["REDIS_DB"]
REDIS_PASSWORD = STARTUP_VALUES["REDIS_PASSWORD"]

if REDIS_PASSWORD:
    REDIS_URL = f"redis://:{REDIS_PASSWORD}@{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"
else:
    REDIS_URL = f"redis://{REDIS_HOST}:{REDIS_PORT}/{REDIS_DB}"

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL

# MCP 出口启动开关（/mcp 是否加载）；限流是运行级配置（core.ConfigSetting）。
MCP_ENABLED = STARTUP_VALUES["MCP_ENABLED"]

# 访问流重建链路：任务名与任务类型名的唯一定义处；阈值 / 投递开关是运行级配置。
# 配置保存后投递的是 core.Task（任务页可见），不是裸 Celery 消息：
# 任务类型名（core.tasktypes 注册键）与执行阶段任务名分开定义。
ACCESS_FLOW_TASK_TYPE = "access_flow_rebuild"
ACCESS_FLOW_TASK = "analysis.run_access_flow_rebuild_stage"
# 空流回收（beat 周期条目 accessflow-prune 与 manage.py prune access-flows 共用）。
ACCESS_FLOW_PRUNE_TASK = "analysis.prune_access_flows"

# 大屏采集 / 写库两段链路：DASHBOARD_WRITE_TASK 是任务名的唯一定义处，
# 与 ingest.tasks 的 name= 及测试对账。payload 方案 / TTL 是运行级配置。
DASHBOARD_WRITE_TASK = "ingest.write_dashboard"
# 大屏周期链的采集侧任务名（beat 调度与 CELERY_TASK_ROUTES 共用；与 ingest/tasks.py 对账）。
DASHBOARD_COLLECT_TASK = "ingest.collect_dashboard"
DASHBOARD_LINK_CACHE_TASK = "ingest.refresh_link_cache"

# 外部连接健康探活：beat 写 core.IntegrationHealth，API 只读。任务名与 core/tasks.py 对账。
INTEGRATION_PROBE_TASK = "core.integrations.probe_all"
INTEGRATION_PROBE_SECONDS = STARTUP_VALUES["INTEGRATION_PROBE_SECONDS"]
# 探活是高频心跳：成功不建 Task，任务级异常才补失败记录（provider down 只进 IntegrationHealth）。
INTEGRATION_PROBE_TASK_TYPE = "integration_probe"

# 域名资产内外网判定分组名是运行级配置（NETOPS_EXTERNAL_GTM_GROUP）。

# 设备组（zabbix）与工单（autotask）的采集周期：beat 投递
# ingest.collect_dashboard(source)。单位秒，必须 > 0（0 等于每轮重投）。
DASHBOARD_COLLECT_SECONDS = STARTUP_VALUES["DASHBOARD_COLLECT_SECONDS"]
DASHBOARD_AUTOTASK_SECONDS = STARTUP_VALUES["DASHBOARD_AUTOTASK_SECONDS"]

# 链路带宽走 Zabbix 直取 + Redis 缓存，不落库：采集清单的唯一权威在数据库（ingest 链路采集目标表），
# conf/links.json 只是种子数据（不入库、可能不存在，import_seed links 缺失时跳过）与测试夹具，路径保留给这条链路。
DASHBOARD_LINKS_FILE = STARTUP_VALUES["DASHBOARD_LINKS_FILE"]
# 巡检目标种子文件：import_seed inspection 的默认路径（不入库、可能不存在，缺失时跳过）。
INSPECTION_SEED_FILE = STARTUP_VALUES["INSPECTION_SEED_FILE"]
DASHBOARD_LINK_CACHE_KEY = "dashboard:link:series"
DASHBOARD_LINK_REFRESH_SECONDS = STARTUP_VALUES["DASHBOARD_LINK_REFRESH_SECONDS"]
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
INSPECTION_PRUNE_HOUR = STARTUP_VALUES["INSPECTION_PRUNE_HOUR"]
INSPECTION_PRUNE_MINUTE = STARTUP_VALUES["INSPECTION_PRUNE_MINUTE"]

# 阿里云 SLB 同步链：beat 周期条目 aliyun-slb-sync 投 ingest.sync_aliyun_slb（入口只拆发）。
# 按「要不要参数」拆任务：账号级无参数列表（实例 / 监听清单 / 证书 / ACL）一次拉全存库；
# 需要参数的再逐个采集——服务器组清单逐实例（LoadBalancerId）、组后端逐组（GroupId）、
# 实例默认后端逐实例（LoadBalancerId）、后端健康状态与转发规则逐实例（LoadBalancerId）、
# 监听协议参数逐监听（实例 + 端口）。任务名与 ingest/tasks/aliyun_slb.py、core/taskcatalog.py
# 对账；手动入口 manage.py sync_aliyun slb 与调度条目共用同一开关。全链走默认 celery 队列
# （外部 API 逐个调用，是慢任务，不进 fast 心跳队列）。
ALIYUN_SLB_SYNC_TASK = "ingest.sync_aliyun_slb"
ALIYUN_SLB_SYNC_SECONDS = STARTUP_VALUES["ALIYUN_SLB_SYNC_SECONDS"]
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
# rebuild internet-soft。走默认 celery 队列（全量解析是慢任务，不进 fast 心跳队列）。
INTERNET_SOFT_REBUILD_TASK = "analysis.refresh_internet_soft"
INTERNET_SOFT_REBUILD_SECONDS = STARTUP_VALUES["INTERNET_SOFT_REBUILD_SECONDS"]

# Zabbix / 阿里云 / autotask / Dify 的连接地址与凭据已改由数据库提供：
# 后台「外部连接配置」（core.IntegrationConfig）维护，解析见 core/integrations/config.py。
# 这里不再从环境变量读取这四套配置。


# Git 配置仓库：每台设备一个独立仓库 <CONFIG_REPO_PATH>/<hostname>/。
# 默认 <项目根>/data/config_repo；容器覆盖成命名卷挂载点。每次调用都重新读。
CONFIG_REPO_PATH = Path(STARTUP_VALUES["CONFIG_REPO_PATH"])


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
    # beat 调度持久化（DatabaseScheduler）：条目由 seed periodic 播种进 DB（只在缺失时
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
    "netops.whitenoise_asgi.NetopsWhiteNoiseMiddleware",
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
_DOCS_REQUIRE_LOGIN = STARTUP_VALUES["DJANGO_API_DOCS_REQUIRE_LOGIN"]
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
# beat 周期条目不在 settings：清单在 core.taskcatalog，由 seed periodic 播种进
# django_celery_beat 的 DB 表（只在缺失时创建，之后调度以 DB 为准，页面改动不被还原）。
