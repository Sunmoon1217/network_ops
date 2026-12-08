<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import { getGrafanaDashboards, getGrafanaInstances, getGrafanaPanels } from '@/api/grafana'
import { getPreferences, savePreference } from '@/api/preferences'
import { useThemeStore } from '@netops/stores/theme'
import { buildGrafanaDashboardUrl, buildGrafanaPanelUrl } from '@/utils/grafana'

import type { GrafanaTimeRange } from '@/utils/grafana'
import type { GrafanaBoardTab, GrafanaDashboardOption, GrafanaInstanceOption, GrafanaPanelOption } from '@/types'

/** 标签页配置的偏好键（按用户存 /api/me/preferences/） */
const PREF_KEY = 'grafana_board_tabs'

const themeStore = useThemeStore()

const tabs = ref<GrafanaBoardTab[]>([])
const activeTab = ref('')
const loaded = ref(false)
const instances = ref<GrafanaInstanceOption[]>([])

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

// ---------- 面板渲染：实例地址缺失时保留结构只给提示 ----------
const baseByInstance = computed(() => new Map(instances.value.map((i) => [i.instance, i.base_url])))
const panelViews = computed(() =>
  tabs.value.map((tab) => {
    const baseUrl = baseByInstance.value.get(tab.instance)
    return {
      tab,
      missing: !baseUrl,
      url: baseUrl
        ? buildGrafanaPanelUrl({ baseUrl, dashboardUid: tab.dashboardUid, panelId: tab.panelId, isDark: themeStore.isDark, time: timeRange.value })
        : '',
    }
  })
)
const activeView = computed(() => panelViews.value.find((v) => v.tab.id === activeTab.value) ?? null)

const openDashboard = () => {
  const view = activeView.value
  if (!view || view.missing) return
  window.open(
    buildGrafanaDashboardUrl({ baseUrl: baseByInstance.value.get(view.tab.instance)!, dashboardUid: view.tab.dashboardUid, isDark: themeStore.isDark }),
    '_blank',
    'noopener'
  )
}

// ---------- 偏好读写 ----------
const persist = () => {
  savePreference({ key: PREF_KEY, value: tabs.value }).catch(() => ElMessage.error('标签页配置保存失败'))
}

const loadAll = async () => {
  const [prefs] = await Promise.all([getPreferences().catch(() => ({}) as Record<string, unknown>), getGrafanaInstances().then((r) => (instances.value = r)).catch(() => ElMessage.error('Grafana 实例列表拉取失败'))])
  const raw = (prefs as Record<string, unknown>)[PREF_KEY]
  if (Array.isArray(raw)) {
    tabs.value = (raw as GrafanaBoardTab[]).filter((t) => t && t.id && t.instance && t.dashboardUid && t.panelId)
  }
  loaded.value = true
  activeTab.value = tabs.value[0]?.id ?? ''
}

onMounted(loadAll)

// ---------- 标签页管理 ----------
const removeTab = (name: string | number) => {
  tabs.value = tabs.value.filter((t) => t.id !== name)
  if (activeTab.value === name) activeTab.value = tabs.value[tabs.value.length - 1]?.id ?? ''
  persist()
}

// ---------- 编辑器：实例 → dashboard → panel 三级联动，选项经后端实时拉取 ----------
const editorVisible = ref(false)
const editingId = ref<string | null>(null)
const form = reactive({ title: '', instance: '', dashboardUid: '', panelId: '', height: 300 })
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

const openEditor = async (tab?: GrafanaBoardTab | null) => {
  editingId.value = tab?.id ?? null
  form.title = tab?.title ?? ''
  form.instance = tab?.instance ?? ''
  form.dashboardUid = tab?.dashboardUid ?? ''
  form.panelId = tab?.panelId ?? ''
  form.height = tab?.height ?? 300
  dashboards.value = []
  panels.value = []
  editorVisible.value = true
  if (form.instance) {
    await loadDashboards()
    if (form.dashboardUid) await loadPanels()
  }
}

const saveTab = () => {
  if (!form.title.trim() || !form.instance || !form.dashboardUid || !form.panelId) {
    ElMessage.warning('请填写标题并依次选择实例 / Dashboard / 面板')
    return
  }
  if (editingId.value) {
    const target = tabs.value.find((t) => t.id === editingId.value)
    if (target) Object.assign(target, { ...form, title: form.title.trim() })
  } else {
    const tab: GrafanaBoardTab = { id: crypto.randomUUID(), ...form, title: form.title.trim() }
    tabs.value.push(tab)
    activeTab.value = tab.id
  }
  persist()
  editorVisible.value = false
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
          <el-button :disabled="!activeView || activeView.missing" @click="openDashboard">在 Grafana 中打开</el-button>
          <el-button type="primary" :disabled="!activeView" @click="openEditor(activeView?.tab)">编辑标签页</el-button>
        </div>
      </div>

      <el-empty v-if="loaded && !tabs.length" description="还没有标签页，添加一个 Grafana 面板开始使用">
        <el-button type="primary" @click="openEditor()">新建标签页</el-button>
      </el-empty>

      <el-tabs v-else v-model="activeTab" type="card" editable @tab-add="openEditor()" @tab-remove="removeTab">
        <el-tab-pane v-for="view in panelViews" :key="view.tab.id" :name="view.tab.id" :label="view.tab.title">
          <div class="panel-card">
            <div v-if="view.missing" class="panel-missing">实例 {{ view.tab.instance }} 不存在或未启用，请在「外部连接配置」里检查</div>
            <iframe
              v-else
              :src="view.url"
              :title="view.tab.title"
              class="panel-frame"
              :style="{ height: `${view.tab.height ?? 300}px` }"
              loading="lazy"
            />
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <el-dialog v-model="editorVisible" :title="editingId ? '编辑标签页' : '新建标签页'" width="520px">
      <el-form label-width="100px">
        <el-form-item label="标题" required>
          <el-input v-model="form.title" placeholder="标签页显示名" maxlength="32" />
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
        <el-form-item label="高度（px）">
          <el-input-number v-model="form.height" :min="150" :max="1000" :step="50" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" @click="saveTab">保存</el-button>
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

.panel-card {
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 12px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.panel-frame { width: 100%; border: 0; }
.panel-missing { padding: 24px 0; text-align: center; font-size: 13px; color: var(--el-text-color-secondary); }
</style>
