// Grafana 独立部署的固定寻址信息
const GRAFANA_BASE = 'http://localhost:3000'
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
