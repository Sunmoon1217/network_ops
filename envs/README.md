# envs/ —— 全部「环境配置」都在这里：**一套文件，宿主与容器共用**

宿主直跑（`uv run manage.py …` / `deploy-host.sh`）与 compose 部署读**同一套**文件。
`common.env` 是现场值与**本机部署拓扑**、环境档位的唯一维护点；`db.env` 是**自包含的数据库层**
（库名 / 账号 / 凭据路径），db 服务只加载它、Django 进程也读它。一台服务器只有一种部署形态
（全容器 / 宿主 app / 混合），按本机实际拓扑填 `common.env` 即可。

## 分层

| 文件 | 层 | 谁加载 | 放什么 |
|------|----|--------|--------|
| `common.env` | **现场值与拓扑的唯一维护点** | 容器：compose `env_file`；宿主：`settings/base.py` 启动时 `load_dotenv` | `DJANGO_ALLOWED_HOSTS`/`DJANGO_CSRF_TRUSTED_ORIGINS`、Redis、Celery 旋钮 + 本机部署拓扑（`DB_HOST`/`DB_PORT`/`REDIS_HOST`/`REDIS_PORT`、`DJANGO_SECRET_KEY_FILE`、`CONFIG_REPO_PATH`、`DASHBOARD_LINKS_FILE`）+ 环境档位 `DJANGO_ENV`。**不含任何数据库凭据 / 库名**（那些在 db.env） |
| `db.env` | **数据库层（自包含）** | compose `env_file`：**db 服务只加载它**；四个应用进程与宿主 Django 由 `base.py` `load_dotenv` 补读 | 库名与账号（`DB_NAME`/`DB_USER`，不算密钥）+ docker secrets 路径 `/run/secrets/*` + 同文件内 `${}` 嵌套出镜像认的 `POSTGRES_*` / `MYSQL_*`。凭据路径是容器语义，宿主直跑由 `settings` 自动优先落到 `envs/secrets/<同名>`（见「凭据链」） |
| `gunicorn.env` | 服务层 | compose `env_file`（只给 app）+ `deploy-host.sh` source | gunicorn 启动参数，与部署方式无关（celery 旋钮已并入 `common.env`） |
| `secrets/*` | 密钥 | 容器：`secrets` 挂载 `/run/secrets/*`；宿主/混合：经 common.env 的相对 `*_FILE` | 数据库凭据 + `django_secret_key`；只有密钥被 `.gitignore` 排除，见 `secrets/README.md` |
| `docker/.env` | **compose 插值层** | **compose 自己**（`${VAR}`） | 宿主映射端口（`NGINX_PORT` / `DB_PORT_POSTGRES` / `DB_PORT_MYSQL` / `REDIS_HOST_PORT`）、镜像 tag（`DB_IMAGE_*`）、`DJANGO_ENV`、secrets 文件路径 |

> **策略参数不进 env 文件**：MCP 开关与限流、API 文档鉴权、AccessFlow 阈值、大屏采集周期、
> 各 HTTP 超时、Dify 分段等，默认值集中在 `netops/settings/defaults.py`（按 `DJANGO_ENV`
> 区分 dev / prod），需要现场覆盖时 export 同名变量或在 env 文件里取消注释。
> 变量清单见 `handbook/settings.md`。

`common.env` / `db.env` 的注入组合（docker/compose.yml）：

```yaml
db:                              env_file: [envs/db.env]                   # 自包含，不读 common.env
app:                             env_file: [envs/common.env, envs/gunicorn.env, envs/db.env]
worker / worker-fast / consumer / beat:
                                 env_file: [envs/common.env, envs/db.env]
```

四个应用进程另有 `x-app-base.environment`（**优先于 env_file**）：`DJANGO_ENV`
（`docker/.env` 插值，`./scripts/switch-env.sh` 与 common.env 同步维护）与
`DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key`（盖掉 common.env 里可能的宿主相对路径）。

## 谁读哪些变量（逐服务清单）

`env_file` 是**整份注入**：common.env 里的每个键都会进容器环境，但每个进程只消费其中
一部分——db 容器环境里躺着一堆 `DJANGO_*` / `CELERY_*` 没人读，是无害的。下表列的是
**实际被读取的键**；给某个服务加变量前，先对照这张表确认真的有人消费。策略参数
（`DASHBOARD_*` / `INTEGRATION_PROBE_*` / `MCP_*` 等）由对应任务或接口按
`handbook/settings.md` 全表消费，不逐行重复。

| 服务 / 进程 | 加载来源 | 实际消费的变量 |
|---|---|---|
| **db**（MySQL/PG 二选一） | **只 `db.env`**（自包含）；docker/compose.yml 内建 mysql 另注 `DJANGO_ENV` | db.env 全部：`POSTGRES_DB`/`MYSQL_DATABASE`（首启建库）、`MYSQL_USER`（MySQL 建账号，镜像无 `*_FILE` 机制）、`DB_USER_FILE`/`DB_PASSWORD_FILE` 嵌套出 `POSTGRES_*_FILE`/`MYSQL_*_FILE`。healthcheck 读 `/run/secrets/*` 与 `POSTGRES_DB`；`mysql_init.sh` 读 `DJANGO_ENV`（prod 跳过测试库授权）、`MYSQL_DATABASE`/`MYSQL_USER`、`DB_PASSWORD_FILE` |
| **redis** | 无 env_file | 什么都不读（密码若启用只能走环境变量，redis 镜像没有 `*_FILE` 机制） |
| **app** | `common.env` + `gunicorn.env` + `db.env`；environment 注 `DJANGO_ENV`、`DJANGO_SECRET_KEY_FILE`；secrets ×3 | Django settings 全量：`DJANGO_SECRET_KEY(_FILE)`、`DJANGO_ALLOWED_HOSTS`、`DJANGO_CSRF_TRUSTED_ORIGINS`、`DJANGO_LOG_LEVEL`、`DB_*`（DATABASES）、`REDIS_*`（REDIS_URL：MCP 限流、缓存）、`CONFIG_REPO_PATH`（配置仓库写入）、`DASHBOARD_LINKS_FILE`、`MCP_ENABLED` / `DJANGO_API_DOCS_REQUIRE_LOGIN`（defaults）。entrypoint `app.sh` 另读 `MIGRATE_ON_START` 与 `gunicorn.env` 的 `GUNICORN_*`（**仅此服务**） |
| **worker** | `common.env` + `db.env`；environment 同 app | 同 app 的 settings 部分（无 `GUNICORN_*`）+ celery 侧 `CELERY_QUEUES`（默认 `celery,access_flow`）、`CELERY_NODENAME`、`CELERY_CONCURRENCY`、`CELERY_MAX_TASKS_PER_CHILD`、`CELERY_LOGLEVEL` |
| **worker-fast** | 同 worker；environment 另注 `CELERY_QUEUES=fast`、`CELERY_NODENAME` | 同 worker，队列被 environment 覆盖为 fast |
| **consumer** | `common.env` + `db.env`；environment 同 app | Django settings（`DB_*`、`REDIS_*`：访问流 Stream 消费、`DJANGO_SECRET_KEY(_FILE)` 等）；`access_flow_consumer` 不读 celery 旋钮 |
| **beat** | `common.env` + `db.env`；environment 同 app | 同 worker + DatabaseScheduler（经 `DB_*` 连库）；启动钩子跑 `seed_periodic_tasks` / `refresh_link_cache` / `collect_dashboard`（消费 `DASHBOARD_*` 等任务变量） |
| **code-init** | 无 env_file | 不读 envs（只把代码与静态成品铺进命名卷） |
| **nginx** | 无 env_file | 不读 envs（resolver 由 `nginx/docker-entrypoint.d/05-netops-resolver.sh` 运行时推导；端口映射走 `docker/.env` 插值） |

两个刻意的设计点：**db 服务只加载 db.env**（自包含，不依赖 common.env，覆盖文件替换也不会
带上现场值）；`GUNICORN_*` 只进 app——worker 的入口脚本不认这些键，注入了也没人读。

## 本机部署拓扑（写在 common.env，一台机器一种形态）

| 场景 | `DB_HOST` / `REDIS_HOST` | `CONFIG_REPO_PATH` / `DASHBOARD_LINKS_FILE` | `DJANGO_ENV` |
|------|--------------------------|---------------------------------------------|--------------|
| 全容器（compose 起全套） | `db` / `redis` | `/configs`、`/etc/netops/conf/links.json` | `prod`（脚本同步 `docker/.env`） |
| 宿主 app（纯宿主或**混合**：db/redis 容器 + 宿主五进程） | `127.0.0.1`（不写 localhost：Windows 先试 `::1`，每次连接白等约 10s） | 不写（默认 `data/config_repo`、`conf/links.json`） | `prod`（脚本同步 `docker/.env`） |

数据库凭据不随拓扑变：`db.env` 统一写 `/run/secrets/*`（容器语义），宿主直跑由 `settings`
的双位置解析自动优先落到 `envs/secrets/<同名>`——宿主与容器**共用同一份** `envs/secrets/*`，
凭据轮换一处生效，env 文件里不用为两种部署写两套路径。

数据库引擎只有一处：`common.env` 的 `DB_ENGINE`（MySQL 默认；PG 部署人工改为
`postgresql`，宿主直跑与容器进程读同一份，无需 export）。它与 `-f docker/compose.db.yml`
是 PG 部署的两件事——前者选驱动、后者换库容器，忘了改前者会在连库时以驱动不匹配报错。

混合部署（db / redis 容器 + 宿主应用）的操作路径：

```bash
docker compose -f docker/compose.yml up -d db redis     # 只起基础设施（数据卷 / 凭据 / healthcheck 全复用）
./scripts/switch-env.sh prod      # common.env 拓扑段填宿主视角（127.0.0.1）
./scripts/deploy-host.sh deploy   # 五个应用进程照旧
```

nginx / 静态不走 compose 的 nginx 服务（它依赖 code 卷 + static 卷，宿主进程喂不到），
宿主侧由 gunicorn 直接对外或宿主 nginx 托管 `www/`（`deploy-host.sh build` 的 collectstatic 产物）。

## 加载与优先级（宿主侧）

`netops/settings/base.py` import 时：

1. `NETOPS_SKIP_DOTENV=1` → 全部跳过（tests/deploy 用它拿到纯净默认值，不吃本机 envs/ 实例）；
2. `load_dotenv(envs/common.env)` + `load_dotenv(envs/db.env)`——两份各管一摊：
   common.env 现场值与拓扑，db.env 库名 / 账号 / 凭据路径（自包含）。

`load_dotenv` 全程 `override=False`：**真实进程环境永远优先**（compose 注入的值、手工
`export` 的值都赢过文件），文件只是兜底——想临时覆盖某个值，直接 export 即可，不用改文件。

## 密钥：一份文件，两种部署

凭据链 `<NAME>_FILE > 同名环境变量 > 默认值` 统一在 `settings/base.py`（`DJANGO_SECRET_KEY`
同链）。`*_FILE` 指到 `/run/secrets/*` 时做**双位置解析**：`envs/secrets/<同名>` 存在则
**优先**（宿主直跑），否则用原路径（容器 secrets 挂载）；两处都读不到**直接报错**（不静默
回退默认密码），报错信息会列出两个被搜索的位置。因此 `db.env` 里只需写容器语义的
`/run/secrets/*`，宿主与容器共用同一份 `envs/secrets/*`。

- 生产必配：`DJANGO_SECRET_KEY(_FILE)`（`prod.py` 守卫查原始值）与 `envs/secrets/*` 三个文件；
  开发机也要先 `bash envs/secrets/generate.sh`（db.env 的 `*_FILE` 指向的文件缺了会拒绝启动）。
  生成与轮换见 `secrets/README.md`；`./scripts/switch-env.sh prod` 会校验必填项。

## `MIGRATE_ON_START` 与初始管理员

`common.env` 里的 `MIGRATE_ON_START=1`（默认）让 app 容器启动时**按需**跑数据库迁移：
只在确实有未应用的迁移时才执行 `migrate --noinput`，且整段「检查 + 迁移」由**数据库自带的
命名锁**串行化（PostgreSQL 用 `pg_advisory_lock`、MySQL 用 `GET_LOCK`，Django 自己不给
migrate 加锁），所以多副本同时启动不会互相竞争；其它后端直接报错，不做「静默不加锁」的
降级。设成 0 就跳过、交给外部发布流水线或人工：
`docker compose -f docker/compose.yml run --rm app python manage.py migrate`。宿主部署不走它，迁移用
`./scripts/deploy-host.sh migrate`。实现见
`apps/core/management/commands/migrate_if_needed.py`。

**初始管理员不需要任何配置**（不占环境变量、不进 compose、不用 secret）：app 启动时调
`manage.py ensure_superuser`，只在「库里一个超级用户都没有」时创建 `admin`，把随机初始密码
**打印在启动日志里**（`docker compose -f docker/compose.yml logs app`），已经有超管就是空操作——不覆盖已有密码、
也不把同名普通账号静默提权。登录后请立即改密码。实现见
`apps/core/management/commands/ensure_superuser.py`。

## 上下切换：`scripts/switch-env.sh`

```bash
./scripts/switch-env.sh dev | prod [--dry-run]
./scripts/switch-env.sh --check
```

同步改写 `envs/common.env` 与 `docker/.env` 的 `DJANGO_ENV` 行（宿主 load_dotenv 与 compose
插值两个来源，杜绝漂移）；切 `prod` 时先校验必填项（SECRET_KEY / ALLOWED_HOSTS 非空且不含
`*` / DB / Redis / 凭据文件），检查不通过不落盘；发现旧的 `container.env` / `host.env`
残留会警告迁移。

## 容易踩的规则

1. **compose 的 `${VAR}` 只读 compose 文件所在目录（docker/）的 `.env`**，不会读 `envs/*.env`。要在 compose 文件里
   插值的变量（宿主映射端口等）必须留在 `docker/.env`；反过来，给进程用的变量放这里就够了。
   注意 `docker/.env` 的 `DB_PORT_POSTGRES` 等是**宿主映射端口**；容器内端口固定
   （PG 5432 / MySQL 3306 / Redis 6379），由 `settings/base.py` 按 `DB_ENGINE` 取默认，
   `common.env` 里不写（宿主 app 且映射端口 ≠ 默认值时才写 `DB_PORT` / `REDIS_PORT`）。
2. 同一个变量同时出现在 `environment:` 与 `env_file` 时 **`environment` 优先**。
3. 多个 `env_file` 按顺序合并，**后面的覆盖前面的**（应用进程的组合里 `db.env` 排最后；
   PG 覆盖文件的 `environment` 再盖一层 `DB_ENGINE`）。
4. **同名配置的优先级**：环境变量覆盖配置文件（`env > conf/*.json > 代码默认`），与
   `load_dotenv(override=False)` 一致；只覆盖顶层单值（路径、TTL 等），数组 / 映射结构
   不做环境变量覆盖。
5. **库名 / 账号 / 凭据路径只在 `db.env` 定义一次**（镜像认的名字在同一文件内 `${}` 嵌套；
   db 服务自包含，不加载 common.env）。`DB_ENGINE` 只在 `common.env` 定义一次
   （显式后端值：MySQL 默认，PG 部署人工改 postgresql，宿主与容器进程读同一份）。

## 这些文件入库吗？

`envs/*.env`（`example/` 除外）**不入库**（已被 `.gitignore` 排除）——部署本地的运行配置，
不同环境/部署的值不同。入库的是 `envs/example/*.env` 模板（与实际文件同构，列全部所需变量
及注释说明）。首次部署/克隆后：

```bash
cp envs/example/*.env envs/
```

然后按实际环境修改 `envs/common.env`（部署拓扑段按本机形态填）；compose 的 `env_file`
与 `base.py` 指向的都是无 `.example` 后缀的实例。`envs/secrets/*` 用
`bash envs/secrets/generate.sh` 生成（不入库）。

`conf/*.json` 相反：**入库、随版本走**（现场值不同时走 git 提交或 env 同名覆盖），
不参与上面的 `cp envs/example/*.env envs/` 初始化。

## 语法提醒

这些文件与 `docker/.env` 用的是同一套 compose dotenv 解析规则：`$` 会做变量插值（要字面量 `$`
写 `$$`）、`#` 前面有空格就是行内注释、行尾空格会被去掉、含特殊字符的值用单引号。
