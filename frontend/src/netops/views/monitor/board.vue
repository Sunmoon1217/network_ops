<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import { useGrafanaDashboardUrl } from '@/composables/useGrafanaPanelUrl'
import { useThemeStore } from '@netops/stores/theme'
import { buildGrafanaUrl } from '@/utils/grafana'
import { GRAFANA_PANELS } from './boardPanels'

const themeStore = useThemeStore()
const dashboardUrl = useGrafanaDashboardUrl()

const panels = computed(() =>
  GRAFANA_PANELS.map((p) => ({ ...p, url: buildGrafanaUrl(p.panelId, themeStore.isDark) }))
)

const openDashboard = () => window.open(dashboardUrl.value, '_blank', 'noopener')
</script>

<template>
  <PageLayout title="监控大盘">
    <div class="board">
      <div class="board-head">
        <span class="board-hint">面板来自 Grafana（Zabbix 数据源），主题跟随亮暗模式自动切换。</span>
        <el-button @click="openDashboard">在 Grafana 中打开</el-button>
      </div>
      <div class="board-grid">
        <div v-for="panel in panels" :key="panel.panelId" class="board-card">
          <div class="board-title">{{ panel.title }}</div>
          <iframe
            :src="panel.url"
            :title="panel.title"
            class="board-frame"
            :style="{ height: `${panel.height ?? 300}px` }"
            loading="lazy"
          />
        </div>
      </div>
    </div>
  </PageLayout>
</template>

<style scoped>
.board { display: flex; flex-direction: column; gap: 14px; }
.board-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.board-hint { font-size: 12px; color: var(--el-text-color-secondary); }

.board-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.board-card {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.board-title { font-size: 15px; font-weight: 600; }
.board-frame { width: 100%; border: 0; }

@media (max-width: 960px) {
  .board-grid { grid-template-columns: 1fr; }
}
</style>
