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
├── aliyun/              阿里云通道：apis.py（API 注册表）+ client.py + response.py + sls.py（无状态，不注册 provider）
└── providers/
    └── zabbix/          具体系统：client.py（单例）+ schemas.py（DTO）+ provider.py
```

## 连接配置

四套外部连接（Zabbix / 阿里云 / Dify / autotask）的地址与凭据**全部由数据库提供**：
后台「外部连接配置」（`core.IntegrationConfig`）按 `(system, instance)` 维护，解析在
`core/integrations/config.py`。**凭证在子表** `core.IntegrationCredential`（一实例可挂多条
不同权限的 token / 账号，admin 用 inline 编辑），自动任务统一取「默认且启用」的那条
（未标默认则取第一条启用的）。四套配置字典共用 `base_url` / `credential_ref` / `timeout` /
`enabled` 四个字段；消费方一律看 `enabled`，未配置时抛 `ImproperlyConfigured`
（Dify 推送接口据此返回 503）。变量与配置项清单见 [`settings.md`](settings.md)。

**阿里云的账号口径（2026-12 起）**：一朵云 = 一个实例行（`system=aliyun, instance=<云名>`，
region / endpoints 挂行上），云内**凭证子表的每条启用 AK/SK 是一个资源集账号**（主账号 /
子账号 / 子公司各覆盖一套资源）。SLB / VPC 采集按「云 × 账号」循环：账号清单用
`load_aliyun_accounts()`（返回项带复合键 `key = "云/账号"`），单账号解析用
`resolve_aliyun_account(key)`（只传云名回落到该云默认凭证，兼容旧口径）。
`load_aliyun_config()` 仍返回「每实例行一套默认凭证」的旧形状，供 Zabbix 式单账号消费方。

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

## 还没做的（设计稿 Step 5 / 多实例）

- **Dify 接入 provider**：无状态、每次新建，接进来只为统一入口，收益有限，按需做。
  （阿里云已按无状态通道落地、不注册 provider，见下节。）
- **多实例**：注册键与健康表都已支持 `(system, instance)`，目前只有 `default`；
  T16 的多 Zabbix 实例治理再铺开。

## 阿里云通道（`core/integrations/aliyun/`）

**无状态，不注册 provider**（2026-11-25 自 `apps/cloud` 迁入）：调用方直接
`from core.integrations.aliyun import AliyunASAPI, APIS`，不经 `acquire()`。

一朵云一个实例行，云内凭证子表的多条 AK/SK 各覆盖一个资源集（见上「连接配置」的账号口径）；
出站统一走 ASAPI 网关（现场没有产品 openapi 直连），**不引用产品 SDK 的请求类**。

| 模块 | 职责 |
|------|------|
| `apis.py` | **API 注册表**：`AliyunApi(name, product, version, action)` 数据类 + `APIS` dict（键 = 短名称）。新增采集面在这里登记一条，调用方只传业务参数 |
| `client.py` | `AliyunASAPI(account)`：账号装配（复合键 ``云/账号`` 或旧云名）+ `call(api, **params)`（RegionId 注入账号 region、信封校验、异常统一转 RuntimeError）；SLS 日志查询（`sls.py`）同源取凭据 |
| `sls.py` | SLS 日志查询：`query_logs` 走 `aliyun-log-python-sdk` 的 `LogClient`（endpoint 为 `<region>.log.aliyuncs.com`），凭据与账号取自 `core.IntegrationConfig` |
| `response.py` | ASAPI 响应解包：`AsapiResponse` / `asapi_payload` 校验 `asapiSuccess` 信封（信封与产品字段同层，不剥键） |

调用形态：

```python
from core.integrations.aliyun import APIS, AliyunASAPI

api = AliyunASAPI("prod/主账号")
payload = api.call(APIS["slb_lb_list"], PageNumber=1, PageSize=100)
```

响应不是产品 SDK 的 DTO——`asapiSuccess` 为假时抛 `ValueError`（带回 message），别按产品
响应结构解析。采集侧的分页（PageNumber 上限、NextToken）见 handbook/assets.md「云平台 SLB」。

云资源缓存表（`AliyunVPC` / `AliyunVSwitch` / `AliyunLoadBalancer`）在 assets，见
[`assets.md`](assets.md)「云资源缓存」：通道与数据分属两个域。

## 与「被管设备连接」的边界

`assets.AssetAccess` 存的是**网络设备**的接入信息（SSH / SNMP / IPMI 等，地址、账号、
enable 密码），属于「平台 ↔ 被管设备」；本模块管的是「平台 ↔ 外部平台」。两者不要混，
`AssetAccess` 的明文密码问题另议（见设计稿待定项 3）。
