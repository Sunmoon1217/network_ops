// Grafana 嵌入地址拼接；默认实例（巡检页用）可用构建时环境变量 VITE_GRAFANA_BASE 覆盖
const DEFAULT_GRAFANA_BASE = import.meta.env.VITE_GRAFANA_BASE || 'http://localhost:3000'
const LEGACY_DASHBOARD_UID = 'ad86r9v'
const LEGACY_DASHBOARD_SLUG = 'zabbix-server-cpue4bdbf-e794a8-e78e87'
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

/** 巡检页的固定面板地址（默认 Grafana 实例 + 内置 dashboard） */
export const buildGrafanaUrl = (panelId: string, isDark: boolean): string =>
  buildGrafanaPanelUrl({
    baseUrl: DEFAULT_GRAFANA_BASE,
    dashboardUid: `${LEGACY_DASHBOARD_UID}/${LEGACY_DASHBOARD_SLUG}`,
    panelId,
    isDark,
  })
