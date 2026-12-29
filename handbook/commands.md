# 管理命令（`manage.py`）

> 这里只收**命令入口**：分组、用法、旧名对照与启动脚本调用点。各命令背后的业务规则
> 仍在对应域文档（ingest / dashboard / analysis / settings）。新增命令优先并入现有组，
> 不再为单个资源拆一个顶层命令。

## 分组总览

### 启动与默认值

| 命令 | 用途 |
|------|------|
| `manage.py migrate_if_needed` | 有未应用迁移时执行 `migrate`，数据库命名锁串行化（entrypoint 专用） |
| `manage.py ensure_superuser` | 没有超管时创建初始管理员，随机密码打印在启动日志 |
| `manage.py seed [config / integrations / periodic / all] [--dry-run] [--update-schedule]` | 数据库默认值播种：系统配置 / 外部连接 / 周期任务，幂等且不覆盖已有值 |

### 导入与同步

| 命令 | 用途 |
|------|------|
| `manage.py import_seed links [--file x.csv] [--format json / yaml / csv] [--dry-run]` | 链路采集目标种子文件全量同步进库（upsert + 删多余行，幂等） |
| `manage.py import_seed inspection --file x.csv [--prune] [--dry-run]` | 巡检目标批量导入（默认增量 upsert，`--prune` 才删多余行） |
| `manage.py import_server_owners --file x.xlsx` | xlsx 导入服务器负责人 |
| `manage.py sync_soft_assets [--type all / domain / lb] [--dry-run]` | GTM / LTM 配置行归并为域名 / 负载均衡服务资产 |
| `manage.py register_assets [--type all / device / ip / subnet] [--dry-run]` | 存量资产登记进统一 CI 主表（信号之外的兜底对账） |
| `manage.py sync_aliyun slb [--account 云/账号] [--prune] [--dry-run] [--sync] [--force]` | 阿里云 SLB → 配置行；默认投递，`--sync` 本进程执行 |
| `manage.py sync_aliyun vpc [--account] [--prune] [--dry-run]` | 阿里云 VPC 路由表 → 资产缓存；本进程采集落库 |

### 重算与刷新

| 命令 | 用途 |
|------|------|
| `manage.py reparse --device <H> / --all [--no-parse] [--workers N]` | 重跑已入库配置的解析与 Saver |
| `manage.py rebuild access-flows --device <H> / --all [--force] [--sync]` | 重建访问流（只针对防火墙：`--all` 只遍历防火墙，`--device` 指定非防火墙时跳过）；默认投递 `access_flow` 队列，`--force` 忽略签名未变跳过（不写 `--sync` 时也绕过投递总开关；全部策略按组事务差异写库），`--sync` 进程内全量执行（使用配置的分组线程数） |
| `manage.py prune access-flows [--days N] [--batch-size N] [--max-batches N]` | 空流回收：分批纯 SQL 删除 `has_hit=False`、无命中且过冷却期（默认 7 天）的 `AccessFlow`；与 beat 周期条目 `accessflow-prune` 同一函数 |
| `manage.py rebuild internet-soft` | 重建软资产大表快照（`analysis.InternetSoftRow`） |
| `manage.py dashboard collect [zabbix / autotask] [--sync] [--force]` | 大屏采集：默认投递，`--sync` 本进程采集（写库仍投给 worker） |
| `manage.py dashboard links [--check] [--force]` | 刷新链路带宽 Redis 缓存；`--check` 只校验数据库链路配置 |

### 巡检与排障

| 命令 | 用途 |
|------|------|
| `manage.py queue [status / backlog] [--json] [--limit N]` | 队列积压巡检：`status` 超阈值退出码 1（可接 cron），`backlog` 看明细 |
| `manage.py probe_aliyun_api --list / --api slb.list / --group slb` | 阿里云 ASAPI 逐动作探活（只读排障） |

### 不在 `manage.py` 的运维入口

- `python scripts/purge_configs.py --device <H> [--yes]`：清理配置解析产物（默认 dry-run；跨四域，刻意不放在 app 内）。
- `./scripts/deploy-host.sh {build|migrate|start|stop|restart|status|deploy}`：宿主直跑四进程。

## 启动脚本调用点

| 入口 | 按序执行 |
|------|----------|
| `docker/entrypoint/app.sh` / `scripts/deploy-host.sh migrate` | `migrate_if_needed` → `seed config` → `ensure_superuser` |
| `docker/entrypoint/beat.sh` / `scripts/deploy-host.sh` 的 `cmd_beat` | `seed config` → `seed periodic` → `dashboard links` → `dashboard collect` → 调度自检 |

## 旧命令 → 新命令

外部 cron / 现场脚本需要按这张表改名（仓库内 entrypoint、测试与文档已同步）：

| 旧命令 | 新命令 |
|--------|--------|
| `sync_config` | `seed config` |
| `seed_db_defaults` | `seed`（或 `seed integrations` 只播外部连接 / 巡检配置） |
| `seed_periodic_tasks` | `seed periodic` |
| `queue_status` | `queue` |
| `queue_backlog` | `queue backlog` |
| `migrate_links_to_db` | `import_seed links` |
| `import_inspection_targets` | `import_seed inspection` |
| `sync_aliyun_slb` | `sync_aliyun slb` |
| `sync_aliyun_vpc` | `sync_aliyun vpc` |
| `collect_dashboard` | `dashboard collect` |
| `refresh_link_cache` | `dashboard links` |
| `rebuild_access_flows` | `rebuild access-flows` |
| `rebuild_internet_soft` | `rebuild internet-soft` |

**别混淆**：`ingest.collect_dashboard` / `ingest.refresh_link_cache` / `ingest.sync_aliyun_slb`
仍是 **Celery 任务名**（beat 条目与 `send_task` 用），本次只改管理命令入口，任务名未动。
