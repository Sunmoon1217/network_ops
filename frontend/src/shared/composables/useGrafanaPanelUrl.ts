import { computed } from 'vue'
import { useThemeStore } from '@netops/stores/theme'
import { buildGrafanaUrl } from '@/utils/grafana'

/** 构建巡检页的固定 Grafana 面板地址，主题跟随全局亮暗模式切换 */
export const useGrafanaPanelUrl = (panelId: string) => {
  const themeStore = useThemeStore()
  return computed(() => buildGrafanaUrl(panelId, themeStore.isDark))
}
