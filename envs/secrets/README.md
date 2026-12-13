# envs/secrets/

密钥放这里，走 **docker secrets**（放在 `envs/` 下是为了和 `envs/*.env` 这类「给容器的配置」聚在一起；
它俩的区别只在**密钥文件被 `.gitignore` 排除**，并且只读挂给需要的容器）（compose 在非 swarm 模式下就是把文件只读挂到容器内的
`/run/secrets/<name>`），不再放进 `.env`、也不再进容器环境变量——环境变量会被
`docker inspect`、`/proc/1/environ` 看到，而 secret 文件只有挂它的容器读得到。

| 文件 | 容器内路径 | 谁读 |
|------|-----------|------|
| `db_user` | `/run/secrets/db_user` | db（envs/db.env 里嵌套成 postgres 镜像的 `POSTGRES_USER_FILE`；mysql 的用户名走 `MYSQL_USER` 环境变量，不用文件）、app / worker（`settings/base.py` 的 `_env_or_file("DB_USER")` 读 `DB_USER_FILE`） |
| `db_password` | `/run/secrets/db_password` | 同上（app 侧是 `DB_PASSWORD_FILE`；镜像侧映射成 `POSTGRES_PASSWORD_FILE` / `MYSQL_PASSWORD_FILE`） |
| `django_secret_key` | `/run/secrets/django_secret_key` | app / worker / worker-fast / consumer / beat：`settings/base.py` 的 `_env_or_file("DJANGO_SECRET_KEY")` 读 `DJANGO_SECRET_KEY_FILE`（全容器由 compose `x-app-base.environment` 注入 `/run/secrets/*` 路径；宿主 app 与混合部署在 `envs/common.env` 凭据链段写相对路径 `envs/secrets/django_secret_key`） |

**两个数据库后端共用 db_user / db_password**（PG 与 MySQL 的凭据是同一个人工轮换的两项，不按后端分叉）。

阿里云 AK/SK 已改由数据库维护（后台「外部连接配置」的凭证子表），不再走 secrets 或环境变量。

这些文件**不入库**（`.gitignore` 排除）、不进构建上下文（`.dockerignore` 排除）。

## 生成

```bash
bash envs/secrets/generate.sh            # db 凭据沿用 .env 里的值（默认）；django_secret_key 缺失时生成
bash envs/secrets/generate.sh --random   # db 凭据生成随机强密码（**只适用于全新的数据卷**）
bash envs/secrets/generate.sh --force    # 覆盖已存在的文件
```

db 凭据默认沿用 `.env` 的值，是为了让**已有部署**平滑迁移：postgres 只在**首次初始化数据卷**时
应用这套凭据，之后改文件不会改库里的密码。因此：

- 已有 `postgres_data` / `mysql_data` 卷：跑默认模式（沿用 `.env` 的值）→ `docker compose up -d` 后 app 照旧能连。
- 想真正换密码：`--random` 之后要么删掉数据卷重建（**数据会没**），要么进库改：
  `docker compose exec db psql -U <user> -c "ALTER USER <user> WITH PASSWORD '<新密码>';"`（MySQL 用 `ALTER USER` 同理）。
- 数据卷还是空的（全新部署）：随便哪种模式都行，`--random` 更好。

`django_secret_key` **没有「沿用旧值」的语义**：缺文件就生成 50 位随机密钥，已存在则跳过（保持稳定）。
轮换即换新（`--force`）：所有已签发的 session / 密码重置 token 全部失效，用户需重新登录——
泄漏才轮换，平时不要动它；换机器部署要把这份文件带过去，而不是重新生成。

## 其他

- 权限：脚本用 `umask 077` + `chmod 600`，文件默认只有当前用户可读写。
- 容器侧指向这三个文件的 `*_FILE` 路径：db 凭据在 `envs/db.env`（`/run/secrets/*`）；
  `DJANGO_SECRET_KEY_FILE` 在 `docker/compose.yml` 的 `x-app-base.environment`（`environment`
  优先于 `env_file`，盖掉 `common.env` 里可能的宿主相对路径）。宿主 app / 混合部署在
  `envs/common.env` 的凭据链段写**相对路径**——见 `envs/README.md`。
- 路径可改：compose 里 `secrets.*.file` 用的是 `${DB_USER_SECRET_FILE:-./envs/secrets/db_user}`
  这类写法，也可以指到别处（例如 `/etc/netops/secrets/...`）。
- `DB_NAME`（库名）不算密钥，在 `envs/common.env` 里。
- redis 密码**没有**走 secrets：redis 官方镜像没有 `*_FILE` 机制，`REDIS_PASSWORD` 仍是
  环境变量（留空即不启用）。
- 宿主机直跑 Django 时读取链路统一在 `settings/base.py`
  （`*_FILE > 同名环境变量 > 默认值`）——`export DB_PASSWORD=<值>` 也可以；想与容器
  **共用同一份密钥文件**，打开 `envs/common.env` 凭据链段的相对路径行（按 `BASE_DIR` 解析）。
