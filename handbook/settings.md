# settings 分层与环境变量

`DJANGO_SETTINGS_MODULE` 恒为 `netops.settings`（包），环境旋钮只有 **`DJANGO_ENV`**：
`dev`（默认，不设即此）/ `prod`，**未知值拒绝启动**（拼错如 `prd`、旧分层的 `container`
都不静默落 dev）。宿主与容器共用同一份 `envs/common.env`（现场值 + 本机部署拓扑），
档位切换用 `./scripts/switch-env.sh`（同步改写 common.env 与 `docker/.env`）。

## 配置分层（2026-12）

统一配置表 `core.ConfigSetting`（后台「系统配置」）+ 代码注册表 `netops/config_schema.py`：

- **startup（启动级）**：进程启动时由 `netops/settings/env.py` 从 env / secret 文件解析
  （启动阶段不能查库）；`seed config` 把当前启动值镜像进 DB，admin 只读，**不是**启动来源。
  启动级参数改了要改 env 并重启。
- **runtime（运行级）**：消费方启动后经 `core.config` 从 DB 现读（短 TTL 5s 进程内缓存），
  admin 可改，改完最迟一个 TTL 生效。`seed config` **首次播种**：未建行时用 env 显式值覆盖
  默认值，已有行不覆盖（保护后台修改）。
- **secret 类配置**：明文不落库，密文存 `ConfigSetting.secret_value`（Fernet，密钥由
  `SECRET_KEY` 派生，可为 NULL）；admin 不显示明文。
- **域配置 / 周期调度**：`IntegrationConfig`、`InspectionConfig`、`django_celery_beat`
  继续各管各的；周期类 env 只在首次播种时作为种子值。

部署 / 启动顺序：`migrate` → `manage.py seed config` → 业务进程 / beat 启动钩子。
`deploy-host.sh migrate` 与容器 `app.sh` 已接入；beat 启动钩子容错执行。

## 分层依据

1. **启动级 env 读取只在 `netops/settings/env.py` 定义一遍**，schema 与默认值集中在
   `netops/config_schema.py`（纯数据模块，不依赖 Django）；`base.py` 只装配 Django 静态配置。
   运行级配置不经过 settings，启动后由 `core.config` 从数据库现读。
2. **环境文件只放「不走环境变量、但必须按环境硬改」的东西**：
   - `dev.py`：空壳，base 即 dev 语义；
   - `prod.py`：`DEBUG=False` 硬覆盖 + 5 项必填守卫。
3. **覆盖顺序**：`from .base import *` 在前、`from .<env> import *` 在后，
   所以环境文件的少数硬差异（含「守卫即 import 副作用」）胜出。
4. **防循环导入硬规矩**：`base.py` 与两个环境文件只允许 `from .base import ...`、
   标准库与 Django 的 import；**禁止** `from netops.settings import ...` / `from . import ...`
   ——反向依赖父包执行结果会在 `__init__` 半初始化时炸（`ModuleNotFoundError` /
   `ImportError: cannot import name`；`BASE_DIR` 那次事故就是这个形态）。

包入口 `netops/settings/__init__.py` 另做两件事：把 `_env_list` / `_env_or_file` 显式补导出
（`import *` 不带下划线名字，而 `tests/deploy` 直接用 `netops.settings._env_or_file`）；
把 `BASE_DIR` 与 `apps/` 插进 `sys.path`（根下 `llmtools`、`apps/` 下的 `core/ingest/...`
以顶层包出现，不依赖 CWD）。

### 策略参数：代码默认 + 按环境区分

**确实随环境不同**的策略默认值集中在 `netops/config_schema.py`（`SettingSpec.env_defaults`：
`MCP_ENABLED` dev 开 prod 关、`DJANGO_API_DOCS_REQUIRE_LOGIN` dev 关 prod 开、prod 的
`DEBUG` 硬覆盖），读取顺序是 `env > schema 档位默认 > 兜底`。`docker/compose.yml` 把
`DJANGO_ENV` 显式注入四个应用进程（`docker/.env` 插值，`switch-env.sh` 与 common.env
同步维护），所以生产容器与宿主进程一样走 `prod` 档、过同一套守卫。

所有 env 变量都在 `netops/config_schema.py` 登记；启动级默认值写在 schema 的 `default`，
运行级默认值在首次 `seed config` 时播种进 `core.ConfigSetting`。env 文件通常只写现场值
与拓扑；要现场调整时 export 同名变量或在 env 文件里取消注释即可。

## 凭据链

统一为 **`<NAME>_FILE` > 同名环境变量 > 默认值**，实现在 `settings/env.py._env_or_file`（`netops.settings` 仍补导出）：

- `*_FILE` 指向的文件优先（Docker secrets 在 compose 下就是 `/run/secrets/<name>` 文件）；
- 文件存在但读不出来时**直接报错**，不静默回退到默认密码——那只会把「密钥配错了」
  伪装成「数据库连不上」；
- 内容 `strip()`，与 postgres 官方 entrypoint 的 `$(cat file)` 行为一致（否则末尾换行
  会变成密码的一部分）；
- **双位置解析**：`envs/db.env` 统一写容器语义的 `/run/secrets/<名>`；`_env_or_file` 发现
  路径指到 `/run/secrets/` 时先找 `envs/secrets/<同名>`（**优先**，宿主直跑），否则用原路径
  （容器 secrets 挂载）。两处都读不到直接报错（列出两个被搜索的位置），不静默回退默认密码
  ——结果：宿主与容器共用同一份 `envs/secrets/*`，env 文件不用为两种部署写两套路径。

## 宿主直跑的 `.env` 兜底（`load_dotenv`）

`settings/env.py` 导入时做一次环境文件兜底，**真实进程环境永远优先**：

1. `NETOPS_SKIP_DOTENV=1` → 全部跳过（`tests/deploy` 用它拿纯净默认值，不吃本机实例）；
2. `load_dotenv(envs/common.env)` + `load_dotenv(envs/db.env)`——common.env 现场值与拓扑，
   db.env 库名 / 账号 / 凭据路径（自包含，db 服务在容器里也只加载它）。

`load_dotenv` 全程 `override=False`，所以 compose `env_file` 注入的值与手工 `export` 都赢过文件。
目录约定与逐文件职责见 [`envs/README.md`](../envs/README.md)。

## 环境变量全表（Django 侧）

「谁注入」一列只说明常规来源；容器里的注入文件与插值规则见 `envs/README.md`。

### Django 自身

| 变量 | 默认 | 说明 |
|------|------|------|
| `DJANGO_SECRET_KEY` / `DJANGO_SECRET_KEY_FILE` | 内置开发期密钥 | 走凭据链；生产必须给出其一（`prod.py` 查原始值，不吃 fallback）。密钥文件 `envs/secrets/django_secret_key`，生成与轮换见 `envs/secrets/README.md` |
| `DJANGO_DEBUG` | `1` | `0/false/no` 收紧；prod 硬覆盖为 `False`，此变量无效 |
| `DJANGO_ALLOWED_HOSTS` | `*` | 逗号分隔；浏览器访问的 Host（含宿主映射端口）就是 Django 收到的原样值，Django 校验时剥端口再比对，所以必须放行；prod 必填且不许 `*` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 空 | 正常拓扑留空（Origin 天然等于当前 host）。只在「浏览器看到的来源 ≠ 转给 Django 的 Host」时才需要（外层 LB 改写 Host、TLS 提前终结）；值带 scheme，逗号分隔 |
| `DJANGO_LOG_LEVEL` | `INFO` | 业务命名空间（`core/ingest/assets/analysis/docs/llmtools/netops`）的日志级别，见下方 `LOGGING` |
| `DJANGO_API_DOCS_REQUIRE_LOGIN` | dev 关、prod 开 | 控制 `/api/schema/*` 是否收紧成 `IsAuthenticated`；默认值在 `netops/config_schema.py`，env 可覆盖 |

### 数据库 / Redis

| 变量 | 默认 | 说明 |
|------|------|------|
| `DB_ENGINE` | `mysql` | `mysql` / `postgresql`，其它值**拒绝启动**；MySQL 的默认端口是 3306（PG 5432） |
| `DB_NAME` | `netops` | 库名；值在 `envs/db.env`（数据库层，db 服务与 Django 共读） |
| `DB_USER` / `DB_USER_FILE` | `netops` | 走凭据链；值在 `envs/db.env` |
| `DB_PASSWORD` / `DB_PASSWORD_FILE` | `netops_password` | 走凭据链；prod 必须给出其一 |
| `DB_HOST` | `127.0.0.1` | 本机拓扑写在 `common.env`：全容器 `db`、宿主 app `127.0.0.1`；prod 必填 |
| `DB_PORT` | `5432`（MySQL 下 `3306`） | 容器内固定为后端默认端口；宿主 app 且映射端口 ≠ 默认值时显式写 |
| `REDIS_HOST` | `127.0.0.1` | 本机拓扑写在 `common.env`：全容器 `redis`、宿主 app `127.0.0.1`；prod 必填 |
| `REDIS_PORT` / `REDIS_DB` | `6379` / `0` | |
| `REDIS_PASSWORD` | 空 | 非空时拼进 `REDIS_URL`；redis 官方镜像没有 `*_FILE` 机制，密码只走环境变量 |

`CELERY_BROKER_URL` 与 `CELERY_RESULT_BACKEND` 都等于 `REDIS_URL`。

**连接参数统一用 `DB_*`**（`DB_ENGINE` / `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` /
`DB_PORT`）：settings 只认这一套名字，两种部署一致。各数据库镜像自己认的 `POSTGRES_*` /
`MYSQL_*` 在 `envs/db.env` 里用 `${}` 嵌套出来（`DB_NAME → POSTGRES_DB/MYSQL_DATABASE`、
`DB_USER → MYSQL_USER`），不进 settings。`DB_NAME` / `DB_USER` / `DB_USER_FILE` /
`DB_PASSWORD_FILE` **只在 db.env 定义一次**（自包含，db 服务只加载它）；`DB_ENGINE`
**只在 common.env 定义一次**（显式后端值：MySQL 默认，PG 部署人工改 postgresql，宿主与
容器进程读同一份）；compose 侧引擎选择不走环境变量——MySQL 内建在 `docker/compose.yml`，
PostgreSQL 用 `-f docker/compose.db.yml` 覆盖，真实进程环境仍永远优先。

MySQL 驱动是 **mysqlclient**（C 扩展）。它在 PyPI 没有 cp312 manylinux 轮子，宿主直跑要先装
`pkg-config` 与 `libmariadb-dev`（`uv sync` 才编得出来）；镜像里由 `docker/dockerfile.venv` 的两阶段
构建解决，运行阶段只保留 `libmariadb3`。跨库差异清单见 [`deploy.md`](deploy.md) 的「MySQL 后端」。

两个 `HOST` 的默认值写 `127.0.0.1` 而不是 `localhost`：Windows 上 `localhost` 优先解析成
`::1`，而本机的 PostgreSQL / Redis 通常只监听 IPv4，驱动会逐个地址回退——每次连接白等
约 10s（实测 10.03s vs 0.03s）。pytest 一个会话要建两三条连接，setup 直接被拖到 40s 级。

### 访问流（AccessFlow）链路

| 变量 | 默认 | 说明 |
|------|------|------|
| `ACCESS_FLOW_TASK` | `analysis.run_access_flow_rebuild_stage` | 执行阶段任务名的**唯一定义处**：装饰器 `name=` 与 `CELERY_TASK_ROUTES` 的 key 必须与之一致，`tests/analysis/test_access_flow_task.py` 对账 |
| `ACCESS_FLOW_TASK_TYPE` | `access_flow_rebuild` | core 任务类型注册键：`configs.trigger` 按它 `create_task`（任务页可见），`analysis` 在 `ready()` 注册；与执行任务名分开，`creatable=False` |

投递开关 `ACCESS_FLOW_DISPATCH`、重试间隔 `ACCESS_FLOW_RETRY_SECONDS`（默认 2 秒）、
分片写库线程数 `ACCESS_FLOW_WRITE_THREADS`（默认 4）、分片流键数
`ACCESS_FLOW_SHARD_SIZE`（默认 5000）均为运行级配置（`core.ConfigSetting`，见下文
「系统配置」），口径见 [`analysis.md`](analysis.md)。

### 大屏（Dashboard）链路

| 变量 | 默认 | 说明 |
|------|------|------|
| `DASHBOARD_WRITE_TASK` | `ingest.write_dashboard` | 任务名的**唯一定义处**：`ingest.tasks.collect_dashboard` 按它 `send_task`（采集 / 写库分任务、只靠任务名衔接）。`tests/ingest/test_dashboard_collect.py` + `tests/ingest/test_dashboard_write.py` 对账 |
| `DASHBOARD_COLLECT_TASK_TYPE` | `dashboard_collect` | 大屏采集**失败记录**的 core 类型键（成功心跳不建 Task，`creatable=False`） |
| `DASHBOARD_WRITE_TASK_TYPE` | `dashboard_write` | 大屏写库**失败记录**的 core 类型键（成功心跳不建 Task，`creatable=False`） |
| `DASHBOARD_LINK_CACHE_TASK_TYPE` | `dashboard_link_cache` | 大屏链路缓存**失败记录**的 core 类型键（成功心跳不建 Task，`creatable=False`） |
| `DASHBOARD_COLLECT_SECONDS` | `180` | 设备组采集周期（秒）：内置 beat 投递 `ingest.collect_dashboard("zabbix")`，**必须 > 0** |
| `DASHBOARD_AUTOTASK_SECONDS` | `600` | 工单采集周期（秒）：投递 `ingest.collect_dashboard("autotask")`，外部系统较慢故默认更长 |
| `DASHBOARD_LINKS_FILE` | `conf/links.json` | 链路种子文件路径（`manage.py import_seed links` 与文件加载用，JSON / YAML / CSV 皆可；采集清单权威在数据库链路采集目标表；**文件不入库、缺失时命令跳过**）。容器 `/etc/netops/conf/links.json`、宿主相对 `BASE_DIR` 解析 |
| `INSPECTION_SEED_FILE` | `conf/inspection.csv` | 巡检目标种子文件路径（`manage.py import_seed inspection` 缺省 `--file` 时读它；采集目标权威在数据库巡检目标表；**文件不入库、缺失时命令跳过**）。容器 `/etc/netops/conf/inspection.csv`、宿主相对 `BASE_DIR` 解析 |
| `DASHBOARD_LINK_CACHE_KEY` | `dashboard:link:series` | 链路缓存 key（常量，不支持 env 覆盖）；ingest 写、读接口直读 |
| `DASHBOARD_LINK_REFRESH_SECONDS` | `180` | beat 刷新周期（秒）；管理命令 `dashboard links` 可立即刷新 |

大屏 payload 方案 `DASHBOARD_PAYLOAD_VIA_REDIS`（默认 0）、TTL `DASHBOARD_PAYLOAD_TTL`（600）、
折线窗口 `DASHBOARD_LINK_WINDOW_HOURS`（3）与缓存 TTL `DASHBOARD_LINK_CACHE_TTL`（600）均为
运行级配置（`core.ConfigSetting`，见下文「系统配置」）。

### 外部连接健康探活

| 变量 | 默认 | 说明 |
|------|------|------|
| `INTEGRATION_PROBE_TASK` | `core.integrations.probe_all` | 任务名的**唯一定义处**：`apps/core/tasks.py` 的装饰器 `name=` 与 beat key 必须与之一致（`tests/core/test_integration_health.py` 对账） |
| `INTEGRATION_PROBE_TASK_TYPE` | `integration_probe` | 探活**失败记录**的 core 类型键（成功心跳不建 Task；provider down 只进 `IntegrationHealth`，`creatable=False`） |
| `INTEGRATION_PROBE_SECONDS` | `300` | beat 探活周期（秒）；结果 upsert 到 `core.IntegrationHealth`，`GET /api/core/integrations/` 只读 |

### 软资产归并判定

域名资产内外网判定用的设备分组名（`NETOPS_EXTERNAL_GTM_GROUP`，默认「外网GTM」）与
设备环境判定用的测试区名（`NETOPS_TEST_SECURITY_ZONE`，默认「测试区」）都是**运行级配置**
（见下文「系统配置」）；同名分组在 admin / 资产页维护，判定口径见
[`assets.md`](assets.md)「软资产归并」。

### MCP 工具出口（`/mcp`）

| 变量 | 默认 | 说明 |
|------|------|------|
| `MCP_ENABLED` | dev 开、prod 关 | `0` = 不 import `llmtools`、不建 MCP 子应用、不装 lifespan 钩子，`/mcp` 明确回 404（**不能**交给 Django，SPA 兜底会返回 `index.html`）。默认值在 `netops/config_schema.py`，env 可覆盖。见 [`llmtools.md`](llmtools.md) |

MCP 限流 `MCP_RATE_LIMIT_PER_MINUTE`（默认 60，0 = 不限流，Redis 不可用时放行）为运行级配置，
见下文「系统配置」。

### 系统配置：数据库提供（`core.ConfigSetting`）

统一配置表 `core.ConfigSetting`（后台「系统配置」，admin 维护），key 与全部 env 变量
一一对应（注册表 `netops/config_schema.py`）。行分两类：

- `startup`：进程启动时从 env / settings 读取（`netops/settings/env.py`），DB 行是
  `seed config` 写入的启动快照（admin 只读，改它不生效，需改 env 重启）；
- `runtime`：消费方启动后经 `core.config` 从 DB 现读（`get_int` / `get_str` / `get_bool`），
  带 5 秒进程内短 TTL 缓存；admin 可改，保存后把来源置为 `admin`，最迟一个 TTL 生效；
  未建行 / 值类型非法回落代码默认值，DB 临时不可用用上次缓存兜底。

secret 类配置（`DJANGO_SECRET_KEY`、`DB_PASSWORD`、`REDIS_PASSWORD`）明文不落库：密文存
`ConfigSetting.secret_value`（Fernet，密钥由 `SECRET_KEY` 派生，可空），`value` 留空；
admin 不显示明文。

`manage.py seed config`（`migrate` 之后调用，幂等）负责播种：startup 行刷新当前启动快照；
runtime 行**首次播种**——未建行时 env 显式值覆盖默认值（来源 `env`），否则写默认值；
已有行一律不覆盖，保护后台修改。`seed integrations` 也会调用它。

运行级配置清单：

| key | 默认 | 说明 |
|-----|------|------|
| `ACCESS_FLOW_DISPATCH` | `true` | 访问流重建投递总开关（关掉时配置保存不建任务，已排队任务执行时也直接跳过；`--sync` 手工重建仍绕过） |
| `ACCESS_FLOW_RETRY_SECONDS` | `2` | 访问流任务设备锁被占后的重试间隔（秒）；`max_retries=150` 按此间隔累加 |
| `ACCESS_FLOW_WRITE_THREADS` | `4` | worker 内写库分片并发线程数（0/1 = 首片后也顺序写） |
| `ACCESS_FLOW_SHARD_SIZE` | `5000` | 写库每个分片的流键数（跨策略合并成片） |
| `DASHBOARD_LINK_WINDOW_HOURS` | `3` | 大屏链路折线窗口（小时），下一轮缓存刷新生效 |
| `DASHBOARD_LINK_CACHE_TTL` | `600` | 大屏链路缓存 TTL（秒），应大于刷新周期 |
| `DASHBOARD_PAYLOAD_VIA_REDIS` | `false` | 大屏 payload 投递方案：false 随消息直投（A），true 暂存 Redis 只投 key（C） |
| `DASHBOARD_PAYLOAD_TTL` | `600` | C 方案暂存 key 的 TTL（秒） |
| `MCP_RATE_LIMIT_PER_MINUTE` | `60` | MCP 匿名出口每 IP 每分钟限流（0 = 不限流，Redis 不可用放行） |
| `NETOPS_EXTERNAL_GTM_GROUP` | `外网GTM` | 域名资产内外网判定用的设备分组名（下一轮软资产重建 / 解析生效） |
| `NETOPS_TEST_SECURITY_ZONE` | `测试区` | 设备环境判定用的安全区名：该安全区归测试环境，其余（含未设安全区）归生产（下一轮软资产重建 / 解析生效） |

只放「改完要最短时间生效」的运行级旋钮；任务名、路由、缓存 key 仍是契约常量，巡检
保留天数同类挂在域内 `InspectionConfig`，周期调度以 `django_celery_beat` 表为权威。

**回收清单与种子**：`core.ConfigSetting` 覆盖启动级与运行级全部 env（旧 `RuntimeSetting`
四行由迁移迁入新表）；Zabbix / 阿里云 / Autotask / Dify 四套连接配置与
`INSPECTION_RETENTION_DAYS` 继续由 `seed integrations` 播种（只建缺失行、不动已有值；
真实地址 / 凭据仍在 admin 填）。

### Git 配置仓库（`core/repo.py`）

| 变量 | 默认 | 说明 |
|------|------|------|
| `CONFIG_REPO_PATH` | `<项目根>/data/config_repo` | 配置快照仓库根：**每台设备一个独立仓库** `<CONFIG_REPO_PATH>/<hostname>/`。容器里覆盖成命名卷挂载点（`/configs`，见 [`deploy.md`](deploy.md)）——宿主与容器各一份历史，互不影响 |

路径的唯一来源是 `settings.CONFIG_REPO_PATH`：`core/repo.py` **每次调用都读**（不缓存成
模块常量），所以测试用 `override_settings(CONFIG_REPO_PATH=tmp_path)` 就能换目录，
`scripts/purge_configs.py --purge-repo` 也读同一个值。

### 外部连接配置：数据库提供（Zabbix / 阿里云 / autotask / Dify）

四套连接的地址、凭据、region、endpoint、扩展参数已**从环境变量迁到数据库**：后台
「外部连接配置」（`core.IntegrationConfig`，Django admin）维护，解析在
`core/integrations/config.py`。消费方仍按统一 schema 使用——`base_url` / `credential_ref` /
`timeout` / `enabled`，域特有项（Zabbix 的 token/user/password、阿里云的 region/endpoints/accounts、
Dify 的 dataset_id 与分段参数，存 `params` JSON）原样保留。

配置行的键是 `(system, instance)`：

| system | instance | 说明 |
|--------|----------|------|
| `zabbix` | `default` | 地址 + 凭证子表（Token 或用户名密码；`auth_type` 在凭证上，`none` 时 Token 优先） |
| `aliyun` | `prod` / `test` | 每个账号一行，AK/SK 在该行的默认凭证上；region / endpoints / timeout 多行共用 |
| `autotask` | `default` | 只有地址，内网服务无凭据 |
| `dify` | `default` | API Key 在凭证子表的 `token`；dataset_id 与分段参数存 `params`，缺项回落代码默认 |

未建行或必填项不全时 `enabled=False`，消费方抛 `ImproperlyConfigured`（Dify 推送接口据此
返回 503）。配置改完不需要重启，下一轮任务 / 探活即生效。`settings` 里不再有
`ZABBIX_CONFIG` / `ALIYUN_CONFIG` / `AUTOTASK_CONFIG` / `DIFY_CONFIG`，对应环境变量
（含 `DIFY_*`）也不再被读取。连接健康状态异常时采集 / 巡检任务会快速失败，见
[`integrations.md`](integrations.md)「健康状态」。

## 守卫矩阵（什么时候拒绝启动）

| 环境 | 硬覆盖 | 守卫（缺即 `ImproperlyConfigured`） |
|------|--------|-----------------------------------|
| `dev` | 无 | 无 |
| `prod` | `DEBUG = False` | `DJANGO_SECRET_KEY(_FILE)`、`DJANGO_ALLOWED_HOSTS`（非空且不含 `*`）、`DB_HOST`、`DB_PASSWORD(_FILE)`、`REDIS_HOST` |

两条设计取舍：

- **宿主与容器共用同一套守卫**：档位只看 `DJANGO_ENV`，不分部署形态——容器生产与宿主生产
  过同一关（旧 `container` 档的两条 host 守卫已并入 prod 守卫；旧值 `DJANGO_ENV=container`
  直接拒绝启动，逼迁移到 dev / prod 两档）。
- **守卫一次报全**：缺几个就一条消息列出几个，不做「修一个、再启动、又缺一个」的挤牙膏式失败。

守卫与分发矩阵由 `tests/deploy/test_settings_environments.py` 守。

## LOGGING：只给项目命名空间装 handler

Django 的 `DEFAULT_LOGGING` 只给 `django` / `django.server` 装了 handler，业务模块的
`getLogger(__name__)` 一路传播到 root 也没有 handler，只剩 `logging.lastResort`——它只放行
WARNING 以上，INFO 全被静默丢弃。常驻进程的运行期输出大多是 INFO，于是「日志文件里除了
报错什么都没有」。

`base.py` 的 `LOGGING` 给 `core / ingest / assets / analysis / docs / llmtools / netops`
各配一个 `StreamHandler(ext://sys.stderr)`，级别取 `DJANGO_LOG_LEVEL`：

- **不动 root**：第三方库的 INFO 不该跟着喷进日志；celery 的日志配置权整体交给
  `netops/celery.py` 的 `setup_logging` 接收器（见下），root 保持空白；
- **celery 日志去重**：celery 默认会 hijack root 另装一份 handler，业务 logger propagate=True
  时被「项目 handler + celery root handler」各打一次，worker 日志每条重复两遍（两种格式）。
  `netops/celery.py` 注册了 `setup_logging` 接收器（只要接收器存在，celery 就完全跳过自己的
  日志配置），改为按 `settings.LOGGING` + `disable_existing_loggers=False` 配置，worker 里
  celery 自己只保留 `celery.app.trace` 的任务生命周期行（received / succeeded / retry）；
- **不动 Django 默认配置**：`django.request` / `mail_admins` 保持原样；
- `propagate` 保持默认 True，pytest 的 `caplog`（挂在 root）仍能捕获这些记录；
- 输出走 stderr：`StreamHandler` 每次 emit 都 flush，宿主重定向的 `data/logs/*.log` 与
  `docker logs` 都能实时收到；
- **命令给操作者看的输出不属于日志**，走 `BaseCommand` 的 `self.stdout` / `self.stderr`
  （见 `manage.py rebuild` 等命令），不受日志级别影响。

## API 文档（OpenAPI 3）

`REST_FRAMEWORK.DEFAULT_SCHEMA_CLASS` 指向 `drf_spectacular.openapi.AutoSchema`；
`SPECTACULAR_SETTINGS` 的 UI 资源一律 `SIDECAR`（内网不通外网，随 `collectstatic` 进
`/static/` 由 whitenoise 直出），`SERVE_INCLUDE_SCHEMA=False`；权限取 `API_DOCS_PERMISSION`
（dev 默认 `AllowAny`、prod 默认 `IsAuthenticated`，见 `netops/config_schema.py`；
env 设 `DJANGO_API_DOCS_REQUIRE_LOGIN` 可覆盖）。
路由见 [`api.md`](api.md)。
