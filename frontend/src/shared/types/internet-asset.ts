import type { DeviceOption } from './api'

/**
 * 设备下拉项（只列 GSLB 设备）；与任务下拉的 DeviceOption 字段不同故单独命名，
 * 公共的 id / hostname 由 extends 复用（新增 device_type 等 GSLB 专有字段）。
 */
export interface GslbDeviceOption extends DeviceOption {
    device_type: string
    device_type_display?: string
    security_zone_name?: string
}

/** 地址与端口的分隔符，与后端 `analysis.py` 的 TARGET_SEPARATOR 一致（IPv6 用 ":" 分不开） */
export const TARGET_SEPARATOR = '#'

/** 拼成「地址#端口」，端口缺失时只显示地址 */
export const formatTarget = (address: string, port: string): string =>
    address ? (port ? `${address}${TARGET_SEPARATOR}${port}` : address) : ''

/**
 * 表格的一行：一条从域名到最终后端的完整链路（后端 build_path_rows 扁平化给出）。
 *
 * 列固定为 GTM 四列 + LTM 两级（LLB / SLB）各 5 列 + 负责人 + 说明。
 * 注意 LTM 的两级并非数据库外键关系：GTM 虚拟服务器的 ip:port 命中某个
 * LTM 虚拟服务器即为 LLB，LLB 池成员的 address:port 再命中一个 LTM 虚拟服务器
 * 即为 SLB，任何一跳匹配不上对应列就留空。
 */
export interface InternetChainRow {
    wideip: string
    rtype: string
    gtm_ip: string
    gtm_port: string
    llb_address: string
    llb_port: string
    llb_rules: string
    llb_member_address: string
    llb_member_port: string
    slb_address: string
    slb_port: string
    slb_rules: string
    slb_member_address: string
    slb_member_port: string
    owner: string
    note: string
    final_ip: string
}

/** 域名链路接口响应：资产元信息 + 扁平化链路行 */
export interface InternetChainPayload {
    id: number
    fqdn: string
    rtypes: string[]
    devices: string[]
    wideip_count: number
    rows: InternetChainRow[]
}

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
