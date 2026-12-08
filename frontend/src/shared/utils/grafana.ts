// Grafana 独立部署的寻址信息；base 可用构建时环境变量 VITE_GRAFANA_BASE 覆盖
const GRAFANA_BASE = import.meta.env.VITE_GRAFANA_BASE || 'http://localhost:3000'
const DASHBOARD_UID = 'ad86r9v'
const DASHBOARD_SLUG = 'zabbix-server-cpue4bdbf-e794a8-e78e87'
const ORG_ID = 1
const TIMEZONE = 'browser'

/** 拼接嵌入 URL：baseUrl/dashboardId?panelId=xxx&k=v... */
function buildUrl(
  baseUrl: string,
  dashboardId: string,
  panelId: string,
  params: Record<string, string | number | boolean | undefined> = {}
): string {
  const search = new URLSearchParams({ panelId })
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined) search.append(k, String(v))
  })
  return `${baseUrl.replace(/\/+$/, '')}/${dashboardId}?${search.toString()}`
}

/** 构建单面板嵌入地址（d-solo），theme 跟随当前亮暗模式 */
export function buildGrafanaUrl(panelId: string, isDark: boolean): string {
  return buildUrl(`${GRAFANA_BASE}/d-solo`, `${DASHBOARD_UID}/${DASHBOARD_SLUG}`, panelId, {
    orgId: ORG_ID,
    timezone: TIMEZONE,
    theme: isDark ? 'dark' : 'light',
    hideLogo: true,
  })
}

/** 构建整版 dashboard 地址（kiosk 模式，用于新窗口打开） */
export function buildGrafanaDashboardUrl(isDark: boolean): string {
  const search = new URLSearchParams({
    orgId: String(ORG_ID),
    timezone: TIMEZONE,
    theme: isDark ? 'dark' : 'light',
    kiosk: '',
  })
  return `${GRAFANA_BASE.replace(/\/+$/, '')}/d/${DASHBOARD_UID}/${DASHBOARD_SLUG}?${search.toString()}`
}
