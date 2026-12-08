import api from './index'

import type { GrafanaDashboardOption, GrafanaInstanceOption, GrafanaPanelOption } from '@/types'

/** 启用的 Grafana 实例清单（数据可视化页选实例 + 拼 iframe 地址） */
export const getGrafanaInstances = () =>
  api.get<GrafanaInstanceOption[]>('/api/core/grafana/instances/').then((r) => r.data)

/** 实例下全部 dashboard（经后端实时调 Grafana API 拉取） */
export const getGrafanaDashboards = (instance: string) =>
  api.get<GrafanaDashboardOption[]>('/api/core/grafana/dashboards/', { params: { instance } }).then((r) => r.data)

/** dashboard 内全部面板（经后端实时调 Grafana API 拉取） */
export const getGrafanaPanels = (instance: string, dashboard: string) =>
  api.get<GrafanaPanelOption[]>('/api/core/grafana/panels/', { params: { instance, dashboard } }).then((r) => r.data)
