"""访问流：策略展开的派生 / 分析产物。"""

from django.db import models


class AccessFlow(models.Model):
    """访问流：一条 (源地址, 目的地址, 服务) 的业务流，命中明细放在 ``AccessFlowHit``。

    由防火墙策略（``assets.Policy`` 的 src/dst/service 三个 M2M）展开而来，
    用于跨设备审计同一条访问流的**遗漏**（该放行没放行）与**多开**（不该放行却放行了）。
    2026-09 由 ingest 迁入：它是策略展开的**派生 / 分析产物**（不进配置解析入库管道，
    唯一写入口是 access_flow_consumer 单写者），属派生缓存；
    模型、展开、重建链路一并归入分析域，表经 ``analysis.0002_accessflow`` RENAME 迁入。

    键的形状（**十一个字段全非空**，一起构成唯一约束）：

    - 地址每侧三段：``ip``（GenericIPAddressField，主机地址或网络地址）+ ``prefix``
      （前缀长度：子网=实际值、单 IP=v4 的 32 / v6 的 128、范围与任意=0）+
      ``range_end``（范围结束地址的归一化文本，非范围形态为空串）——四种形态
      （单 IP / 子网 / 范围 / 任意）都装得下，且**不靠 NULL 表达任何语义**
      （NULL 不参与唯一约束，重复行会从那里漏进来；空串与 0 是值，约束始终生效）。
      任意（any）固定归一到 ``0.0.0.0/0``（ip=0.0.0.0, prefix=0），与显式的
      ``0.0.0.0/0`` 子网同键——语义本就相同，聚到一行是期望行为。
    - 服务三段：``protocol``（choices，与 ``Service.protocol`` 同一套，空值归 any）+
      ``port`` / ``port2``（范围结束，非范围为空串；icmp 等无端口时两者皆空）。
    - **服务名一位**：``service_name``（解析依据是服务名的占位流才有值，空串=非占位）——
      内置（预定义）服务、服务组等在配置里没有定义段、解析不出协议端口的引用，
      以服务名本身作为解析依据单独成键（protocol 固定 any、端口两段空），**不与
      真正的 any 流混键**——把「只放行 http」算成「任意服务放行」会放大审计口径。
      空串是值（与 range_end 同哲学），跨设备同名内置服务同键聚合。
    - **动作一位**：``action``（allow / deny，与 ``Policy.action`` 同一套归一词）——
      同一条五元组访问流被放行策略和拒绝策略命中时是**两条独立的流**（两行），
      「遗漏 / 多开」审计要拿 allow 行对照应放、deny 行对照应拒，混在一行里两种
      审计互斥。行级 action 恒等于其命中上下文内各 context 的 action（展开侧
      按 action 分组建行保证；升级迁移已把存量混合行拆开）。
    - **不挂外键**：``AddressBook`` / ``Service`` 都按设备隔离（``ConfigBase.device``），
      用外键 id 做键的话同一条访问流会在每台设备各落一行，跨设备聚合的目的就落空了。
      键值全部来自归一化（IPv6 大小写/压缩写法先经 ``ipaddress`` 规整）。

    命中上下文（``AccessFlowPolicy`` + ``AccessFlowHit``）：

    - ``AccessFlowPolicy`` 按 ``(device_id, policy_pk)`` 去重保存策略上下文快照；
      ``AccessFlowHit`` 是流与策略快照的 M2M 关系，``(flow, policy)`` 唯一。
    - 旧版本的 ``contexts`` / ``device_ids`` / ``policy_ids`` 三个 JSON 列 2026-12 拆成
      这两张表：清理变成按设备/策略的索引删除，不再扫 JSON 做集合 diff。
      不继承 ``ConfigBase``：它是跨设备聚合行，没有归属设备（基类的 device 非空）。
      由 ``purge_configs`` 显式纳入清理（跨域运维工具，见其模块注释）。
    """

    #: 与 assets.Service.protocol 同一套取值（那边是权威；tests/analysis/test_policy_expand.py
    #: 有对账测试防两边漂移）。不直接 import Service 是因为 analysis.models 加载时 assets
    #: 尚未就绪（INSTALLED_APPS 顺序），choices 只是展示层数据，重复声明最省事。
    PROTOCOL_CHOICES = (
        ("tcp", "TCP"),
        ("udp", "UDP"),
        ("tcp-udp", "TCP/UDP"),
        ("icmp", "ICMP"),
        ("any", "ANY"),
    )

    #: 与 assets.Policy.action 同一套取值（那边归一后落库；同样不 import——理由同
    #: PROTOCOL_CHOICES）。进唯一键，所以不带 blank/default：写入侧必须给值。
    ACTION_CHOICES = (
        ("allow", "放行"),
        ("deny", "拒绝"),
    )

    src_ip = models.GenericIPAddressField(protocol="both", verbose_name="源地址")
    src_prefix = models.PositiveSmallIntegerField(verbose_name="源前缀长度")
    # range_end 存 CharField 而不是 GenericIPAddressField：后者 blank=True 时 Django
    # 强制走 NULL 存储（系统检查 E150），而 NULL 不参与唯一约束，「非范围」的语义
    # 一旦是 NULL，重复行就从这里漏进来了。文本值同样经 ipaddress 归一化，格式可控。
    src_range_end = models.CharField(max_length=45, blank=True, default="", verbose_name="源结束地址")
    dst_ip = models.GenericIPAddressField(protocol="both", verbose_name="目的地址")
    dst_prefix = models.PositiveSmallIntegerField(verbose_name="目的前缀长度")
    dst_range_end = models.CharField(max_length=45, blank=True, default="", verbose_name="目的结束地址")
    protocol = models.CharField(max_length=10, choices=PROTOCOL_CHOICES, verbose_name="协议")
    port = models.CharField(max_length=15, blank=True, default="", verbose_name="起始端口")
    port2 = models.CharField(max_length=15, blank=True, default="", verbose_name="结束端口")
    # 占位流的解析依据是服务名（内置服务 / 服务组等无定义段的引用）；空串=非占位，
    # 进唯一约束（空串是值，与 range_end 同哲学——NULL 不参与约束会漏重复行）
    service_name = models.CharField(max_length=255, blank=True, default="", verbose_name="占位服务名")
    action = models.CharField(max_length=10, choices=ACTION_CHOICES, verbose_name="动作")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    # 关系重建不再刷新（原排序依据改用 created_at；字段保留为行保存时间）
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "访问流"
        verbose_name_plural = verbose_name
        constraints = (
            models.UniqueConstraint(
                fields=[
                    "src_ip",
                    "src_prefix",
                    "src_range_end",
                    "dst_ip",
                    "dst_prefix",
                    "dst_range_end",
                    "protocol",
                    "port",
                    "port2",
                    "service_name",
                    "action",
                ],
                name="uni_accessflow_action_key",
            ),
        )
        ordering = ("-created_at", "-pk")

    def __str__(self):
        return f"{self.src_ip}/{self.src_prefix} -> {self.dst_ip}/{self.dst_prefix} {self._service_label()}"

    def _service_label(self) -> str:
        # 占位流以服务名为解析依据，直接展示名字（协议位固定 any 无信息量）
        if self.service_name:
            return self.service_name
        if self.port:
            label = f"{self.protocol}/{self.port}" + (f"-{self.port2}" if self.port2 else "")
        else:
            label = self.protocol
        return label


class AccessFlowPolicy(models.Model):
    """访问流的策略上下文快照：一条策略只存一份，被它命中的多条流共享。

    旧版本把 context 随每个命中副本反复写进 ``AccessFlow.contexts``；拆出本表后，
    JSON 快照按 ``(device_id, policy_pk)`` 去重，命中关系表只存两个外键。
    内容与旧 contexts 值一致（hostname / policy_id / name / action / order / enabled）。
    """

    device_id = models.PositiveBigIntegerField(verbose_name="设备ID")
    policy_pk = models.PositiveBigIntegerField(verbose_name="策略主键")
    context = models.JSONField(default=dict, verbose_name="策略上下文快照")

    class Meta:
        verbose_name = "访问流策略上下文"
        verbose_name_plural = verbose_name
        constraints = (
            models.UniqueConstraint(
                fields=("device_id", "policy_pk"),
                name="uni_accessflow_policy",
            ),
        )
        indexes = (models.Index(fields=["policy_pk"], name="idx_accessflow_policy_pk"),)

    def __str__(self):
        return f"{self.device_id}:{self.policy_pk}"


class AccessFlowHit(models.Model):
    """访问流 → 策略上下文的 M2M 关系（一条流被哪些设备的哪些策略命中）。

    关系行只有两个外键；清理退化为按策略归属设备的索引删除，不再扫 JSON 做 diff。
    API 的 ``contexts`` / ``device_ids`` / ``policy_ids`` 由本表 join 策略上下文组装。
    """

    # 不建外键默认索引：下面 (flow, policy) 唯一约束的前缀已覆盖 flow_id 查询
    flow = models.ForeignKey(AccessFlow, on_delete=models.CASCADE, related_name="hits", db_index=False, verbose_name="访问流")
    policy = models.ForeignKey(AccessFlowPolicy, on_delete=models.CASCADE, related_name="flow_hits", verbose_name="策略上下文")

    class Meta:
        verbose_name = "访问流命中关系"
        verbose_name_plural = verbose_name
        constraints = (
            models.UniqueConstraint(
                fields=("flow", "policy"),
                name="uni_accessflow_hit",
            ),
        )

    def __str__(self):
        return f"{self.flow_id}: {self.policy}"
