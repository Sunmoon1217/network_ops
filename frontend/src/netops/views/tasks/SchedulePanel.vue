<script setup lang="ts">
import { ref, onMounted } from 'vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { Refresh } from '@element-plus/icons-vue'
import { getScheduleTasks, toggleScheduleTask } from '@/api/schedule'
import type { ScheduleTask } from '@/types'
import { useAuthStore } from '@netops/stores/auth'

// 定时任务目录：beat 周期调度 + 链内触发的运维台账；开关写 PeriodicTask.enabled，下一轮 beat 生效
const authStore = useAuthStore()
const rows = ref<ScheduleTask[]>([])
const loading = ref(false)

const load = async () => {
  loading.value = true
  try {
    rows.value = (await getScheduleTasks()).data?.results ?? []
  } catch {
    ElMessage.error('定时任务加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

const GROUP_TAGS: Record<string, string> = {
  dashboard: 'primary',
  inspection: 'success',
  integration: 'warning',
}
const groupTag = (group: string) => GROUP_TAGS[group] || 'info'
const KIND_TAGS: Record<string, string> = { beat: 'success', chain: 'info' }
const kindTag = (kind: string) => KIND_TAGS[kind] || 'info'

// 接口返回 ISO 时间，去掉 T 与毫秒便于阅读；beat 没跑过为 null
const formatTime = (value: string | null) => (value ? value.replace('T', ' ').slice(0, 19) : '—')

// 开关切换：model-value 受控（不用 v-model），失败回滚显示值
const switchingId = ref<number | null>(null)
const handleToggle = async (row: ScheduleTask, value: boolean) => {
  switchingId.value = row.id
  try {
    const res = await toggleScheduleTask(row.id)
    row.enabled = res.data.enabled
    ElMessage.success(res.data.enabled ? '已启用（下一轮调度生效）' : '已停用（下一轮调度生效）')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.error || '开关切换失败')
  } finally {
    switchingId.value = null
  }
}
</script>

<template>
  <div class="schedule-panel">
    <div class="panel-toolbar">
      <el-button :icon="Refresh" @click="load()">刷新</el-button>
    </div>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.scheduleTasks" :data="rows" :loading="loading">
        <DataColumn prop="display_name" label="任务" min-width="200" show-overflow-tooltip />
        <DataColumn label="分组" width="110">
          <template #default="{ row }">
            <el-tag :type="groupTag(row.group) as any" size="small">{{ row.group_display }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn label="类型" width="100">
          <template #default="{ row }">
            <el-tag :type="kindTag(row.kind) as any" size="small">{{ row.kind_display }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="task" label="Celery 任务" min-width="220" show-overflow-tooltip />
        <DataColumn label="周期" width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.schedule_display || '—' }}</template>
        </DataColumn>
        <DataColumn label="上次调度" width="170">
          <template #default="{ row }">{{ formatTime(row.last_run_at) }}</template>
        </DataColumn>
        <DataColumn label="执行次数" width="100" align="center">
          <template #default="{ row }">{{ row.total_run_count ?? '—' }}</template>
        </DataColumn>
        <DataColumn label="开关" width="90" align="center">
          <template #default="{ row }">
            <el-switch
              v-if="row.kind === 'beat'"
              :model-value="row.enabled ?? false"
              :loading="switchingId === row.id"
              :disabled="!authStore.canWrite"
              @change="(value: boolean | string | number) => handleToggle(row as ScheduleTask, Boolean(value))"
            />
            <span v-else class="muted">—</span>
          </template>
        </DataColumn>
        <DataColumn prop="description" label="说明" min-width="180" show-overflow-tooltip />
      </DataTable>
    </div>
  </div>
</template>

<style scoped>
.schedule-panel { display: flex; flex-direction: column; gap: 12px; }
.panel-toolbar { display: flex; gap: 8px; }
.table-wrapper { background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.muted { color: var(--el-text-color-secondary); }
</style>
