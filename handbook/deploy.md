# 部署与容器化

compose 起 **db（MySQL 内建默认；PostgreSQL/TimescaleDB 用 `-f docker/compose.db.yml` 覆盖）/ redis /
code-init（一次性）/ app / worker / worker-fast / consumer / beat**，
app 是唯一对外入口（`WEB_PORT` 映射容器内 8000），静态托管在 Django 进程内完成。
compose 文件在 `docker/` 子目录（连同 dockerfile 与 entrypoint 脚本、
compose 插值用的 `docker/.env`），`docker compose` 命令一律从仓库根目录执行、
带 `-f docker/compose.yml`（`${PWD}/data` 卷的 bind 后端也以根目录为基准）。
本文档收「部署侧的硬要求与代价」；构建顺序、分层取舍、`uv sync` 参数、
冒烟清单契约见 `docker/entrypoint/README.md`。第三方软件的实测行为（compose 插值、挂载属主、容器里
git、健康检查、uv）在 `.dsh/skills`，本文只点名。

## 入口与静态资源（单一代码卷）

app 容器（gunicorn + UvicornWorker）直接对外：`/api/*`、`/admin/*`、`/media/*`、`/mcp` 照常走
Django，静态部分也由同一个进程回答——

| URL | 谁回答 |
|-----|--------|
| `/static/*` | **whitenoise 中间件**（`base.py` MIDDLEWARE 紧跟 SecurityMiddleware，`urls.py` 没有 DEBUG 门控的 static 路由），从 `STATIC_ROOT`（容器内 `/app/www`）直出；存储后端 `whitenoise.storage.CompressedStaticFilesStorage`（collectstatic 时预压缩，不建 manifest） |
| `/` 与未知路径 | SPA 兜底 `views.vue_index` 回主站 `index.html` |
| `/dashboard`、`/dashboard.html` | 兜底之前交给 `views.vue_dashboard`，单独回大屏入口 |
| `/assets/*`、`/favicon.ico` | `views.serve_frontend_assets` / `views.favicon`（读 `frontend/dist`） |

静态成品与源码走同一条「镜像 → 一次性容器 → 命名卷」链路（不设独立静态卷）：

```
宿主机（pnpm build + collectstatic）
  → docker/dockerfile.code COPY 源码与静态成品到 /opt/netops/code（frontend/dist、www 就在 code/ 里）
  → code-init（docker/entrypoint/code_init.sh）把整份**权威**铺进 code 命名卷
  → app / worker / worker-fast / consumer / beat 挂 code:/app:ro 运行
```

**换代码镜像或改源码后必须重跑 `code-init` 再 `up -d`**：app 用的是卷里的代码，不是镜像里的
`/app`（`up -d --build` 也不会换容器，见技能 `docker-compose-behavior` 第 3 节）；whitenoise 在
进程启动时索引 `STATIC_ROOT`，静态成品换新后同样要重启 app 容器。

`code_init.sh` 每次 `rm -rf` 再 `cp -a`（权威重铺）——不清会留下上一版带 hash 的遗留资源；
宿主侧 `www/` 与 `frontend/dist/` 仍由各自工具清空（`collectstatic --clear` / Vite 的
`emptyOutDir`），互不干扰。为什么非要绕一层卷（跨容器只能靠卷；卷遮住镜像内容且只播种一次）：
技能 `docker-mounts-and-ownership`。

### 双入口：大屏必须单独接管

Vite 打的是 `index.html`（主站，挂载点 `#app`）与 `dashboard.html`（大屏，挂载点
`#dashboard`），两者共用 `/assets/*` 里同一份 main chunk，靠页面里的挂载点决定启动哪个应用。
所以 code 卷里必须有 `dashboard.html`，且 Django 不能把大屏请求交给 SPA 兜底：
`vue_index` 只兜主站，`/dashboard*` 在兜底之前就交给 `views.vue_dashboard`
（`netops/urls.py`）。

漏掉这条接管，症状是「打开大屏却是主站登录页 / 一片空白」：拿到的是 `index.html`，页面里
没有 `#dashboard`。`pnpm dev` 由 `dashboardEntryPlugin` 把 `/dashboard` 归一到
`dashboard.html`（Vite 自带的 SPA fallback 原本会改写成 `/index.html`）；两个 Dockerfile
构建时都校验两个入口齐全，`code-init` 把整份 dist 铺进 code 卷。契约由
`tests/deploy/test_dashboard_entry.py` 守。

根路径 `/` 统一 **302 到 `/dashboard`**（Django `path("")` 与 `vite dev` 中间件），
主站入口挪到 `/overview`、登录页是真路由 `/login`。服务端不维护前端路由表，未知路径仍由
SPA 兜底返回 `index.html`，由 Vue Router 在前端渲染 404 页
（`views/common/NotFound.vue`）。契约由 `tests/test_urls.py` 守。

## 四个挂载：仓库卷 / 配置源 bind / 配置目录 / 代码卷

| 路径 | 形式 | 为什么 |
|------|------|--------|
| `/configs`（`CONFIG_REPO_PATH`） | **命名卷** `repo`（读写） | 解析流水线的内部工作目录，**不需要宿主可见**；属主继承自镜像、容器 root 写自己的卷，无需 uid 对齐（技能 `docker-mounts-and-ownership`） |
| `/data` | **bind** `${PWD}/data`（`driver_opts: type none, o bind`） | 运维放文件的地方（Excel「配置文件」sheet 的 `config_dir` 默认 `/data/configs`）；宿主目录不存在时 `up` 直接失败，**首次部署要先 `mkdir -p data`**；同名卷已存在时 `driver_opts` 被静默忽略，换绑定点要先 `docker volume rm network-ops-extradata` |
| `/etc/netops/conf` | **bind** `./conf`（`ro`） | 平台自身的结构化配置（`conf/links.json`）：入库、随版本走；不在 code/static 卷里，**重跑 `code-init` / recreate 都不会覆盖现场内容**；挂载点刻意避开容器内已有的 `/configs`（repo 卷）与 `/data/configs` |
| `/app`（代码 + 静态成品） | **命名卷** `code`（`ro` 挂进 app / worker / worker-fast / consumer / beat） | 由 `code-init` 铺入（`frontend/dist`、`www` 一并在卷里），跨沙箱只传镜像不复制源码 |

worker / worker-fast / consumer / beat 用 `volumes_from: [app:ro]` 继承同一组卷（导入配置是 app 的接口）。

`config_repo` 是**每台设备一个独立仓库**（`init_repo(hostname)` 在
`<CONFIG_REPO_PATH>/<hostname>/` 下 git init + 初始 commit），`save_config` / `get_config` /
`diff_configs` / `get_history` 都按设备打开；内容未变时返回**自己**的上次提交
（`configs` 表按 `(device, hash)` 去重因此天然命中，不会拿到别的设备的 commit）。首次打开
某设备仓库时，自动把旧**共享仓库**（根 `.git`，只读兜底、不主动创建）里该设备的历史重放
进来并回写 `DeviceConfig.git_commit_hash`。

**沿革别绕回去**：它曾经是 bind，为此要「容器跑成宿主 uid + `export UID GID` +
`HOME=/tmp` + 静态卷 777 + `safe.directory` + 两处挂载点自检」，这些**已全部删除**；唯一
保留的是**镜像里的 git 提交身份**（`user.name` / `user.email`），它不是为 bind 服务的
（原因见技能 `git-in-containers`）。一旦改回 bind 或给容器加 `user:`，必须补回镜像层的
`git config --system --add safe.directory '*'`。

**代价**：宿主侧看不到这份仓库，宿主直跑 Django 用的是 `<项目根>/data/config_repo`
（另一份，dev 用）。看/清理容器那份：

```bash
docker compose -f docker/compose.yml exec app git -C /configs/<hostname> log --oneline
docker compose -f docker/compose.yml exec app python scripts/purge_configs.py --all --purge-repo --yes
```

卷名用新的 `repo` / `data`（不复用旧 `network_ops_app_data`，避免静默合并两份历史）；旧的
`network_ops_app_data` 卷不会自动删除，确认空后可 `docker volume rm`。

## 启动命令与旋钮

**整条启动命令在 entrypoint 里拼：硬要求写死，可调参数取环境变量**。`docker/entrypoint/app.sh`
拼出 `gunicorn netops.asgi:application --worker-class uvicorn_worker.UvicornWorker --bind
0.0.0.0:8000 --workers "${GUNICORN_WORKERS:-1}" …`；**镜像里刻意没有 CMD**（同一个镜像还要
当 celery worker 用——worker 在 compose 里被整条换掉、走不到这里；且 CMD 的 exec 形式不展开
`${...}`）。entrypoint 按「`$1` 以 `-` 开头就追加、否则整条替换」的通行写法：

- `docker compose -f docker/compose.yml run --rm app --workers 4`（追加）
- `docker compose -f docker/compose.yml run --rm app python manage.py migrate`（换整条）
- worker 的 `entrypoint: ["/bin/sh","-c"]` + `command:`（`exec celery ...`）

**环境分发在 compose 层**：`x-app-base.environment` 注入 `DJANGO_ENV: ${DJANGO_ENV:-dev}`，
五个应用进程共用；生产容器与宿主进程一样走 `DJANGO_ENV=prod`（`./scripts/switch-env.sh prod`
同步改写 `docker/.env` 与 `envs/common.env`）即切到 `settings/prod.py`（`DEBUG` 硬关 + 5 项守卫）。
`environment` 的优先级高于 `env_file`，所以还能注入 `DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key`
盖掉 common.env 里可能的宿主相对路径。

**gunicorn 可调参数在 `envs/gunicorn.env`**（app 用
`env_file: [../envs/common.env, ../envs/gunicorn.env, ../envs/db.env]`；worker 只有
`common.env` + `db.env`，**拿不到**这些旋钮）：`GUNICORN_WORKERS` /
`GUNICORN_TIMEOUT` / `GUNICORN_GRACEFUL_TIMEOUT` / `GUNICORN_KEEP_ALIVE` /
`GUNICORN_MAX_REQUESTS` / `GUNICORN_MAX_REQUESTS_JITTER` / `GUNICORN_LOG_LEVEL`（空值/未设置
取默认，写 `0` 就是 0）；**默认值只在 entrypoint 写一份**。改 env 文件后
`docker compose -f docker/compose.yml up -d app` 生效、不必重建镜像；**改 `docker/entrypoint/`、任何源码或依赖必须重建
venv / code 镜像并重跑 `code-init`**（技能 `docker-compose-behavior` 第 3 节）。

`--bind` 与 `--worker-class` **写死、不做成变量**：`--bind` 与 compose 的端口映射耦合
（`ports: "${WEB_PORT:-8000}:8000"` 映射的是容器内 8000），gunicorn 默认 `127.0.0.1:8000`
一旦漏掉就是端口不通，且它是 **append**
语义（追加只会多一个监听）。给变量等于给一个必然配错的旋钮。
celery 侧暴露 `CELERY_LOGLEVEL` 与 `CELERY_MAX_TASKS_PER_CHILD`（写在共享层
`envs/common.env`，worker / worker-fast / beat 与宿主直跑共用；子进程处理 N 个任务后重建，
默认 50，用于回收不归还的 RSS）；`--concurrency` 刻意不暴露（同设备并发会写坏数据，
见 [`ingest.md`](ingest.md)「并发」）。

### 队列与 worker 拆分（celery / access_flow / fast）

队列在 `CELERY_TASK_ROUTES`（`netops/settings/base.py`）声明，**没有队列独立部署就是空谈**：

| 队列 | 消费者 | 任务 | 为什么单独 |
|------|--------|------|-----------|
| `celery`（默认） | worker | 设备采集、解析、巡检两阶段等重活 | 主队列 |
| `access_flow` | worker | `ACCESS_FLOW_TASK`（访问流重建） | 毒消息隔离与监控口径（见 [`analysis.md`](analysis.md)） |
| `fast` | worker-fast | 探活 / 大屏采集与写库 / 链路缓存 / 巡检 tick 与滚存 | beat 周期心跳不能被慢任务挤占 |

worker 入口的 `-Q` 由 `CELERY_QUEUES` 决定（默认 `celery,access_flow`）；compose 的
**worker-fast** 服务用 `environment: CELERY_QUEUES: fast` 盖掉默认值，与 worker 共用
`docker/entrypoint/worker.sh`——一个脚本、两种角色。`--concurrency` 沿用同一默认 2：fast 里
的巡检采集仍会写库，并发不放开。宿主路径对应 `scripts/deploy-host.sh` 的 `cmd_worker_fast`。

节点名（`-n`）**必须让两个 worker 可区分**：`docker/entrypoint/worker.sh` 默认 `worker@%h`，
`scripts/deploy-host.sh` 的 `cmd_worker_fast` 默认 `worker-fast@%h`，compose 的 worker-fast 显式注入
`CELERY_NODENAME: worker-fast`，统一由 `CELERY_NODENAME` 覆盖。宿主直跑时有多个 worker
共用同一主机名，不加 `-n` 两个进程都叫 `celery@<主机名>`——inspect 按节点名聚合，重名会
让运行监控的 worker 名单与任务归属无法分辨（表现为「只看到一个 worker」或归属错乱）。

queue_monitor 的监控队列名从 `CELERY_TASK_ROUTES` 自动推导（`analysis/monitor/queue.py` 的
`queue_names()`），fast 队列自动纳入积压监控，不用单独注册。契约由
`tests/deploy/test_task_queues.py` 守（路由集合 / 入口脚本 / compose / 宿主路径四处对账）。

**滚动注意**：改路由（任务换队列）时，旧消息可能滞留在旧队列里——旧 worker 只认旧 `-Q`。
先让新实例上线消费新队列，确认旧队列排空（queue_monitor 或 `celery inspect active_queues`）
再下线旧实例；直接全量替换会丢滞留消息。

**beat 的启动钩子**（`docker/entrypoint/beat.sh`，`scripts/deploy-host.sh` 的 `cmd_beat` 同构）：

1. `python manage.py seed periodic` —— 播种周期任务（失败只警告、不阻塞启动）；
2. `python manage.py dashboard links` —— **同步**刷一次链路缓存（失败只警告、不阻塞启动）；
3. `python manage.py dashboard collect` —— **投递**一次设备组 + Autotask 工单采集（异步，worker 消费）。
   为什么必须补这一次：Celery 的 interval 条目在**首次加入时**把 `last_run_at` 记为「加入时刻」
   （`celery.beat.Entry`），第一次发送要等满一个周期。Autotask 默认 600s，不补投的话 beat 起来
   后前 10 分钟大屏没有工单数据——这不是调度没生效。
   补投与立即执行**尊重调度条目开关**：对应条目（`dashboard-collect-<source>` /
   `dashboard-link-cache`）`enabled=False` 时命令跳过并提示（条目缺失不拦截），`--force`
   强制执行（人工排障用）——admin 里停用的任务重启后不会被启动钩子补投。
   开关判定统一在 `core.taskcatalog.entry_disabled`，两条启动路径共用。
4. `manage.py shell -c "...print(sorted(PeriodicTask.objects.values_list('name', flat=True)))"`
   自检 **DB 调度表**：条目缺失 = 播种没跑（DB 不可达）或迁移没跑（表不存在）。
5. `exec celery -A netops beat --scheduler=django_celery_beat.schedulers:DatabaseScheduler
   --pidfile=/tmp/celerybeat.pid`。

**调度持久化在 DB（django_celery_beat）**：settings 不再存 `CELERY_BEAT_SCHEDULE` 种子——
周期条目清单在 `core/taskcatalog.py`，由 `seed periodic` 播种进 `PeriodicTask` 表
（**只在缺失时创建**，之后调度完全以 DB 为准；已存在条目的间隔与开关不会被播种还原，
调整环境旋钮后可用 `--update-schedule` 强制把间隔刷回 settings 当前值；唯一例外是
`task` 名——任务迁 app / 改名后播种会按清单对齐旧条目，否则 beat 继续投旧任务名，
worker 报 `KeyError: '<old task name>'`）。admin 的
「周期任务目录」（`core.PeriodicTaskCatalog`）按分组（大屏供数 / 巡检 / 外部探活）展示
台账并承载开关动作——开关直接写 `PeriodicTask.enabled`，beat 运行中经 `PeriodicTasks.last_update`
即时生效（每 5 分钟还有一次全量对账）。目录里 `kind=chain` 的链内任务（如大屏写库）
没有调度条目，只做展示、不可开关。本地 `--schedule` 状态文件不再需要；pidfile 仍在 `/tmp`
（`/app` 是只读 code 卷，写 cwd 会 EROFS）。beat **单实例**，不能 scale（会重复调度）。
**换代码后只重启 `beat` 不够**：code 卷没重铺时它读到的还是旧代码，必须先
`docker compose -f docker/compose.yml up -d code-init` 再重启 `beat`；`django_celery_beat` 的表迁移由 app 启动时的
`migrate_if_needed` 负责（beat / worker 不自己跑迁移）。

两条启动路径（`docker/entrypoint/beat.sh` 与 `scripts/deploy-host.sh` 的 `cmd_beat`）必须同构，
由 `tests/deploy/test_beat_startup_hooks.py` 对账：播种 → 同步刷链路缓存 → 补投两个采集源 →
打印生效调度 → `exec celery beat`，且每步都有 `|| echo` 兜底（`set -e` 下失败不阻塞启动）。
漏掉补投会让大屏空 10 分钟，而调度条目测试全绿——这类脚本级回归只有这条契约能拦住。

## 启动三步（`docker/entrypoint/app.sh`）

1. 拼出整条 gunicorn 命令（代码与静态成品已由 `code-init` 铺进 code 卷，这里不再复制）；
2. **按需迁移** `migrate_if_needed`：只在**确实有未应用迁移**时才 `migrate --noinput`
   （依据 `MigrationExecutor.migration_plan(loader.graph.leaf_nodes())`），已是最新就打印一行
   跳过。**并发由数据库命名锁（PG advisory / MySQL `GET_LOCK`）串行化**，多副本同时启动不会
   互相竞争——为什么必须自己加锁、PgBouncer transaction pooling 的禁忌：技能
   `django-drf-gotchas` 第 2 节。开关 `envs/common.env` 的 `MIGRATE_ON_START`（默认 1；设 0
   交给外部流水线或人工）；迁移失败 `set -e` 直接退出，**不会**带着过期表结构起 gunicorn；
3. **零配置建管理员** `ensure_superuser`：不占环境变量、不进 compose、不用 secret（进了环境
   变量就会出现在 `docker inspect` / `/proc/1/environ` 里）。判定只看数据库：**一个超管都没有**
   时才建 `admin`，随机密码打印在启动日志（`docker compose -f docker/compose.yml logs app`）。四条边界：① 已有超管
   → 只跳过；② 同名但不是超管 → 只警告、**不自动提权**、也不改密码；③ 人工用法
   `--username ops --password '...'`、`--update-password`；④ 首次登录不需要预建 Token。

## 健康检查

compose 给 **db / redis / app** 配了 healthcheck，worker / worker-fast / consumer / beat 没有
（`depends_on` 用 `service_started`，由 `restart: unless-stopped` 兜底；consumer 的判活依据是
Redis 里的 `access_flow:heartbeat` 键，TTL 300s；beat 额外等 `redis: service_healthy`，
因为启动即刷缓存需要 Redis 就绪）。细节与实测：技能 `container-healthchecks`。

| 服务 | 探针 | 不能省的参数 |
|------|------|--------------|
| db | `pg_isready -U "$$(cat /run/secrets/db_user)" -d "$${DB_NAME:-netops}"` | **`-U` 不能省**：healthcheck 由 docker 以镜像默认用户 root 执行，不带 `-U` 会刷 `role "root" does not exist` 而容器照样 healthy |
| redis | `redis-cli ping` | — |
| app | `python -c "…u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8000/static/drf_spectacular_sidecar/swagger-ui-dist/swagger-ui.css', timeout=3)"` | **`ProxyHandler({})` 等价 curl 的 `--noproxy '*'`**（urllib 认环境代理变量）；探 `/static/` 而不是 `/`——whitenoise 在 CommonMiddleware 之前应答、不吃 `ALLOWED_HOSTS` 校验（现场收紧 hosts 后探 `/` 会误报），探 sidecar css 同时验证「gunicorn 已起 + 静态成品已铺进 code 卷」；venv 镜像没有 curl，用标准库 |

app 的 `depends_on: code-init: service_completed_successfully` 是为了**等代码卷铺完**；
worker / worker-fast / consumer 只是 `app: service_started`；beat 等 `code-init` 完成 + `redis: service_healthy`。

## 部署形态：全容器 / 宿主 app / 混合

一台服务器只按一种形态部署，`envs/common.env` 的「部署拓扑」段按本机形态填
（详细对照表见 [`envs/README.md`](../envs/README.md)）：

- **全容器**：`docker compose -f docker/compose.yml up -d` 起全套；拓扑段填 `DB_HOST=db` / `REDIS_HOST=redis`、
  `CONFIG_REPO_PATH=/configs`、`DASHBOARD_LINKS_FILE=/etc/netops/conf/links.json`，
  凭据链 `*_FILE` 不写（容器侧由 `db.env` 与 compose secrets 提供 `/run/secrets/*`）。
- **宿主 app**：五个应用进程用 `./scripts/deploy-host.sh` 直跑；拓扑段填 `127.0.0.1`，
  凭据链打开 `envs/secrets/*` 相对路径（与容器共用同一份密钥文件）。
- **混合（db / redis 容器 + 宿主应用）**：`docker compose -f docker/compose.yml up -d db redis` 只起基础设施，
  其余同宿主 app；两种形态的静态托管一致（whitenoise + SPA 视图，同一套 Django 代码路径）。

## 环境变量与凭据

按「谁读」分三处（完整表格见 `envs/README.md`）：`docker/.env` 只给 compose 插值；`envs/*.env`
按服务 `env_file` 注入（容器），宿主直跑读同一份 `common.env`、由 `base.py` 的 `load_dotenv`
兜底（见 [`settings.md`](settings.md)）；`envs/secrets/*` 只读挂载给凭据。三条规则：**compose 的
`${VAR}` 只读 `docker/.env`**、`environment:` 优先于 `env_file`、多个 `env_file` **后面的覆盖前面
的**（所以 `db.env` 排最后，容器侧的 `/run/secrets/*` 凭据路径一定生效）。分层与凭据链契约由
`tests/deploy/test_env_composition.py` 守。
链路清单已迁数据库（`ingest` 链路采集目标表）；`DASHBOARD_LINKS_FILE` 只指种子文件，
全容器部署写在 `common.env`（`/etc/netops/conf/links.json`），宿主 app 用默认的 `conf/links.json`
（相对 `BASE_DIR`）——`manage.py import_seed links` 用它做首次同步，之后 admin 维护。

命令已在 `docker/entrypoint/*.sh` 里拼好，compose 里没有需要 `$$` 转义的 shell 字符串；`$$` 只出现在
healthcheck 的 `CMD-SHELL` 里（要留给容器内的 `sh` 展开）。

**数据库凭据走 docker secrets，不进 `.env` / 环境变量**（为什么不用环境变量：技能
`container-healthchecks` 第 5 节）：`envs/secrets/db_user` / `db_password` 由 compose 顶层
`secrets:` 只读挂到 `/run/secrets/*`。阿里云 AK/SK 已改由数据库条目维护（后台「外部连接配置」）。
数据库连接参数集中在 **`envs/db.env`** 一份文件里，compose 直接用 `env_file` 加载它：

- `envs/db.env` 是**自包含的数据库层**（db 服务只加载它，Django 进程也读）：`DB_NAME` /
  `DB_USER` 与凭据路径 `/run/secrets/*`，并在同一文件内嵌套出 `POSTGRES_DB=${DB_NAME}`、
  `MYSQL_DATABASE=${DB_NAME}`、`MYSQL_USER=${DB_USER}`、`POSTGRES_USER_FILE=${DB_USER_FILE}`、
  `MYSQL_PASSWORD_FILE=${DB_PASSWORD_FILE}`；`DB_HOST` 是本机拓扑项，写在 `common.env`
  （全容器 `db`、宿主 app `127.0.0.1`）。
  这是 **env_file 自身的插值**（Compose 加载时展开）：镜像认的名字（`POSTGRES_DB` 等）靠
  db.env 同文件内的 `${DB_NAME}` / `${DB_USER}` 嵌套出来，与部署方式无关的这些项只在
  `db.env` 出现一次；
- 五个应用进程与 db 容器都加载 `envs/db.env`：应用只认 `DB_*`（settings 的 `_env_or_file()`
  读 `*_FILE`，宿主直跑自动优先落到 `envs/secrets/<同名>`），db 镜像各取自己那份
  `POSTGRES_*` / `MYSQL_*`，对方的变量被忽略；
- docker/compose.yml 内建的 mysql 服务经 `environment: DJANGO_ENV: ${DJANGO_ENV:-dev}` 拿到档位（初始化脚本判断生产），
  db 容器不读 `DB_HOST` / `REDIS_HOST`。

**两条别改回去**：

1. postgres 官方 entrypoint 规定 `POSTGRES_USER` 与 `POSTGRES_USER_FILE` 同时设置就报错退出，
   所以 `envs/db.env` 里只给 `_FILE`；
2. db 的 healthcheck 靠容器内 `sh` 读 secret，**`-U` 必须显式给**。

生成 / 迁移：`bash envs/secrets/generate.sh`（默认**沿用旧值**；postgres 只在**首次初始化数据卷**
时应用凭据，换值不改库里已有密码——详见 `envs/secrets/README.md`）。密钥不入库（`.gitignore`）、
不进构建上下文（`.dockerignore`）；redis 密码仍是环境变量（官方镜像没有 `*_FILE` 机制）。

## MySQL 后端（默认部署形态）

默认是 MySQL（官方 `mysql:8.0-oracle` 镜像，要求 8.0.17+），服务定义**直接内建在
`docker/compose.yml`**，裸 `docker compose -f docker/compose.yml up -d` 即可。数据库类型不由环境变量选择；
换 PostgreSQL 两处（缺一会以驱动不匹配报错）：

```bash
# envs/common.env：DB_ENGINE=postgresql
docker compose -f docker/compose.yml -f docker/compose.db.yml up -d
```

`docker/compose.db.yml` 是 **PostgreSQL 覆盖文件**，做两件事：

1. `services.db` 用 `!override` 标签**整体替换** docker/compose.yml 里内建的 MySQL 服务。
   为什么必须整体替换：compose 多文件合并默认只做按键合并——`volumes` / `ports` /
   `secrets` 是异键并集（MySQL 的 `mysql_data` 卷、3306 映射会残留），`command` 是标量
   会被 MySQL 的字符集参数占住，`healthcheck.test` 序列会拼串——逐键覆盖在这些键上
   全部出错，只有 `!override`（compose 2.24+）能干净替换。加载后用
   `docker compose -f docker/compose.yml -f docker/compose.db.yml config` 确认 db 只有一套卷 / 端口 /
   healthcheck。
2. `DB_ENGINE` 不在覆盖文件里：它只在 `envs/common.env` 定义一次（显式后端值，宿主与
   容器进程读同一份）。PG 部署前人工把它改为 `postgresql`——这是与 `-f` 配套的第二件事，
   忘改会在连库时以驱动不匹配报错。

两个引擎的卷是**各一套数据卷**（`network-ops-mysqldata` ↔ `network-ops-pgdata`），换引擎等于
换库，数据不会互通；未引用的卷不会被创建，旧卷留着以便回滚。

官方 mysql 镜像**没有 `MYSQL_USER_FILE`**：用户名走 `MYSQL_USER`（不是秘密），密码走
`envs/secrets/db_password`（root 复用同一份，不新增轮换流程）。两个引擎共用
`envs/secrets/db_user` / `db_password`。

**测试库权限**：官方镜像在**首次初始化**（数据目录为空）时执行 `/docker-entrypoint-initdb.d/`
下的脚本；docker/compose.yml 内建的 mysql 服务挂入了 `docker/entrypoint/mysql_init.sh`，按 `MYSQL_DATABASE` /
`MYSQL_USER` 给应用账号授予 `test_<库名>%` 的全部权限。MySQL 的库级权限按**库名模式**存在
`mysql.db`，不绑定库对象，所以 Django 每次测试 DROP/CREATE `test_<库名>`（xdist 再加 `_gwN`）
都不需要重新授权。数据卷已存在（初始化脚本不会重跑）时手动执行一次：

```bash
docker compose -f docker/compose.yml exec -u root db sh /docker-entrypoint-initdb.d/01-grant-test-db.sh
```

初始化脚本由 entrypoint 在 `gosu mysql` **之后**执行，读不到宿主 `600` 的 secret；认证用入口在
降权前 `file_env` 导出的 `MYSQL_ROOT_PASSWORD`。手动 `exec` 以 root 运行时没有该变量，脚本回退
读 `DB_PASSWORD_FILE`（root 可读）。

前提是 `partial_revokes=OFF`（MySQL 8 默认），否则 `_` / `%` 会被当成字面量。

`DJANGO_ENV=prod` 时脚本**直接跳过**（不授予 `CREATE/DROP test_*`），手动 exec 也一样；
判断用白名单 `dev`，未设置或拼错一律跳过（宁可不授权，也不在 prod 放权）。

**不能复用 PG 的数据卷**：换后端等于换一套库（`network-ops-pgdata` ↔ `network-ops-mysqldata`），
数据不会互通。

跨库差异（2026-11 在 MySQL 8.4.13 上实测，`-n auto` 全量 769 项通过）：

| 项 | PostgreSQL | MySQL | 处理 |
|----|-----------|-------|------|
| `AccessFlow.device_ids` / `policy_ids` 的索引 | `GinIndex` | JSON 列不能直接建索引（3152） | 建表不带索引，按后端补建（`operator.0002`）：PG 用 `CREATE INDEX ... USING gin`，MySQL 8.0.17+ 用多值索引 `((CAST(col AS UNSIGNED ARRAY)))`。20 万行实测：MySQL 全表扫描 160 ms → 1.3 ms，写入约 +50%；PG 顺序扫描 47 ms → GIN 1.5 ms |
| `Service` 五列自然键 | 3108 字节没问题 | 超 InnoDB 3072 字节上限（1071） | 按后端分建：PG 普通唯一约束，MySQL 函数唯一索引 `(device_id, MD5(CONCAT_WS(...)))`（`assets.0029`） |
| 大小写 | 唯一键与 `exact` 区分大小写；`iexact` / `icontains` 等原生不敏感 | 默认 `utf8mb4_0900_ai_ci` 不区分；`LIKE` 系 i-lookups 的不敏感依赖 collation | 全库统一 `utf8mb4_0900_as_cs`（区分大小写/重音、NO PAD，与 PG varchar 等值语义一致）：新部署由 compose 的 `--collation-server` pin 继承，存量数据卷由 `configs.0007` 全表 `CONVERT`（幂等跳过已一致的表，库默认值一并 `ALTER DATABASE`）；都不动模型 state，`ai_ci -> as_cs` 相等集合单调变小、零预检。**代价**：MySQL 的 i-lookups（`LIKE` 系）随之变敏感（登录 / 注册查重 / 搜索），由 `netops/lookups.py` 重写为 `UPPER(lhs)` + Python 侧大写化 rhs 的 collation 无关实现（`core.apps.ready` 全局注册，PG / MySQL 行为一致），调用点零改动 |
| DDL 回滚 | 迁移失败可回滚 | DDL 隐式提交，回滚不了 | 迁移失败会留半套 schema；MySQL 部署以「删库重建」为恢复手段，见下 |
| `bulk_create` 取主键 | 支持 `RETURNING` | 不支持 | `assets/services/registry.py` 按 `ci_id` 查回主键再回填；其余代码不用返回值 |
| 事务级串行锁 | `pg_advisory_xact_lock`，事务结束自动释放 | 只有会话级 `GET_LOCK`，必须**提交后**释放 | `apps/assets/services/db_locks.py`：MySQL 锁放 `atomic()` 外层（获取 → 事务 → 释放）；提前释放会让别的进程在提交前拿锁、读到旧数据。锁名带库名前缀，xdist 各 worker 不互阻塞 |

MySQL 侧要求 **8.0.17+**（多值索引；函数索引只要 8.0.13，Django 6.1 的下限是 8.0.11）。迁移失败（MySQL 上不可回滚）
的处理：停止 app → `DROP DATABASE netops` → 重建空库 → 重跑 `migrate_if_needed`；MySQL 只面向
新部署，不接受从 PG 迁移数据。

## 离线交付（RHEL 7.9 wheel 目录）

内网服务器（RHEL 7.9，glibc 2.17）无法访问 PyPI 时，Python 依赖用
`uv run python scripts/export_wheels.py` 预生成 wheel 目录随源码一起交付：

- **平台钉死 manylinux2014**（glibc 2.17 基线）。开发机上裸跑 `pip download` 会按本机
  glibc 挑 `manylinux_2_28+` 的 wheel，到 RHEL 7.9 跑不起来；脚本用 `--platform
  manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform any --python-version
  3.12 --implementation cp --abi cp312/abi3/none` 显式钉标签。`pyproject.toml` 的
  `environments` 已把本项目锁死为单平台（linux x86_64 py3.12），wheel 导出集确定。
- **`uv sync --frozen --offline --find-links` 不可用**（2026-12 实测）：lock 记录的是
  远程 registry URL，`--frozen` 按 lock 逐字取包，即使本地 wheel 完全一致也不回退
  find-links。交付侧安装走 `requirements.lock.txt + --no-index --find-links`：
  `python3.12 -m pip install --no-index --find-links wheels/ -r wheels/requirements.lock.txt`。
- **sdist-only 包第二通道**：`aliyun-log-python-sdk` / `aliyun-python-sdk-asapi` 没有
  PyPI wheel，脚本按 lock hash 校验下载 sdist、本地构建纯 wheel（平台无关），并把构建
  产物的 sha256 补录进 `requirements.lock.txt`（sdist 下载本身过了 `--require-hashes`，
  链路可信；交付侧 hash 校验继续生效）。pip wheel 的 zip 时间戳每次构建都不同，
  所以已有产物跳过重建保证 hash 稳定——依赖变更后清空 `wheels/` 重导出。
- **终检**：脚本自检每个二进制 wheel 的平台标签里必须存在 glibc <= 2.17 的档位
  （复合标签如 `manylinux1+2_28` 按最低档位算）且 requirements 里每个包都有 wheel。
- 产物 `wheels/`（约 46MB，103 个 wheel + requirements.lock.txt）不入库，随交付包携带。
  目标机需自带 glibc 2.17 构建的 CPython 3.12。脚本支持 `--out` / `--check-only`。

## 镜像

`pyproject.toml` / `uv.lock` 变了必须重建 `docker/dockerfile.venv`（不是 base），否则运行期才报
`ModuleNotFoundError`；换源要用 uv 自己的变量、且必须重新 `uv lock`——见技能
`uv-package-and-lockfile`。

**分层与重建时机**：`docker/dockerfile.base`（OS：git / libpq5，不含 Python 依赖）→
`docker/dockerfile.venv`（`uv sync --frozen --no-dev --no-install-project`）→ `docker/dockerfile.code`
（busybox + 源码 + 静态成品，跨沙箱传输用）/ `docker/dockerfile`（传统项目镜像，备选）。换 Python 版本
或系统包才重建 base；只改依赖就只重建 venv；改源码 / 入口脚本要重建 code 镜像并重跑
`code-init`。compose 的 app / worker / worker-fast / consumer 共用 `VENV_IMAGE`（`docker/.env`，`x-app-base` 锚点
保证不漂移），`code-init` 用 `CODE_IMAGE`（git SHA 做 tag 便于回滚）；换私有 registry 只改这两个
镜像变量，不必改 compose。

**跨沙箱传代码镜像**（内网 ↔ 服务器只传镜像，不复制源码）：

```bash
# 内网开发机
TAG=$(git rev-parse --short HEAD)
docker build -t network-ops-code:$TAG -f docker/dockerfile.code .
docker save network-ops-code:$TAG | gzip -9 > code-$TAG.tar.gz
scp code-$TAG.tar.gz server:/opt/images/
# 服务器
gunzip -c /opt/images/code-$TAG.tar.gz | docker load
cd /opt/netops && CODE_IMAGE=network-ops-code:$TAG docker compose -f docker/compose.yml up -d code-init app
# 回滚（旧镜像已在服务器上）
CODE_IMAGE=network-ops-code:<旧SHA> docker compose -f docker/compose.yml up -d code-init app
```

换源构建加 `--build-arg APT_MIRROR=... --build-arg UV_DEFAULT_INDEX=...`（uv 不读 pip 配置，
换源后必须重新 `uv lock`，见 [`settings.md`](settings.md) 与技能 `uv-package-and-lockfile`）。

### 静态资源与流式警告（`netops/whitenoise_asgi.py`）

UvicornWorker 跑 ASGI 时，Django 的 `ASGIHandler` 对每个 `streaming=True` 的响应都按异步消费；
whitenoise 命中静态文件返回的 `WhiteNoiseFileResponse` 携带**同步**文件迭代器，于是每请求一次就
打一条 `Warning: StreamingHttpResponse must consume synchronous iterators...`（伴随全量缓冲，
内容本身不会坏）。实测只有**非 `text/*` 后缀**才告警（`.js.map` / 无扩展名 `LICENSE`；
`.LICENSE.txt` 判 `text/plain` 反而静默），所以它出现得很稀疏。

`NetopsWhiteNoiseMiddleware` 把该响应物化（`streaming=False` + 一次读入设 `content`），让
handler 走非流式发送路径——与原警告路径行为等价（本来就是 `sync_to_async(list)` 全量缓冲），
只是不再告警；静态文件体积小，无内存风险。WSGI（`manage.py runserver` 的 WSGI 模式、gunicorn
sync worker）不经过这条路径，不受影响。上游若给 whitenoise 加上原生 ASGI 支持，本模块可整体删除。
