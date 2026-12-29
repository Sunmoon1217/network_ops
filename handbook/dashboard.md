# dashboard：总览大屏供数

大屏是**无人值守展示页**：后端两条供数链（落库链 + 链路缓存链）+ 一组免认证只读接口 +
独立前端入口 `dashboard.html`。供数域（采集 / 写库 / 读接口 / 模型）2026-12 整体落在
`ingest`，本文把跨 `ingest` / `analysis` / `core` / 前端的完整链路收拢到一处；
[`analysis.md`](analysis.md) 与 [`ingest.md`](ingest.md) 只留指针。

分层边界（都是刻意的）：

- 大屏供数域整体在 `ingest` 自洽：`collectors/dashboard.py` 采集、`tasks.write_dashboard`
  唯一写库入口、`api/dashboard.py` 只读接口，四张表定义在 `ingest/models/dashboard.py`
  （2026-12 从 analysis 迁入，表名经迁移重命名为 `operator_*`）；
- 采集与写库仍拆成两个任务、只靠**任务名字符串**衔接（`analysis` 域消费侧如需读供数表，
  走合法的 `analysis → ingest` import）；
- 链路采集清单的权威源在 **ingest 链路采集目标表**（面板与 scope 分组由前端每张图声明）；
- 巡检域（模型 / API / 调度 / 写库）同样在 `ingest`（见 [`ingest.md`](ingest.md)「巡检」），
  其大屏物化写进本域的 `DashboardMetric`；
- 大屏接口免认证是显式决定（无人值守、不依赖登录态），投影字段经过脱敏。

## 三条链总览

```
① 落库链（设备状态 / 工单）
   beat: dashboard-collect-zabbix(180s) / dashboard-collect-autotask(600s)
   → ingest.collect_dashboard(source)        # 采集编排，纯 dict payload
   → send_task("ingest.write_dashboard")     # 只认任务名，采集/写库分任务
   → ingest.write_dashboard                  # 一个事务 upsert 四张表

② 链路缓存链（链路带宽，不落库）
   ingest 链路采集目标表（种子 conf/links.json 不入库、可缺失，admin 可改）
   → ingest.refresh_link_cache               # beat 180s / manage.py dashboard links / beat 启动钩子
   → Zabbix history.get（窗口 3h 运行级配置，180s 分桶取 max）
   → SET dashboard:link:series（TTL 运行级配置 600s > 刷新周期）

③ 读接口（免认证）
   GET /api/dashboard/?panel=&group=&name=   # 落库读 + linechart 直读缓存
   GET /api/dashboard/cabinets/              # 机柜 / 设备 U 位最小投影
```

巡检面板（`panel=inspection`）**不走这两条链**：由每日 Zabbix 巡检链物化
（`ingest.run_inspection_write_stage`，见 [`ingest.md`](ingest.md)「巡检」）。
物化行按巡检目标 `topic` 分组：每个 topic（如 `device` / `dwdm` / `ext_line`）一组
`name=list`（逐行明细）+ `name=summary`（`{count, avg, max}` 汇总），另写一行
`group=dashboard_overview` 的 list + summary（**仅这三类 topic 的汇总**，供主站概览卡读）；
未知 topic 自成组但不进汇总，上轮存在本轮消失的组会被清掉。前端大屏分别请求
`dashboard_overview` / `device` / `dwdm` / `ext_line` 四路。

## 一、落库链

### 采集编排（`ingest/tasks/dashboard.py` + `collectors/dashboard.py`）

Celery 任务 `collect_dashboard(source)`（name=`ingest.collect_dashboard`）：先
`ensure_healthy` 校验连接实例健康（不等采集器逐个超时），再 `asyncio.run(collect(source))`。

- **采样时刻 3 分钟对齐**：`_aligned_now()` 对齐到最近的整 3 分钟，`batch_at` /
  `sampled_at` 都用它——采样时刻与落库时刻分离，重复采集自然对齐。
- **zabbix 分支**：5 个设备组（`DEVICE_GROUPS`：switch / router / firewall / loadbalance /
  dns，slug 与前端 `DeviceStatusWidget` 的分组对齐）。组内并发查 device_count / problems /
  CPU 与 MEM 监控项（键清单 `CPU_KEYS` / `MEM_KEYS`），失败按四类彼此隔离：单组失败只
  warning 跳过，**全部组失败整批上抛**。告警查询按 `problem.get` 口径过滤未确认 / 未抑制 /
  警告(2)及以上，获取触发器时用 `monitored` 过滤（启用且属于受监控主机的触发器），再按结果只保留命中触发器的问题（正常 eventid）；**Zabbix 5.x 兼容**：5.x 用单值 `severity`（枚举 0-5）与整数 `acknowledged` / `suppressed`（枚举 0/1），
  按级别并发查询后合并（见 `ingest/collectors/zabbix/queries.py` 的 `problems`）。问题页相关方法（`group_ids` / `host_ids` / `problems_for_targets` / `problem_details` / `alerts_by_event_ids` / `triggers_by_ids` / `hosts_by_ids` / `problem_overview`）也在同模块，供按需组装。每组产出 `devicestatus/{slug}/count`、
  `/problems`（告警列表）、`/{cpu|mem}max`（标量）与 `/{cpu|mem}top`（Top5 列表）。最后加
  `statusbar/devicecount/count`。
- **autotask 分支**：只采工单（`fetch_case()`）。工单每单产出 `cases` 行 +
  `statusbar/itsmtask/count` 指标（成功率只按 `raw.status == "成功"` 统计，没有状态就不给值，
  不写恒 100 的假指标）。负载均衡面板不走这条链——读接口现算资产（见「三、读接口」）。
- 采集异常被捕获写进 `run.status="failed"` 的兜底 payload，**仍继续投递**（让大屏看见
  新鲜度），任务最后再上抛让 Celery 记 FAILURE。

### payload 契约（`DashboardPayload` TypedDict）

| 键 | 子结构 | 说明 |
|----|--------|------|
| `source` | str | `zabbix` / `autotask` |
| `batch_at` | ISO 串 | 采样时刻（3 分钟对齐） |
| `metrics` | `MetricPayload[]`：`panel/group/name/value/list_value/sampled_at` | 当前值指标；`value` 标量、`list_value` 列表，双列分开 |
| `cases` | `CasePayload[]`：`case_no/title/applicant/raw` | 工单；`raw` 保留外部原字段 |
| `run` | `RunPayload`：`status/item_count/started_at/finished_at/error` | 批次自述 |

### 投递：A / C 两种方案

默认 **A 方案**：payload 随 Celery 消息直投。运行级配置 `DASHBOARD_PAYLOAD_VIA_REDIS=true` 切 **C 方案**：
payload 写 Redis `dashboard:batch:{uuid}`（TTL `DASHBOARD_PAYLOAD_TTL`，默认 600s），消息只带
`{"__redis_key__": …}`；写库侧 GET 后**立即 DELETE**，key 丢失抛 `ValueError`（loud fail）。

### 写库（任务入口 `ingest/tasks/dashboard.py: write_dashboard`，实现 `ingest/services/dashboard_writer.py`）

唯一写库入口，**整批一个事务**，唯一键保证重复投递幂等：

| 表 | upsert 键 | 说明 |
|----|-----------|------|
| `DashboardMetric` | `(panel, group, name)` | 当前值 EAV |
| `ItsmCase` | `case_no`（unique） | 工单快照 |
| `CollectionRun` | 每批 insert 新行 | 只追加，新鲜度 / 失败审计 |

payload 里多余的键一律忽略：滚动升级期队列中的在途消息仍带 2026-12 已删的 `samples` 键，
不能因为多一个键就整批回滚（`tests/ingest/test_dashboard_write.py` 守）。

工单**双重写**：每单除 `ItsmCase.update_or_create(is_active=True)` 外，还物化一行
`panel=itsmtask, group=case, name=case_no` 的指标行（前端直接取工单号）。批次结束做
**全量快照语义**：本批没出现的工单置 `is_active=False`（留历史不出屏），对应指标行物理删除。

### 模型（`ingest/models/dashboard.py`）

| 模型 | 用途 |
|------|------|
| `DashboardMetric` | 当前值 EAV：`panel`（statusbar/devicestatus/link/slb/inspection/itsmtask）/ `group` / `name` / `value` / `list_value` |
| `ItsmCase` | `raw` 保留外部原字段（前端还要 `zhixing` / `shijian` / `status`） |
| `CollectionRun` | 每批一行（source / status / item_count / error / 时间）；写库事务失败时**另起事务**补一行 `failed`，这是大屏新鲜度的兜底来源 |

三张表均未注册 admin；admin 侧栏的「运行监控」页是 `RuntimeMonitor` 代理模型，与本链无关。

### 失败记录（只记异常）

大屏是高频心跳，**成功不建 `core.Task`**；异常由 `core.tasks.record_failed_task` 补一条
`failed` 单阶段记录（不投递、不重试，error 截 2000 字符，任务页可见）：

| 任务类型 | 补记录的触发 |
|----------|--------------|
| `dashboard_collect` | payload `run.status=failed` / 采集抛异常 / 投递写库任务失败 |
| `dashboard_write` | payload 解析失败 / 写库事务失败（先补 failed `CollectionRun` 再 raise） |
| `dashboard_link_cache` | 全部链路失败（`LinkCollectionError`）或基础设施异常 |

正常心跳的观测看 `CollectionRun` 与 Redis，不看任务页。三个任务都**没有 autoretry**——
失败靠下个 beat 周期重投恢复。外部连接缺失 / 连接失败（`is_integration_error`）只记一行
`ERROR` 并落失败记录，不向 Celery 上抛 traceback；其它异常照旧上抛。

## 二、链路缓存链（不落库）

### 配置：ingest 链路采集目标表

权威源在 `ingest/models/link.py` 的单表 `LinkTarget`，admin 可改、改动即时生效：

| 表 | 内容 | 键 |
|----|------|----|
| `LinkTarget` | 链路清单（`link_type` / `link_group`=scope / `link_name`=subject / `label` / `host` / `ifname` / `enabled`） | `(link_group, link_name)` unique |

- 两个聚合维度：**`link_type`（互联网 / 三方·人行专线 / 广域网 / 防火墙）作用于「链路运行总览」
  的分类卡片**；**`link_group`（scope）作用于使用率折线图**——折线图的面板与 scope 列表
  **由前端声明**（`Bandwidth.vue` 的 `CHARTS` 常量），总览卡片按 `LINK_TYPES` 常量聚合，
  后端不存这两套展示定义——新增 scope 或类型只需前端加一行。
- `conf/links.json` 是**种子数据**（只含 targets，**不入库、可以不存在**）：`python manage.py import_seed links [--file x.csv]`
  按自然键全量同步（upsert + 删多余行，幂等）；种子文件支持 **JSON / YAML / CSV**（格式按扩展名识别，
  `--format` 可显式指定，CSV 表头即字段名、空单元格走默认值）；`DASHBOARD_LINKS_FILE` 只指这个种子文件，
  默认种子缺失时命令跳过并提示（显式 `--file` 缺失才报错）；测试用随仓库的 `tests/ingest/fixtures/links_seed.json`
  （同内容的 `.csv` / `.yaml` 各一份）。
- `subject` 是稳定数据键，`label` 可随意改；`host` / `ifname` 只给采集侧。
- `link_config.load_links_config()` 默认读数据库（空表视为未初始化，返回空配置——读接口
  下发空 meta 画空图框，不报错；导入种子后即有数据），显式传文件
  路径时走原文件加载（测试 / 校验用）。脱敏投影 `LinkConfig.meta()` 只含
  targets（scope / subject / label / link_type / enabled），**不含 host / ifname**——免认证接口不暴露
  现场拓扑。

### 采集与缓存（`collectors/link_cache.py`）

- `build_link_payload`：并发 `queries.link_history(host, ifname)`（`history_type=0`、
  `limit=600`）；窗口 `DASHBOARD_LINK_WINDOW_HOURS`（运行级配置，默认 3 小时，协程里
  `sync_to_async` 读）；**180 秒分桶**（`BUCKET_SECONDS`），桶内 `[scope][subject]` 取
  多监控项的 **max**（一个 target 命中进出方向多个 item）；窗口外样本丢弃。
- `refresh_link_cache` 是唯一同步入口（Celery 任务 / 管理命令 `dashboard links` / beat 启动钩子共用）：
  `SET dashboard:link:series`，`ex=DASHBOARD_LINK_CACHE_TTL`（运行级配置，默认 600s，
  **应大于刷新周期**——Zabbix 抖动时旧值还能继续服务）。
- payload 形状：`{**meta, "window_hours", "refreshed_at", "health"（健康度汇总，见下）,
  "points": [{"time": "HH:MM", "data": {scope: {subject: 峰值}}}]}`。

### 链路健康度（采集侧随缓存算好，前端只展示）

健康度 = 1 - (使用率 > 90% 的采样值个数 / 全部采样值个数)，分母即「链路数量 × 每个
链路的指标数量」——每个链路每个 3 分钟桶一个 max 合并值（进出方向多监控项已取 max），
所以每个链路的指标数就是它有数值样本的桶数，各链路可以不相等，总量按 Σ 分链路求和。
聚合在**写缓存时**由 `_health_summary`（`collectors/link_cache.py`，阈值常量
`HEALTH_THRESHOLD=90`）算进 `payload["health"]`，不随 points 走前端重算：

- 形状：`{health, over, total, links, by_type}`——总量 + 有数值样本的链路数 +
  按 `link_type` 分组；`by_type` 覆盖 enabled target 的全部类型，无样本的类型
  `total=0`、`health=null`（前端显示 `--`）。
- 读接口经 `_link_meta` 原样透传给前端 `meta.health`；缓存空壳 `health=null`
  （「还没采到过」）；健康度随窗口长度变化（窗口越长分母越大）。
- 消费：`Dashboard.vue` 状态栏「链路健康度」卡片显示总量（副文案「N 条链路 ·
  超阈值采样 x/y」，分档 ≥95% ok / ≥85% warn / 其余 danger）；`Bandwidth.vue`
  总览卡片按 `by_type[slug].health` 显示分类型健康度。

两个运行级参数存 `core.ConfigSetting`（admin「系统配置」可改，短 TTL 缓存后下一轮刷新生效）：
窗口 `DASHBOARD_LINK_WINDOW_HOURS=3`、TTL `DASHBOARD_LINK_CACHE_TTL=600`（`core/config.py`）。

### 失败隔离

- 单条链路失败只 warning、其余照常；**全部失败才抛 `LinkCollectionError`**（消息带每条
  target 的原因摘要、`from None` 去掉异常链），**不写缓存**。
- 管理命令：异常上抛 → `CommandError` 非零退出（可接 cron）。
- Celery 任务 `refresh_link_cache_task`：**捕获 `LinkCollectionError`**，记一条 ERROR +
  补 `dashboard_link_cache` 失败 Task + 返回 `{"status": "failed"}`，**不 raise**——
  180s 一轮的周期任务全挂时不能刷屏；基础设施异常（Redis 等）照常上抛记 FAILURE。

### 缓存未生成时的降级

`read_link_cache()`（GET）在 Redis 不可用 / key miss / 坏 JSON / 非 dict 时返回 `None`
（不抛进请求）。读接口据此用 `empty_link_payload()` 下发「静态 meta + `points: []` +
`refreshed_at: null`」空壳：**不写 Redis、不造 0 值曲线**（全 0 会把 Zabbix 全挂伪装成
零流量）。meta 每次现读数据库（没有 lru_cache，配置改动即时生效）；前端拿 meta 画空图框，
`refreshed_at` 为空且已有旧图时提示「数据未更新，显示上一次结果」。

## 三、读接口（`ingest/api/dashboard.py`）

### `GET /api/dashboard/?panel=&group=&name=`

- **显式 `AllowAny`**（全局默认 `IsOperatorOrReadOnly` 被覆盖——无人值守页面）。
- `panel` / `group` / `name` 全部可选，AND 过滤 `DashboardMetric`。
- **lb 分支**（`panel=lb`）：**不查库**，现算**生产环境**资产（`environment=prod`）——
  云平台 SLB 实例 / 监听数取 `configs` 的阿里云 SLB 配置行（按实例环境过滤），云下负载均衡
  服务数取 `assets.LoadBalancerService` 中 `devices` 非空且生产环境的行（环境来自归并时
  设备安全区判定，见 `handbook/assets.md`「软资产归并」）；返回一行 `panel=group=name=lb`、
  `list_value[0]` 为 `{cloud_instances, cloud_listeners, onprem_services}`。`group` / `name` 仍按 `lb` 过滤。
- **linechart 分支**判定：`(not panel or panel == "link") and (group == "linechart" or
  name.startswith("bandwidth-"))` → **不查库**，读 Redis 缓存拼回旧 EAV 行
  （`id`=数组下标、`panel=link`、`group=linechart`、`name=bandwidth-HH:MM`、
  `list_value=[原始点]`）；`meta`（panels / scopes / targets / window_hours / refreshed_at）
  **只在这个分支返回**。
- 响应是**全项目唯一** `{status: 200, message: "ok", result: …[, meta]}` 包装（旧大屏
  拦截器只取 `res.result`）；`status` 恒 200，不透传真实 HTTP 状态。
- 没有 serializer：两个视图手拼 dict（`_metric_row` / `_lb_metric_row` / `_link_points`），
  改动时对照 `tests/ingest/test_dashboard_api.py`。

### `GET /api/dashboard/cabinets/`

机柜 + 设备 U 位**最小投影**（含 `device_type_display` 中文与管理地址），不返回账号、
SNMP / 口令、备注。单独存在的原因：`/api/assets/` 系列走全局权限，GET 也要登录，大屏进不去。

## 四、beat 调度与启动钩子

周期条目清单在 `core/taskcatalog.py`（分组「大屏供数」），由 `seed periodic` 播种进
django_celery_beat 的 DB 表——**只在缺失时创建**，之后以 DB 为准（admin 可开关、改周期；
`--update-schedule` 把周期刷回 settings 当前值、开关不动）：

| 条目 | 任务 | 周期 |
|------|------|------|
| `dashboard-collect-zabbix` | `ingest.collect_dashboard("zabbix")` | `DASHBOARD_COLLECT_SECONDS`（180s） |
| `dashboard-collect-autotask` | `ingest.collect_dashboard("autotask")` | `DASHBOARD_AUTOTASK_SECONDS`（600s） |
| `dashboard-link-cache` | `ingest.refresh_link_cache` | `DASHBOARD_LINK_REFRESH_SECONDS`（180s） |
| `ingest.write_dashboard` | 同名 | **chain**（台账展示、不可开关；要停就停采集侧） |

三个任务全部路由 `fast` 队列（worker-fast 专门消费；改路由要等旧队列排空再滚动）。

**首轮陷阱**：interval 条目加入时 `last_run_at` 记为当前时刻，第一次发送要等满一个周期。
所以 `docker/entrypoint/beat.sh` 启动钩子按序补位：`seed periodic` →
`dashboard links`（先刷链路缓存）→ `dashboard collect`（补投一次采集）→ 打印 DB 调度
自检 → `exec celery … beat`。各自失败只告警不阻塞启动，下个周期重试。
仓库外若还留着调度器（cron 调 `collect_dashboard.delay`）**必须先停**，否则同一份数据采两遍。

## 五、前端消费（`frontend/src/dashboard/`）

### 双入口与数据获取

- `dashboard.html` 挂 `#dashboard`；`main.ts` 按 `#app` / `#dashboard` 各自建 app + pinia
  （**大屏没有 router**，`App.vue` 直接渲染 `views/Dashboard.vue`）。Vite 双 html input，
  `/dashboard` 友好 URL 两处一致（vite 插件 / Django `vue_dashboard`）。
- API client `src/shared/api/dashboard.ts`：独立 axios 实例（`baseURL=/api/dashboard/`、
  无 token、401 不跳登录），`getDashboard(query)` / `getLinkSeries()` /
  `getLinkLatest(time)` / `getDashboardCabinets()`，直接取包装里的 `result` / `meta`。
- 所有 widget 统一 **5 分钟轮询**（`useInterval(fn, 5*60*1000, immediate=true)`）。

### widgets 一览

| Widget | 数据 | 说明 |
|--------|------|------|
| `Dashboard.vue` | statusbar + inspection + 链路健康度 | 状态栏卡片 + 全屏缩放；健康度 ≥95% ok / ≥85% warn / 其余 danger |
| `Bandwidth.vue` | `getLinkSeries()` | 链路折线 + 分类型健康度总览（核心，见下） |
| `DeviceStatus.vue` | `panel=devicestatus` | 5 组设备 gauge + TOP5 弹层 |
| `Inspection.vue` | `panel=inspection`，分请求 `group=dashboard_overview` / `device` / `dwdm` / `ext_line` 四路 | 每日巡检：总览 + 三 topic 小卡（概览与摘要优先读 summary 行）+ 全局峰值 TOP5 |
| `LoadBalanceOverview.vue` | `panel=lb` | 生产环境：云平台 SLB 实例 / 监听 + 云下负载均衡服务数（读接口现算资产） |
| `Ticket.vue` | `panel=itsmtask, group=case` | 工单 KPI + 明细（raw 中文状态直接当 CSS 类） |
| `Cabinet.vue` | `cabinets` 接口 | 机柜 U 位可视化（默认 42U 空架兜底） |
| `TopList.vue` | 纯 props | CPU / 内存 TOP5 |

### Bandwidth.vue 的消费细节（跨文件契约最多的一块）

- **meta 消费**：图题用 `meta.panels`（缺失时从数据里出现的 scope 兜底生成一个默认
  panel）；系列名 `labelOf` = targets 里 `subject → label`；scope 中文名 `scopes[scope]`；
  `enabled` 过滤收集 `scope/subject` 键——**meta 未到时放行全部**，避免配置没到就整块空白；
  `scopeCounts` 按 `scopes` 定义顺序统计启用链路数。
- **null 哨兵契约**：后端未采到的样本 `value=null`，前端转成 `-1`，`LineCharts` 把 `-1`
  转 `null` 并 `connectNulls: true`——**null 不能画成 0**，否则 Zabbix 全挂伪装成零流量。
  改任何一侧都要对照另一侧。
- **旧值保留**：空结果不覆盖 `points`，meta 只在存在时覆盖；`refreshed_at=null` 显示
  「数据未更新，显示上一次结果」。
- `Bandwidth.vue` 与 `Dashboard.vue` **各自独立调用** `getLinkSeries()`（各挂自己的
  5 分钟 timer，无共享 store——大屏不使用 pinia store）。
- **主题**：大屏颜色是 `ui/theme/stylevar.ts` 的字面量深色变量表 + `LineCharts` 固定
  palette 按系列名 hash 取色（线路增删时其余线路颜色不重排），**不走 `--el-*` 主站主题**；
  数据更新用 `setOption(option, { replaceMerge: ["series", "legend"] })` 清掉已删线路，
  多 panel 5 秒轮播。

## 六、任务名与测试对账

任务名唯一定义处 `netops/settings/base.py:142-173`（改任务名要按部署步骤走：停 worker、
清空对应队列再滚动——Redis 里未消费的旧名消息会 `Unknown task`）：

| 常量 | 值 |
|------|----|
| `DASHBOARD_WRITE_TASK` | `ingest.write_dashboard` |
| `DASHBOARD_COLLECT_TASK` | `ingest.collect_dashboard` |
| `DASHBOARD_LINK_CACHE_TASK` | `ingest.refresh_link_cache` |
| 任务类型 | `dashboard_collect` / `dashboard_write` / `dashboard_link_cache`（`creatable=False`，只用于失败展示） |

| 测试 | 覆盖 |
|------|------|
| `tests/ingest/test_dashboard_collect.py` | 任务名与 settings **对账**、A/C 投递、失败 Task 三分支 |
| `tests/ingest/test_beat_schedule.py` | beat 条目与 settings **对账**、chain 条目、周期关系 |
| `tests/ingest/test_dashboard_write.py` | 写库幂等、failed CollectionRun、payload 解析 loud fail |
| `tests/ingest/test_dashboard_api.py` | 免认证、旧包装、linechart 读缓存带 meta、空壳不造数值 |
| `tests/ingest/test_link_cache.py` | 分桶取 max、失败隔离、Redis 读写降级、TTL |
| `tests/ingest/test_link_config.py` | 配置校验、脱敏、DB 加载与种子一致、幂等同步 |
| `tests/ingest/test_refresh_link_task.py` | Celery 任务三分支（全挂不 raise / 基建异常 raise / 成功不建 Task） |
| `tests/ingest/test_refresh_link_cache_command.py` | `--check` 校验 / 默认动作写缓存 |

## 七、容易误判的点

- **linechart / lb 不查库**：链路时序只走 Redis 缓存；负载均衡概览（`panel=lb`）每次请求
  现算 `configs` / `assets` 资产表（只统计生产环境，测试环境来源不计入），`DashboardMetric` 里没有 lb 行（别去写库找）。
- **MetricSample 已删（2026-12）**：删掉了零读路径的时序供数表（迁移 `operator/0011`
  直接 `DROP TABLE`，唯一键含 `sampled_at` 导致每轮只增不减），别再往库里找时序。
- **缓存 miss ≠ 无数据**：读接口降级空壳带 `refreshed_at=null`，前端据此区分「还没采到过」
  与「真的没有」。
- **beat 日志里的「生效调度」**：启动钩子把 DB 调度条目打进日志；条目缺失说明播种没跑
  （DB 不可达）或迁移没跑，不是调度配置写错。
- **新增读接口投影字段前先想脱敏**：大屏接口免认证，meta 不含 host / ifname 是刻意的。
- **大屏 widget 之间没有共享 store**：同一接口（如 `getLinkSeries`）会被两个组件各自拉
  一次，属现状事实，改动轮询结构时别假设有缓存层。
