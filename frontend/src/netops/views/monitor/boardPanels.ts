import type { GrafanaPanelConfig } from '@/types'

/** 监控大盘面板清单：新增面板在数组里加一条即可（panelId 对应 Grafana 面板 ID） */
export const GRAFANA_PANELS: GrafanaPanelConfig[] = [
  { panelId: 'panel-1', title: 'CPU 使用率趋势' },
  { panelId: 'panel-2', title: '资源仪表盘' },
]
