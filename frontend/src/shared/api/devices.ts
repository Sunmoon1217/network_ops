import api from './index'

// 设备
export const getDevices = (params?: Record<string, any>) =>
  api.get('/api/assets/devices/', { params })

export const getDevice = (id: number) =>
  api.get(`/api/assets/devices/${id}/`)

// 设备配置（列表为轻量版不带 config_json，详情才返回全量解析结果）
export const getDeviceConfigs = (params?: Record<string, any>) =>
  api.get('/api/configs/device-configs/', { params })

export const getDeviceConfig = (id: number) =>
  api.get(`/api/configs/device-configs/${id}/`)

// 导入
export const importDevices = (file: File) => {
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/api/ingest/import-devices/', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000,
  })
}

// 导入模板（后端按 IMPORT_SHEETS 生成 xlsx，列头与导入实现同源；前端只把响应当 Blob 下载）
export const downloadImportTemplate = () =>
  api.get('/api/ingest/import-template/', { responseType: 'blob', timeout: 30000 })

// Git 配置
export const getGitConfigContent = (hostname: string, commitHash: string) =>
  api.get('/api/ingest/config-repo/content/', { params: { hostname, commit_hash: commitHash } })

export const getGitDiff = (hostname: string, oldHash: string, newHash: string) =>
  api.get('/api/ingest/config-repo/diff/', { params: { hostname, old_hash: oldHash, new_hash: newHash } })

export const getConfigHistory = (hostname: string, limit = 20) =>
  api.get('/api/ingest/config-repo/history/', { params: { hostname, limit } })

// DCIM
export const getDatacenters = (params?: Record<string, any>) =>
  api.get('/api/assets/datacenters/', { params })

export const getRooms = (params?: Record<string, any>) =>
  api.get('/api/assets/rooms/', { params })

export const getCabinets = (params?: Record<string, any>) =>
  api.get('/api/assets/cabinets/', { params })
