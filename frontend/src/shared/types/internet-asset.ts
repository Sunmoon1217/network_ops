/**
 * 软资产全字段大表的一行（后端 build_soft_rows 扁平化给出，一行 = 一条完整链路）。
 *
 * 字段是全量口径：CI 走域名资产列表接口；设备名 / is_active / mask / SNAT 等
 * 后端保留、页面不展示。地址与端口已合并成 `地址#端口`（*_target / final_target）。
 * l1 / l2 / l3 是 LTM 三级同构列（LLB / SLB / 三级级联），链路没到该级时为空值。
 */
export interface InternetAssetSoftRow {
    fqdn: string
    // 域名段
    wideip: string
    rtype: string
    wideip_lb_mode: string
    device_hostname: string
    wideip_is_active: boolean | null
    // GTM 池段
    pool_order: number | null
    pool_ratio: number | null
    pool_name: string
    pool_found: boolean | null
    pool_lb_mode: string
    pool_alternate_mode: string
    pool_fallback_mode: string
    pool_fallback_ip: string
    pool_ttl: number | null
    pool_monitors: string[]
    pool_is_active: boolean | null
    // GTM 成员段
    member_order: number | null
    member_ratio: number | null
    member_status: string
    member_monitor: string
    member_ref: string
    gtm_server: string
    gtm_datacenter: string
    gtm_server_monitor: string
    gtm_server_type: string
    gtm_vs_name: string
    gtm_vs_found: boolean
    gtm_ip: string
    gtm_port: string
    gtm_target: string
    gtm_vs_monitor: string
    gtm_vs_enabled: boolean | null
    // LTM 三级同构列
    l1_device_hostname: string
    l1_name: string
    l1_address: string
    l1_port: string
    l1_target: string
    l1_mask: string
    l1_protocol: string
    l1_status: string
    l1_source: string
    l1_snat_type: string
    l1_snat_pool: string
    l1_persist: string
    l1_profiles: string[]
    l1_rules: string[]
    l1_is_active: boolean | null
    l1_pool_name: string
    l1_pool_found: boolean | null
    l1_pool_mode: string
    l1_pool_monitors: string[]
    l1_member_name: string
    l1_member_address: string
    l1_member_port: string
    l1_member_target: string
    l1_matched: boolean
    l2_device_hostname: string
    l2_name: string
    l2_address: string
    l2_port: string
    l2_target: string
    l2_mask: string
    l2_protocol: string
    l2_status: string
    l2_source: string
    l2_snat_type: string
    l2_snat_pool: string
    l2_persist: string
    l2_profiles: string[]
    l2_rules: string[]
    l2_is_active: boolean | null
    l2_pool_name: string
    l2_pool_found: boolean | null
    l2_pool_mode: string
    l2_pool_monitors: string[]
    l2_member_name: string
    l2_member_address: string
    l2_member_port: string
    l2_member_target: string
    l2_matched: boolean
    l3_device_hostname: string
    l3_name: string
    l3_address: string
    l3_port: string
    l3_target: string
    l3_mask: string
    l3_protocol: string
    l3_status: string
    l3_source: string
    l3_snat_type: string
    l3_snat_pool: string
    l3_persist: string
    l3_profiles: string[]
    l3_rules: string[]
    l3_is_active: boolean | null
    l3_pool_name: string
    l3_pool_found: boolean | null
    l3_pool_mode: string
    l3_pool_monitors: string[]
    l3_member_name: string
    l3_member_address: string
    l3_member_port: string
    l3_member_target: string
    l3_matched: boolean
    // 终点段：final_type = server 真实服务器 / vs 无成员的 VS 终点 / gtm_vip 断链回退
    final_ip: string
    final_target: string
    final_type: string
    // 负责人段（owner_status = enabled/disabled，空 = 未登记）
    owner: string
    owner_hostname: string
    owner_status: string
    // 说明段
    note: string
    depth: number
}

/**
 * 互联网资产统计的一行（后端 analysis.services.internet_boundary 计算）：
 * 行粒度 = 公网VIP × 域名 × 内网LTM VIP；域名 / 内部SLB / 服务器列是 `地址#端口` 列表。
 * boundary_device 是后端保留的内部字段（排序 / 搜索用），页面不展示。
 */
export interface InternetBoundaryRow {
    /** 环境名（分组配置的键，如 生产 / 测试） */
    group: string
    /** 命中的边界设备主机名（逗号拼接，页面不展示） */
    boundary_device: string
    /** 域名列表（反查不到为空） */
    fqdns: string[]
    /** 域名VS端口列表（该域名对应 VIP 在域名资产里记录的端口，透明发布无端口可展示为空） */
    vip_vs_ports: string[]
    /** 公网地址端口（ip#port，透明发布保留 #0） */
    vip_target: string
    /** 内网LTM VIP（ip#port，空 = 公网VIP成员未命中负载资产） */
    inner_vip: string
    /** 内部SLB 列表（ip#port） */
    slb_targets: string[]
    /** 服务器地址端口列表（ip#port，私网地址或未命中资产的成员） */
    server_targets: string[]
    /** 外部地址端口列表（ip#port，地址非私网且不是另一个负载 VIP 的成员） */
    external_targets: string[]
}

/** 互联网资产统计列表接口响应：整表分页 + 上次计算时间 + 分组过滤器选项 */
export interface InternetBoundaryResponse {
    count: number
    next: string | null
    previous: string | null
    results: InternetBoundaryRow[]
    computed_at: string
    groups: string[]
}
