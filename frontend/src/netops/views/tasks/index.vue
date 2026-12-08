<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PageLayout from '@/components/PageLayout.vue'
import TaskListPanel from './TaskListPanel.vue'
import MonitorPanel from './MonitorPanel.vue'
import SchedulePanel from './SchedulePanel.vue'

// 任务列表 + 运行监控 + 定时任务合并成一个页面，顶层 Tab 切换；tab 状态同步到
// ?tab= 查询参数，旧路径 /monitor/status、/monitor/schedule 重定向后能直达对应页签。
const route = useRoute()
const router = useRouter()
const TAB_NAMES = ['tasks', 'status', 'schedule']
const activeTab = ref(TAB_NAMES.includes(String(route.query.tab)) ? String(route.query.tab) : 'tasks')

watch(() => route.query.tab, (tab) => {
  activeTab.value = TAB_NAMES.includes(String(tab)) ? String(tab) : 'tasks'
})

const switchTab = (name: string | number) => {
  router.replace({ query: { ...route.query, tab: name === 'tasks' ? undefined : name } })
}
</script>

<template>
  <PageLayout title="任务监控">
    <el-tabs v-model="activeTab" class="merged-tabs" @tab-change="switchTab">
      <el-tab-pane label="任务列表" name="tasks">
        <TaskListPanel v-if="activeTab === 'tasks'" />
      </el-tab-pane>
      <el-tab-pane label="运行监控" name="status">
        <MonitorPanel v-if="activeTab === 'status'" />
      </el-tab-pane>
      <el-tab-pane label="定时任务" name="schedule">
        <SchedulePanel v-if="activeTab === 'schedule'" />
      </el-tab-pane>
    </el-tabs>
  </PageLayout>
</template>

<style scoped>
/* 内容整体流式：面板内部不固定高，超出由 tab 容器统一滚动 */
.merged-tabs { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.merged-tabs :deep(.el-tabs__content) { flex: 1; min-height: 0; overflow: auto; }
/* 页签内容撑满内容区：任务列表页签靠「表格吃满剩余高度」限定表格高度（同设备列表） */
.merged-tabs :deep(.el-tab-pane) { height: 100%; }
</style>
