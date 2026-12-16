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
