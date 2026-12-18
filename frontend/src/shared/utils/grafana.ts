// Grafana 嵌入地址拼接（数据可视化页用；地址来自实例配置，无本文件默认值）
const ORG_ID = 1
const TIMEZONE = 'browser'

/** 嵌入面板的时间范围：Grafana 相对时间（now-1h）或 epoch 毫秒 */
export interface GrafanaTimeRange {
  from: string
  to: string
}

/** 公共参数：org / 时区 / 主题，可附时间范围 */
const baseParams = (isDark: boolean, time?: GrafanaTimeRange | null): URLSearchParams => {
  const search = new URLSearchParams({
    orgId: String(ORG_ID),
    timezone: TIMEZONE,
    theme: isDark ? 'dark' : 'light',
  })
  if (time) {
    search.append('from', time.from)
    search.append('to', time.to)
  }
  return search
}

/** 单面板嵌入地址（d-solo + hideLogo），base 用实例配置的浏览器可达地址 */
export const buildGrafanaPanelUrl = (opts: {
  baseUrl: string
  dashboardUid: string
  panelId: string
  isDark: boolean
  time?: GrafanaTimeRange | null
}): string => {
  const search = baseParams(opts.isDark, opts.time)
  search.append('panelId', opts.panelId)
  search.append('hideLogo', 'true')
  const base = opts.baseUrl.replace(/\/+$/, '')
  return `${base}/d-solo/${opts.dashboardUid}?${search.toString()}`
}

/** 整版 dashboard 地址（kiosk 模式，用于新窗口打开） */
export const buildGrafanaDashboardUrl = (opts: { baseUrl: string; dashboardUid: string; isDark: boolean }): string => {
  const search = baseParams(opts.isDark)
  search.append('kiosk', '')
  const base = opts.baseUrl.replace(/\/+$/, '')
  return `${base}/d/${opts.dashboardUid}?${search.toString()}`
}
