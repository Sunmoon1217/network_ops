# envs/ —— 全部「环境配置」都在这里：**一套文件，宿主与容器共用**

宿主直跑（`uv run manage.py …` / `deploy-host.sh`）与 compose 部署读**同一套**文件。
业务配置只有一个维护点：`common.env`（现场值 + **本机部署拓扑** + 环境档位）；
`db.env` 只做数据库容器的凭据包装。一台服务器只有一种部署形态（全容器 / 宿主 app /
混合），按本机实际拓扑填 `common.env` 即可，不存在「宿主一份、容器一份」的漂移。

## 分层

| 文件 | 层 | 谁加载 | 放什么 |
|------|----|--------|--------|
| `common.env` | **唯一维护点** | 容器：compose `env_file`；宿主：`settings/base.py` 启动时 `load_dotenv` | 现场值（`DB_ENGINE`/`DB_NAME`/`DB_USER` 及镜像认的 `POSTGRES_DB`/`MYSQL_DATABASE`/`MYSQL_USER`、Redis、`DJANGO_ALLOWED_HOSTS`/`DJANGO_CSRF_TRUSTED_ORIGINS`、Celery 旋钮）+ 本机部署拓扑（`DB_HOST`/`REDIS_HOST`、凭据链 `*_FILE`、`CONFIG_REPO_PATH`、`DASHBOARD_LINKS_FILE`）+ 环境档位 `DJANGO_ENV` |
| `db.env` | **数据库凭据层（仅容器）** | compose `env_file`（四个应用进程 + db 容器；排在 common.env **之后**） | docker secrets 的文件路径 `/run/secrets/*`，并 `${}` 嵌套成镜像认的 `POSTGRES_*_FILE` / `MYSQL_*_FILE`；排后面是为了盖掉 common.env 里宿主侧的相对 `*_FILE` 路径（见下） |
| `gunicorn.env` | 服务层 | compose `env_file`（只给 app）+ `deploy-host.sh` source | gunicorn 启动参数，与部署方式无关（celery 旋钮已并入 `common.env`） |
| `secrets/*` | 密钥 | 容器：`secrets` 挂载 `/run/secrets/*`；宿主/混合：经 common.env 的相对 `*_FILE` | 数据库凭据 + `django_secret_key`；只有密钥被 `.gitignore` 排除，见 `secrets/README.md` |
| `.env`（项目根） | **compose 插值层** | **compose 自己**（`${VAR}`） | 宿主映射端口（`NGINX_PORT` / `DB_PORT_POSTGRES` / `DB_PORT_MYSQL` / `REDIS_HOST_PORT`）、数据库后端 `DB_SERVICE` / `DB_NAME` / `DB_USER`、镜像 tag、`DJANGO_ENV`、secrets 文件路径 |

> **策略参数不进 env 文件**：MCP 开关与限流、API 文档鉴权、AccessFlow 阈值、大屏采集周期、
> 各 HTTP 超时、Dify 分段等，默认值集中在 `netops/settings/defaults.py`（按 `DJANGO_ENV`
> 区分 dev / prod），需要现场覆盖时 export 同名变量或在 env 文件里取消注释。
> 变量清单见 `handbook/settings.md`。

`common.env` / `db.env` 的注入组合（compose.yml）：

```yaml
db:                              env_file: [envs/common.env, envs/db.env]
app:                             env_file: [envs/common.env, envs/gunicorn.env, envs/db.env]
worker / worker-fast / consumer / beat:
                                 env_file: [envs/common.env, envs/db.env]
```

四个应用进程另有 `x-app-base.environment`（**优先于 env_file**）：`DJANGO_ENV`
（根 `.env` 插值，`./scripts/switch-env.sh` 与 common.env 同步维护）与
`DJANGO_SECRET_KEY_FILE=/run/secrets/django_secret_key`（盖掉 common.env 里可能的宿主相对路径）。

## 本机部署拓扑（写在 common.env，一台机器一种形态）

| 场景 | `DB_HOST` / `REDIS_HOST` | 凭据链 `*_FILE` | `CONFIG_REPO_PATH` / `DASHBOARD_LINKS_FILE` | `DJANGO_ENV` |
|------|--------------------------|-----------------|---------------------------------------------|--------------|
| 全容器（compose 起全套） | `db` / `redis` | 不写（`db.env` 给 `/run/secrets/*`） | `/configs`、`/etc/netops/conf/links.json` | `prod`（脚本同步根 `.env`） |
| 宿主 app（纯宿主或**混合**：db/redis 容器 + 宿主五进程） | `127.0.0.1`（不写 localhost：Windows 先试 `::1`，每次连接白等约 10s） | 打开 `envs/secrets/*` 相对路径 | 不写（默认 `data/config_repo`、`conf/links.json`） | `prod`（脚本同步根 `.env`） |

`*_FILE` 两种路径能共存的机制：宿主相对路径写在 `common.env`，而 `db.env` 在 env_file
组合里**排最后**，它自带的 `/run/secrets/*` 覆盖回去——容器侧不受污染；宿主进程只
`load_dotenv(common.env)`，自然拿到相对路径。结果：宿主与容器**共用同一份**
`envs/secrets/*`，凭据轮换一处生效。

混合部署（db / redis 容器 + 宿主应用）的操作路径：

```bash
docker compose up -d db redis     # 只起基础设施（数据卷 / 凭据 / healthcheck 全复用）
./scripts/switch-env.sh prod      # common.env 拓扑段填宿主视角（127.0.0.1）
./scripts/deploy-host.sh deploy   # 五个应用进程照旧
```

nginx / 静态不走 compose 的 nginx 服务（它依赖 code 卷 + static 卷，宿主进程喂不到），
宿主侧由 gunicorn 直接对外或宿主 nginx 托管 `www/`（`deploy-host.sh build` 的 collectstatic 产物）。

## 加载与优先级（宿主侧）

`netops/settings/base.py` import 时：

1. `NETOPS_SKIP_DOTENV=1` → 全部跳过（tests/deploy 用它拿到纯净默认值，不吃本机 envs/ 实例）；
2. `load_dotenv(envs/common.env)`——只有这一个文件。

`load_dotenv` 全程 `override=False`：**真实进程环境永远优先**（compose 注入的值、手工
`export` 的值都赢过文件），文件只是兜底——想临时覆盖某个值，直接 export 即可，不用改文件。

## 密钥：一份文件，两种部署

凭据链 `<NAME>_FILE > 同名环境变量 > 默认值` 统一在 `settings/base.py`（`DJANGO_SECRET_KEY`
同链）。文件路径来源：

- 全容器：`db.env` / compose `environment` 给绝对路径 `/run/secrets/*`（compose secrets 挂载）；
- 宿主 / 混合：打开 `common.env` 凭据链段的相对路径行（如 `envs/secrets/db_password`），
  由 `base.py` 按 `BASE_DIR` 解析，与容器共用同一份文件。
- 生产必配：`DJANGO_SECRET_KEY(_FILE)`（`prod.py` 守卫查原始值）；开发不配则用内置开发期密钥。
  生成与轮换见 `secrets/README.md`；`./scripts/switch-env.sh prod` 会校验必填项。

## `MIGRATE_ON_START` 与初始管理员

`common.env` 里的 `MIGRATE_ON_START=1`（默认）让 app 容器启动时**按需**跑数据库迁移：
只在确实有未应用的迁移时才执行 `migrate --noinput`，且整段「检查 + 迁移」由**数据库自带的
命名锁**串行化（PostgreSQL 用 `pg_advisory_lock`、MySQL 用 `GET_LOCK`，Django 自己不给
migrate 加锁），所以多副本同时启动不会互相竞争；其它后端直接报错，不做「静默不加锁」的
降级。设成 0 就跳过、交给外部发布流水线或人工：
`docker compose run --rm app python manage.py migrate`。宿主部署不走它，迁移用
`./scripts/deploy-host.sh migrate`。实现见
`apps/core/management/commands/migrate_if_needed.py`。

**初始管理员不需要任何配置**（不占环境变量、不进 compose、不用 secret）：app 启动时调
`manage.py ensure_superuser`，只在「库里一个超级用户都没有」时创建 `admin`，把随机初始密码
**打印在启动日志里**（`docker compose logs app`），已经有超管就是空操作——不覆盖已有密码、
也不把同名普通账号静默提权。登录后请立即改密码。实现见
`apps/core/management/commands/ensure_superuser.py`。

## 上下切换：`scripts/switch-env.sh`

```bash
./scripts/switch-env.sh dev | prod [--dry-run]
./scripts/switch-env.sh --check
```

同步改写 `envs/common.env` 与根 `.env` 的 `DJANGO_ENV` 行（宿主 load_dotenv 与 compose
插值两个来源，杜绝漂移）；切 `prod` 时先校验必填项（SECRET_KEY / ALLOWED_HOSTS 非空且不含
`*` / DB / Redis / 凭据文件），检查不通过不落盘；发现旧的 `container.env` / `host.env`
残留会警告迁移。

## 容易踩的规则

1. **compose 的 `${VAR}` 只读根目录的 `.env`**，不会读 `envs/*.env`。要在 compose 文件里
   插值的变量（宿主映射端口等）必须留在根 `.env`；反过来，给进程用的变量放这里就够了。
   注意根 `.env` 的 `DB_PORT_POSTGRES` 等是**宿主映射端口**；容器内端口固定
   （PG 5432 / MySQL 3306 / Redis 6379），由 `settings/base.py` 按 `DB_ENGINE` 取默认，
   `common.env` 里不写（宿主 app 且映射端口 ≠ 默认值时才写 `DB_PORT` / `REDIS_PORT`）。
2. 同一个变量同时出现在 `environment:` 与 `env_file` 时 **`environment` 优先**。
3. 多个 `env_file` 按顺序合并，**后面的覆盖前面的**（`db.env` 排最后就是利用这条保证
   容器侧的 `/run/secrets/*` 路径一定生效）。
4. **同名配置的优先级**：环境变量覆盖配置文件（`env > conf/*.json > 代码默认`），与
   `load_dotenv(override=False)` 一致；只覆盖顶层单值（路径、TTL 等），数组 / 映射结构
   不做环境变量覆盖。
5. **`DB_ENGINE` / `DB_NAME` / `DB_USER` 只在 `common.env` 定义一次**
   （`DB_ENGINE=${DB_SERVICE:-<默认值>}`，镜像名在同一文件内嵌套）。`${}` 里的默认值是宿主直跑的
   兜底后端：容器侧由根 `.env` 的 `DB_SERVICE` 插值、与默认值无关；`switch-db.sh` 切换后端时会同步
   改写它，所以宿主不用再 `export DB_SERVICE`。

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

这些文件与根 `.env` 用的是同一套 compose dotenv 解析规则：`$` 会做变量插值（要字面量 `$`
写 `$$`）、`#` 前面有空格就是行内注释、行尾空格会被去掉、含特殊字符的值用单引号。
