<script setup lang="ts">
/**
 * 域名资产关联关系查询（/tools/internet-asset，原「互联网资产分析」）。
 *
 * 2026-12 改为资产驱动：主体是域名资产（DomainAsset）列表——域名清单与归一键
 * （FQDN）由 sync_soft_assets 从 GTM 配置行归并产出；展开行按需调链路接口，
 * 后端按 FQDN 跨设备实时解析「域名 → GTM 池/成员 → VIP → LLB → SLB → 服务器」
 * 并扁平化成行（负责人按链路最后的 IP 现查 ServerOwner）。不再按 GSLB 设备
 * 触发分析、不再有缓存，配置或负责人改动展开即见。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getDomainAssets, getInternetAssetChain } from '@/api/asset'
import api from '@/api/index'

import { formatTarget } from '@/types'

import type { DomainAsset, GslbDeviceOption, InternetChainPayload, InternetChainRow } from '@/types'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } = useCrudApi()

const onlyInconsistent = ref(false)
/** 过滤值是设备主机名（域名资产 API 的 device 参数按 hostname 精确过滤） */
const filterDevice = ref('')
const devices = ref<GslbDeviceOption[]>([])
const devicesLoading = ref(false)

const fetchAll = () =>
  fetchData(() =>
    getDomainAssets(
      pageParams({
        inconsistent: onlyInconsistent.value ? 'true' : undefined,
        device: filterDevice.value || undefined,
      }),
    ),
  )

watch([onlyInconsistent, filterDevice], resetAndFetch)

/** 链路按需加载：展开某一行时才解析该域名的链路（避免整页 N+1） */
const chainMap = ref<Record<number, InternetChainPayload>>({})
const chainLoading = ref<Record<number, boolean>>({})

const loadChain = async (row: DomainAsset) => {
  if (chainMap.value[row.id] || chainLoading.value[row.id]) return
  chainLoading.value[row.id] = true
  try {
    const res = await getInternetAssetChain(row.id)
    chainMap.value[row.id] = res.data as InternetChainPayload
  } catch (e: any) {
    chainMap.value[row.id] = { id: row.id, fqdn: row.fqdn, rtypes: [], devices: [], wideip_count: 0, rows: [] }
    ElMessage.error(e?.response?.data?.error || '获取链路失败')
  } finally {
    chainLoading.value[row.id] = false
  }
}

/** 链路最后一跳的服务器「地址#端口」：两级取 SLB 池成员，一级取 LLB 池成员，断链时回退到 GTM */
const serverTarget = (row: Partial<InternetChainRow>): string => {
  if (row.slb_member_address) return formatTarget(row.slb_member_address, row.slb_member_port!)
  if (row.llb_member_address) return formatTarget(row.llb_member_address, row.llb_member_port!)
  return formatTarget(row.gtm_ip!, row.gtm_port!)
}

/** 链路行状态标签：解析成功不带标签，断链 / 提示按内容归类 */
const noteTag = (note: string | undefined): { type: 'success' | 'danger' | 'warning' | 'info'; text: string } | null => {
  if (!note) return null
  if (note.includes('GTM 虚拟服务器未找到')) return { type: 'danger', text: 'GTM VS 未找到' }
  if (note.includes('无对应 LTM 虚拟服务器')) return { type: 'warning', text: '无对应 LTM VS' }
  if (note.includes('未找到')) return { type: 'danger', text: note }
  return { type: 'info', text: note }
}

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
 * 导出当前过滤条件下的链路为 xlsx。
 *
 * 文件由后端用 openpyxl 生成（前端因此不需要引入 xlsx 依赖），
 * 这里只负责把响应体当 Blob 下载；过滤参数与列表一致。
 */
const exportLoading = ref(false)
const handleExport = async () => {
  exportLoading.value = true
  try {
    const res = await api.get('/api/analysis/internet-analysis/export/', {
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
    link.download = 'internet-assets.xlsx'
    link.click()
    URL.revokeObjectURL(url)
  } catch {
    ElMessage.error('导出失败')
  } finally {
    exportLoading.value = false
  }
}

onMounted(() => {
  fetchDevices()
  fetchAll()
})
</script>

<template>
  <PageLayout title="域名资产关联关系查询">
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
      <el-input v-model="search" placeholder="搜索域名 / CI 标识" clearable style="width: 220px" />
      <el-button :loading="exportLoading" @click="handleExport">导出 xlsx</el-button>
      <el-button :loading="loading" @click="refetch">刷新</el-button>
    </template>

    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.internetAsset" :data="data" :loading="loading" @expand-change="loadChain">
        <DataColumn type="expand" label="">
          <template #default="{ row }">
            <div class="panel">
              <el-skeleton v-if="chainLoading[row.id]" :rows="3" animated />
              <template v-else-if="chainMap[row.id]">
                <div class="panel-title">
                  <span class="mono strong">{{ chainMap[row.id].fqdn }}</span>
                  <span class="muted">
                    WideIP {{ chainMap[row.id].wideip_count }} 个 · 链路 {{ chainMap[row.id].rows.length }} 条 ·
                    部署设备 {{ chainMap[row.id].devices.join('、') || '—' }}
                  </span>
                </div>
                <el-empty
                  v-if="!chainMap[row.id].rows.length"
                  description="没有解析到链路：配置里还没有这个域名的 GTM 记录"
                  :image-size="60"
                />
                <el-table v-else :data="chainMap[row.id].rows" size="small" class="chain-table">
                  <el-table-column prop="wideip" label="域名" min-width="200" show-overflow-tooltip>
                    <template #default="{ row: chain }">
                      <span class="mono strong">{{ chain.wideip || '-' }}</span>
                      <el-tag v-if="chain.rtype" size="small" type="info" class="tag-gap">{{ chain.rtype }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="LLB_VS地址#端口" min-width="160">
                    <template #default="{ row: chain }">
                      <span v-if="chain.llb_address" class="mono">{{ formatTarget(chain.llb_address, chain.llb_port) }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="llb_rules" label="LLB_Rule规则" min-width="150" show-overflow-tooltip>
                    <template #default="{ row: chain }">
                      <span v-if="chain.llb_rules" class="mono">{{ chain.llb_rules }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="SLB_VS地址#端口" min-width="160">
                    <template #default="{ row: chain }">
                      <span v-if="chain.slb_address" class="mono">{{ formatTarget(chain.slb_address, chain.slb_port) }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="slb_rules" label="SLB_Rule规则" min-width="150" show-overflow-tooltip>
                    <template #default="{ row: chain }">
                      <span v-if="chain.slb_rules" class="mono">{{ chain.slb_rules }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="服务器地址#端口" min-width="160">
                    <template #default="{ row: chain }">
                      <span v-if="serverTarget(chain)" class="mono">{{ serverTarget(chain) }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="owner" label="负责人" width="100">
                    <template #default="{ row: chain }">
                      <span v-if="chain.owner">{{ chain.owner }}</span>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="note" label="说明" min-width="140" show-overflow-tooltip>
                    <template #default="{ row: chain }">
                      <el-tag v-if="noteTag(chain.note)" :type="noteTag(chain.note)!.type" size="small">
                        {{ noteTag(chain.note)!.text }}
                      </el-tag>
                      <span v-else class="muted">-</span>
                    </template>
                  </el-table-column>
                </el-table>
              </template>
              <div v-else class="muted">展开后加载该域名的解析链路…</div>
            </div>
          </template>
        </DataColumn>
        <DataColumn prop="fqdn" label="域名" min-width="220" fixed show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono strong">{{ row.fqdn || '-' }}</span>
          </template>
        </DataColumn>
        <DataColumn prop="rtypes" label="记录类型" width="110">
          <template #default="{ row }">
            <el-tag v-for="rtype in row.rtypes" :key="rtype" size="small" class="tag-gap">{{ rtype }}</el-tag>
            <span v-if="!row.rtypes.length">—</span>
          </template>
        </DataColumn>
        <DataColumn prop="lb_mode" label="负载算法" width="120">
          <template #default="{ row }">{{ row.lb_mode || '—' }}</template>
        </DataColumn>
        <DataColumn prop="vips" label="GTM VIP" min-width="190" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vips.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="devices" label="部署设备" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.devices.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="inconsistent" label="一致性" width="90">
          <template #default="{ row }">
            <el-tag :type="row.inconsistent ? 'warning' : 'success'" size="small">
              {{ row.inconsistent ? '不一致' : '一致' }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="ci_id" label="CI 标识" width="150" />
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
  </PageLayout>
</template>

<style scoped>
.table-wrapper { flex: 1; min-height: 0; background: var(--el-bg-color); border-radius: 8px; overflow: hidden; }
.panel { padding: 4px 12px 8px 48px; }
.panel-title { display: flex; align-items: baseline; gap: 10px; margin: 4px 0 8px; }
.chain-table { width: 100%; }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
.tag-gap { margin-right: 4px; }
</style>
