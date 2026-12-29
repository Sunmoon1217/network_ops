<script setup lang="ts">
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import DataPagination from '@/components/DataPagination.vue'
import { Refresh } from '@element-plus/icons-vue'
import { useCrudApi } from '@/composables/useCrudApi'
import {
  getTasks, getTask, createTask, cancelTask, getTaskDeviceOptions, getTaskFailureSummary,
} from '@/api/tasks'
import type { Task, DeviceOption, TaskFailureSummary } from '@/types'
import { useAuthStore } from '@netops/stores/auth'

const { data: tasks, loading, page, pageSize, total, fetchData, refetch, pageParams } =
  useCrudApi<Task>()

const authStore = useAuthStore()
const deviceOptions = ref<DeviceOption[]>([])
const filterStatus = ref<string>('')
// 创建时间范围（Date 对象数组）；接口参数 created_after / created_before 传 ISO
const timeRange = ref<[Date, Date] | null>(null)

// 状态 / 时间筛选变化回到第一页（重新构造请求，首次 fetch 完成前也不会失效）
watch([filterStatus, timeRange], () => {
  page.value = 1
  fetchAll()
})

const fetchAll = () =>
  fetchData(() =>
    getTasks(
      pageParams({
        status: filterStatus.value || undefined,
        // 持续失败的任务（同类错误近 7 天重复失败 ≥2 次）只在错误聚合里展示，不进明细列表
        exclude_recurring: 1,
        ...(timeRange.value
          ? {
              created_after: timeRange.value[0].toISOString(),
              created_before: timeRange.value[1].toISOString(),
            }
          : {}),
      })
    )
  )

// 周期任务错误聚合：同一「类型 + 目标 + 错误」只显示一条（首末时间 + 持续时长），不逐条刷屏
const failureRows = ref<TaskFailureSummary[]>([])
const failureLoading = ref(false)
const loadFailures = async () => {
  failureLoading.value = true
  try {
    failureRows.value = (await getTaskFailureSummary()).data ?? []
  } catch {
    failureRows.value = []
  } finally {
    failureLoading.value = false
  }
}

// 手动刷新：列表与错误聚合一起拉（两边的排除口径一致，分开刷新会出现列表已隐藏但聚合未更新的空窗）
const refreshAll = () => {
  fetchAll()
  loadFailures()
}

const loadDeviceOptions = async () => {
  try {
    const res = await getTaskDeviceOptions()
    deviceOptions.value = res.data?.results ?? []
  } catch {
    ElMessage.error('设备列表加载失败')
  }
}

// 状态 / 类型的展示映射
const STATUS_LABELS: Record<string, string> = {
  pending: '等待中',
  running: '运行中',
  success: '成功',
  failed: '失败',
  cancelled: '已取消',
}
// 状态下拉选项（显式数组，避免直接在模板里遍历 Record 的键）
const STATUS_OPTIONS = [
  { value: 'pending', label: '等待中' },
  { value: 'running', label: '运行中' },
  { value: 'success', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
]
const STATUS_TAGS: Record<string, string> = {
  pending: 'info',
  running: 'primary',
  success: 'success',
  failed: 'danger',
  cancelled: 'warning',
}
const TASK_TYPE_LABELS: Record<string, string> = {
  collect_config: '采集配置',
  backup_config: '备份配置',
  ansible_playbook: 'Ansible执行',
  batch_collect: '批量采集',
  config_backup: '配置备份',
  import_config: '导入配置',
}
// 新建任务只开放可手工建的类型：「导入配置」由 Excel 导入按份投递，手工建必然缺 config_id
const CREATABLE_TASK_TYPES = Object.fromEntries(
  Object.entries(TASK_TYPE_LABELS).filter(([key]) => key !== 'import_config'),
)
const STAGE_TYPE_LABELS: Record<string, string> = {
  collection: '数据采集',
  parsing: '配置解析',
  storage: '数据存储',
  config_parse: '配置解析',
  config_storage: '配置入库',
}

const statusLabel = (status: string, fallback = '') => STATUS_LABELS[status] || fallback || status
const statusTag = (status: string) => STATUS_TAGS[status] || 'info'
const taskTypeLabel = (row: any) => TASK_TYPE_LABELS[row.task_type] || row.task_type_display || row.task_type
const stageTypeLabel = (row: any) => STAGE_TYPE_LABELS[row.stage_type] || row.stage_type_display || row.stage_type
const stageStatusLabel = (row: any) => statusLabel(row.status, row.status_display)
const stageStatusTag = (row: any) => statusTag(row.status)
const resultText = (result: any) => (result ? JSON.stringify(result, null, 2) : '')
// 接口返回 ISO 时间，去掉 T 与毫秒便于阅读
const formatTime = (value: string | null) => (value ? value.replace('T', ' ').slice(0, 19) : '-')
// 耗时：开始到完成；仍在执行时算到当前（有活动任务时列表轮询会刷新）
const formatDuration = (startedAt: string | null, completedAt: string | null) => {
  if (!startedAt) return '-'
  const end = completedAt ? new Date(completedAt) : new Date()
  const total = Math.floor((end.getTime() - new Date(startedAt).getTime()) / 1000)
  if (!Number.isFinite(total) || total < 0) return '-'
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  if (hours) return `${hours}小时${minutes}分${seconds}秒`
  if (minutes) return `${minutes}分${seconds}秒`
  return `${seconds}秒`
}

// 自动刷新：列表里还有等待中 / 运行中的任务时每 5 秒拉一次
const hasActiveTask = computed(() =>
  (tasks.value as Task[]).some((item: Task) => item.status === 'pending' || item.status === 'running')
)
let pollTimer: ReturnType<typeof setInterval> | null = null
let polling = false
const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}
// 请求慢于轮询间隔时跳过本次，避免请求重叠
const poll = async () => {
  if (polling) return
  polling = true
  try {
    await refetch()
  } finally {
    polling = false
  }
}
watch(hasActiveTask, (active) => {
  stopPolling()
  if (active) {
    pollTimer = setInterval(() => {
      poll()
    }, 5000)
  }
})
onUnmounted(stopPolling)

// 新建任务
const createVisible = ref(false)
const submitting = ref(false)
const form = reactive({ device: undefined as number | undefined, task_type: 'collect_config' })

const openCreate = () => {
  form.device = undefined
  form.task_type = 'collect_config'
  createVisible.value = true
}

const submitCreate = async () => {
  if (!form.device) {
    ElMessage.warning('请选择设备')
    return
  }
  submitting.value = true
  try {
    await createTask({ device: form.device, task_type: form.task_type, params: {} })
    ElMessage.success('任务创建成功')
    createVisible.value = false
    await refetch()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '任务创建失败')
  } finally {
    submitting.value = false
  }
}

// 详情抽屉
const detailVisible = ref(false)
const detailLoading = ref(false)
const detailTask = ref<Task | null>(null)

const openDetail = async (id: number) => {
  detailVisible.value = true
  detailLoading.value = true
  detailTask.value = null
  try {
    const res = await getTask(id)
    detailTask.value = res.data
  } catch {
    ElMessage.error('任务详情加载失败')
    detailVisible.value = false
  } finally {
    detailLoading.value = false
  }
}

// 取消任务（仅等待中 / 运行中可用）
const canCancel = (status: string) => status === 'pending' || status === 'running'
const handleCancel = async (id: number, hostname = '') => {
  const label = hostname ? `（${hostname}）` : ''
  try {
    await ElMessageBox.confirm(`确认取消任务 #${id}${label}？`, '提示', { type: 'warning' })
  } catch {
    return
  }
  try {
    await cancelTask(id)
    ElMessage.success('已取消')
    await refetch()
    // 抽屉正打开同一个任务时同步刷新详情
    if (detailVisible.value && detailTask.value?.id === id) {
      await openDetail(id)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.error || '取消失败')
  }
}

// 表格插槽给的 row 是 Element Plus 的 DefaultRow，只把 id 传进来再自行查找
const cancelRow = (id: number) => {
  const row = (tasks.value as Task[]).find((item: Task) => item.id === id)
  return handleCancel(id, row?.device_hostname)
}

onMounted(() => {
  loadDeviceOptions()
  fetchAll()
  loadFailures()
})
</script>

<template>
  <div class="task-panel">
    <div class="panel-toolbar">
      <el-select v-model="filterStatus" placeholder="状态" clearable style="width: 130px">
        <el-option v-for="item in STATUS_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
      </el-select>
      <el-date-picker
        v-model="timeRange"
        type="datetimerange"
        start-placeholder="创建开始"
        end-placeholder="创建结束"
        clearable
        style="width: 360px"
      />
      <el-button :icon="Refresh" @click="refreshAll">刷新</el-button>
      <el-button v-if="authStore.canWrite" type="primary" @click="openCreate">新建任务</el-button>
    </div>

    <!-- 周期任务错误聚合：只报「类型 + 目标 + 错误」一条，看持续时长判断故障是否还在继续 -->
    <el-collapse v-if="failureRows.length" class="failure-collapse">
      <el-collapse-item :title="`周期任务错误聚合（${failureRows.length} 类，近 7 天）`" name="failures">
        <div class="failure-hint">同类错误近 7 天重复失败 ≥2 次的持续失败任务只在这里聚合展示，已从下方任务列表隐藏</div>
        <div class="table-wrapper failure-wrapper">
          <DataTable height="auto" :table-key="TABLE_KEYS.taskFailures" :data="failureRows" :loading="failureLoading">
            <DataColumn prop="task_type_display" label="类型" width="130" />
            <DataColumn prop="target_label" label="目标" min-width="110" show-overflow-tooltip />
            <DataColumn prop="error_message" label="错误信息" min-width="240" show-overflow-tooltip />
            <DataColumn prop="count" label="次数" width="80" align="center" />
            <DataColumn label="首次失败" width="170">
              <template #default="{ row }">{{ formatTime(row.first_at) }}</template>
            </DataColumn>
            <DataColumn label="最后失败" width="170">
              <template #default="{ row }">{{ formatTime(row.last_at) }}</template>
            </DataColumn>
            <DataColumn label="持续" width="130">
              <template #default="{ row }">{{ formatDuration(row.first_at, row.last_at) }}</template>
            </DataColumn>
          </DataTable>
        </div>
      </el-collapse-item>
    </el-collapse>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.taskList" :data="tasks" :loading="loading">
        <DataColumn label="类型" width="130">
          <template #default="{ row }">{{ taskTypeLabel(row) }}</template>
        </DataColumn>
        <DataColumn label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusTag(row.status) as any" size="small">{{ statusLabel(row.status, row.status_display) }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn label="进度" width="180">
          <template #default="{ row }">
            <el-progress :percentage="row.progress" :stroke-width="10" />
          </template>
        </DataColumn>
        <DataColumn prop="created_at" label="创建时间" width="170">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </DataColumn>
        <DataColumn prop="started_at" label="开始时间" width="170">
          <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
        </DataColumn>
        <DataColumn prop="completed_at" label="完成时间" width="170">
          <template #default="{ row }">{{ formatTime(row.completed_at) }}</template>
        </DataColumn>
        <DataColumn column-key="duration" label="耗时" width="140">
          <template #default="{ row }">{{ formatDuration(row.started_at, row.completed_at) }}</template>
        </DataColumn>
        <DataColumn label="操作" width="150" fixed="right" align="center">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="openDetail(row.id)">详情</el-button>
            <el-button
              v-if="authStore.canWrite"
              size="small" link type="danger"
              :disabled="!canCancel(row.status)"
              @click="cancelRow(row.id)"
            >取消</el-button>
          </template>
        </DataColumn>
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />

    <el-dialog v-model="createVisible" title="新建任务" width="460px">
      <el-form label-width="80px">
        <el-form-item label="设备" required>
          <el-select v-model="form.device" placeholder="请选择设备" filterable style="width: 100%">
            <el-option v-for="d in deviceOptions" :key="d.id" :label="d.hostname" :value="d.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="任务类型">
          <el-select v-model="form.task_type" style="width: 100%">
            <el-option v-for="(label, key) in CREATABLE_TASK_TYPES" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitCreate">提交</el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="detailVisible" title="任务详情" size="60%">
      <div v-loading="detailLoading" class="detail">
        <template v-if="detailTask">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="任务 ID">{{ detailTask.id }}</el-descriptions-item>
            <el-descriptions-item label="设备">{{ detailTask.device_hostname }}</el-descriptions-item>
            <el-descriptions-item label="类型">{{ taskTypeLabel(detailTask) }}</el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag :type="statusTag(detailTask.status) as any" size="small">
                {{ statusLabel(detailTask.status, detailTask.status_display) }}
              </el-tag>
            </el-descriptions-item>
            <el-descriptions-item label="进度">{{ detailTask.progress }}%</el-descriptions-item>
            <el-descriptions-item label="创建时间">{{ formatTime(detailTask.created_at) }}</el-descriptions-item>
            <el-descriptions-item label="开始时间">{{ formatTime(detailTask.started_at) }}</el-descriptions-item>
            <el-descriptions-item label="完成时间">{{ formatTime(detailTask.completed_at) }}</el-descriptions-item>
            <el-descriptions-item label="耗时">{{ formatDuration(detailTask.started_at, detailTask.completed_at) }}</el-descriptions-item>
          </el-descriptions>

          <div class="section-title">阶段列表</div>
          <div class="stage-wrapper">
            <DataTable :table-key="TABLE_KEYS.taskStages" :data="detailTask.stages || []">
              <DataColumn label="阶段" width="120">
                <template #default="{ row }">{{ stageTypeLabel(row) }}</template>
              </DataColumn>
              <DataColumn label="状态" width="100">
                <template #default="{ row }">
                  <el-tag :type="stageStatusTag(row) as any" size="small">{{ stageStatusLabel(row) }}</el-tag>
                </template>
              </DataColumn>
              <DataColumn prop="started_at" label="开始时间" width="170">
                <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
              </DataColumn>
              <DataColumn prop="completed_at" label="结束时间" width="170">
                <template #default="{ row }">{{ formatTime(row.completed_at) }}</template>
              </DataColumn>
              <DataColumn prop="error_message" label="错误信息" min-width="160" show-overflow-tooltip />
            </DataTable>
          </div>

          <div class="section-title">结果</div>
          <pre class="result-block">{{ resultText(detailTask.result) || '暂无结果' }}</pre>

          <template v-if="detailTask.error_message">
            <div class="section-title">错误信息</div>
            <el-alert type="error" :closable="false" :title="detailTask.error_message" />
          </template>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.task-panel { display: flex; flex-direction: column; gap: 12px; height: 100%; }
.panel-toolbar { display: flex; gap: 8px; }
.failure-collapse { border-radius: 8px; }
.failure-collapse :deep(.el-collapse-item__header) { font-weight: 600; padding: 0 12px; }
.failure-collapse :deep(.el-collapse-item__content) { padding: 0 0 12px; }
/* 主表格吃满剩余高度（同设备列表）：页面不随行数变长，表格内部滚动 */
.failure-hint {
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.failure-wrapper { max-height: 320px; overflow: auto; }
.table-wrapper { flex: 1; min-height: 240px; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.detail { min-height: 120px; }
.section-title { margin: 16px 0 8px; font-size: 0.95rem; font-weight: 600; }
.stage-wrapper { height: 320px; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.result-block {
  margin: 0; padding: 10px; max-height: 220px; overflow: auto;
  background: var(--el-fill-color-light); border-radius: 6px;
  font-size: 12px; white-space: pre-wrap; word-break: break-all;
}
</style>
