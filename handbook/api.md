# API 路由

`netops/urls.py` 依次 include 六个应用的 urls，全部挂在 `/api/` 下。
其余路径交给前端 SPA（`netops/views.py` 托管 `frontend/dist`）。

## 前缀归属（一个顶层前缀只归一个域）

| 前缀 | 归属 app | 内容 |
|------|----------|------|
| `/api/auth/`、`/api/me/` | core | 认证与「当前用户」是横切入口，故意留在根下，不进 `/api/core/` |
| `/api/core/` | core | 域资源：`tasks` / `stages` |
| `/api/assets/` | assets | DCIM（安全区/机房/机柜）、设备、IPAM（标签/网段/IP）、拓扑、CI、软资产 |
| `/api/configs/` | configs | 26 个配置行资源（device-configs / vlans / ltm-* / gtm-* / policies …） |
| `/api/ingest/` | ingest | 配置仓库读取（config-repo/）、Excel 导入（import-*）、解析器（parsers/） |
| `/api/analysis/` | analysis | 追踪 / 互联网资产 / 关联链 / 分组聚合 / 运行监控 / 资产总览 |
| `/api/docs/` | docs | 表格编辑与文档转换 |
| `/api/dashboard/` | analysis | 大屏供数：免认证、独立契约（`{status,message,result}`），不并入 `/api/analysis/` |
| `/api/schema/` | — | OpenAPI 3 文档 |

**为什么这样切**：2026-11 之前 `/api/assets/` 同时装着 assets、configs 的 26 个配置行、
ingest 的 Excel 导入、analysis 的 overview——四个 app 抢一个前缀，而 `/api/configs/`
反被 ingest 的配置仓库读取占着；analysis 域则有五种前缀并存。现在按 app 收口，
前端 `shared/api/*.ts` 的路径与 `handbook` 里的路由表一一对得上。

## 认证约定

- **「账号密码换 token」的接口必须显式 `@authentication_classes([])`**（`login` / `register`
  都是）：否则浏览器带着已登录的 `sessionid` 打过来会被 DRF 的 `SessionAuthentication` 拦成
  403——**换个 host 就"好了"是假象**（cookie 域不同而已）。原理见技能
  `django-drf-gotchas` 第 1 节；回归测试 `tests/core/test_auth_login_csrf.py`。
- **注册开放，但只创建普通账号**：`POST /api/auth/register/` 只开放 `username` / `password` /
  `email`（可选）/ `phone`（可选），`is_staff` / `is_superuser` / `is_active` 由服务端决定，
  走 `create_user()`（**不是** `create_superuser()`）。四条要点：① 视图显式
  `@authentication_classes([])`；② 密码过 `AUTH_PASSWORD_VALIDATORS` 的
  `validate_password(password, user=candidate)`（**必须传候选用户**，否则相似度校验不生效）；
  ③ 用户名用 `iexact` 判重（数据库唯一约束**大小写敏感**，只查 `exact` 会放过 `Admin` 与
  `admin` 并存）；④ 成功直接返回 token（与 `login` 同形 `{token, user:{id,username}}`）。
  **没有邮箱验证 / 审批 / 限流**（项目没配 `CACHES`，DRF 限流只会退化成单进程计数），要收紧得
  自己加开关 / 邀请码 / 审批；`email` 不是 unique。前端：`views/auth/Register.vue` + `/register`
  （`meta.skipLayout`）。
- 权限走全局默认 `IsOperatorOrReadOnly`：读任何已认证用户可用，写限操作员（`role=operator`）
  或超管；`/api/me/` 返回派生的写权限，前端据此隐藏写入口，不必复刻后端规则。
- 分页与搜索排序是全局默认（`netops/pagination.py` 的 `StandardPagination`：默认 50 条/页、
  最大 500，`?page_size=` 覆盖），列表返回 `{count, next, previous, results}`；各 ViewSet 声明
  `search_fields` / `ordering_fields`。前端统一用 `useCrudApi` + `DataPagination` 消费；
  必须全量的场景（下拉选项、前端聚合统计）用 `fetchAllPages`。

## core（`core/api/urls.py`：auth / me 在根下，域资源在 `/api/core/`）

| 路径 | 说明 |
|------|------|
| `/api/auth/register/` | 注册普通账号（**开放**，成功即返回 token） |
| `/api/auth/login/` | 登录获取 Token |
| `/api/auth/logout/` | 登出 |
| `/api/me/` | 当前用户信息 |
| `/api/me/preferences/` | 当前用户的前端配置（表格列宽等）：GET 全量 / PUT 单条 upsert（`value=null` 即删）/ DELETE `?key=`；按用户隔离 |
| `/api/core/tasks/` | 任务列表 / 新建（**新建即投递采集阶段**，是 Celery 工作流的入口） |
| `/api/core/tasks/<id>/` | 任务详情（含嵌套的阶段数组） |
| `/api/core/tasks/<id>/cancel/` | 取消任务（已结束的返回 400） |
| `/api/core/stages/` | 阶段列表（只读，可按 `task` / `stage_type` / `status` 过滤） |
| `/api/core/schedule-tasks/` | 周期任务目录（只读，前端「任务监控 → 定时任务」页签）：台账来自 `PeriodicTaskCatalog`（分组 / 类型 / Celery 任务名 / 周期 / 上次调度 / 执行次数），可按 `?group=` / `?kind=` 过滤 |
| `/api/core/schedule-tasks/<id>/toggle/` | 切换 beat 型条目的调度开关（POST，写 `PeriodicTask.enabled`，下一轮 beat tick 生效）；链内任务（`kind≠beat`）返回 400，间隔调整不开放 |
| `/api/core/integrations/` | 外部连接实例与健康状态（只读）：provider 自描述 + 最近一次探活（`status` / `checked_at` / `error`），未探过为 `unknown` |
| `/api/core/sls-projects/`、`/api/core/sls-logstores/`、`/api/core/sls-query-templates/` | SLS 查询登记项（只读，维护走 admin）；Logstore 可按 `?project=` 过滤，模板可按 `?logstore=` 过滤 |
| `/api/core/sls/query/` | 按登记 Logstore 查询 SLS 日志（POST：`logstore` / `query` / `from_time` / `to_time` / `limit` / `reverse`，时间为 epoch 秒）；登录用户均可查询 |

## assets（`assets/api/urls.py`，前缀 `/api/assets/`）

DRF `SimpleRouter`（`trailing_slash=True`）。资源列表：

```
security-zones, datacenters, rooms, cabinets,
vendors, device-models, devices,
device-groups, device-group-members,
topologies, subnet-usage-logs,
tags, subnets, ip-addresses,
configuration-items, physical-servers, virtual-machines,
database-instances, application-services, ci-relationships,
domain-assets, load-balancer-services
```

`domain-assets` / `load-balancer-services` 是软资产：只读，数据由 `sync_soft_assets` 归并产出。

## configs（`configs/api/urls.py`，前缀 `/api/configs/`）

同为 DRF `SimpleRouter`。26 个配置行资源（`ConfigBase` 的 25 个子类 + `DeviceConfig`）：

```
device-configs, device-accounts,
vlans, vrfs, interfaces,
snmp-configs, ntp-configs, syslog-configs,
ltm-virtual-servers, ltm-pools, ltm-pool-members, ltm-profiles, ltm-irules, ltm-snats, ltm-persists,
gtm-datacenters, gtm-wideips, gtm-pools, gtm-servers, gtm-vservers,
address-books, services, policies, nat-rules, routes, arp-mac
```

云平台 SLB 的配置行（不继承 `ConfigBase`，只读，写入由 `manage.py sync_aliyun slb` / `ingest.sync_aliyun_slb` 链路负责）：

```
aliyun-load-balancers, aliyun-lb-listeners, aliyun-protocols, aliyun-profiles,
aliyun-lb-server-groups, aliyun-lb-backend-servers
```

软资产证据链（T4 详情展开；按资产归一键反查配置行**全参数**，只读，前端资产页展开懒加载）：

| 路径 | 说明 |
|------|------|
| `/api/configs/domain-assets/<pk>/evidence/` | 域名资产的 GTM 证据链：WideIP → 池 → 成员 → GTM 虚拟服务器 / GTM 服务器全部参数 |
| `/api/configs/load-balancer-services/<pk>/evidence/` | LB 服务资产的 LTM 证据链：虚拟服务器 → 池 → 成员全部参数，云 SLB 附监听段（实例 / 监听 / 服务器组 / 后端） |

资产域另有云资源缓存（只读，写入由 `manage.py sync_aliyun vpc` 负责）：

```
aliyun-vpcs, aliyun-vswitches, aliyun-route-tables
```

`basename` 与拆分前一致（`reverse("vlan-list")` 仍是 `vlan-list`），改的只有 URL 前缀。

防火墙策略与访问流共用同一组过滤参数：`?device=`、`?src=`、`?dst=`、`?service=`（分开过滤源地址 / 目的地址 / 服务端口，子串匹配，支持 `ip/前缀` 与 `name(内容)` 展示串；多个条件是 AND）。策略列表在 `/api/configs/policies/`，访问流在 `/api/analysis/access-flows/`（另加 `?policy=` / `?action=`）。这些字段**不做 DB 唯一值下拉**，前端是自由文本搜索框；两边的 `search_fields` 也覆盖了同样的字段集合（地址：名称 / 域名 / 起止 IP，服务：名称 / 协议 / 端口）。

## ingest（`ingest/api/urls.py`，前缀 `/api/ingest/`）

| 路径 | 说明 |
|------|------|
| `/api/ingest/import-devices/` | Excel 导入设备。Sheet 清单 / 顺序 / 列头 / 导入函数唯一来源是 `ingest/device_import.py` 的 `IMPORT_SHEETS`（接口在 `ingest/api/imports.py`）；含「设备组」Sheet：`组类型 \| 设备名(多个用逗号分隔) \| 描述`，**一行 = 一个设备组**。组名与角色不填表、由导入推：非集群第一台 = 主、第二台 = 备且组名 = 主设备 hostname；集群全部 = 成员且组名由设备名结构里的「安全区+设备类型」得到（设备名 `NET-<数据中心+机柜位置>-<安全区>-<设备类型+编号>`，首段 `NET` 大小写不敏感、段数 ≥ 4，安全区与类型取最后两段、类型段去尾部编号，如 `NET-SH01-R05-SEC-FW01`/`…FW02` → `SEC-FW`），不符合结构或同行拆出的安全区/类型不一致则回退第一台 hostname。行是该组的**完整快照**，不在行里的既有成员会被摘掉 |
| `/api/ingest/import-template/` | 下载导入模板 xlsx：按 `IMPORT_SHEETS` 生成表头（与导入分发同源，只写表头、不放示例行） |
| `/api/ingest/config-repo/content/` | 获取指定 commit 的配置内容 |
| `/api/ingest/config-repo/diff/` | 对比两个版本的配置差异 |
| `/api/ingest/config-repo/history/` | 设备配置变更历史 |
| `/api/ingest/config-repo/devices/` | 列出有配置的设备 |
| `/api/ingest/parsers/` | 已注册解析器列表 |
| `/api/ingest/parsers/mapping/` | 解析器 → 模板 → 产出键 → Saver 的映射清单与契约缺口（顶层增量字段 `key_aliases` / `field_aliases` / `savers`，`consumers` 条目附 `canonical_key` / `models`） |
| `/api/ingest/parsers/templates/` | TTP 模板文件列表（`configs/` + `running/`） |
| `/api/ingest/parsers/templates/<name>/` | 模板文件内容 |
| `/api/ingest/parsers/templates/<name>/update/` | 更新模板文件内容（PUT） |

## analysis（`analysis/api/urls.py`，前缀 `/api/analysis/`）

| 路径 | 说明 |
|------|------|
| `/api/analysis/overview/` | 资产 + 配置行总览聚合（Home 页一次拿全）。`assets` + `configs` 的跨域只读统计，实现在 `analysis/api/overview.py`；name 仍是 `assets-overview` |
| `/api/analysis/trace/` | 路径追踪 |
| `/api/analysis/trace/route-collect/` | 路由采集 |
| `/api/analysis/trace/route-collect-raw/` | 路由采集（原始输出） |
| `/api/analysis/trace/routes/` | 路由列表 |
| `/api/analysis/trace/dns-query/` | DNS 查询 |
| `/api/analysis/internet-analysis-soft/` | 域名资产关联关系查询（全字段大表）：读 `analysis.InternetSoftRow` 快照分页（beat 周期 / `manage.py rebuild internet-soft` 重建），行是全量口径（列口径见 handbook/analysis.md） |
| `/api/analysis/internet-analysis-soft/export/` | 导出全字段大表 xlsx（列序与前端展示列一致），过滤参数同列表接口 |
| `/api/analysis/access-flows/` | 访问流（策略展开结果）**只读**列表，`?device=` / `?policy=` 走 GIN 包含过滤；`?src=` / `?dst=` / `?service=` 与策略列表同口径 |
| `/api/analysis/queue-status/` | 队列积压巡检（只读）：celery 队列 / Stream lag / PEL / 消费者心跳 + 告警列表，Home 页卡片 30s 轮询 |
| `/api/analysis/queue-backlog/` | 队列积压**明细**（只读，`collect_backlog` 口径）：各队列头部消息 / Stream PEL 逐条（设备、空闲、重投次数）/ 未投递积压，每队列最多 20 条，「任务监控 → 运行监控」队列积压组 30s 轮询 |
| `/api/analysis/redis-status/` | Redis 服务状态（只读，INFO 口径）：内存/连接/命中率/键空间/运行时长，「任务监控 → 运行监控」页签轮询 |
| `/api/analysis/celery-status/` | Celery worker/任务（只读，inspect 口径）：worker 名单 / 执行中 / 排队 / 延迟 / 最近完成 + 各 worker 声明的消费队列（`active_queues`），每个任务带提交、领取开始、完成三个时间点（信号埋点，见 `analysis/monitor/task_clock.py`），同页轮询 |
| `/api/ingest/inspection-samples/`、`/api/ingest/inspection-metrics/` | 巡检历史明细 / 日统计（只读）：`?date=` 缺省取最新有数据的一天，`?topic=` / `?host=` 模糊；另有 `inspection-metrics/summary/` 当天概览 |
| `/api/ingest/inspection-runs/` | 巡检批次（只读）：每日一条，支持 `?date=`，含成功 / 失败与采集条数 |
| `/api/ingest/inspection-config/` | 巡检全局配置（GET / PATCH）：巡检时间点、每天采集时段、保留天数、最近投递日期 |
| `/api/ingest/inspection-targets/` | 统一巡检目标（主题 + 主机 + 监控项参数，hostid / itemids 由写库任务回写缓存）：登录用户可读，operator / 超管可增删改 |
| `/api/analysis/lb-chain/slb/`、`/api/analysis/lb-chain/gslb/` 等 | SLB/GSLB 链路查询与导出（含 `facets/`、`export/`） |
| `/api/analysis/gslb-clusters/`、`/api/analysis/ltm-groups/`、`/api/analysis/firewall-groups/` | 分组聚合查询（列表 / `facets/` / `export/`；防火墙分 `policies/` 与 `nat-rules/`） |
| `/api/analysis/alarms/`、`/api/analysis/alarms/<id>/` | 告警记录只读查询（登录用户可读）：列表不随行带 `payload`，详情带原始报文；`?source=` / `?severity=` 精确过滤，`?start=` / `?end=` 是接收时间闭区间（ISO 8601），`?search=` 搜标题 / 对象 / 级别，`?ordering=` 支持 `occurred_at` / `received_at` / `severity` / `source`，缺省按接收时间倒序 |
| `/api/analysis/alarms/summary/` | 告警全局统计（只读，不随列表过滤变化）：总数 / 今日接收数（服务器时区）/ 按来源与级别计数；告警页顶部卡片与筛选下拉取数 |
| `/api/analysis/alarms/webhook/<source>/` | 告警 webhook 接收（**免认证** POST）：阿里云 SLS / 云监控（SLB 等）推送入口，`source` 取 `sls` / `cloudmonitor`；报文原样入 `analysis.Alarm`，富化与转发（外部连接 `alarm_push`）后续实现 |

## docs 业务域（`apps/docs/api/urls.py`，前缀 `/api/docs/`）

| 路径 | 说明 |
|------|------|
| `/api/docs/spreadsheets/` | 通用表格工作簿列表 / 上传 xlsx 建簿（原 `/api/sheets/`） |
| `/api/docs/spreadsheets/<id>/`、`/export/`、`/revisions/…` | 详情 / 保存编辑 / 导出 xlsx / 修改历史与回滚 |
| `/api/docs/documents/` | 文档列表 / **上传**（multipart：`file` 主文档 + `attachments` 图片附件）；转换异步（返回 `converting`，失败置 `convert_failed`），转换规则见 [`docs-domain.md`](docs-domain.md) |
| `/api/docs/documents/<id>/` | 详情（含转换产物）/ **编辑产物**（PUT，同步落新版本快照）/ 删除；转换或推送进行中 409 |
| `/api/docs/documents/<id>/preview/` | 查看用渲染产物（md 由后端 markdown 库渲染 html，前端沙箱 iframe 展示） |
| `/api/docs/documents/<id>/download/` | 源文件下载（docx/pdf 等原文件留档） |
| `/api/docs/documents/<id>/reconvert/` | 替换源文件重新转换（异步 202；成功落新版本，已推送文档完成后标待同步） |
| `/api/docs/documents/<id>/revisions/…` | 版本历史（`DocumentRevision` 产物快照）/ 快照详情 / 回滚（恢复以新版本落地，历史不改写） |
| `/api/docs/documents/<id>/push/` | 投递推送任务（异步 202，返回 `pushing`）：未推送 create（md/html 走 `create_by_text`、pdf 走 `create-by-file`）；已推送且 `pending_sync` 走 `update_by-text` / `update-by-file` 按 `dify_document_id` **原地更新**（不产生重复文档）；已推送无待同步 409、未配置 503；结果由任务写回 `pushed` / `push_failed` |
| `/api/docs/documents/<id>/status/` | 从 Dify 同步索引进度（waiting / indexing / completed / error） |

Dify 推送配置在后台「外部连接配置」（`core.IntegrationConfig`，system=dify），清单见
[`settings.md`](settings.md)；API Key 存 `token` 字段，dataset_id 与分段参数存 `params`。

## API 文档（OpenAPI 3，drf-spectacular）

| 路径 | 说明 |
|------|------|
| `/api/schema/` | 浏览器入口，302 重定向到 Swagger UI（打开手册用这个） |
| `/api/schema/swagger-ui/` | Swagger UI |
| `/api/schema/redoc/` | ReDoc |
| `/api/schema/openapi.yaml` | OpenAPI 3 描述文件（YAML；`?format=json` 取 JSON），给 Postman / 代码生成器 / curl 用 |

**不叫 `/api/docs/`**——那是 docs 业务域前缀。两个 UI 都靠 `name="schema"` 反解描述文件地址，
所以 `/api/schema/` 不能再挂 `SpectacularAPIView`：那会让 UI 拉到重定向后的 HTML。重定向是
302（不缓存），也不透传 query string——原来 `/api/schema/?format=json`、`?lang=xx` 这类用法
改走 `/api/schema/openapi.yaml`。UI 资源走本地 sidecar（内网不通外网，随
`collectstatic` 进 `/static/` 由 whitenoise 直出）；权限由 `DJANGO_API_DOCS_REQUIRE_LOGIN` 控制
（默认放开，`SERVE_PERMISSIONS` 同时作用于四条路由）。四条路由按 `/api/` 前缀天然不会被 SPA
兜底吃掉，`tests/deploy/test_api_docs.py` 守。

## 大屏供数（`ingest/api/dashboard.py`）

| 路径 | 说明 |
|------|------|
| `GET /api/dashboard/` | **只读**供数：`?panel=` / `?group=` / `?name=` 过滤当前值；`group=linechart` 或 `name=bandwidth-*` 时把 Redis 链路缓存里最近 3 小时的点拼回 EAV 行视图 |

这是全项目**唯一**用 `{status, message, result}` 包装的响应（旧大屏前端的 axios 拦截器只取
`res.result`），别按 `{count, next, previous, results}` 的口径去改。写入口只有
`ingest.write_dashboard` 这个 celery 任务，没有写接口。路由由 `apps/ingest/api/urls.py`
接管（2026-12 随域从 analysis 迁入，路径不变）。
