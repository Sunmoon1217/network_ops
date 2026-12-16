<script setup lang="ts">
/**
 * 域名资产关联关系查询（全字段）（/tools/internet-asset-soft，原「互联网资产明细」）：
 * 域名 → 负载均衡 → 服务所有者的软资产全字段大表，一行 = 一条完整链路。
 * 后端 /api/analysis/internet-analysis-soft/ 全量解析 + 分页返回（build_soft_rows），
 * 行是全量口径——CI、各段设备名、is_active、mask、SNAT 等字段后端保留但本页不
 * 展示；地址与端口已合并成 `地址#端口`。列口径见 handbook/analysis.md「软资产全字段大表」。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getInternetAssetSoftRows } from '@/api/asset'
import api from '@/api/index'

import type { GslbDeviceOption } from '@/types'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } = useCrudApi()

const onlyInconsistent = ref(false)
/** 过滤值是设备主机名（域名资产 API 的 device 参数按 hostname 精确过滤） */
const filterDevice = ref('')
const devices = ref<GslbDeviceOption[]>([])
const devicesLoading = ref(false)

const fetchAll = () =>
  fetchData(() =>
    getInternetAssetSoftRows(
      pageParams({
        inconsistent: onlyInconsistent.value ? 'true' : undefined,
        device: filterDevice.value || undefined,
      }),
    ),
  )

watch([onlyInconsistent, filterDevice], resetAndFetch)

/** 下拉项文案：主机名（· 安全区） */
const deviceLabel = (device: GslbDeviceOption) => {
  const zone = device.security_zone_name ? ` · ${device.security_zone_name}` : ''
  return `${device.hostname}${zone}`
}

/** 加载 GSLB 设备下拉（仅 gslb 类型），用于按部署设备过滤 */
const fetchDevices = async () => {
  devicesLoading.value = true
  try {
    const res = await api.get('/api/assets/devices/', { params: { device_type: 'gslb', page_size: 500 } })
    devices.value = res.data?.results ?? res.data ?? []
  } catch {
    devices.value = []
  } finally {
    devicesLoading.value = false
  }
}

/**
 * 导出当前过滤条件下的全字段大表为 xlsx（列序与页面展示列一致）。
 *
 * 文件由后端用 openpyxl 生成（前端因此不需要引入 xlsx 依赖），
 * 这里只负责把响应体当 Blob 下载；过滤参数与列表一致。
 */
const exportLoading = ref(false)
const handleExport = async () => {
  exportLoading.value = true
  try {
    const res = await api.get('/api/analysis/internet-analysis-soft/export/', {
      params: {
        search: search.value || undefined,
        device: filterDevice.value || undefined,
        inconsistent: onlyInconsistent.value ? 'true' : undefined,
      },
      responseType: 'blob',
    })
    const url = URL.createObjectURL(res.data as Blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'domain-asset-relations.xlsx'
    link.click()
    URL.revokeObjectURL(url)
  } catch {
    ElMessage.error('导出失败')
  } finally {
    exportLoading.value = false
  }
}

/** 链路行状态标签：解析成功不带标签，断链 / 提示按内容归类 */
const noteTag = (note: string | undefined): { type: 'success' | 'danger' | 'warning' | 'info'; text: string } | null => {
  if (!note) return null
  if (note.includes('GTM 虚拟服务器未找到')) return { type: 'danger', text: 'GTM VS 未找到' }
  if (note.includes('无对应 LTM 虚拟服务器')) return { type: 'warning', text: '无对应 LTM VS' }
  if (note.includes('未找到')) return { type: 'danger', text: note }
  return { type: 'info', text: note }
}

// —— 列配置：普通文本列走 v-for 统一渲染（空值显示 -，list 列数组顿号连接） ——

interface SoftColumn {
  prop: string
  label: string
  minWidth: number
  mono?: boolean
  list?: boolean
}

const cellText = (row: Record<string, any>, col: SoftColumn): string => {
  const value = row[col.prop]
  if (col.list) return Array.isArray(value) ? value.filter(Boolean).join('、') : ''
  return value === null || value === undefined ? '' : String(value)
}

const boolText = (value: boolean | null | undefined): string => (value === null || value === undefined ? '' : value ? '启用' : '停用')

const finalTypeText: Record<string, string> = { server: '真实服务器', vs: '中间 VS', gtm_vip: 'GTM VIP' }
const ownerStatusText: Record<string, string> = { enabled: '启用', disabled: '停用' }

const domainColumns: SoftColumn[] = [
  { prop: 'wideip_lb_mode', label: 'WideIP算法', minWidth: 90 },
  { prop: 'pool_order', label: '池Order', minWidth: 70 },
  { prop: 'pool_ratio', label: '池Ratio', minWidth: 70 },
]

const gtmColumns: SoftColumn[] = [
  { prop: 'pool_lb_mode', label: '池算法', minWidth: 90 },
  { prop: 'pool_alternate_mode', label: '池备选', minWidth: 90 },
  { prop: 'pool_fallback_mode', label: '池回退', minWidth: 90 },
  { prop: 'pool_fallback_ip', label: '回退IP', minWidth: 110, mono: true },
  { prop: 'pool_ttl', label: '池TTL', minWidth: 60 },
  { prop: 'pool_monitors', label: '池监控', minWidth: 100, list: true },
  { prop: 'member_order', label: '成员Order', minWidth: 80 },
  { prop: 'member_ratio', label: '成员Ratio', minWidth: 80 },
  { prop: 'member_status', label: '成员状态', minWidth: 80 },
  { prop: 'member_monitor', label: '成员监控', minWidth: 100 },
  { prop: 'gtm_server', label: 'GTM Server', minWidth: 110 },
  { prop: 'gtm_datacenter', label: '数据中心', minWidth: 90 },
  { prop: 'gtm_server_monitor', label: 'Server监控', minWidth: 100 },
  { prop: 'gtm_server_type', label: 'Server类型', minWidth: 90 },
  { prop: 'gtm_target', label: 'GTM VIP', minWidth: 130, mono: true },
  { prop: 'gtm_vs_monitor', label: 'GTM VS监控', minWidth: 100 },
]

/** LTM 三级同构列（l1=LLB / l2=SLB / l3=三级级联），每级同一段列 + 级联标记 */
const levelColumns: SoftColumn[] = [
  { prop: 'name', label: 'VS名', minWidth: 120 },
  { prop: 'target', label: 'VS地址#端口', minWidth: 130, mono: true },
  { prop: 'protocol', label: '协议', minWidth: 60 },
  { prop: 'status', label: 'VS状态', minWidth: 70 },
  { prop: 'source', label: '源地址', minWidth: 90, mono: true },
  { prop: 'persist', label: '会话保持', minWidth: 100 },
  { prop: 'profiles', label: 'Profile', minWidth: 120, list: true },
  { prop: 'rules', label: 'iRule', minWidth: 120, list: true },
  { prop: 'pool_name', label: '池名', minWidth: 120 },
  { prop: 'pool_mode', label: '池算法', minWidth: 90 },
  { prop: 'pool_monitors', label: '池监控', minWidth: 100, list: true },
  { prop: 'member_name', label: '成员名', minWidth: 110 },
  { prop: 'member_target', label: '成员地址#端口', minWidth: 130, mono: true },
]
const levels = ['l1', 'l2', 'l3'] as const
const levelLabels: Record<(typeof levels)[number], string> = { l1: '一级', l2: '二级', l3: '三级' }

onMounted(() => {
  fetchDevices()
  fetchAll()
})
</script>

<template>
  <PageLayout title="域名资产关联关系查询（全字段）">
    <template #actions>
      <el-select
        v-model="filterDevice"
        filterable
        clearable
        placeholder="按部署设备过滤"
        style="width: 220px"
        :loading="devicesLoading"
      >
        <el-option v-for="device in devices" :key="device.id" :label="deviceLabel(device)" :value="device.hostname" />
      </el-select>
      <el-switch v-model="onlyInconsistent" active-text="仅看配置不一致" />
      <el-input v-model="search" placeholder="搜索域名" clearable style="width: 200px" />
      <el-button :loading="exportLoading" @click="handleExport">导出 xlsx</el-button>
      <el-button :loading="loading" @click="refetch">刷新</el-button>
    </template>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.internetAssetSoft" :data="data" :loading="loading">
        <DataColumn prop="wideip" label="域名" min-width="200" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.wideip || '-' }}</span>
            <el-tag v-if="row.rtype" size="small" type="info" class="tag-gap">{{ row.rtype }}</el-tag>
          </template>
        </DataColumn>

        <DataColumn
          v-for="col in domainColumns"
          :key="col.prop"
          :prop="col.prop"
          :label="col.label"
          :min-width="col.minWidth"
          show-overflow-tooltip
        >
          <template #default="{ row }">
            <span :class="{ mono: col.mono }">{{ cellText(row, col) || '-' }}</span>
          </template>
        </DataColumn>

        <DataColumn prop="pool_name" label="池名" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.pool_name">{{ row.pool_name }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.pool_found === false" size="small" type="danger" class="tag-gap">池缺失</el-tag>
          </template>
        </DataColumn>

        <DataColumn
          v-for="col in gtmColumns"
          :key="col.prop"
          :prop="col.prop"
          :label="col.label"
          :min-width="col.minWidth"
          show-overflow-tooltip
        >
          <template #default="{ row }">
            <span :class="{ mono: col.mono }">{{ cellText(row, col) || '-' }}</span>
          </template>
        </DataColumn>

        <DataColumn prop="gtm_vs_name" label="GTM VS" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.gtm_vs_name">{{ row.gtm_vs_name }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.gtm_vs_found === false" size="small" type="danger" class="tag-gap">未找到</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="gtm_vs_enabled" label="GTM VS启用" min-width="90">
          <template #default="{ row }">
            <span v-if="boolText(row.gtm_vs_enabled)">{{ boolText(row.gtm_vs_enabled) }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>

        <template v-for="level in levels" :key="level">
          <DataColumn
            v-for="col in levelColumns"
            :key="`${level}_${col.prop}`"
            :prop="`${level}_${col.prop}`"
            :label="`${levelLabels[level]}·${col.label}`"
            :min-width="col.minWidth"
            show-overflow-tooltip
          >
            <template #default="{ row }">
              <span :class="{ mono: col.mono }">{{ cellText(row, { ...col, prop: `${level}_${col.prop}` }) || '-' }}</span>
            </template>
          </DataColumn>
          <DataColumn :prop="`${level}_matched`" :label="`${levelLabels[level]}·级联`" min-width="70">
            <template #default="{ row }">
              <el-tag v-if="row[`${level}_matched`]" size="small" type="success">已级联</el-tag>
              <span v-else class="muted">-</span>
            </template>
          </DataColumn>
        </template>

        <DataColumn prop="final_target" label="终点地址#端口" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.final_target" class="mono strong">{{ row.final_target }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_type" label="终点类型" min-width="90">
          <template #default="{ row }">
            <span v-if="finalTypeText[row.final_type]">{{ finalTypeText[row.final_type] }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="owner" label="负责人" min-width="100">
          <template #default="{ row }">
            <span v-if="row.owner">{{ row.owner }}</span>
            <span v-else class="muted">-</span>
            <el-tag v-if="row.owner_status === 'disabled'" size="small" type="warning" class="tag-gap">停用</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="owner_status" label="负责人状态" min-width="90">
          <template #default="{ row }">
            <span v-if="ownerStatusText[row.owner_status]">{{ ownerStatusText[row.owner_status] }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="owner_hostname" label="负责人主机名" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.owner_hostname">{{ row.owner_hostname }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="final_ip" label="匹配IP" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.final_ip" class="mono">{{ row.final_ip }}</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="depth" label="链路级数" min-width="80">
          <template #default="{ row }">
            <span v-if="row.depth">{{ row.depth }}级LTM</span>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
        <DataColumn prop="note" label="说明" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <el-tag v-if="noteTag(row.note)" :type="noteTag(row.note)!.type" size="small">{{ noteTag(row.note)!.text }}</el-tag>
            <span v-else class="muted">-</span>
          </template>
        </DataColumn>
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
  </PageLayout>
</template>

<style scoped>
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
.tag-gap { margin-left: 4px; }
</style>
