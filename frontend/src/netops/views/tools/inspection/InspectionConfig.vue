<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useAuthStore } from '@netops/stores/auth'
import {
  createInspectionTarget,
  deleteInspectionTarget,
  getInspectionConfig,
  getInspectionTargets,
  updateInspectionConfig,
  updateInspectionTarget,
} from '@/api/inspection'

import type { InspectionConfig } from '@/types'

const router = useRouter()
const authStore = useAuthStore()

// ———————————————————— 调度配置 ————————————————————
const configLoading = ref(false)
const saving = ref(false)
const config = ref<InspectionConfig | null>(null)
const scheduleTime = ref('06:00')
const windowStart = ref('00:00')
const windowEnd = ref('06:00')
const retentionDays = ref(365)
const pad = (value: number) => String(value).padStart(2, '0')

const loadConfig = async () => {
  configLoading.value = true
  try {
    const data = (await getInspectionConfig()).data
    config.value = data
    scheduleTime.value = `${pad(data.schedule_hour)}:${pad(data.schedule_minute)}`
    windowStart.value = data.window_start.slice(0, 5)
    windowEnd.value = data.window_end.slice(0, 5)
    retentionDays.value = data.retention_days
  } catch {
    ElMessage.error('加载巡检配置失败')
  } finally {
    configLoading.value = false
  }
}

const saveSchedule = async () => {
  if (windowStart.value >= windowEnd.value) {
    ElMessage.warning('巡检时间范围的结束必须晚于开始')
    return
  }
  const [hour, minute] = scheduleTime.value.split(':').map(Number)
  saving.value = true
  try {
    config.value = (
      await updateInspectionConfig({
        schedule_hour: hour,
        schedule_minute: minute,
        window_start: `${windowStart.value}:00`,
        window_end: `${windowEnd.value}:00`,
        retention_days: retentionDays.value ?? 365,
      })
    ).data
    ElMessage.success('巡检调度已保存')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.response?.data?.non_field_errors?.[0] || '保存失败')
  } finally {
    saving.value = false
  }
}

// ———————————————————— 巡检目标 ————————————————————
const targetSearch = ref('')
const targets = ref<any[]>([])
const targetLoading = ref(false)
const targetPage = ref(1)
const targetPageSize = ref(20)
const targetTotal = ref(0)

const loadTargets = async () => {
  targetLoading.value = true
  try {
    const params = { search: targetSearch.value || undefined, page: targetPage.value, page_size: targetPageSize.value }
    const response = await getInspectionTargets(params)
    targets.value = response.data.results
    targetTotal.value = response.data.count
  } catch {
    targets.value = []
    targetTotal.value = 0
  } finally {
    targetLoading.value = false
  }
}

let searchTimer: ReturnType<typeof setTimeout> | null = null
watch(targetSearch, () => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    targetPage.value = 1
    loadTargets()
  }, 300)
})
watch(targetPage, loadTargets)
watch(targetPageSize, () => {
  targetPage.value = 1
  loadTargets()
})
onUnmounted(() => {
  if (searchTimer) clearTimeout(searchTimer)
})

// 新增 / 编辑巡检目标
const targetDialog = ref(false)
const targetSubmitting = ref(false)
const targetFormRef = ref()
const editingTargetId = ref(0)
const targetForm = reactive({ topic: '', host_param: '', item_param: '', itemidsText: '', enabled: true })
const targetDialogTitle = computed(() => (editingTargetId.value ? '编辑巡检目标' : '新增巡检目标'))
const targetRules = {
  topic: [{ required: true, message: '请输入巡检主题', trigger: 'blur' }],
  host_param: [{ required: true, message: '请输入主机参数（Zabbix 主机名）', trigger: 'blur' }],
}

const openTargetCreate = () => {
  editingTargetId.value = 0
  targetForm.topic = ''
  targetForm.host_param = ''
  targetForm.item_param = ''
  targetForm.itemidsText = ''
  targetForm.enabled = true
  targetDialog.value = true
  nextTick(() => targetFormRef.value?.clearValidate())
}

const openTargetEdit = (row: any) => {
  editingTargetId.value = row.id
  targetForm.topic = row.topic
  targetForm.host_param = row.host_param
  targetForm.item_param = row.item_param ?? ''
  targetForm.itemidsText = (row.itemids ?? []).join(', ')
  targetForm.enabled = row.enabled
  targetDialog.value = true
  nextTick(() => targetFormRef.value?.clearValidate())
}

const submitTarget = async () => {
  try {
    await targetFormRef.value?.validate()
  } catch {
    return
  }
  targetSubmitting.value = true
  try {
    const payload = {
      topic: targetForm.topic.trim(),
      host_param: targetForm.host_param.trim(),
      item_param: targetForm.item_param.trim(),
      itemids: targetForm.itemidsText.split(/[\s,，]+/).filter(Boolean),
      enabled: targetForm.enabled,
    }
    if (editingTargetId.value) {
      await updateInspectionTarget(editingTargetId.value, payload)
    } else {
      await createInspectionTarget(payload)
    }
    ElMessage.success('已保存')
    targetDialog.value = false
    loadTargets()
  } catch (e: any) {
    const data = e?.response?.data
    ElMessage.error(data?.non_field_errors?.[0] || data?.detail || '保存失败')
  } finally {
    targetSubmitting.value = false
  }
}

const toggleTarget = async (row: any) => {
  try {
    await updateInspectionTarget(row.id, { enabled: row.enabled })
  } catch {
    row.enabled = !row.enabled
    ElMessage.error('切换启用状态失败')
  }
}

const removeTarget = async (row: any) => {
  try {
    await ElMessageBox.confirm(`确认删除巡检目标「${row.topic}: ${row.host_param}」？`, '提示', { type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteInspectionTarget(row.id)
    ElMessage.success('已删除')
    loadTargets()
  } catch {
    ElMessage.error('删除失败')
  }
}

const fmtTime = (value: string | null) => (value ? value.replace('T', ' ').slice(0, 19) : '—')

onMounted(() => {
  loadConfig()
  loadTargets()
})

const goOverview = () => router.push('/monitor/inspection')
</script>

<template>
  <PageLayout title="巡检配置">
    <div class="config-page">
      <div class="page-head">
        <el-button link type="primary" @click="goOverview">← 返回巡检总览</el-button>
      </div>

      <!-- 调度配置 -->
      <div v-loading="configLoading" class="card">
        <h4 class="card-title">巡检调度</h4>
        <el-alert
          type="info"
          :closable="false"
          show-icon
          title="时间设置对所有巡检目标共同生效"
          description="每到巡检时间点，采集当天「巡检时间范围」内的数据；修改后当日未执行前立即生效。"
          class="card-tip"
        />
        <el-form label-width="120px" class="schedule-form">
          <el-row :gutter="24">
            <el-col :span="8">
              <el-form-item label="巡检时间点">
                <el-time-picker
                  v-model="scheduleTime"
                  format="HH:mm"
                  value-format="HH:mm"
                  :clearable="false"
                  style="width: 160px"
                />
              </el-form-item>
            </el-col>
            <el-col :span="10">
              <el-form-item label="巡检时间范围">
                <div class="range-row">
                  <el-time-picker v-model="windowStart" format="HH:mm" value-format="HH:mm" :clearable="false" style="width: 140px" />
                  <span class="range-sep">至</span>
                  <el-time-picker v-model="windowEnd" format="HH:mm" value-format="HH:mm" :clearable="false" style="width: 140px" />
                </div>
              </el-form-item>
            </el-col>
            <el-col :span="6">
              <el-form-item label="保留天数">
                <el-input-number v-model="retentionDays" :min="0" :step="30" controls-position="right" style="width: 130px" />
              </el-form-item>
            </el-col>
          </el-row>
          <el-alert
            type="info"
            :closable="false"
            show-icon
            title="保留天数：巡检历史按业务日期滚存，0 = 永久保留；修改后下一轮每日滚存生效"
            class="card-tip"
          />
          <el-alert
            v-if="scheduleTime < windowEnd"
            type="warning"
            :closable="false"
            show-icon
            title="巡检时间点早于时间范围结束，当天只能采到巡检时刻之前的数据"
            class="card-tip"
          />
          <div class="form-row">
            <span v-if="config?.last_dispatch_date" class="muted">最近投递：{{ config.last_dispatch_date }}</span>
            <el-button v-if="authStore.canWrite" type="primary" :loading="saving" @click="saveSchedule">保存调度</el-button>
          </div>
        </el-form>
      </div>

      <!-- 巡检目标 -->
      <div class="card card-flex">
        <div class="card-head">
          <h4 class="card-title">巡检目标</h4>
          <span class="muted">hostid / 监控项 ID 缓存留空时，采集器按参数自动解析并回写</span>
        </div>

        <div class="target-toolbar">
          <el-input v-model="targetSearch" placeholder="搜索主题 / 主机参数 / 监控项参数" clearable style="width: 240px" size="small" />
          <el-button v-if="authStore.canWrite" type="primary" size="small" @click="openTargetCreate">新增目标</el-button>
        </div>

        <div class="target-table">
          <DataTable :table-key="TABLE_KEYS.inspectionTargets" :data="targets" :loading="targetLoading" height="100%" size="small">
            <DataColumn prop="topic" label="巡检主题" min-width="130" show-overflow-tooltip />
            <DataColumn prop="host_param" label="主机参数" min-width="160" show-overflow-tooltip />
            <DataColumn prop="hostid" label="主机 ID" width="120" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.hostid" class="mono">{{ row.hostid }}</span>
                <el-tag v-else size="small" type="info">未解析</el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="item_param" label="监控项参数" min-width="140" show-overflow-tooltip />
            <DataColumn prop="itemids" label="监控项 ID" min-width="150" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.itemids.length" class="mono">{{ row.itemids.join(', ') }}</span>
                <el-tag v-else size="small" type="info">按参数自动解析</el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="enabled" label="启用" width="80" align="center">
              <template #default="{ row }">
                <el-switch v-if="authStore.canWrite" v-model="row.enabled" size="small" @change="toggleTarget(row)" />
                <el-tag v-else :type="row.enabled ? 'success' : 'info'" size="small">{{ row.enabled ? '是' : '否' }}</el-tag>
              </template>
            </DataColumn>
            <DataColumn prop="updated_at" label="更新时间" width="170">
              <template #default="{ row }">{{ fmtTime(row.updated_at) }}</template>
            </DataColumn>
            <DataColumn v-if="authStore.canWrite" label="操作" width="110" align="center">
              <template #default="{ row }">
                <el-button size="small" link type="primary" @click="openTargetEdit(row)">编辑</el-button>
                <el-button size="small" link type="danger" @click="removeTarget(row)">删除</el-button>
              </template>
            </DataColumn>
          </DataTable>
        </div>
        <DataPagination v-model:page="targetPage" v-model:page-size="targetPageSize" :total="targetTotal" @change="loadTargets" />
      </div>

      <el-dialog v-model="targetDialog" :title="targetDialogTitle" width="500px" append-to-body>
        <el-form ref="targetFormRef" :model="targetForm" :rules="targetRules" label-width="110px">
          <el-form-item label="巡检主题" prop="topic">
            <el-input v-model="targetForm.topic" placeholder="如 设备巡检 / 专线巡检" />
          </el-form-item>
          <el-form-item label="主机参数" prop="host_param">
            <el-input v-model="targetForm.host_param" placeholder="Zabbix 主机名；也可直接填 hostid 由后端缓存" />
          </el-form-item>
          <el-form-item label="监控项参数">
            <el-input v-model="targetForm.item_param" placeholder="监控项名称 / key 关键词，如 cpu / 带宽使用率" />
          </el-form-item>
          <el-form-item label="监控项 ID">
            <el-input
              v-model="targetForm.itemidsText"
              type="textarea"
              :rows="2"
              placeholder="可留空；监控项参数与 ID 至少填一个，ID 留空时按参数自动解析"
            />
          </el-form-item>
          <el-form-item label="启用">
            <el-switch v-model="targetForm.enabled" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="targetDialog = false">取消</el-button>
          <el-button type="primary" :loading="targetSubmitting" @click="submitTarget">保存</el-button>
        </template>
      </el-dialog>
    </div>
  </PageLayout>
</template>

<style scoped>
.config-page { display: flex; flex-direction: column; gap: 14px; flex: 1; min-height: 0; }
.page-head { flex-shrink: 0; }

.card { background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter); border-radius: 10px; padding: 18px 20px; }
.card-flex { display: flex; flex-direction: column; min-height: 0; flex: 1; }
.card-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.card-title { margin: 0 0 10px; font-size: 15px; font-weight: 600; }
.card-head .card-title { margin: 0; }
.card-tip { margin-bottom: 12px; }

.schedule-form { margin-top: 6px; }
.range-row { display: flex; align-items: center; gap: 8px; }
.range-sep { color: var(--el-text-color-secondary); font-size: 12px; }
.form-row { display: flex; align-items: center; gap: 12px; margin-top: 4px; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; }

.target-toolbar { display: flex; align-items: center; gap: 8px; margin: 12px 0 10px; flex-shrink: 0; }
.target-table { flex: 1; min-height: 280px; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
</style>
