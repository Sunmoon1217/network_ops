import { computed } from 'vue'
import { useThemeStore } from '@netops/stores/theme'
import { buildGrafanaUrl } from '@/utils/grafana'

/** 构建 Grafana 单面板嵌入地址，主题跟随全局亮暗模式切换 */
export function useGrafanaPanelUrl(panelId: string) {
  const themeStore = useThemeStore()
  return computed(() => buildGrafanaUrl(panelId, themeStore.isDark))
}
