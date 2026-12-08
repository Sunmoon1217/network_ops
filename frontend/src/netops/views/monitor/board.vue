<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import { getGrafanaDashboards, getGrafanaInstances, getGrafanaPanels } from '@/api/grafana'
import { getPreferences, savePreference } from '@/api/preferences'
import { useThemeStore } from '@netops/stores/theme'
import { buildGrafanaDashboardUrl, buildGrafanaPanelUrl } from '@/utils/grafana'

import type { GrafanaTimeRange } from '@/utils/grafana'
import type { GrafanaBoardChart, GrafanaBoardTab, GrafanaDashboardOption, GrafanaInstanceOption, GrafanaPanelOption } from '@/types'

/** 标签页配置的偏好键（按用户存 /api/me/preferences/） */
const PREF_KEY = 'grafana_board_tabs'

const themeStore = useThemeStore()

const tabs = ref<GrafanaBoardTab[]>([])
const activeTab = ref('')
const loaded = ref(false)
const instances = ref<GrafanaInstanceOption[]>([])
/** 编辑模式：卡片编辑/删除、添加图表、标签页增删改名只在编辑模式可用 */
const editMode = ref(false)

const CHART_SIZES: GrafanaBoardChart['size'][] = ['full', 'half', 'third']

/** 旧格式（标签页本身即单图表）归一为 charts 数组 */
const normalizeTabs = (raw: unknown): GrafanaBoardTab[] => {
  if (!Array.isArray(raw)) return []
  return (raw as (GrafanaBoardTab & Partial<GrafanaBoardChart>)[])
    .filter((t) => t && t.id && t.title)
    .map((t) => {
      if (Array.isArray(t.charts)) {
        return {
          id: t.id,
          title: t.title,
          charts: t.charts
            .filter((c) => c && c.instance && c.dashboardUid && c.panelId)
            .map((c) => ({ ...c, size: CHART_SIZES.includes(c.size) ? c.size : 'half' })),
        }
      }
      const legacy = t as GrafanaBoardTab & Partial<GrafanaBoardChart>
      const chart: GrafanaBoardChart | null =
        legacy.instance && legacy.dashboardUid && legacy.panelId
          ? { id: crypto.randomUUID(), instance: legacy.instance, dashboardUid: legacy.dashboardUid, panelId: legacy.panelId }
          : null
      return { id: t.id, title: t.title, charts: chart ? [chart] : [] }
    })
}

// ---------- 时间范围：Grafana 相对时间预设 + 自定义绝对范围（epoch 毫秒） ----------
const TIME_PRESETS = [
  { value: 'now-30m', label: '近 30 分钟' },
  { value: 'now-1h', label: '近 1 小时' },
  { value: 'now-6h', label: '近 6 小时' },
  { value: 'now-12h', label: '近 12 小时' },
  { value: 'now-24h', label: '近 24 小时' },
  { value: 'now-2d', label: '近 2 天' },
  { value: 'now-7d', label: '近 7 天' },
  { value: 'custom', label: '自定义' },
]
const timeMode = ref('now-24h')
const customRange = ref<[string, string] | null>(null)

const timeRange = computed<GrafanaTimeRange | null>(() => {
  if (timeMode.value === 'custom') {
    return customRange.value ? { from: customRange.value[0], to: customRange.value[1] } : null
  }
  return { from: timeMode.value, to: 'now' }
})

// ---------- 图表渲染：实例地址缺失时保留卡片只给提示 ----------
const baseByInstance = computed(() => new Map(instances.value.map((i) => [i.instance, i.base_url])))

const buildChartUrl = (chart: GrafanaBoardChart) => {
  const baseUrl = baseByInstance.value.get(chart.instance)
  if (!baseUrl) return ''
  return buildGrafanaPanelUrl({ baseUrl, dashboardUid: chart.dashboardUid, panelId: chart.panelId, isDark: themeStore.isDark, time: timeRange.value })
}

const activeTabObj = computed(() => tabs.value.find((t) => t.id === activeTab.value) ?? null)

const openDashboard = () => {
  const first = activeTabObj.value?.charts[0]
  if (!first) return
  const baseUrl = baseByInstance.value.get(first.instance)
  if (!baseUrl) return
  window.open(buildGrafanaDashboardUrl({ baseUrl, dashboardUid: first.dashboardUid, isDark: themeStore.isDark }), '_blank', 'noopener')
}

// ---------- 偏好读写 ----------
const persist = () => {
  savePreference({ key: PREF_KEY, value: tabs.value }).catch(() => ElMessage.error('标签页配置保存失败'))
}

const loadAll = async () => {
  const [prefs] = await Promise.all([
    getPreferences().catch(() => ({}) as Record<string, unknown>),
    getGrafanaInstances()
      .then((r) => (instances.value = r))
      .catch(() => ElMessage.error('Grafana 实例列表拉取失败')),
  ])
  tabs.value = normalizeTabs((prefs as Record<string, unknown>)[PREF_KEY])
  loaded.value = true
  activeTab.value = tabs.value[0]?.id ?? ''
}

onMounted(loadAll)

// ---------- 标签页管理：新建 / 重命名 / 关闭 ----------
const addTab = async () => {
  const { value } = await ElMessageBox.prompt('标签页名称', '新建标签页', {
    inputPattern: /\S/,
    inputErrorMessage: '名称不能为空',
  }).catch(() => ({ value: '' }))
  if (!value) return
  const tab: GrafanaBoardTab = { id: crypto.randomUUID(), title: value.trim(), charts: [] }
  tabs.value.push(tab)
  activeTab.value = tab.id
  persist()
}

const renameTab = async () => {
  const tab = activeTabObj.value
  if (!tab) return
  const { value } = await ElMessageBox.prompt('标签页名称', '重命名标签页', {
    inputValue: tab.title,
    inputPattern: /\S/,
    inputErrorMessage: '名称不能为空',
  }).catch(() => ({ value: '' }))
  if (!value) return
  tab.title = value.trim()
  persist()
}

const removeTab = async (name: string | number) => {
  const tab = tabs.value.find((t) => t.id === name)
  if (!tab) return
  const confirmed = await ElMessageBox.confirm(`确定删除标签页「${tab.title}」及其下 ${tab.charts.length} 个图表？`, '删除标签页', { type: 'warning' }).then(() => true).catch(() => false)
  if (!confirmed) return
  tabs.value = tabs.value.filter((t) => t.id !== name)
  if (activeTab.value === name) activeTab.value = tabs.value[tabs.value.length - 1]?.id ?? ''
  persist()
}

// ---------- 图表编辑器：实例 → dashboard → panel 三级联动，选项经后端实时拉取 ----------
const editorVisible = ref(false)
const editingId = ref<string | null>(null)
const form = reactive({ title: '', instance: '', dashboardUid: '', panelId: '', size: 'half' as GrafanaBoardChart['size'], height: 300 })
const dashboards = ref<GrafanaDashboardOption[]>([])
const panels = ref<GrafanaPanelOption[]>([])
const dashLoading = ref(false)
const panelLoading = ref(false)

const loadDashboards = async () => {
  dashLoading.value = true
  try {
    dashboards.value = await getGrafanaDashboards(form.instance)
  } catch {
    dashboards.value = []
    ElMessage.error('Dashboard 列表拉取失败')
  } finally {
    dashLoading.value = false
  }
}

const loadPanels = async () => {
  panelLoading.value = true
  try {
    panels.value = await getGrafanaPanels(form.instance, form.dashboardUid)
  } catch {
    panels.value = []
    ElMessage.error('面板列表拉取失败')
  } finally {
    panelLoading.value = false
  }
}

const onInstanceChange = () => {
  form.dashboardUid = ''
  form.panelId = ''
  dashboards.value = []
  panels.value = []
  if (form.instance) void loadDashboards()
}

const onDashboardChange = () => {
  form.panelId = ''
  panels.value = []
  if (form.dashboardUid) void loadPanels()
}

const openChartEditor = async (chart?: GrafanaBoardChart | null) => {
  if (!activeTabObj.value) {
    ElMessage.warning('请先新建标签页')
    return
  }
  editingId.value = chart?.id ?? null
  form.title = chart?.title ?? ''
  form.instance = chart?.instance ?? ''
  form.dashboardUid = chart?.dashboardUid ?? ''
  form.panelId = chart?.panelId ?? ''
  form.size = chart?.size ?? 'half'
  form.height = chart?.height ?? 300
  dashboards.value = []
  panels.value = []
  editorVisible.value = true
  if (form.instance) {
    await loadDashboards()
    if (form.dashboardUid) await loadPanels()
  }
}

const saveChart = () => {
  const tab = activeTabObj.value
  if (!tab) return
  if (!form.instance || !form.dashboardUid || !form.panelId) {
    ElMessage.warning('请依次选择实例 / Dashboard / 面板')
    return
  }
  const panelTitle = panels.value.find((p) => String(p.id) === form.panelId)?.title
  const title = form.title.trim() || panelTitle || `面板 ${form.panelId}`
  if (editingId.value) {
    const target = tab.charts.find((c) => c.id === editingId.value)
    if (target) Object.assign(target, { instance: form.instance, dashboardUid: form.dashboardUid, panelId: form.panelId, title, size: form.size, height: form.height })
  } else {
    tab.charts.push({ id: crypto.randomUUID(), instance: form.instance, dashboardUid: form.dashboardUid, panelId: form.panelId, title, size: form.size, height: form.height })
  }
  persist()
  editorVisible.value = false
}

const removeChart = async (chartId: string) => {
  const tab = activeTabObj.value
  if (!tab) return
  const confirmed = await ElMessageBox.confirm('确定删除该图表？', '删除图表', { type: 'warning' }).then(() => true).catch(() => false)
  if (!confirmed) return
  tab.charts = tab.charts.filter((c) => c.id !== chartId)
  persist()
}
</script>

<template>
  <PageLayout title="数据可视化">
    <div class="board">
      <div class="board-head">
        <div class="board-time">
          <span class="head-label">时间范围</span>
          <el-select v-model="timeMode" class="time-select">
            <el-option v-for="p in TIME_PRESETS" :key="p.value" :value="p.value" :label="p.label" />
          </el-select>
          <el-date-picker
            v-if="timeMode === 'custom'"
            v-model="customRange"
            type="datetimerange"
            value-format="x"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
          />
        </div>
        <div class="board-actions">
          <el-button :disabled="!activeTabObj?.charts.length" @click="openDashboard">在 Grafana 中打开</el-button>
          <el-button :type="editMode ? 'warning' : 'primary'" @click="editMode = !editMode">{{ editMode ? '完成编辑' : '编辑模式' }}</el-button>
          <template v-if="editMode">
            <el-button :disabled="!activeTabObj" @click="renameTab">重命名标签页</el-button>
            <el-button type="primary" :disabled="!activeTabObj" @click="openChartEditor()">添加图表</el-button>
          </template>
        </div>
      </div>

      <el-empty v-if="loaded && !tabs.length" description="还没有标签页，新建一个开始组织你的 Grafana 图表">
        <el-button type="primary" @click="addTab">新建标签页</el-button>
      </el-empty>

      <el-tabs v-else v-model="activeTab" type="card" :editable="editMode" @tab-add="addTab" @tab-remove="removeTab">
        <el-tab-pane v-for="tab in tabs" :key="tab.id" :name="tab.id" :label="tab.title">
          <el-empty v-if="!tab.charts.length" description="本标签页还没有图表">
            <el-button v-if="editMode" type="primary" @click="openChartEditor()">添加图表</el-button>
          </el-empty>
          <div v-else class="chart-grid" :class="{ editing: editMode }">
            <div v-for="chart in tab.charts" :key="chart.id" class="chart-card" :class="`size-${chart.size ?? 'half'}`">
              <div class="chart-head">
                <span class="chart-title" :title="chart.title">{{ chart.title }}</span>
                <span v-if="editMode" class="chart-tools">
                  <el-button link type="primary" @click="openChartEditor(chart)">编辑</el-button>
                  <el-button link type="danger" @click="removeChart(chart.id)">删除</el-button>
                </span>
              </div>
              <div v-if="!baseByInstance.get(chart.instance)" class="chart-missing">实例 {{ chart.instance }} 不存在或未启用，请在「外部连接配置」里检查</div>
              <iframe
                v-else
                :src="buildChartUrl(chart)"
                :title="chart.title"
                class="chart-frame"
                :style="{ height: `${chart.height ?? 300}px` }"
                loading="lazy"
              />
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <el-dialog v-model="editorVisible" :title="editingId ? '编辑图表' : '添加图表'" width="520px">
      <el-form label-width="100px">
        <el-form-item label="图表标题">
          <el-input v-model="form.title" placeholder="留空则用 Grafana 面板名" maxlength="32" />
        </el-form-item>
        <el-form-item label="Grafana 实例" required>
          <el-select v-model="form.instance" placeholder="选择实例" @change="onInstanceChange">
            <el-option v-for="i in instances" :key="i.instance" :value="i.instance" :label="i.instance" />
          </el-select>
        </el-form-item>
        <el-form-item label="Dashboard" required>
          <el-select v-model="form.dashboardUid" :loading="dashLoading" placeholder="先选实例" @change="onDashboardChange">
            <el-option v-for="d in dashboards" :key="d.uid" :value="d.uid" :label="d.title" />
          </el-select>
        </el-form-item>
        <el-form-item label="面板" required>
          <el-select v-model="form.panelId" :loading="panelLoading" placeholder="先选 Dashboard">
            <el-option v-for="p in panels" :key="p.id" :value="String(p.id)" :label="`${p.title}（${p.type}）`" />
          </el-select>
        </el-form-item>
        <el-form-item label="尺寸">
          <el-radio-group v-model="form.size">
            <el-radio-button value="full">整行 1/1</el-radio-button>
            <el-radio-button value="half">半行 1/2</el-radio-button>
            <el-radio-button value="third">三分之一 1/3</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="高度（px）">
          <el-input-number v-model="form.height" :min="150" :max="1000" :step="50" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" @click="saveChart">保存</el-button>
      </template>
    </el-dialog>
  </PageLayout>
</template>

<style scoped>
.board { display: flex; flex-direction: column; gap: 14px; }
.board-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.board-time { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.head-label { font-size: 12px; color: var(--el-text-color-secondary); }
.time-select { width: 120px; }

.chart-grid { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 14px; }
.chart-card {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.chart-grid.editing .chart-card { border-style: dashed; border-color: var(--el-color-primary-light-5); }
.size-full { grid-column: span 6; }
.size-half { grid-column: span 3; }
.size-third { grid-column: span 2; }
.chart-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.chart-title { font-size: 14px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.chart-tools { flex-shrink: 0; }
.chart-frame { width: 100%; border: 0; }
.chart-missing { padding: 24px 0; text-align: center; font-size: 13px; color: var(--el-text-color-secondary); }

@media (max-width: 960px) {
  .chart-card { grid-column: 1 / -1; }
}
</style>
