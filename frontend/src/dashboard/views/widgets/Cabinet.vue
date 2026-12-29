<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { getDashboardCabinets } from '@/api/dashboard'
import type { DashboardCabinet, DashboardCabinetDevice } from '@dashboard/types'
import { useInterval } from '@dashboard/utils/timer'
const emit = defineEmits<{ loading: [value: boolean]; error: [value: string] }>()

const cabinets = ref<DashboardCabinet[]>([])
const devices = ref<DashboardCabinetDevice[]>([])
const selectedDC = ref('')
const selectedCabinet = ref<number | null>(null)
const hoverDevice = ref<DashboardCabinetDevice | null>(null)
const loadError = ref('')
// 尚未取到机柜数据（初始或失败）时不展示 U 号
const showScale = computed(() => !loadError.value && cabinets.value.length > 0)

const dcOptions = computed(() =>
  Array.from(new Set(cabinets.value.map((c) => c.datacenter_name).filter(Boolean))),
)
const cabinetOptions = computed(() =>
  cabinets.value.filter((c) => !selectedDC.value || c.datacenter_name === selectedDC.value),
)
const current = computed(() => cabinets.value.find((c) => c.id === selectedCabinet.value) ?? null)
const uCount = computed(() => current.value?.total_u || 42)
const cabinetDevices = computed(() =>
  devices.value.filter((d) => d.cabinet === selectedCabinet.value && d.u_position),
)
const usedU = computed(() => cabinetDevices.value.reduce((sum, d) => sum + (d.height || 1), 0))
const utilization = computed(() =>
  uCount.value ? Math.round((usedU.value / uCount.value) * 100) : 0,
)
const uRows = computed(() => Array.from({ length: uCount.value }, (_, i) => uCount.value - i))
const rackRowsStyle = computed(() => ({ gridTemplateRows: `repeat(${uCount.value}, 16px)` }))

const deviceAtU = (u: number) =>
  cabinetDevices.value.some((device) => {
    const start = Number(device.u_position)
    return u >= start && u < start + (device.height || 1)
  })

const deviceStyle = (device: DashboardCabinetDevice) => {
  const height = device.height || 1
  const start = uCount.value - Number(device.u_position) - height + 2
  return {
    gridColumn: '1',
    gridRow: `${Math.max(1, start)} / span ${height}`,
  }
}

const loadCabinets = async () => {
  try {
    const previous = selectedCabinet.value
    // 大屏专用只读接口（免认证）：一次返回机柜与设备上架位置，不需要登录态
    const data = await getDashboardCabinets()
    cabinets.value = data.cabinets ?? []
    devices.value = data.devices ?? []
    if (!selectedDC.value) selectedDC.value = dcOptions.value[0] ?? ''
    if (!cabinets.value.some((c) => c.id === previous)) {
      selectedCabinet.value = cabinetOptions.value[0]?.id ?? null
    }
    loadError.value = ''
  } catch (error) {
    console.error('[dashboard] 机柜数据获取失败:', error)
    loadError.value = '机柜数据获取失败'
  } finally {
    emit('error', loadError.value)
    emit('loading', false)
  }
}

watch(selectedDC, () => {
  if (!cabinetOptions.value.some((c) => c.id === selectedCabinet.value)) {
    selectedCabinet.value = cabinetOptions.value[0]?.id ?? null
  }
})

const { start } = useInterval(loadCabinets, 5 * 60 * 1000, true)

onMounted(() => {
  start()
})
</script>

<template>
  <div class="container">
    <div class="rack-wrap">
      <!-- rack 框架始终渲染：有选中机柜显示其 U 位，无选中/无数据显示默认 42U 空架 -->
      <div class="rack">
        <div class="rack-side left" :style="rackRowsStyle">
          <template v-for="u in uRows" :key="`left-${u}`">
            <div
              v-if="u % 2 === 0"
              class="scale-cell"
              :class="{ 'last-cell': u === uCount }"
              :style="{ gridRow: uCount - u + 1 }"
            ><p v-if="showScale" class="side">{{ u }}U</p></div>
          </template>
        </div>
        <div class="rack-main" :style="rackRowsStyle">
          <template v-for="u in uRows" :key="`slot-${u}`">
            <div
              v-if="!deviceAtU(u)"
              class="cell-empty"
              :style="{ gridRow: uCount - u + 1 }"
            >{{ showScale ? `${u}U` : '' }}</div>
          </template>
          <template v-if="showScale">
            <div
              v-for="device in cabinetDevices"
              :key="device.id"
              class="cell-device"
              :style="deviceStyle(device)"
              :title="`${device.hostname} · ${device.u_position}U · ${device.height || 1}U`"
              @mouseenter="hoverDevice = device"
            >{{ device.hostname }}</div>
          </template>
        </div>
        <div class="rack-side right" :style="rackRowsStyle">
          <template v-for="u in uRows" :key="`right-${u}`">
            <div
              v-if="u % 2 === 1"
              class="scale-cell"
              :class="{ 'last-cell': u === uCount }"
              :style="{ gridRow: uCount - u + 1 }"
            ><p v-if="showScale" class="side">{{ u }}U</p></div>
          </template>
        </div>
      </div>
    </div>
    <div class="side-panel">
      <div class="select">
        <select v-model="selectedDC" aria-label="数据中心" :disabled="!!loadError">
          <template v-if="loadError"><option value=""></option></template>
          <template v-else>
            <option value="">全部数据中心</option>
            <option v-for="dc in dcOptions" :key="dc" :value="dc">{{ dc }}</option>
          </template>
        </select>
        <select v-model.number="selectedCabinet" aria-label="机柜" :disabled="!!loadError || !cabinets.length">
          <template v-if="loadError"><option value=""></option></template>
          <template v-else>
            <option v-if="!cabinets.length">资产库暂无机柜</option>
            <option v-for="cabinet in cabinetOptions" :key="cabinet.id" :value="cabinet.id">
              {{ cabinet.name }}
            </option>
          </template>
        </select>
      </div>
      <div class="info">
        <div v-if="showScale" class="usage">
          机柜 {{ current?.name || (cabinets.length ? '--' : '空库') }} · {{ uCount }}U · 已用 {{ usedU }}U · 利用率 {{ utilization }}%
        </div>
        <div class="detail">
          <h4>设备信息</h4>
          <template v-if="hoverDevice">
            <p>名称：{{ hoverDevice.hostname }}</p>
            <p>IP：{{ hoverDevice.management_address || '未分配' }}</p>
            <p>类型：{{ hoverDevice.device_type_display || '未设置' }}</p>
            <p>U 位：{{ hoverDevice.u_position }}（{{ hoverDevice.height || 1 }}U）</p>
          </template>
          <p v-else-if="!cabinetDevices.length && cabinets.length" class="hint">该机柜暂无上架设备</p>
          <p v-else-if="!cabinets.length" class="hint">资产库暂无机柜，显示 42U 空机柜框架</p>
          <p v-else class="hint">鼠标移到机柜设备上查看详情</p>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.container { position: relative; height: 100%; display: grid; grid-template-columns: 1fr 1fr; gap: 8px; overflow: hidden; }
.empty-state { padding: 12px; font-size: 12px; color: #88a9c8; }

.rack-wrap { min-height: 0; overflow-y: auto; display: flex; scrollbar-width: none; -ms-overflow-style: none; }
.rack-wrap::-webkit-scrollbar { width: 0; height: 0; display: none; }

.side-panel { min-height: 0; display: flex; flex-direction: column; gap: 8px; overflow: hidden; }

.select { display: flex; flex-direction: column; gap: 4px; padding: 4px 0; }
.select select {
  width: 100%;
  box-sizing: border-box;
  padding: 4px 6px;
  border-radius: 4px;
  border: 1px solid #455f87;
  background: #263740;
  color: #d7ecfb;
  font-size: 11px;
}

.info { flex: 1; min-height: 0; display: flex; flex-direction: column; gap: 8px; overflow: hidden; }

.usage { font-size: 11px; color: #9fd7ff; }

.rack {
  flex: 1;
  width: 100%;
  height: fit-content;
  display: grid;
  grid-template-columns: 30px 1fr 30px;
  padding: 4px;
  border: 1px solid #455f87;
  border-radius: 4px;
  background: linear-gradient(180deg, var(--panel), var(--panel-soft));
}

.rack-side { display: grid; text-align: center; background-color: rgba(47, 47, 106, 0.5); }

.scale-cell {
  display: flex;
  align-items: center;
  justify-content: center;
  border-right: 1px solid #404060;
}

.rack-side.right .scale-cell { border-right: 0; border-left: 1px solid #404060; }

.last-cell { border-bottom: 1px solid #404060; }

.side {
  margin: 0;
  padding: 0;
  text-align: center;
  white-space: nowrap;
  font-size: 10px;
  color: #40c0ff;
  text-shadow: 0 0 5px rgba(0, 200, 255, 0.8);
}

.rack-main { display: grid; border: 1px solid #455f87; }

.cell-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  background-color: rgba(20, 20, 40, 0.3);
  font-size: 10px;
  color: #6688aa;
  text-align: center;
}

.cell-device {
  z-index: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  margin: 0 1px;
  padding: 0 4px;
  border: 1px solid #60ffcc;
  border-radius: 4px;
  background: rgba(10, 20, 40, 0.7);
  color: #a0ffdd;
  font-size: 10px;
  font-weight: 500;
  text-align: center;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.detail {
  flex: 1;
  min-height: 0;
  border: 1px solid rgba(111, 244, 255, 0.14);
  border-radius: 12px;
  padding: 10px;
  font-size: 12px;
  color: #d7ecfb;
  overflow: hidden;
}

.detail h4 { margin: 0 0 8px; font-size: 13px; color: #ecf7ff; }
.detail p { margin: 6px 0; word-break: break-all; }
.detail .hint { color: #88a9c8; }
</style>
