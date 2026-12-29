# core 外部连接实例（`core/integrations/`）

外部系统（Zabbix / 阿里云 / Dify / 未来的 egest 写侧）的 **client 实例归 core 统管**。
业务域只交一个 provider，不交实现；core 负责懒建、复用与释放。

**例外是无状态的通道**（目前只有阿里云）：没有 session / 登录态 / 循环亲和，core 没有可托管
的东西，因此不注册 provider，调用方直接 import。判据是「手里有没有需要托管的进程内资源」，
不是「是不是外部平台」——见下方「阿里云通道」。

设计取向与未落地部分见 [`design/external-clients.md`](design/external-clients.md)；
本文只写**现在已经这么跑**的行为。

## 为什么不是「各域自己管单例」

迁移前 Zabbix 的单例住在 `apps/ingest/collectors/zabbix/client.py`，形态本身是对的
（懒建 + 复用 + 显式释放），但两个问题：

1. **`close_zapi()` 全项目没有调用点**——session 一直泄漏到进程退出；
2. 实例住在业务域里，将来 egest / MCP 写侧要用同一个 client 时，只能反向 import ingest。

现在的分工：实例与生命周期归 core，**「用哪个系统、连哪个实例」归业务域**（在
`AppConfig.ready()` 里注册 provider）。

## 目录

```
apps/core/integrations/
├── __init__.py          对外出口：acquire / acquire_sync / release_all / register_provider
├── provider.py          Provider 协议（system / instance / acquire / release / describe）
├── registry.py          注册表（纯 dict，不 import models、不 import 业务域）
├── aliyun/              阿里云通道：client.py（名称表 + ASAPI 通道）+ products.py + sls.py + response.py（无状态，不注册 provider）
└── providers/
    └── zabbix/          具体系统：client.py（单例）+ schemas.py（DTO）+ provider.py
```

## 连接配置

四套外部连接（Zabbix / 阿里云 / Dify / autotask）的地址与凭据**全部由数据库提供**：
后台「外部连接配置」（`core.IntegrationConfig`）按 `(system, instance)` 维护，解析在
`core/integrations/config.py`。**凭证在子表** `core.IntegrationCredential`（一实例可挂多条
不同权限的 token / 账号，admin 用 inline 编辑），自动任务统一取「默认且启用」的那条
（未标默认则取第一条启用的）；阿里云的「多账号」仍由多实例行（prod/test）表达，AK/SK
挂在各自实例行的凭证上。四套配置字典共用 `base_url` / `credential_ref` / `timeout` /
`enabled` 四个字段；消费方一律看 `enabled`，未配置时抛 `ImproperlyConfigured`
（Dify 推送接口据此返回 503）。变量与配置项清单见 [`settings.md`](settings.md)。

**阿里云的账号口径（2026-12 起）**：一朵云 = 一个实例行（`system=aliyun, instance=<云名>`，
region / endpoints 挂行上），云内**凭证子表的每条启用 AK/SK 是一个资源集账号**（主账号 /
子账号 / 子公司各覆盖一套资源）。SLB / VPC 采集按「云 × 账号」循环：账号清单用
`load_aliyun_accounts()`（返回项带复合键 `key = "云/账号"`），单账号解析用
`resolve_aliyun_account(key)`（只传云名回落到该云默认凭证，兼容旧口径）。
`load_aliyun_config()` 仍返回「每实例行一套默认凭证」的旧形状，供 Zabbix 式单账号消费方；`AliyunASAPI` 的出站账号解析走 `resolve_aliyun_account`，复合键与云名都认。

另有 `alarm_push`（告警推送，2026-12 新增）：告警转发下游的接收地址（`base_url`）与可选
Token（默认凭证），读取层 `load_alarm_push_config` / `aload_alarm_push_config` 已就绪，
转发链路（富化后推送）尚未实现——告警接收见 `/api/analysis/alarms/webhook/<source>/`。

admin 页面按实例的 system 动态出区块（`IntegrationConfigForm`）：Dify 的 `params` JSON
拆成 dataset / 索引方式 / 分段表单字段，保存时打包回 `params`，行上已有的未知扩展键
原样保留；非 Dify 系统看不到 Dify 区块、保存不触碰 `params`，原始 JSON 不再直接暴露。

## 取用

```python
from core.integrations import acquire, acquire_sync

zapi = await acquire("zabbix")        # 异步 client（Zabbix / autotask 这类）
client = acquire_sync("dify")         # 同步 client：provider 需显式实现 acquire_sync()
```

规则：

- **未注册立刻报错**（`LookupError`），不返回 `None`、不静默降级——拿不到 client 就该炸，
  而不是让上游拿到空数据当成「今天没有告警」；
- `acquire_sync` **只给实现了 `acquire_sync()` 的 provider 用**。async-only 的 provider
  直接 `TypeError`：绝不在同步栈里偷偷 `asyncio.run`（会跟 Celery 任务自己的循环打架）；
- core **不缓存第二份实例**——谁持有实例由 provider 决定，否则「以为释放了其实没有」。

## 注册

方向永远是 **域 → core**（`tests/core/test_layering.py` 扫 core 的 import，反向会被拦）：

```python
# apps/ingest/apps.py
def ready(self):
    from core.integrations import register_provider
    from core.integrations.providers.zabbix import ZabbixProvider

    register_provider(ZabbixProvider())
```

同键重复注册以**最后一次**为准（测试可借此替换实现）；`registered()` 给测试与排障看。

## 释放

| 进程 | 挂载点 |
|---|---|
| ASGI（gunicorn worker） | `netops/asgi.py` 的 `LIFESPAN_HOOKS`（`_release_integrations`），由 `netops/lifespan.py` 的 `AsyncExitStack` 逆序退出 |
| Celery prefork 子进程 | `netops/celery.py` 的 `worker_process_shutdown` 信号（子进程各持一份实例，只能在这里释放） |

两处都只调 `release_all()`：逐个 provider `release()`，**单个失败只记日志**（收尾阶段不能
让一个外部系统挡住其它进程退出），并保证重复触发安全（provider 的 `release` 必须幂等）。
实例是进程内的，所以**没有跨进程的「全局释放」这回事**。

## Zabbix 这条链的具体形态

- 单例、登录、循环亲和检查都在 `providers/zabbix/client.py`：Celery 每个采集任务一次
  `asyncio.run(...)` = 一个新事件循环，实例绑在旧 loop 上就必须先释放再重建
  （`_zapi_loop is loop` 判定）。**这条判定留在 provider 实现里，不上提到 registry**——
  否则 core 得懂事件循环，provider 变成哑的。
- `apps/ingest/collectors/zabbix/client.py` 是**薄转发**（`from core.integrations.providers.zabbix import ...`），
  目的是让 `queries.py` 的 9 处 `await get_zapi()` 与
  `tests/ingest/test_link_cache.py` 的 `patch.object(queries, "get_zapi")` 都不用动。
  新代码请直接走 `acquire("zabbix")`。
- `queries.py`（查什么、怎么组装）**没搬**：那是采集语义，留在 ingest。
- 进程收尾时实例常绑在已关闭的 loop 上，`_dispose` 对登出与 `session.close()` 都兜住异常
  ——迁移前 `close_zapi()` 无人调用是「不释放」，这里是「想关但关不掉也不炸」。

### `TypedZabbixAPI` 的薄封装契约

- 只有 `<object>_get` 扩展方法：一次官方 `<object>.get` + 结果校验并实例化成 `schemas.py`
  的 DTO。ID 提取、映射组装、条件组合、峰值计算等编排**仍在** `queries.py`。
- 允许有限的参数固化：只固化保证 DTO 能校验通过的字段（`output` / `selectHosts` /
  `object`）；过滤条件（`hostids` / `time_*` / `limit` ...）原样透传，固化项以本类为准。
- **不覆写** `__init__` / `login` / `logout`：父类构造会做同步版本探测，登录态与 session
  存在 name-mangled 私有属性里。**不覆写** `__getattr__`：父类对任意未知属性都返回
  `APIObject`（拼错也不抛 `AttributeError`），动态分派不能被截断——扩展方法因此统一叫
  `<object>_get`，避开 `item` / `history` 这些动态对象名。
- 调用必须在 async 函数里；同步栈（Celery / management command）用
  `asyncio.run(collect())` 把「取实例 + 业务调用」包在**同一个** loop 里，分两次
  `asyncio.run` 会让单例因 loop 变化而重建。

## 健康状态（`IntegrationHealth` + beat 探活）

实例是进程内的，跨进程只能看外化状态：

- `core.IntegrationHealth`：唯一键 `(system, instance)`，存 `status` / `checked_at` / `error`；
- beat 每 `INTEGRATION_PROBE_SECONDS`（默认 300 秒）投递 `core.integrations.probe_all`，
  逐 provider `acquire()` 一次（成功记 `ok`、异常记 `down` + 错误）后**立刻释放**，
  探活后不长期占用 worker 的 session；正常探活**不建 Task**，provider `down` 只进健康表
  （否则每 5 分钟一条噪音），任务级异常（DB / 未预期）才补一条 `integration_probe` 失败记录；
- `GET /api/core/integrations/` 只读返回「已注册实例 ∪ 健康行」：没探过的记 `unknown`
  （不把「没探过」伪装成健康），库里有的行即使本进程没注册也会列出（暴露跨进程差异）；
  admin 同样只读。
- 探活语义只是「连得上」：Zabbix 登录失败也算 `down`；`degraded` 预留给 T16 对账。
- **探活范围只覆盖已注册 provider**（当前只有 Zabbix）。Grafana / Dify / Autotask / 阿里云 /
  告警推送是无状态通道、没接 provider，**不在探活范围**——健康表里没有它们的行不代表连接
  异常，配置本身是否启用以后台「外部连接配置」为准；要纳入探活就按 provider 接入
  （见「还没做的」）。
- **采集 / 巡检门禁**：`core.integrations.health.ensure_healthy(system)` 在任务开始时读最近一次
  探活结果，`down` 直接抛 `IntegrationUnavailableError`，让任务快速失败——不再等采集器逐个
  连接超时，也不把「整批连不上」当成「这轮没数据」。`unknown`（还没探过）与 `ok` 放行。
- **外部连接异常口径**：`is_integration_error()` 为真的异常（`IntegrationError` 子类 /
  `ImproperlyConfigured` / `LookupError` / `OSError`）在任务壳层只记一行 `ERROR`（不带
  traceback）并落失败记录，不再上抛给 Celery；其它未预期异常仍 `logger.exception` + 上抛。

## 还没做的（设计稿 Step 5 / 多实例）

- **Dify 接入 provider**：无状态、每次新建，接进来只为统一入口，收益有限，按需做。
  （阿里云已按无状态通道落地、不注册 provider，见下节。）
- **多实例**：注册键与健康表都已支持 `(system, instance)`，目前只有 `default`；
  T16 的多 Zabbix 实例治理再铺开。

## 阿里云通道（`core/integrations/aliyun/`）

**无状态，不注册 provider**（2026-11-25 自 `apps/cloud` 迁入）：调用方直接
`from core.integrations.aliyun import aliyunapi, slb_call`，不经 `acquire()`。

一朵云、两个资源集（生产 / 测试），两套账号，**共用 region**；region 与 ASAPI 网关地址来自
后台「外部连接配置」的 `system=aliyun` 行（见上文「连接配置」）。

| 模块 | 职责 |
|------|------|
| `client.py` | `ApiSpec`（一个 API 的 `product` / `version` / `action` / `method`）+ `aliyunapi` 名称表（各产品在用动作的集中清单）+ `AliyunASAPI`（ASAPI 网关调用，`timeout` 取配置、`verify=False`，异常统一转 `RuntimeError`） |
| `products.py` | 各产品调用封装：`ecs_call` / `vpc_call` / `slb_call(account, aliyunapi.<产品>.<动作>, **params)`，只校验名称表项与封装产品是否相符，其余交给 `AliyunASAPI` |
| `sls.py` | SLS 日志查询（**唯一不走 ASAPI 的路径**）：`query_logs` 走 `aliyun-log-python-sdk` 的 `LogClient`（endpoint 为 `<region>.log.aliyuncs.com`），凭据与账号取自 `core.IntegrationConfig`；单次查询条数不设上限，超过单批上限（`MAX_LIMIT=100`）时按 `offset` 翻页累积（受 SLS offset 上限约束）；`query_histogram` 走 `GetHistograms` 返回时间分桶分布（查询接口顺带返回，失败不影响日志结果） |
| `response.py` | `unwrap_asapi_payload`：ASAPI 信封解包（见下） |

**现场只有 ASAPI 网关、没有产品 openapi 直连**，所以通道里**没有**产品 endpoint 的
`AcsClient`（原先的 `get_client` / 按 SDK 请求类直连的 `_call` 已删）。产品 SDK
（`aliyun-python-sdk-{ecs,slb,vpc}`）只剩一个用途——**API 名称的来源**：`aliyunapi` 名称表逐项
与 SDK 的 Request 类对账（`tests/core/test_aliyun_asapi.py`），不参与任何请求。新增动作只需在
`aliyunapi` 加一行 `ApiSpec`，采集器不 import 产品 SDK。

几个容易踩的点：

- **method 不显式设**：`AsapiRequest` 继承 `RpcRequest`，默认方法就是 `GET`（`request.py` 里传
  `mt.GET`），业务参数与签名全在 query、按标准 RPC 签名——现场实测只有这个口径可用。显式
  `set_method("POST")` 后两种形态网关都不认：`sign_with_asapi=0` 时 body 是 form 编码且**不带**
  `x-ascm-sign-version`，`sign_with_asapi=1` 时 body 换成 JSON 并带上那个头（`_make_http_response`
  的 POST 分支），两种都是不报错、不响应、直到 `read timed out`。`ApiSpec.method` 因此只是
  **产品 SDK 口径的记录**（与 SDK Request 类对账用），不参与出站；现场要试 POST 用 `--method POST`。
- **入口用 `do_request`**：现场走 `do_action_with_exception` 时全部动作超时，`do_request` 是唯一
  实测可用的入口——**别因为它标了 deprecated 就换掉**，只认现场结论。它内部会置
  `sign_with_asapi=1`（`aliyunsdkasapi/client.py:575`），但那个标志只在 POST 分支起作用，走 GET 时
  两个入口在传输层等价。代价是 `do_request` 只返回 body、**不抛传输异常**，超时与连接失败都只
  表现为空应答，所以 `AliyunASAPI.call` 把空应答当错误并带上超时上下文。
- **HTTP 状态码不可信**：`aliyunsdkasapi` 的 `ASClient` 把服务端异常检测整段注释掉了
  （`client.py` 的 `_handle_single_request` 里 `_get_server_exception` 那行），网关回 4xx/5xx
  不抛异常、只把应答原样返回。所以 `AliyunASAPI.call` 自己判空应答与非 JSON 应答，
  不能指望 `do_action_with_exception` 兜住传输以外的失败。
- **信封**：业务失败也回 HTTP 200，错误信息在 `asapiSuccess=false` + `code` / `message` 里。
  `unwrap_asapi_payload` 对此**抛错**而不是返回空 dict——否则采集会把「调用失败」读成「云上
  没资源」，`sync_aliyun slb --prune` 会据此误删资产表。信封字段缺失时放行（不同网关版本
  信封不一致，不能因为少个字段就拒掉正常应答）。
- **参数**：网关侧没有产品 SDK 的 RepeatList 展平，参数值必须是标量或已按阿里云口径展平的键
  （`Tag.1.Key`）；`RegionId` 未显式传时由通道按配置注入。

`ASClient` 按 `(账号, AK, region, timeout)` 缓存在模块级（`client._clients`）：一次 SLB 同步要
发几十次请求，不能每次重建；后台换 AK 自然换 key。`endpoints.Asapi` 缺失时在装配阶段就抛
`ImproperlyConfigured`，不会带着空网关地址把请求发出去。

现场排障用 `manage.py probe_aliyun_api`：绕开采集链路逐个动作直连网关，`--group slb` 一次探完
一个产品，再用 `--call do_request|do_action` / `--method` / `--timeout` / `--raw` 逐个摊开变量
对比——「action 未注册」「网关不可达」「SDK 入口不对」在传输层都只表现为 read timed out，只能
这样二分。命令只发读接口、不写库，全部失败退出码 1。

**名称表允许先登记动作、采集侧后接**：`slb.acl_attribute` /
`slb.master_slave_server_group_attribute` 已登记但采集器还没调它们——专有云网关放行哪些动作要现场
探（`ListTLSCipherPolicies` 就是登记后探出不可用而移除的），先登记能让 `--group slb` 一次把可用性
与返回字段都摊出来，再决定落库形状。已接进采集的 `slb.health_status`（后端运行态）与 `slb.rules`
（转发规则）同样只能按监听查，采集侧逐监听调用，单监听失败只记日志、该监听的数据留空。

云资源缓存表（`AliyunVPC` / `AliyunVSwitch` / `AliyunLoadBalancer`）在 assets，见
[`assets.md`](assets.md)「云资源缓存」：通道与数据分属两个域。

### SLB 同步的任务拓扑（`ingest/tasks/aliyun_slb.py`，业务在 `ingest/services/slb_sync.py`）

同步是外部调用密集、纯 I/O 等待的活。按「要不要参数」拆任务：账号级能一次拉全的一律一次拉完，
只能按实例 / 按组 / 按监听查的才逐个拆出去；入口只拆发，链内任务自行衔接下一跳：

| 任务 | 名字 | 口径 |
|------|------|------|
| `sync_aliyun_slb` | `ingest.sync_aliyun_slb` | beat / 命令投递的编排入口：逐账号投三个账号级清单任务，自己不碰外部接口 |
| `collect_aliyun_slb_instances` | `ingest.collect_aliyun_slb_instances` | 实例清单一次拉全落库（prune 限本账号本轮地域）→ 续投监听清单 + 逐实例四类任务 |
| `collect_aliyun_slb_listeners` | `ingest.collect_aliyun_slb_listeners` | 监听清单 `NextToken` 翻页一次拉全（不带 `LoadBalancerId`），逐监听投协议参数任务 |
| `collect_aliyun_slb_certificates` / `collect_aliyun_slb_acls` | `ingest.collect_aliyun_slb_{certificates,acls}` | 账号级修饰对象翻页拉全 → `apply_aliyun_profiles`（按 account+profile_id 唯一，不挂实例） |
| `collect_aliyun_slb_server_groups` | `ingest.collect_aliyun_slb_server_groups` | 单实例的普通组 + 主备组两个列表接口，组身份行落库 → 逐组投后端任务 |
| `collect_aliyun_slb_group_detail` | `ingest.collect_aliyun_slb_group_detail` | 单服务器组的后端成员（组属性接口），先删后建 |
| `collect_aliyun_slb_instance_backends` | `ingest.collect_aliyun_slb_instance_backends` | 单实例默认后端（`DescribeLoadBalancerAttribute` 的 `BackendServers`），先删后建 |
| `collect_aliyun_slb_instance_health_rules` | `ingest.collect_aliyun_slb_instance_health_rules` | 单实例运行态：后端健康状态（逐监听查、同后端取最差）+ 七层转发规则；监听清单从库里读 |
| `collect_aliyun_slb_listener_detail` | `ingest.collect_aliyun_slb_listener_detail` | 单监听协议参数（四协议属性接口），更新监听行 + upsert 协议块 |

- **业务与任务分两层**：采集 → 落库的组合步骤全部在 `ingest/services/slb_sync.py`（`sync_*` 函数，
  不 import celery），任务体只做投递衔接与失败口径；本进程全链 `slb_sync.run_sync` 保留给
  `manage.py sync_aliyun slb --sync` / `--dry-run`（试算靠事务回滚，不刷软资产也不投子任务），
  与拆分链共用同一批 `sync_*` 步骤。
- **失败口径**：链内任务成功不建 Task，失败才补失败记录（`record_failed_task`，每任务独立
  task_type）；任务失败即断链（后续不投），下一轮同步补齐——监听行缺失跳过、健康状态匹配不到
  后端行丢弃，都是这个口径。
- **`prune` 只在实例清单任务生效**：只有它看得到本账号的完整实例集合，其余任务看到的是子集，
  按「没出现」删会误删；prune 范围 = 本账号 × 本轮出现过的地域。
- **软资产刷新**：挂在实例 / 监听清单落库后（`request_soft_asset_sync`，事务提交后全量归并）。
- **账号口径**：一朵云 = 一个实例行，云内每条启用 AK/SK 凭证是一个资源集账号（`account = 云/账号`
  复合键）；凭证的 `resource_set`（资源集）标明该账号所属资源集，`load_aliyun_accounts()` /
  `resolve_aliyun_account(key)` 把 `resource_set` 一并带出。入口按 `load_aliyun_accounts()`
  缺省**全部账号**循环拆发。实例与修饰对象按 `(account, 资源 ID)` 唯一。
- **实例环境**：实例落库时把账号的 `resource_set` 与据此判定的 `environment`
  （名称含「测试」或为 `test` 判测试，其余生产）写进 `AliyunLoadBalancer`，供软资产归并
  与大屏生产环境统计使用；账号配置解析失败回落空资源集 / 生产环境，不中断同步。


## 与「被管设备连接」的边界

`assets.AssetAccess` 存的是**网络设备**的接入信息（SSH / SNMP / IPMI 等，地址、账号、
enable 密码），属于「平台 ↔ 被管设备」；本模块管的是「平台 ↔ 外部平台」。两者不要混，
`AssetAccess` 的明文密码问题另议（见设计稿待定项 3）。
