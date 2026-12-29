<script setup lang="ts">
/**
 * 域名资产（/asset/domain）：sync_soft_assets 从 GTM 配置行归并产出的软资产，只读。
 *
 * 一行 = fqdn + 记录类型 + 内外网（同一 FQDN 在不同维度可拆多行）。展开行 = 证据链
 * （T4 详情展开）：按资产维度反查配置行、覆盖 GTM 全部参数——
 * WideIP（记录类型 / 负载算法 / 池及 order、ratio）→ 池（lb / alternate / fallback
 * 模式、回退 IP、TTL、监控）→ 成员（状态 / order / ratio / 监控）→ 解析到的
 * GTM 虚拟服务器（地址 / 端口 / 监控 / 启用）与 GTM 服务器（数据中心 / 监控 / 产品类型）。
 * 按需懒加载，展开时才调证据接口。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getDomainAssetEvidence, getDomainAssets } from '@/api/asset'

import type { DomainAsset, DomainEvidence } from '@/types'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } =
  useCrudApi()
const onlyInconsistent = ref(false)
/** 内外网维度切换：all 不过滤（接口不传 scope），同一 FQDN 在内外网各成一行 */
const scopeFilter = ref<'all' | 'internal' | 'external'>('all')
/** 环境筛选：all 不过滤（接口不传 environment），生产 / 测试按归并时判定的环境过滤 */
const environmentFilter = ref<'all' | 'prod' | 'test'>('all')

const fetchAll = () =>
  fetchData(() =>
    getDomainAssets(
      pageParams({
        inconsistent: onlyInconsistent.value ? 'true' : undefined,
        scope: scopeFilter.value === 'all' ? undefined : scopeFilter.value,
        environment: environmentFilter.value === 'all' ? undefined : environmentFilter.value,
      }),
    ),
  )

watch(onlyInconsistent, resetAndFetch)
watch(scopeFilter, resetAndFetch)
watch(environmentFilter, resetAndFetch)

/** 证据链按需加载：展开某一行时才反查该域名的配置行（避免整页 N+1） */
const evidenceMap = ref<Record<number, DomainEvidence>>({})
const evidenceLoading = ref<Record<number, boolean>>({})

const loadEvidence = async (row: DomainAsset) => {
  if (evidenceMap.value[row.id] || evidenceLoading.value[row.id]) return
  evidenceLoading.value[row.id] = true
  try {
    const res = await getDomainAssetEvidence(row.id)
    evidenceMap.value[row.id] = res.data as DomainEvidence
  } catch {
    evidenceMap.value[row.id] = { fqdn: row.fqdn, rtype: row.rtype, scope: row.scope, sources: [] }
    ElMessage.error('获取证据链失败')
  } finally {
    evidenceLoading.value[row.id] = false
  }
}

const formatTarget = (ip: string, port: string) => (ip ? (port ? `${ip}#${port}` : ip) : '')

/** 内外网取值 → 显示文案 */
const scopeLabel = (scope: string) => (scope === 'external' ? '外网' : '内网')

onMounted(fetchAll)
</script>

<template>
  <PageLayout title="域名资产">
    <template #actions>
      <el-radio-group v-model="scopeFilter">
        <el-radio-button value="all">全部</el-radio-button>
        <el-radio-button value="internal">内网</el-radio-button>
        <el-radio-button value="external">外网</el-radio-button>
      </el-radio-group>
      <el-select v-model="environmentFilter" style="width: 120px">
        <el-option label="环境：全部" value="all" />
        <el-option label="生产环境" value="prod" />
        <el-option label="测试环境" value="test" />
      </el-select>
      <el-switch v-model="onlyInconsistent" active-text="仅看配置不一致" />
      <el-input v-model="search" placeholder="搜索域名 / CI 标识" clearable style="width: 220px" />
    </template>
    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.assetDomains" :data="data" :loading="loading" @expand-change="loadEvidence">
        <DataColumn type="expand" label="">
          <template #default="{ row }">
            <div class="panel">
              <div class="panel-row"><span class="cell-k">关联 VIP：</span>{{ row.vips.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">关联池：</span>{{ row.pools.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">回退 IP：</span>{{ row.fallback_ips.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">部署设备：</span>{{ row.devices.join('、') || '—' }}</div>
              <div v-if="row.inconsistent" class="panel-row">
                <span class="cell-k">冲突字段：</span>{{ row.conflict_fields.join('、') }}
              </div>

              <el-skeleton v-if="evidenceLoading[row.id]" :rows="3" animated class="evidence" />
              <template v-else-if="evidenceMap[row.id]">
                <el-empty
                  v-if="!evidenceMap[row.id].sources.length"
                  description="配置里还没有这个域名的 GTM WideIP 记录"
                  :image-size="60"
                />
                <template v-for="source in evidenceMap[row.id].sources" :key="source.device">
                  <div class="section-title">
                    设备 <span class="mono">{{ source.device }}</span>
                    <span class="muted">
                      WideIP {{ source.wideip.name }} · 记录类型 {{ source.wideip.rtype }} · 负载算法
                      {{ source.wideip.lb_mode || '—' }}
                    </span>
                  </div>
                  <div v-for="pool in source.pools" :key="`${source.device}-${pool.name}`" class="pool-block">
                    <div class="pool-head">
                      <span class="mono strong">{{ pool.name }}</span>
                      <el-tag v-if="!pool.found" type="danger" size="small">池未找到</el-tag>
                    </div>
                    <el-descriptions v-if="pool.found" :column="3" size="small" border class="pool-params">
                      <el-descriptions-item label="负载算法">{{ pool.lb_mode || '—' }}</el-descriptions-item>
                      <el-descriptions-item label="备选模式">{{ pool.alternate_mode || '—' }}</el-descriptions-item>
                      <el-descriptions-item label="回退模式">{{ pool.fallback_mode || '—' }}</el-descriptions-item>
                      <el-descriptions-item label="回退 IP">{{ pool.fallback_ip || '—' }}</el-descriptions-item>
                      <el-descriptions-item label="TTL">{{ pool.ttl ?? '—' }}</el-descriptions-item>
                      <el-descriptions-item label="监控">{{ pool.monitor.join('、') || '—' }}</el-descriptions-item>
                    </el-descriptions>
                    <el-table
                      v-if="pool.found && pool.members.length"
                      :data="pool.members"
                      size="small"
                      class="member-table"
                    >
                      <el-table-column label="成员（服务器:虚拟服务器）" min-width="170" show-overflow-tooltip>
                        <template #default="{ row: member }">
                          <span class="mono">{{ member.server }}:{{ member.vserver }}</span>
                        </template>
                      </el-table-column>
                      <el-table-column prop="status" label="状态" width="80">
                        <template #default="{ row: member }">
                          <el-tag v-if="member.status" :type="member.status === 'enabled' ? 'success' : 'info'" size="small">
                            {{ member.status }}
                          </el-tag>
                          <span v-else class="muted">—</span>
                        </template>
                      </el-table-column>
                      <el-table-column prop="order" label="Order" width="70">
                        <template #default="{ row: member }">{{ member.order ?? '—' }}</template>
                      </el-table-column>
                      <el-table-column prop="ratio" label="Ratio" width="70">
                        <template #default="{ row: member }">{{ member.ratio ?? '—' }}</template>
                      </el-table-column>
                      <el-table-column prop="monitor" label="成员监控" width="110">
                        <template #default="{ row: member }">{{ member.monitor || '—' }}</template>
                      </el-table-column>
                      <el-table-column label="GTM 虚拟服务器" min-width="150">
                        <template #default="{ row: member }">
                          <template v-if="member.target">
                            <span class="mono">{{ formatTarget(member.target.ip_address, member.target.port) }}</span>
                            <span class="muted">（{{ member.target.name }} · 监控 {{ member.target.monitor || '—' }}）</span>
                          </template>
                          <el-tag v-else type="danger" size="small">未找到</el-tag>
                        </template>
                      </el-table-column>
                      <el-table-column label="启用" width="70">
                        <template #default="{ row: member }">
                          <span v-if="member.target">{{ member.target.enabled ? '是' : '否' }}</span>
                          <span v-else class="muted">—</span>
                        </template>
                      </el-table-column>
                      <el-table-column label="数据中心" width="100">
                        <template #default="{ row: member }">{{ member.target?.server.datacenter || '—' }}</template>
                      </el-table-column>
                      <el-table-column label="服务器监控" width="110">
                        <template #default="{ row: member }">{{ member.target?.server.monitor || '—' }}</template>
                      </el-table-column>
                      <el-table-column label="产品类型" width="90">
                        <template #default="{ row: member }">{{ member.target?.server.server_type || '—' }}</template>
                      </el-table-column>
                    </el-table>
                    <div v-else-if="pool.found" class="panel-row muted">该池没有成员</div>
                  </div>
                </template>
              </template>
            </div>
          </template>
        </DataColumn>
        <DataColumn prop="fqdn" label="域名" min-width="220" show-overflow-tooltip />
        <DataColumn prop="scope" label="内外网" width="90">
          <template #default="{ row }">
            <el-tag :type="row.scope === 'external' ? 'warning' : 'info'" size="small">{{ scopeLabel(row.scope) }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="environment" label="环境" width="90">
          <template #default="{ row }">
            <el-tag :type="row.environment === 'test' ? 'warning' : 'success'" size="small">
              {{ row.environment === 'test' ? '测试' : '生产' }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="rtype" label="记录类型" width="110">
          <template #default="{ row }">{{ row.rtype || '—' }}</template>
        </DataColumn>
        <DataColumn prop="lb_mode" label="负载算法" width="130" />
        <DataColumn prop="ttl" label="TTL" width="80">
          <template #default="{ row }">{{ row.ttl ?? '—' }}</template>
        </DataColumn>
        <DataColumn prop="pools" label="关联池" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.pools.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="vips" label="关联 VIP" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vips.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="devices" label="部署设备" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.devices.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="inconsistent" label="一致性" width="100">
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
.panel { padding: 4px 0 4px 48px; }
.panel-row { line-height: 24px; color: var(--el-text-color-regular); }
.cell-k { color: var(--el-text-color-secondary); }

.evidence { margin-top: 10px; max-width: 480px; }
.section-title { margin: 12px 0 6px; font-weight: 600; }
.pool-block { margin: 8px 0 14px; }
.pool-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.pool-params { margin-bottom: 8px; max-width: 760px; }
.member-table { max-width: 1020px; }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
