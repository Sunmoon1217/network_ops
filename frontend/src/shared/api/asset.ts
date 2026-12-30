import api from './index'

/** 软资产（T4）：只读接口，数据由后端 sync_soft_assets 归并产出。 */
export const getDomainAssets = (params?: Record<string, any>) =>
  api.get('/api/assets/domain-assets/', { params })

export const getDomainAsset = (id: number) =>
  api.get(`/api/assets/domain-assets/${id}/`)

export const getLoadBalancerServices = (params?: Record<string, any>) =>
  api.get('/api/assets/load-balancer-services/', { params })

export const getLoadBalancerService = (id: number) =>
  api.get(`/api/assets/load-balancer-services/${id}/`)

/** 云资源缓存（只读，写入由后端 sync_aliyun_vpc 负责） */
export const getAliyunVRouterTables = (params?: Record<string, any>) =>
  api.get('/api/assets/aliyun-route-tables/', { params })

export const getAliyunVPCs = (params?: Record<string, any>) =>
  api.get('/api/assets/aliyun-vpcs/', { params })

export const getAliyunVSwitches = (params?: Record<string, any>) =>
  api.get('/api/assets/aliyun-vswitches/', { params })

/** 软资产证据链（T4 详情展开）：按归一键反查配置行全参数，资产页展开时懒加载 */
export const getDomainAssetEvidence = (id: number) =>
  api.get(`/api/configs/domain-assets/${id}/evidence/`)

export const getLoadBalancerServiceEvidence = (id: number) =>
  api.get(`/api/configs/load-balancer-services/${id}/evidence/`)

/** 域名资产关联关系查询（软资产全字段大表）：读后端快照表分页返回扁平行 */
export const getInternetAssetSoftRows = (params?: Record<string, any>) =>
  // 读快照正常毫秒级；timeout 仅兜底快照重建滞后或大表导出的慢场景
  api.get('/api/analysis/internet-analysis-soft/', { params, timeout: 300000 })

/** 互联网资产统计：分组边界设备的负载 VIP 三级级联展开，后端整表 Redis 缓存 + 内存分页 */
export const getInternetBoundaryRows = (params?: Record<string, any>) =>
  // 无缓存时读请求触发现算（秒级到分钟级），timeout 兜底慢场景
  api.get('/api/analysis/internet-boundary/', { params, timeout: 300000 })

/** 互联网资产统计强制重算（统计按钮）：POST 重算整表并回写缓存后返回 */
export const recomputeInternetBoundary = (params?: Record<string, any>) =>
  api.post('/api/analysis/internet-boundary/', null, { params, timeout: 300000 })
