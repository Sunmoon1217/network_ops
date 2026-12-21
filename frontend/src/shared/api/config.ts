import api from './index'

// SLB
export const getLtmVirtualServers = (params?: Record<string, any>) =>
  api.get('/api/configs/ltm-virtual-servers/', { params })

export const getLtmPools = (params?: Record<string, any>) =>
  api.get('/api/configs/ltm-pools/', { params })

// GSLB
export const getGtmWideips = (params?: Record<string, any>) =>
  api.get('/api/configs/gtm-wideips/', { params })

export const getGtmPools = (params?: Record<string, any>) =>
  api.get('/api/configs/gtm-pools/', { params })

// 关联链聚合（analysis 域）：VS/WideIP 每行带出池与成员，供两页单表整链展示
export const getLtmChain = (params?: Record<string, any>) =>
  api.get('/api/analysis/lb-chain/slb/', { params })

export const getGtmChain = (params?: Record<string, any>) =>
  api.get('/api/analysis/lb-chain/gslb/', { params })

// 扁平宽表导出（xlsx 后端生成、前端只下载 Blob）：过滤/搜索参数与列表同语义，全量导出
export const exportLtmChain = (params?: Record<string, any>) =>
  api.get('/api/analysis/lb-chain/slb/export/', { params, responseType: 'blob' })

export const exportGtmChain = (params?: Record<string, any>) =>
  api.get('/api/analysis/lb-chain/gslb/export/', { params, responseType: 'blob' })

// GSLB 过滤下拉选项：记录类型 + 健康检查类型（三处 monitor 合集）
export const getGtmChainFacets = () => api.get('/api/analysis/lb-chain/gslb/facets/')

// GSLB 集群分析（analysis 域新前缀）：同集群多台设备的 GTM 配置逐层合并，device 逗号拼接
export const getGslbClusters = (params?: Record<string, any>) =>
  api.get('/api/analysis/gslb-clusters/', { params })

export const getGslbClusterFacets = () => api.get('/api/analysis/gslb-clusters/facets/')

export const exportGslbClusters = (params?: Record<string, any>) =>
  api.get('/api/analysis/gslb-clusters/export/', { params, responseType: 'blob' })

// Firewall
export const getPolicies = (params?: Record<string, any>) =>
  api.get('/api/configs/policies/', { params })

export const getNatRules = (params?: Record<string, any>) =>
  api.get('/api/configs/nat-rules/', { params })

export const getAddressBooks = (params?: Record<string, any>) =>
  api.get('/api/configs/address-books/', { params })

export const getServices = (params?: Record<string, any>) =>
  api.get('/api/configs/services/', { params })

// 云平台 SLB 配置行（只读，写入由后端 sync_aliyun_slb 负责）
export const getAliyunLoadBalancers = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-load-balancers/', { params })

export const getAliyunLbListeners = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-lb-listeners/', { params })

export const getAliyunProtocols = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-protocols/', { params })

export const getAliyunProfiles = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-profiles/', { params })

export const getAliyunLbServerGroups = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-lb-server-groups/', { params })

export const getAliyunLbBackendServers = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-lb-backend-servers/', { params })

export const getAliyunLbRules = (params?: Record<string, any>) =>
  api.get('/api/configs/aliyun-lb-rules/', { params })
