# AGENTS.md

> 本文件是**约定与入口**：能一眼看完的规则写在这里，细节一律放 `handbook/`（索引见
> [`handbook/README.md`](handbook/README.md)）。第三方软件实测行为放 `.dsh/skills`（见「知识库」）。
> 写代码或改注释前，先看「关键约定」与对应域的那份 handbook。

## 语言（最高优先级）

- Agent 的所有思考（**包括内部推理 / chain-of-thought，不只是给用户看的解释**）、分析、回答一律用中文；仅代码、标识符、报错原文、第三方英文引文保留英文。
- 代码注释、commit message、PR 描述、文档一律用中文。
- All internal reasoning, analysis, and user-facing output must be in Chinese. Keep English only for code identifiers, error messages, and quoted third-party text.

## 项目概述

网络运维管理平台：Django REST 后端 + Vue 3 前端。

**现阶段目标**：资产**信息录入与查询**平台，不是资产全生命周期管理系统。做信息录入（配置解析入库 /
Excel 导入 / 人工维护）与信息查询（跨类型检索 / 关系 / 详情聚合）；不做生命周期管理（新增 / 变更 / 退役
流程、状态机、审批）、数据质量治理闭环。现阶段其他平台联动**只做查询（只读）**；**Zabbix 联动是后续
阶段的写侧例外**，做监控平台统一管理（自动纳管、告警富化、状态回写），不属于「只做查询」限制。范围
边界与任务裁剪见 [`handbook/roadmap.md`](handbook/roadmap.md)「现阶段目标与范围边界」。

- 后端：数据模型 + REST API；设备配置解析入库（`configs/parsers` TTP + `configs/savers`）；
  `ingest/collectors/` 接 Zabbix / Autotask 给总览大屏供数；大屏供数域（模型 / 写库 /
  免认证读接口）与巡检域都在 `ingest`。
- 前端：Vite **双入口**（`index.html` 主站 / `dashboard.html` 大屏），构建产物可由 Django 直接托管（开发调试）。
- 生产：`docker compose -f docker/compose.yml` 起 db / redis / code-init（一次性把代码与静态成品铺进 code 卷）/ app / worker /
  worker-fast / beat；app 直接对外（`WEB_PORT` 映射容器内 8000），静态由 whitenoise 与 SPA 视图直出。
  宿主直跑 `scripts/deploy-host.sh`，与容器共用 `envs/*.env`。

## 项目拓扑

```
外网远程开发 <--git--> 托管平台 <-- 代理git --> 内网开发 | 内网沙箱 <--ssh--> 内网服务器
```

- 代码以托管平台为汇聚点（外网直接 push / pull）；内网经**代理 git** 同步；
  内网 ↔ 内网服务器走 **ssh**（部署、调试、远程执行都在内网服务器上）。

## 项目结构

```
network_ops/
├── netops/          # settings/（base 集中 env 动态项 + dev/prod）、urls、asgi、lifespan、views、schema（外部 DTO 基类）
├── apps/
│   ├── core/        # 用户与认证、Task/Stage、外部连接实例（integrations/）、Git 配置仓库、运维命令
│   ├── assets/      # 资产模型（models/ 包按域分文件，__init__ 只做 re-export）+ 序列化器 + API
│   ├── configs/     # 配置行家族（ConfigBase 25 子类 + DeviceConfig + 云平台 SLB）+ TTP 解析 / Saver / 归一 / 序列化器 / API
│   ├── ingest/      # 采集与入库编排：pipeline / workflow / device_import(Excel) / 配置仓库读接口 + collectors/（外部数据源）；models/ 是包（大屏供数 + 巡检）
│   ├── analysis/    # 只读消费侧：路径追踪、访问流、互联网资产、监控；models/ 是包（大屏 / 巡检已迁 ingest）
│   └── docs/        # 功能域：表格编辑 + 文档转换 + Dify 推送（与 handbook/ 无关）
├── llmtools/        # MCP 工具子系统（根目录包、非 app）：server / registry / query / entities / tools / domains
├── frontend/        # Vue 3 + TS + Vite 双入口；src/{shared,netops,dashboard} 三层，dist/ 由 Django（whitenoise / SPA 视图）托管
├── docker/          # 容器编排与镜像：compose.yml（+ compose.db.yml PG 覆盖）/ dockerfile{,.base,.venv,.code} / entrypoint/（容器入口脚本 + 容器化构建手册）/ .env 插值文件
├── envs/            # common.env 唯一维护点（现场值 + 本机部署拓扑 + DJANGO_ENV）+ db.env/gunicorn.env + secrets/（凭据，不入库）
├── conf/            # 链路 / 巡检目标种子文件（json/yaml/csv）的可选位置（不入库，缺失时 import_seed 跳过）；运行时只读挂 /etc/netops/conf
├── handbook/        # 设计说明（索引 handbook/README.md）；不入镜像
├── scripts/         # deploy-host.sh / switch-env.sh / setup-git-hooks.sh + export_wheels.py / purge_configs.py 运维脚本
├── tests/           # 按应用分目录，pytest testpaths 指向此处
├── typings/         # 第三方库存根（zabbix_utils 等；pyrefly 的 site-packages-path）
├── data/            # 运行期数据（不入库）：config_repo、configs（Excel 源）、run/logs
└── pyproject.toml   # 依赖、pytest、ruff、pyrefly 配置
```

**依赖方向**：`llmtools → apps`，`analysis → ingest → configs → assets`（单向）。`assets`
是叶子节点，不许 import `configs` / `ingest`；`configs` 不许 import `ingest` / `analysis`；
`ingest` 不许 import `analysis`（跨四域的清理工具已迁出 app，见 `scripts/purge_configs.py`）；
`llmtools` 的子模块不许 import 任何业务域（`domains/` 是唯一例外）。依赖矩阵与各域职责
边界见 [`handbook/design/layering.md`](handbook/design/layering.md)。

## 文档地图

| 想知道 | 看 |
|--------|-----|
| 全是 HTTP 接口 / 认证与注册约定 / 分页搜索 | [`handbook/api.md`](handbook/api.md) |
| 部署、容器、卷、健康检查、凭据、镜像 | [`handbook/deploy.md`](handbook/deploy.md) |
| settings 分层、环境变量全表、守卫矩阵 | [`handbook/settings.md`](handbook/settings.md) |
| 采集/解析/入库链路、阶段推进、Saver 契约、并发与性能、巡检 | [`handbook/ingest.md`](handbook/ingest.md) |
| 路径追踪、访问流、资产分析、队列监控（大屏 / 巡检已迁 ingest） | [`handbook/analysis.md`](handbook/analysis.md) |
| 大屏供数三条链（采集 / 写库 / 链路缓存）、读接口与前端 | [`handbook/dashboard.md`](handbook/dashboard.md) |
| 资产模型与导入、admin 约定 | [`handbook/assets.md`](handbook/assets.md) |
| 文档转换规则与 Dify 推送 | [`handbook/docs-domain.md`](handbook/docs-domain.md) |
| MCP 工具子系统 | [`handbook/llmtools.md`](handbook/llmtools.md) |
| 阿里云通道（ASAPI，无状态） | [`handbook/integrations.md`](handbook/integrations.md) |
| 产品路线图（四阶段 18 项 + MCP 工具域路线） | [`handbook/roadmap.md`](handbook/roadmap.md) |

## 知识库（跨会话共享的实测结论）

第三方软件的实测行为放**用户级技能**（跨项目）：事实源 `~/.local/share/dsh/skills/<name>/SKILL.md`
（全局是 git 仓库，跨机器共享就 push + clone；本项目 `.dsh/skills/<name>` 只是软链，`.dsh/` 在
`.gitignore` / `.dockerignore`，不入库不进镜像）。技能清单自动进会话，正文按需加载。

写新技能：① frontmatter 的 `description` / `whenToUse` 用 `>-` 折叠块（值含半角 `: ` 会让整条
技能被丢弃）；② 每个目录一个 `SKILL.md`（嵌套不会被发现）；③ 加完用 `skill` 工具加载确认；
④ 改完在全局仓库提交。

| 技能 | 覆盖 |
|------|------|
| `docker-compose-behavior` | 插值只读根 `.env`、`$$` 转义、`up -d --build` 不换容器、`run/exec` 与 entrypoint 的 `$1` 约定、`down -v` 与残留卷 |
| `docker-mounts-and-ownership` | bind vs 命名卷的属主/权限、镜像里 chmod 是死代码、uid 映射、`:ro` 的 EROFS |
| `git-in-containers` | 提交身份（root 也一样失败）、dubious ownership 与 `safe.directory`、`getpwuid` KeyError |
| `django-drf-gotchas` | `SessionAuthentication` 自己调 `enforce_csrf()`、迁移命名锁、`Path` 按 CWD 解析、pytest 资源定位 |
| `container-healthchecks` | healthcheck 的执行用户、`pg_isready -U`、`celery inspect -d`、`--noproxy '*'`、secrets vs 环境变量 |
| `uv-package-and-lockfile` | uv 不读 pip 配置（只有 `UV_DEFAULT_INDEX` 有效）、`uv.lock` 固化 registry、依赖层镜像的重建时机 |
| `ttp-template-gotchas` | 模板按 **XML** 解析（注释里的尖括号会炸）、`re()` 可内联正则、**单条命中给 dict / 多条给 list**、内置 `IPV6` 不含点号 |
| `frontend-types` | 具名类型进 `src/shared/types/` + barrel、撞名语义化改名、`.ts` / `.d.ts` 分工 |

## 环境搭建

需要 Python >= 3.12，用 `uv` 管理包。

```bash
uv venv --python 3.12
uv sync --all-groups          # 主依赖 + dev + test
cp envs/example/*.env envs/   # 首次：模板入库，实例不入库（日常只改 envs/common.env）
cd frontend && pnpm install
```

数据库 **PostgreSQL**，配置走环境变量（全表见 [`handbook/settings.md`](handbook/settings.md)）。
配置三处：`docker/.env` 只给 compose 插值；`envs/*.env` 是容器与宿主**共用的一套**
（`common.env` 唯一维护点：现场值 + 本机部署拓扑 + `DJANGO_ENV` 档位；`db.env` 自包含数据库层——
库名 / 账号 / `/run/secrets/*` 凭据路径，db 服务只加载它；
`gunicorn` 旋钮单独一份，celery 旋钮在 `common`）；`envs/secrets/*` 凭据只读挂载（见 `envs/README.md`）。
宿主直跑时 `netops/settings/env.py`（`base.py` 导入）自己 `load_dotenv(envs/common.env + envs/db.env)`
（`override=False`，真实进程环境变量永远优先；`NETOPS_SKIP_DOTENV=1` 全跳过）。
凭据链 `*_FILE > 同名环境变量 > 默认值`，容器里 `*_FILE` 指向 `/run/secrets/*`、
宿主 app 在 common.env 写 `envs/secrets/*` 相对路径（同一份文件）。

## 常用命令

```bash
# 后端（项目根）
uv run python manage.py migrate | createsuperuser | runserver
uv run python manage.py queue [status|backlog] [--json]  # 队列积压巡检（status 超阈值退出码 1，可接 cron）/ 积压明细
uv run python manage.py reparse | import_server_owners   # 见 handbook/ingest.md
uv run python manage.py seed [config|integrations|periodic|all] [--dry-run]  # 数据库默认值播种
uv run python manage.py rebuild internet-soft   # 软资产大表快照重建（beat 周期条目同款）
uv run python manage.py import_seed links [--file x.csv] [--dry-run]    # 链路种子同步进数据库（json/yaml/csv，幂等）
uv run python manage.py import_seed inspection --file x.csv [--prune] [--dry-run]   # 巡检目标批量导入
uv run python scripts/purge_configs.py --device <H> [--yes]   # 清理配置解析产物（默认 dry-run）
uv run python manage.py sync_soft_assets [--type all|domain|lb] [--dry-run]   # GTM/LTM/云 SLB → 软资产
uv run python manage.py sync_aliyun slb [--account] [--prune] [--dry-run]      # 阿里云 SLB → 配置行
uv run python manage.py sync_aliyun vpc [--account] [--prune] [--dry-run]      # 阿里云 VPC 路由表 → 资产缓存
uv run python manage.py rebuild access-flows --device <H> [--sync]
uv run python manage.py dashboard [collect [zabbix|autotask] | links] [--sync|--check]
./scripts/deploy-host.sh deploy | status      # 宿主部署：app / worker / worker-fast / beat 四进程
# 完整命令分组与旧命令 → 新命令对照见 handbook/commands.md

# 前端（frontend/）
pnpm dev | build | type-check

# 容器（换代码镜像后必须先重跑 code-init：app 挂的是 code 卷，不是镜像里的 /app）
docker compose -f docker/compose.yml up -d code-init && docker compose -f docker/compose.yml up -d

# 质量
uv run pytest                                 # 单进程；排查单个文件时用它
uv run pytest -n auto --dist loadfile         # 全量多进程（每 worker 建自己的 test_netops_gwN）
uv run ruff check ; uv run ruff format ; uv run pyrefly check
```

> pytest 加 `-v --tb=short`（输出非流式，只有 `-v` 逐条可见；范围大按 `tests/<域>` 拆跑）。
> `-n` 需数据库账号有 createdb 权限（dev 的 `netops` 已具备）；Windows 上
> `test_reparse_command` 两个 fork 用例本来就红；xdist 别混 `-q`。**别用管道截断 pytest
> 输出**（管道提前关闭杀进程、留脏测试库）；要实时进度就独立进程写日志再 tail。

## 关键约定

> 只写本项目自己的约定（路径、服务、旋钮、契约）。第三方实测行为在 `.dsh/skills`，部署侧
> 硬要求与代价在 [`handbook/deploy.md`](handbook/deploy.md)，这里只留「会被踩坏的那一句」。

- **新需求先查路线图，再论证必要性与可行性**：接到新需求 / 想加新功能，先对照 [`handbook/roadmap.md`](handbook/roadmap.md)
  判断是否属于既有规划（四阶段 T1–T18 或 MCP 工具域路线）——属于则按对应任务实施并回写状态，
  不属于再确认是否偏离蓝图定位（资产与关系的权威源 + 运营流程起点）与现阶段范围，避免脱离规划随意加功能。
  归属确认后**先论证再动手**：**必要性**（解决谁的什么问题、不做会怎样、现有功能与已有数据能否覆盖）、
  **可行性**（数据拿不拿得到、是否越界现有分层与范围边界、实现与后续运维代价）、**有没有更简单的做法**
  （复用既有模型 / 接口 / 任务链路优先于新建表、新队列、新外部依赖）。
  **发现更优方案先说明新方案与取舍、取得确认再实施，不直接按原需求闷头做**；定稿的取舍结论一句话记进对应
  handbook（复杂推演不进代码注释）。
- **settings 分层**：全部配置 key 登记在 `netops/config_schema.py`（纯数据）；启动级 env 读取只在
  `netops/settings/env.py` 定义一遍，运行级配置存 `core.ConfigSetting`、启动后由 `core.config` 现读
  （短 TTL 缓存，`migrate` 后跑 `manage.py seed config` 首次播种 / 刷新启动快照；secret 密文可空）；
  两个环境文件只放硬差异（`dev.py` 空壳；`prod.py` `DEBUG=False` 硬覆盖 + 5 项守卫）。
  环境旋钮唯一 `DJANGO_ENV`（不设 → dev，白名单 dev/prod，拼错拒启动；`switch-env.sh` 切换），
  `DJANGO_SETTINGS_MODULE` 恒为 `netops.settings`。`base.py` 与两个环境文件**禁止** `from netops.settings import ...` /
  `from . import ...`（半初始化时会炸）。细节：[`handbook/settings.md`](handbook/settings.md)。
- **数据库后端二选一**：连接参数统一 `DB_*`（`DB_ENGINE` / `DB_NAME` / `DB_USER` / `DB_HOST` /
  `DB_PORT`，其它 ENGINE 值拒启动）。库名 / 账号 / 凭据路径收敛在自包含的 `envs/db.env`
  （镜像认的 `POSTGRES_*` / `MYSQL_*` 同文件 `${}` 嵌套；db 服务只加载它，Django 进程
  由 base 补读）；`_env_or_file` 对 `/run/secrets/*` 做**双位置解析**（`envs/secrets/<同名>`
  优先——宿主直跑，否则原路径——容器 secrets），宿主与容器共用同一份 `envs/secrets/*`。
  **compose 侧不由环境变量选择**：MySQL 定义内建在 `docker/compose.yml`（默认，裸
  `docker compose -f docker/compose.yml up -d`）；
  PostgreSQL 用 `docker compose -f docker/compose.yml -f docker/compose.db.yml up -d`——覆盖文件里
  `db: !override` **整体替换** db 服务（compose 2.24+；逐键合并会残留 MySQL 的 volumes /
  ports / command）。Django 侧引擎只在 common.env：`DB_ENGINE` 显式后端值（MySQL 默认，
  PG 部署人工改 postgresql），宿主与容器进程读同一份。驱动 mysqlclient 靠 `docker/dockerfile.venv` 两阶段构建编译。跨库差异（GIN 只在 PG、MySQL 用多值
  索引、`Service` 唯一键在 MySQL 用函数索引、DDL 不可回滚）见 [`handbook/deploy.md`](handbook/deploy.md)。
- **`.env` / `envs/*.env` 里含 `$` 或 `#` 的值一律用单引号**（compose 会插值 `$`，`#` 前有空格即
  注释，双引号不保护 `$`）。技能 `docker-compose-behavior`。
- **模型包入口**：`assets` 与 `analysis` 都用 `models/` 包，`__init__.py` **只做 re-export、
  不写模型定义**，并用 `__all__` 声明公开名字（**不要**用文件级 `noqa: F401` 抑制 re-export，
  那会把整个文件的未使用导入检查一起关掉）。`assets` 的模型定义按域分文件
  （`dcim.py` / `device.py` / `ipam.py` / `topology.py` / `ci.py` / `access.py` /
  `registry.py` / `relations.py` / `soft_assets.py` / `cloud.py`，配置行已全迁 `configs`），
  `analysis` 在 `accessflow` / `internet` / `dashboard`。`from assets.models import X`
  与 `app_label` 保持不变、历史迁移不受影响；新增内聚模块独立成子文件，`__init__.py` 不写实现。
  **不能同时留 `models.py` 与 `models/`**（包优先，单文件被静默忽略）。细节：[`handbook/assets.md`](handbook/assets.md)。
- **应用注册**：`core.apps.CoreConfig`、`ingest.apps.OperatorConfig`（label 仍是 `operator`）、
  `assets.apps.AssetsConfig`、`analysis.apps.AnalysisConfig`、
  `docs.apps.DocsConfig`；另加 `drf_spectacular` / `drf_spectacular_sidecar`。
- **八条 Celery 链**：① 阶段式工作流（`/api/core/tasks/` 唯一入口，采集→解析→存储由 `Stage` 回写推进）；
  ② 批量导入配置（每份配置建一条 `core.Task`，按中间产物切两阶段：`config_parse` 写 `config_json` → `config_storage` 分发 Saver）；③ 访问流重建
  （配置保存后建 `core.Task` 单阶段任务 → 独立 `access_flow` 队列 → worker 线程池按策略直接写库）；④ 大屏落库（beat 投
  `ingest.collect_dashboard` → `DASHBOARD_WRITE_TASK` → `ingest.write_dashboard` 唯一写库；成功不建 Task，失败才补失败记录）；
  ⑤ 大屏链路缓存（beat 投 `ingest.refresh_link_cache` → Zabbix `history.get` → Redis
  `dashboard:link:series`，**不落库**；成功不建 Task，失败才补失败记录）；⑥ 巡检（tick 到点建 `core.Task`：采集 → 写库两阶段，
  tick 本身不建任务；每日滚存另建一条单阶段清理任务），⑦ 文档转换 / Dify 推送（`docs.convert_document` /
  `docs.push_document`，领域内普通任务不接 core Task，进度用 `Document.status` 表达），
  ⑧ 软资产大表重建（beat 条目 `internet-soft-rebuild` 投 `analysis.refresh_internet_soft`
  全量解析落 `InternetSoftRow` 快照，读接口只查库；不建 Task，失败由 Celery 记 FAILURE）。
  平台高频心跳 `core.integrations.probe_all` 也只记异常：正常探活不建 Task，失败才补一条
  `integration_probe` 记录。
  broker/backend 都是 Redis，**必须有 worker 消费**；beat 周期条目的清单在 `core/taskcatalog.py`
  （大屏三链 / 巡检 / 探活 / 软资产大表 / 访问流空流回收都列在「周期任务目录」），由 `seed periodic` 播种进
  django_celery_beat 的 DB 表——**只在缺失时创建，之后调度以 DB 为准**（admin 里按分组展示、
  开关写 `PeriodicTask.enabled`，settings 里已没有 `CELERY_BEAT_SCHEDULE` 种子）；
  仓库外不要再挂调度器；队列分组（celery / access_flow / fast）见 `CELERY_TASK_ROUTES`，
  改路由要等旧队列排空再滚动（旧 worker 只认旧 `-Q`）。细节：handbook/ingest.md、analysis.md、docs-domain.md。
- **采集器边界**：`ingest/collectors/` 只做「调外部接口 → 归一成可 JSON 序列化的 dict」
  （DTO 用 pydantic + `netops.schema.ExtraModel`），**不碰业务数据、不 import `analysis`**；
  连接配置统一经 `core.integrations.config` 从数据库（`core.IntegrationConfig`）读取，
  不在采集器里直接操作业务模型。
- **OpenAPI 3 文档**：`/api/schema/` 是浏览器入口（302 → Swagger UI）；描述文件在
  `/api/schema/openapi.yaml`（`name="schema"`，**别把 schema 视图挂回 `/api/schema/`**，否则 UI
  拉到 HTML）；另有 `/api/schema/swagger-ui/`、`/api/schema/redoc/`（**不叫 `/api/docs/`**，那是
  docs 业务域）；UI 资源走 sidecar（内网不通外网），权限由 `DJANGO_API_DOCS_REQUIRE_LOGIN` 控制。
  见 [`handbook/api.md`](handbook/api.md)。
- **业务日志**：`LOGGING` 只给项目命名空间（core/ingest/assets/analysis/docs/llmtools/netops）
  装 stderr handler，级别 `DJANGO_LOG_LEVEL`（默认 INFO）；**不动 root**、
  `propagate` 保持 True（`caplog` 仍可捕获）；celery 侧由 `netops/celery.py` 的
  `setup_logging` 接收器接管（否则 hijack root 会和项目 handler 各打一次，worker 日志
  每条重复两遍）。细节：[`handbook/settings.md`](handbook/settings.md)「LOGGING」节。
- **DeviceConfig 解析入库在创建点显式投递**：后台新增经 `configs.hooks` 在事务提交后投「导入配置」Task；
  **批量导入**按份建 Task，阶段里跑同一条 pipeline。模型 `save()` 不再有隐式联动。
- **部署**：app 直接对外（`WEB_PORT` 映射容器内 8000，`--bind 0.0.0.0:8000` 写死在 app.sh）；
  静态资源走「宿主机构建 → 镜像 COPY → `code-init` 铺进 code 卷」（**换代码镜像或改源码后必须
  重跑 `code-init`**：app 挂的是 `code` 卷，不是镜像里的 `/app`；whitenoise 在进程启动时索引
  静态目录，换静态也要重启 app）。`repo` 命名卷、`data` 只读 bind（首次先 `mkdir -p data`）、`conf/` 只读 bind（重跑
  `code-init` 都不覆盖）。app / worker / worker-fast / **beat** 四进程并存：worker 消费
  `celery,access_flow`，worker-fast 只消费 `fast`（beat 周期心跳，路由在 `CELERY_TASK_ROUTES`）；
  beat 单实例、调度持久化在 django_celery_beat 的 DB 表（条目由 `seed periodic`
  启动时播种，只在缺失时创建、之后以 DB 为准），启动先播种、再刷链路缓存。
  细节：[`handbook/deploy.md`](handbook/deploy.md)。
- **双入口静态托管**：`frontend/dist/` 有 `index.html`（主站 `#app`）与 `dashboard.html`
  （大屏 `#dashboard`），共用 `/assets/*` 的 main chunk。**Django 必须在 SPA 兜底前单独返回
  `dashboard.html`**（`vue_dashboard`），SPA 兜底只回主站 `index.html`；
  `/dashboard` 是两处（Vite dev / Django）一致的友好 URL。漏配表现「大屏变主站登录页 / 空白」。
- **代理感知**：`SECURE_PROXY_SSL_HEADER` 让 Django 识别外层反代传来的原始协议（直连时无感）；
  `ALLOWED_HOSTS` 默认 `*`；`DJANGO_CSRF_TRUSTED_ORIGINS` 正常拓扑**留空即可**。
- **「账号密码换 token」的接口必须 `@authentication_classes([])`**（login / register），否则带
  `sessionid` 打过来会被 DRF 拦成 403；注册只创建普通账号。
- **前端**：请求路径以 `/api/` 开头；自动导入用 `unplugin-auto-import` + `unplugin-vue-components`；
  图表用 `@antv/g6` 5.x。
- **前端三层目录**：`src/shared/`（别名 `@`）、`src/netops/`（`@netops`）、`src/dashboard/`
  （`@dashboard`）。两个入口共用 `src/main.ts`，按页面里的 `#app` / `#dashboard` 各自建 app +
  pinia + router；**共享层不许反向 import 两个应用**。
- **`auto-imports.d.ts` / `components.d.ts` 不入库，但 `vue-tsc` 必须要它们**（vite 插件在
  **buildEnd** 写出）：`pnpm build` = `vite build && vue-tsc --noEmit`（先出产物、后检查）；
  `pnpm type-check` / pre-commit 先跑 `pnpm gen-dts` 补全声明再 `vue-tsc`。**别**把 `vue-tsc`
  排到 build 前面：声明还是上一轮的，组件类型静默退化成 any，检查假绿。
- **前端函数风格**：`.vue` / `.ts` 一律箭头函数，不用 `function` 声明。自检（应无输出）：
  `grep -rnE "^[ \t]*(export )?(async )?function [A-Za-z_$]" frontend/src --include=*.ts --include=*.vue`
- **前端类型集中**：具名 `interface` / `type` / `enum` 全在 `frontend/src/shared/types/`（按域分
  文件 + `index.ts` barrel），一律 `import type { ... } from '@/types'`；业务文件不落具名类型定义、
  不做中转导出；barrel 撞名**语义化改名**（别用下划线避让）；`types/index.ts` 用 `.ts` 不是
  `.d.ts`。大屏自有类型在 `src/dashboard/types/`。细节与坑：技能 `frontend-types`。
- **前端颜色禁用硬编码**：UI 颜色只用 `var(--el-*)`（否则暗色主题不跟随）。三类例外保留字面量：
  图表/数据系列色（canvas 不读 CSS 变量）、品牌主色 `#34c8ff`、主题变量定义源头
  （`netops/stores/theme.ts`）。`var(--el-bg-color, #fafafa)` 的 fallback 不算硬编码。
  亮 / 暗两套完整调色板（中性色 + 主色与状态色全色阶）都在 `theme.ts` 按 EP 色阶算法生成；
  亮色主色是同色相加深档（白字可读），暗色亮青主色的实心按钮文字经 `--netops-on-primary`
  （`shared/assets/theme.css`）转深色，link/text/plain 变体不适用。图表骨架色随主题由页面
  重建 option（`useEcharts` 构建时读 CSS 变量）。
- **表格列宽偏好只认注册表**：key 集中在 `frontend/src/shared/constants/tableKeys.ts`
  （`TABLE_KEYS`），页面只传 `<DataTable :table-key="TABLE_KEYS.xxx">`，不自己调 `useTablePrefs` /
  `widthFor`；后端 `/api/me/preferences/` 只是按用户存取的不透明 JSON KV；改 key 走
  `TABLE_KEY_RENAMES`。
- **表格列一律 `<DataColumn>`**，不裸写 `el-table-column`：列 key 解析偏好宽度、内容列走
  `min-width` 参与富余空间分配、锚点列（`anchor` 或 `fixed`）用固定 `width`。
- **Ruff**：`line-length = 180`，`select = ["E","F","I","N","W"]`，忽略 `F405/F403/E402`；
  `**/migrations/*` 忽略 `E501` 且不参与格式化。
- **提交前检查（git hooks）**：hook 随仓库走（`.githooks/pre-commit`），首次需
  `sh scripts/setup-git-hooks.sh`。只检查**暂存文件**：冲突标记、`ruff check`、
  `ruff format --check`（只警告，`NETOPS_HOOK_STRICT_FORMAT=1` 才阻断）、`pyrefly check`
  （阻断；`NETOPS_SKIP_PYREFLY=1` 跳过）、暂存的 `.ts/.tsx/.vue` 跑 `vue-tsc --noEmit`
  （阻断；`NETOPS_SKIP_FRONTEND=1` 跳过）。改 hook 自身要 `git commit --no-verify`。
- **测试**：pytest + pytest-django，`testpaths = ["tests"]`，统一放 `tests/<应用>/`（应用目录下
  不留脚手架的 `tests.py`）。测试内资源定位用包路径（`Path(ingest.__file__).parent / ...`）或
  `settings.BASE_DIR`，**不要** `Path(__file__).parent.parent`（目录一挪就静默失效）。
- **注释只留简单说明（代码与环境变量文件都是）**：代码文件、`.env` / `envs/*.env` / 脚本里的注释
  只写「这段在做什么、怎么用」一两句；函数与类要为**参数 / 返回值**（含单位、边界、副作用）写简短说明。
  **复杂解释、原理推演、跨文件链路、改动历史一律进 `handbook/`**（对应域那份，或
  [`handbook/README.md`](handbook/README.md) 注释规范），代码里最多留一行指针指向它。
  分隔横线、复述下一行代码、注释掉的死代码不写；改动顺手删掉被本次改动作废的旧注释。
- **提交与分支（本仓分支模型，2026-11 从技能 `git-branch-flow` 上收为约定）**：`master` 只整批接收
  `Merge branch 'develop'`（发布线），`develop` 是汇聚线——**feature / fix 一律从 `develop` 切**，
  合并在 develop 侧（`--no-ff`，中文说明）。**一需求 = `feature/<主题>`，一 bug = `fix/<主题>`**；
  多轮迭代在原分支继续 commit，开新分支的判据是「需求 / 问题变了」。**新分支必须 worktree 建在
  项目外 `~/worktrees/{repo}/{branch}`（`git worktree add ~/worktrees/network_ops/<分支> -b <分支> develop`），主工作区常驻 develop**，
  开发 / 构建 / type-check 都在 worktree 里做；合并后可 remove 目录，分支不删（远程留档）。
  **每个改动及时 commit**（中文 conventional message），合并后 `push origin develop <分支>`；
  **除非用户主动要求，不做任何 merge / 合并推送**——默认终点是「已提交在 worktree 分支里」。
- **合并前压缩分支迁移**：feature / fix 分支新增的迁移**超过 2 个（≥ 3）或含撤销动作**（同一字段 /
  索引 / 约束先加后删、先建后改，如 `policy_hash` 加列又删列）时，合并 develop 前必须把分支迁移压缩成
  基于 develop 最新迁移的 1–2 个「最终态」迁移：删掉分支上的迁移文件 → `makemigrations <app>` 重新
  生成 → `makemigrations --check --dry-run` 确认无遗漏；已按旧迁移执行过的测试库用
  `migrate <app> <develop 末迁移> --fake` 再 `migrate <app> --fake` 对账（表结构已是最终态，不改表），
  merge 说明里写明已压缩。合并后的迁移不再压缩（历史迁移不改）。

## 三层架构

| 层 | 职责 | 细节 |
|----|------|------|
| `core/` | 用户与认证、`Task` / `Stage`、外部连接实例（`integrations/`，含无状态的阿里云通道）、Git 配置仓库、运维命令（积压巡检也在这里） | [`handbook/integrations.md`](handbook/integrations.md) |
| `assets/` | 基础资产模型（DCIM / 设备台账 / IPAM / CI 统一台账）+ 序列化器 + API | [`handbook/assets.md`](handbook/assets.md) |
| `configs/` | 配置行家族（`ConfigBase` 25 子类）+ `DeviceConfig` 快照 + TTP 解析 + Saver 写库 + 键归一 + 软资产计算 | [`handbook/design/assets-configs.md`](handbook/design/assets-configs.md) |
| `ingest/` | 采集与入库编排、Git 配置仓库、Excel 批量导入；三阶段工作流；`collectors/` 接外部数据源；大屏供数与巡检（模型 / 写库 / 读接口） | [`handbook/ingest.md`](handbook/ingest.md) |
| `analysis/` | 路径追踪、策略展开 / 访问流、资产分析、队列与运行监控（纯分析消费侧；大屏 / 巡检已迁 ingest） | [`handbook/analysis.md`](handbook/analysis.md) |
| `docs/`（app） | 表格编辑 + 文档转换 + Dify 推送 | [`handbook/docs-domain.md`](handbook/docs-domain.md) |
| `llmtools/` | MCP 工具出口（根目录包，与 `api/` 平行） | [`handbook/llmtools.md`](handbook/llmtools.md) |

## 注意事项

- **解析器 / Saver / 模型三层关联**：解析器按 `(vendor, device_type)` 产出**原始**键 →
  `configs.mapping` 归一（键别名 + 字段别名，纯函数、幂等、**无厂商维度**）→ Saver 按
  `(device_type, key)` 消费、以 `model_paths` 声明写入的模型。归一住在 `BaseSaver.save`
  （模板方法），值语义与结构级差异留 Saver。契约测试 `tests/ingest/test_parser_contract.py` +
  `test_mapping.py`；清单接口 `/api/ingest/parsers/mapping/`。
- **解析器模板管理页面**以**模板文件**为中心单表展示，解析器降级为「关联解析器」列。
- **`parsers/tmpls/running/` 的模板不在 `ParserFactory` 注册表内**（`route.ttp` / `arp.ttp` /
  `mac.ttp` / `lldp.ttp` / `h3c_route.ttp`），由路径追踪 / 路由采集接口按名称动态调用——
  「未关联解析器」不代表可删。
- **TTP 模板引擎**：① 按 **XML** 解析，注释里的尖括号会整模板炸；② `re()` 可内联正则；
  ③ **单条命中给 `dict`、多条给 `list`**，消费方两种都要兼容；④ 内置 `IPV6` 不含点号。
- **F5 池成员端口分隔符有两种**：普通串 / IPv4 用冒号，名字是 IPv6 字面量时用一个点号——
  `f5_ltm.ttp` 两条备选行，端口必须限纯数字，否则冒号那条会贪婪切开 IPv6 成员。
- **互联网资产分析读快照**（2026-12）：域名清单来自 `DomainAsset`（归并键
  `fqdn#rtype#scope` 三字段联合唯一；内外网按 WideIP 来源设备是否在「外网GTM」分组判定，
  组名在后台「系统配置」`NETOPS_EXTERNAL_GTM_GROUP` 可配），
  全量解析由 beat 条目 `internet-soft-rebuild`（投 `analysis.refresh_internet_soft`，
  手动 `manage.py rebuild internet-soft`）落 `analysis.InternetSoftRow` 快照；
  `GET /api/analysis/internet-analysis-soft/` 与导出只查快照、不现算，
  快照滞后到下轮重建（现场要立即生效就手动跑命令）。按设备缓存的 `InternetAnalysis`
  与 `analyze` 端点已删。
- **`ingest` 的 app label 是 `operator`**：migrate 时用 `operator`；拆分只动 Python 路径、
  **不动 label**（迁移历史挂在它上面）。
- **改 celery 任务名要按部署步骤走**：Redis 里未消费的旧名消息会 `Unknown task`——升级前停
  worker、清空对应队列再滚动。
- **清理配置数据用 `python scripts/purge_configs.py`**（默认 dry-run，已从 `manage.py` 迁出）：
  配置原文在 Git 仓库、解析结果在
  资产表，两者与 `DeviceConfig` 无外键，手工清必漏；`--purge-repo` 只删当前环境的仓库。
- **导入服务器负责人**：`manage.py import_server_owners --file x.xlsx`（sheet `servers`，**按列名
  取**、缺列直接报错；`ip` 是唯一键；只覆盖 hostname / owner，不动 `status`；有非法行整批不导入）。
- `Topology` 是单模型（图数据存 `graph_data` JSON）；`Device` 不再存地址，管理地址与连接凭据
  统一在 `AssetAccess`（一台 CI 一种接入方式一条，堆叠备机共用主设备的管理地址）。
- **大屏供数读写分离**：供数域（采集 / 写库 / 读接口 / 模型）整体在 `ingest`，写库只在
  `ingest.write_dashboard` 一个事务里 upsert（采集与写库仍分任务、只靠任务名字符串衔接）；**链路带宽不走库**（采集清单在 `ingest` 链路采集目标表，`conf/links.json` 是
  种子数据（不入库、可缺失，缺失时命令跳过），`manage.py import_seed links` 同步 → Redis），`GET /api/dashboard/?group=linechart`
  直读缓存。这是全项目**唯一**用 `{status, message, result}` 包装的接口（旧大屏拦截器只取
  `res.result`）；任务名由 tests/ingest/test_dashboard_collect.py 等三个测试文件对账。
  完整链路见 [`handbook/dashboard.md`](handbook/dashboard.md)。
- **`asgi.py` 三层**：`django_application` → `_dispatch`（`/mcp*` 交 MCP，其余交 Django）→
  `LifespanApp`（握手 + `LIFESPAN_HOOKS`）。钩子清单只在 `asgi.py` 组合，基建不自己注册；
  换掉 uvicorn worker 就没有 lifespan（`LifespanApp` 会在首个请求上告警一次）。

