/**
 * 云平台资源（阿里云）的只读行结构。
 *
 * 两类来源、两个前缀：
 * - 云 SLB 配置行（/api/configs/aliyun-*）—— 实例 / 监听 / 协议参数 / 修饰对象 / 服务器组 / 后端
 * - 云资源缓存（/api/assets/aliyun-*）—— VPC / VSwitch / 路由表
 *
 * 全部只读：写入由后端 manage.py sync_aliyun_slb / sync_aliyun_vpc 负责。
 */

/** 云 SLB 实例（云侧的「设备」）；account 是采集来源账号（云/账号） */
export interface AliyunLoadBalancer {
  id: number
  account: string
  load_balancer_id: string
  load_balancer_name: string
  load_balancer_status: string
  business_status: string
  spec_type: string
  address_type: string
  region_id: string
  vpc_id: string
  vswitch_id: string
  network_type: string
  address: string
  address_ip_version: string
  internet_charge_type: string
  bandwidth: number | null
  resource_group_id: string
  createtime: string | null
  created_at: string
  updated_at: string
}

/** 监听身份：port + protocol 唯一 */
export interface AliyunLbListener {
  id: number
  load_balancer: number
  port: string
  protocol: string
  status: string
  backend_port: string
  server_group_id: string
  server_group_name: string
  description: string
  created_at: string
  updated_at: string
}

/** 监听协议参数（1:1 挂在监听上） */
export interface AliyunProtocol {
  id: number
  listener: number
  load_balancer_id: string
  protocol: string
  port: string
  scheduler: string
  health_check: Record<string, unknown>
  sticky_session: string
  sticky_session_type: string
  cookie: string
  cookie_timeout: number | null
  idle_timeout: number | null
  request_timeout: number | null
  established_timeout: number | null
  gzip: string
  x_forwarded_for: string
  enable_http2: string
  tls_cipher_policy_id: string
  certificate_id: string
  ca_certificate_id: string
  acl_id: string
  acl_type: string
  acl_status: string
  created_at: string
  updated_at: string
}

/** 修饰对象类型：访问控制列表 / 服务器证书（账号级清单） */
export type AliyunProfileType = 'acl' | 'server_certificate'

/** 账号级修饰对象（证书 / ACL，按 account+profile_id 唯一，可跨实例复用） */
export interface AliyunProfile {
  id: number
  account: string
  profile_id: string
  name: string
  profile_type: AliyunProfileType
  payload: Record<string, unknown>
  description: string
  created_at: string
  updated_at: string
}

/** 服务器组：普通（vserver）/ 主备（master_slave） */
export interface AliyunLbServerGroup {
  id: number
  load_balancer: number
  load_balancer_id: string
  server_group_id: string
  name: string
  group_type: 'vserver' | 'master_slave'
  backend_count: number
  created_at: string
  updated_at: string
}

/** 服务器组后端 */
export interface AliyunLbBackendServer {
  id: number
  server_group: number
  server_group_id: string
  server_id: string
  address: string
  port: string
  weight: number | null
  server_type: string
  is_backup: boolean
  /** 后端健康状态（运行态探测：normal / abnormal / unavailable，空=未采到） */
  health_status: string
  created_at: string
  updated_at: string
}

/** 转发规则：七层监听按域名 / 路径把请求转到指定服务器组（组名由服务器组列表关联） */
export interface AliyunLbRule {
  id: number
  load_balancer: number
  load_balancer_id: string
  rule_id: string
  rule_name: string
  listener_port: string
  listener_protocol: string
  domain: string
  url: string
  server_group_id: string
  created_at: string
  updated_at: string
}

/** 实例默认后端服务器组（没挂组的监听直接打这组成员） */
export interface AliyunLbDefaultBackend {
  id: number
  load_balancer: number
  load_balancer_id: string
  server_id: string
  address: string
  port: string
  weight: number | null
  server_type: string
  created_at: string
  updated_at: string
}

/** 路由条目（内嵌在路由表的 routes JSON 里，不单独立表） */
export interface AliyunRouteEntry {
  destination_cidr_block: string
  type: string
  next_hop_type: string
  next_hop_id: string
  next_hop_ip: string
  status: string
  description: string
}

/** 云 VPC 缓存 */
export interface AliyunVPC {
  id: number
  vpc_id: string
  vpc_name: string | null
  description: string | null
  cidr_block: string | null
  ipv6_cidr_block: string | null
  region_id: string | null
  status: string | null
  creation_time: string | null
  vswitch_ids: string[] | null
  router_table_ids: string[] | null
}

/** 云交换机缓存 */
export interface AliyunVSwitch {
  id: number
  vswitch_id: string
  vswitch_name: string | null
  vpc_id: string | null
  cidr_block: string | null
  zone_id: string | null
  available_ip_address_count: number | null
  status: string | null
  creation_time: string | null
}

/** 云路由表缓存（条目内嵌） */
export interface AliyunVRouterTable {
  id: number
  route_table_id: string
  route_table_name: string | null
  vrouter_id: string | null
  vpc_id: string | null
  route_table_type: string | null
  description: string | null
  resource_group_id: string | null
  creation_time: string | null
  routes: AliyunRouteEntry[] | null
  vswitch_ids: string[] | null
}
