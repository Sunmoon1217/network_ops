<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { getDashboard } from '@/api/dashboard'
import { useInterval } from '@dashboard/utils/timer'
const emit = defineEmits<{ loading: [value: boolean]; error: [value: string] }>()

const EMPTY = '--'
const cloudInstances = ref<number | null>(null)
const cloudListeners = ref<number | null>(null)
const onpremServices = ref<number | null>(null)
const collected = ref(false)
const loadError = ref('')

const num = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value)
  return null
}

const cards = computed(() => [
  { key: 'cloud-instances', label: '云平台 SLB 实例', value: cloudInstances.value, detail: '阿里云 SLB 实例（生产环境）' },
  { key: 'cloud-listeners', label: '云平台 SLB 监听', value: cloudListeners.value, detail: 'TCP / HTTP / HTTPS 监听（生产环境）' },
  { key: 'onprem', label: '云下负载均衡', value: onpremServices.value, detail: '本地负载均衡服务（VIP:端口，生产环境）' },
])

const fetchData = async () => {
  try {
    // 读接口现算生产环境资产：lb/lb/lb 的 list_value[0] = {cloud_instances, cloud_listeners, onprem_services}
    const rows = await getDashboard({ panel: 'lb', group: 'lb' })
    const data = rows.find((row) => row.name === 'lb')?.list_value?.[0]
    cloudInstances.value = num(data?.cloud_instances)
    cloudListeners.value = num(data?.cloud_listeners)
    onpremServices.value = num(data?.onprem_services)
    collected.value = Boolean(data)
    loadError.value = ''
  } catch (error) {
    console.error('[dashboard] 负载均衡数据获取失败:', error)
    loadError.value = '负载均衡数据获取失败'
  } finally {
    emit('error', loadError.value)
    emit('loading', false)
  }
}

const { start } = useInterval(fetchData, 5 * 60 * 1000, true)

onMounted(() => {
  start()
})
</script>

<template>
  <div class="lb-board">
    <div class="lb-header">
      <h4>负载均衡资产状态</h4>
      <span class="health" :class="collected ? 'ok' : 'muted'">
        {{ collected ? '资产库' : '暂无数据' }}
      </span>
    </div>
    <div class="lb-grid">
      <article v-for="card in cards" :key="card.key" class="lb-card">
        <p class="label">{{ card.label }}</p>
        <p class="value">{{ card.value ?? EMPTY }} <small>个</small></p>
        <p class="detail">{{ card.detail }}</p>
      </article>
    </div>
  </div>
</template>

<style scoped>
.lb-board {
  position: relative;
  height: 100%;
  box-sizing: border-box;
  display: grid;
  grid-template-rows: auto 1fr;
  gap: 10px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: linear-gradient(180deg, var(--panel), var(--panel-soft));
  padding: 10px;
}

.lb-header { display: flex; justify-content: space-between; align-items: center; }
.lb-header h4 { margin: 0; font-size: 14px; color: #ecf7ff; }

.health {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  border: 1px solid transparent;
}

.health.ok { color: #9af3cb; border-color: rgba(61, 222, 159, 0.4); background: rgba(61, 222, 159, 0.12); }
.health.muted { color: #9fb6cc; border-color: rgba(159, 182, 204, 0.3); background: rgba(159, 182, 204, 0.1); }

.lb-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; min-height: 0; }

.lb-card {
  border: 1px solid rgba(111, 244, 255, 0.16);
  border-radius: 12px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.045), rgba(255, 255, 255, 0.02));
  padding: 8px;
  display: grid;
  grid-template-rows: auto auto 1fr;
  justify-items: center;
  gap: 6px;
  text-align: center;
}

.label { margin: 0; font-size: 12px; color: #b6d7ef; }
.value { margin: 0; font-size: 22px; font-weight: 700; line-height: 1; color: #6ff4ff; }
.value small { font-size: 12px; color: #9ec5df; }
.detail { margin: 0; font-size: 11px; color: #d7edff; line-height: 1.4; }
</style>
