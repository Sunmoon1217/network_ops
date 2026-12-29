/** 软资产（T4）：由 GTM / LTM 配置行归并产出，接口只读。 */

/** 域名资产内外网取值 */
export type DomainScope = 'internal' | 'external'

/** 软资产环境取值：归并时按云账号资源集 / 设备安全区判定 */
export type AssetEnvironment = 'prod' | 'test'

/** 域名资产：一条 = fqdn + 记录类型 + 内外网（同一 FQDN 可拆多行）。 */
export interface DomainAsset {
  id: number
  ci_id: string
  name: string
  fqdn: string
  rtype: string
  scope: DomainScope
  environment: AssetEnvironment
  ttl: number | null
  lb_mode: string
  pools: string[]
  fallback_ips: string[]
  vips: string[]
  devices: string[]
  inconsistent: boolean
  conflict_fields: string[]
  created_at: string
  updated_at: string
}

/** 负载均衡服务资产：一个 `VIP#port` 一条。 */
export interface LoadBalancerServiceAsset {
  id: number
  ci_id: string
  name: string
  asset_key: string
  vip: string
  port: string
  protocol: string
  environment: AssetEnvironment
  pools: string[]
  members: string[]
  profiles: string[]
  rules: string[]
  devices: string[]
  status: string
  inconsistent: boolean
  conflict_fields: string[]
  created_at: string
  updated_at: string
}

// ---------- 证据链（T4 详情展开）：按归一键反查配置行全参数，接口只读 ----------

/** 域名证据：一台设备上 WideIP 的池条目（含 order / ratio） */
export interface DomainWideipPoolEntry {
  name: string
  order: number | null
  ratio: number | null
}

/** 域名证据：GTM 服务器（gtm server）参数 */
export interface DomainGtmServerInfo {
  name: string
  datacenter: string
  monitor: string
  server_type: string
}

/** 域名证据：成员解析到的 GTM 虚拟服务器及其所属服务器 */
export interface DomainVServerTarget {
  name: string
  ip_address: string
  port: string
  monitor: string
  enabled: boolean
  server: DomainGtmServerInfo
}

/** 域名证据：GTM 池成员（target 为解析到的虚拟服务器，未找到时为 null） */
export interface DomainPoolMember {
  server: string
  vserver: string
  status: string
  order: number | null
  ratio: number | null
  monitor: string
  target: DomainVServerTarget | null
}

/** 域名证据：一台设备上的 WideIP 与其引用的池（全部参数） */
export interface DomainEvidenceSource {
  device: string
  wideip: {
    name: string
    rtype: string
    lb_mode: string
    pools: DomainWideipPoolEntry[]
  }
  pools: {
    name: string
    found: boolean
    lb_mode: string
    alternate_mode: string
    fallback_mode: string
    fallback_ip: string
    ttl: number | null
    monitor: string[]
    members: DomainPoolMember[]
  }[]
}

/** 域名资产的 GTM 证据链响应（按资产维度 fqdn + 记录类型 + 内外网过滤） */
export interface DomainEvidence {
  fqdn: string
  rtype: string
  scope: string
  sources: DomainEvidenceSource[]
}

/** 负载均衡证据：一台设备上的虚拟服务器（全部参数） */
export interface LbVirtualServerInfo {
  name: string
  vs_address: string
  vs_port: string
  mask: string
  protocol: string
  status: string
  source: string
  snat_type: string
  pool: string
  snat_pool: string
  persist: string
  profiles: string[]
  rules: string[]
}

/** 负载均衡证据：LTM 池与成员 */
export interface LbPoolInfo {
  name: string
  mode: string
  monitors: string[]
  members: { name: string; address: string; port: string }[]
}

/** 负载均衡证据：一台设备上的虚拟服务器 + 关联池 */
export interface LbEvidenceSource {
  device: string
  virtual_server: LbVirtualServerInfo
  pool: LbPoolInfo | null
}

/** 负载均衡证据：云 SLB 监听段（实例 / 监听 / 服务器组 / 后端） */
export interface LbCloudListener {
  load_balancer: {
    load_balancer_id: string
    load_balancer_name: string
    load_balancer_status: string
    address: string
    address_type: string
    network_type: string
    region_id: string
    vpc_id: string
  }
  listener: {
    port: string
    protocol: string
    status: string
    backend_port: string
    server_group_id: string
    server_group_name: string
    description: string
  }
  server_group: { name: string; group_type: string } | null
  backends: {
    server_id: string
    address: string
    port: string
    weight: number | null
    server_type: string
    is_backup: boolean
  }[]
}

/** 负载均衡服务资产的 LTM 证据链响应 */
export interface LbServiceEvidence {
  asset_key: string
  vip: string
  port: string
  sources: LbEvidenceSource[]
  cloud: LbCloudListener[]
}
