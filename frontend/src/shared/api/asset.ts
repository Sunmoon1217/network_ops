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

/** 互联网资产分析（资产驱动）：按域名资产现算该 FQDN 的完整链路 */
export const getInternetAssetChain = (id: number) =>
  api.get(`/api/analysis/internet-analysis/domains/${id}/chain/`)

/** 互联网资产明细（软资产全字段大表）：一次解析全部链路，后端分页返回扁平行 */
export const getInternetAssetSoftRows = (params?: Record<string, any>) =>
  api.get('/api/analysis/internet-analysis-soft/', { params })
