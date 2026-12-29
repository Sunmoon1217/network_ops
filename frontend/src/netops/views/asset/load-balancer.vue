<script setup lang="ts">
/**
 * 负载均衡资产（/asset/load-balancer）：sync_soft_assets 从 LTM 虚拟服务器与云 SLB
 * 监听归并产出的软资产（归一键 VIP#port），只读。
 *
 * 展开行 = 证据链（T4 详情展开）：按归一键反查配置行、覆盖 LTM 全部参数——
 * 虚拟服务器（名称 / 地址 / 端口 / 掩码 / 协议 / 状态 / 源地址 / SNAT / 会话保持 /
 * Profile / iRule / 关联池）→ 池（负载模式 / 监控）→ 成员（名称 / 地址 / 端口）；
 * 云 SLB 资产附监听段（实例 / 监听 / 服务器组 / 后端）。按需懒加载。
 */
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import { getLoadBalancerServiceEvidence, getLoadBalancerServices } from '@/api/asset'

import type { LoadBalancerServiceAsset, LbServiceEvidence } from '@/types'

const { data, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } =
  useCrudApi()
const onlyInconsistent = ref(false)
const filterStatus = ref('')
/** 环境筛选：all 不过滤（接口不传 environment），生产 / 测试按归并时判定的环境过滤 */
const environmentFilter = ref<'all' | 'prod' | 'test'>('all')

const statusOptions = [
  { label: '启用', value: 'enabled' },
  { label: '停用', value: 'disabled' },
]

const fetchAll = () =>
  fetchData(() =>
    getLoadBalancerServices(
      pageParams({
        inconsistent: onlyInconsistent.value ? 'true' : undefined,
        status: filterStatus.value || undefined,
        environment: environmentFilter.value === 'all' ? undefined : environmentFilter.value,
      }),
    ),
  )

watch([onlyInconsistent, filterStatus, environmentFilter], resetAndFetch)

/** 证据链按需加载：展开某一行时才反查该 VIP#port 的配置行（避免整页 N+1） */
const evidenceMap = ref<Record<number, LbServiceEvidence>>({})
const evidenceLoading = ref<Record<number, boolean>>({})

const loadEvidence = async (row: LoadBalancerServiceAsset) => {
  if (evidenceMap.value[row.id] || evidenceLoading.value[row.id]) return
  evidenceLoading.value[row.id] = true
  try {
    const res = await getLoadBalancerServiceEvidence(row.id)
    evidenceMap.value[row.id] = res.data as LbServiceEvidence
  } catch {
    evidenceMap.value[row.id] = { asset_key: row.asset_key, vip: row.vip, port: row.port, sources: [], cloud: [] }
    ElMessage.error('获取证据链失败')
  } finally {
    evidenceLoading.value[row.id] = false
  }
}

const formatTarget = (ip: string, port: string) => (ip ? (port ? `${ip}#${port}` : ip) : '')

onMounted(fetchAll)
</script>

<template>
  <PageLayout title="负载均衡资产">
    <template #actions>
      <el-select v-model="filterStatus" placeholder="状态" clearable style="width: 110px">
        <el-option v-for="status in statusOptions" :key="status.value" :label="status.label" :value="status.value" />
      </el-select>
      <el-select v-model="environmentFilter" style="width: 120px">
        <el-option label="环境：全部" value="all" />
        <el-option label="生产环境" value="prod" />
        <el-option label="测试环境" value="test" />
      </el-select>
      <el-switch v-model="onlyInconsistent" active-text="仅看配置不一致" />
      <el-input v-model="search" placeholder="搜索 VIP / 端口 / CI 标识" clearable style="width: 230px" />
    </template>
    <div class="table-wrapper">
      <DataTable
        :table-key="TABLE_KEYS.assetLoadBalancers"
        :data="data"
        :loading="loading"
        @expand-change="loadEvidence"
      >
        <DataColumn type="expand" label="">
          <template #default="{ row }">
            <div class="panel">
              <div class="panel-row"><span class="cell-k">关联池：</span>{{ row.pools.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">成员：</span>{{ row.members.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">Profile：</span>{{ row.profiles.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">iRule：</span>{{ row.rules.join('、') || '—' }}</div>
              <div class="panel-row"><span class="cell-k">部署设备：</span>{{ row.devices.join('、') || '—' }}</div>
              <div v-if="row.inconsistent" class="panel-row">
                <span class="cell-k">冲突字段：</span>{{ row.conflict_fields.join('、') }}
              </div>

              <el-skeleton v-if="evidenceLoading[row.id]" :rows="3" animated class="evidence" />
              <template v-else-if="evidenceMap[row.id]">
                <el-empty
                  v-if="!evidenceMap[row.id].sources.length && !evidenceMap[row.id].cloud.length"
                  description="配置里还没有匹配这个 VIP#端口的虚拟服务器或云监听"
                  :image-size="60"
                />
                <template v-for="source in evidenceMap[row.id].sources" :key="source.device">
                  <div class="section-title">
                    设备 <span class="mono">{{ source.device }}</span>
                    <span class="muted">虚拟服务器 {{ source.virtual_server.name }}</span>
                  </div>
                  <el-descriptions :column="3" size="small" border class="vs-params">
                    <el-descriptions-item label="名称">{{ source.virtual_server.name }}</el-descriptions-item>
                    <el-descriptions-item label="地址#端口">
                      <span class="mono">{{ formatTarget(source.virtual_server.vs_address, source.virtual_server.vs_port) }}</span>
                    </el-descriptions-item>
                    <el-descriptions-item label="掩码">{{ source.virtual_server.mask || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="协议">{{ source.virtual_server.protocol || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="状态">
                      <el-tag
                        v-if="source.virtual_server.status"
                        :type="source.virtual_server.status === 'enabled' ? 'success' : 'info'"
                        size="small"
                      >
                        {{ source.virtual_server.status }}
                      </el-tag>
                      <span v-else>—</span>
                    </el-descriptions-item>
                    <el-descriptions-item label="源地址">{{ source.virtual_server.source || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="SNAT 类型">{{ source.virtual_server.snat_type || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="SNAT 池">{{ source.virtual_server.snat_pool || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="会话保持">{{ source.virtual_server.persist || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="关联池">{{ source.virtual_server.pool || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="Profile" :span="2">{{ source.virtual_server.profiles.join('、') || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="iRule" :span="3">{{ source.virtual_server.rules.join('、') || '—' }}</el-descriptions-item>
                  </el-descriptions>
                  <template v-if="source.pool">
                    <div class="pool-head">
                      <span class="mono strong">{{ source.pool.name }}</span>
                      <span class="muted">负载模式 {{ source.pool.mode || '—' }} · 监控 {{ source.pool.monitors.join('、') || '—' }}</span>
                    </div>
                    <el-table v-if="source.pool.members.length" :data="source.pool.members" size="small" class="member-table">
                      <el-table-column prop="name" label="成员名称" min-width="160" show-overflow-tooltip />
                      <el-table-column prop="address" label="地址" min-width="150">
                        <template #default="{ row: member }">
                          <span class="mono">{{ member.address }}</span>
                        </template>
                      </el-table-column>
                      <el-table-column prop="port" label="端口" width="90">
                        <template #default="{ row: member }">{{ member.port || '—' }}</template>
                      </el-table-column>
                    </el-table>
                    <div v-else class="panel-row muted">该池没有成员</div>
                  </template>
                  <div v-else-if="source.virtual_server.pool" class="panel-row">
                    <el-tag type="danger" size="small">池 {{ source.virtual_server.pool }} 未找到</el-tag>
                  </div>
                </template>

                <template v-for="(cloud, index) in evidenceMap[row.id].cloud" :key="cloud.load_balancer.load_balancer_id">
                  <div class="section-title">
                    云 SLB <span class="mono">{{ cloud.load_balancer.load_balancer_id }}</span>
                    <span class="muted">
                      {{ cloud.load_balancer.load_balancer_name || '—' }} · 监听 {{ cloud.listener.protocol }}:{{ cloud.listener.port }}
                    </span>
                  </div>
                  <el-descriptions :column="3" size="small" border class="vs-params">
                    <el-descriptions-item label="实例名称">{{ cloud.load_balancer.load_balancer_name || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="实例状态">{{ cloud.load_balancer.load_balancer_status || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="服务地址">
                      <span class="mono">{{ cloud.load_balancer.address || '—' }}</span>
                    </el-descriptions-item>
                    <el-descriptions-item label="地址类型">{{ cloud.load_balancer.address_type || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="网络类型">{{ cloud.load_balancer.network_type || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="地域 / VPC">
                      {{ cloud.load_balancer.region_id || '—' }} / {{ cloud.load_balancer.vpc_id || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="监听协议">{{ cloud.listener.protocol }}</el-descriptions-item>
                    <el-descriptions-item label="监听状态">{{ cloud.listener.status || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="后端端口">{{ cloud.listener.backend_port || '—' }}</el-descriptions-item>
                    <el-descriptions-item label="服务器组" :span="2">
                      {{ cloud.server_group ? `${cloud.server_group.name}（${cloud.server_group.group_type}）` : cloud.listener.server_group_name || '—' }}
                    </el-descriptions-item>
                    <el-descriptions-item label="描述">{{ cloud.listener.description || '—' }}</el-descriptions-item>
                  </el-descriptions>
                  <el-table v-if="cloud.backends.length" :data="cloud.backends" size="small" class="member-table">
                    <el-table-column prop="server_id" label="后端 ID" min-width="140" show-overflow-tooltip />
                    <el-table-column prop="address" label="地址" min-width="140">
                      <template #default="{ row: backend }">
                        <span class="mono">{{ backend.address || '—' }}</span>
                      </template>
                    </el-table-column>
                    <el-table-column prop="port" label="端口" width="80">
                      <template #default="{ row: backend }">{{ backend.port || '—' }}</template>
                    </el-table-column>
                    <el-table-column prop="weight" label="权重" width="70">
                      <template #default="{ row: backend }">{{ backend.weight ?? '—' }}</template>
                    </el-table-column>
                    <el-table-column prop="server_type" label="类型" width="80">
                      <template #default="{ row: backend }">{{ backend.server_type || '—' }}</template>
                    </el-table-column>
                    <el-table-column prop="is_backup" label="备机" width="70">
                      <template #default="{ row: backend }">{{ backend.is_backup ? '是' : '否' }}</template>
                    </el-table-column>
                  </el-table>
                </template>
              </template>
            </div>
          </template>
        </DataColumn>
        <DataColumn prop="asset_key" label="VIP#端口" min-width="200" show-overflow-tooltip />
        <DataColumn prop="protocol" label="协议" width="90">
          <template #default="{ row }">{{ row.protocol || '—' }}</template>
        </DataColumn>
        <DataColumn prop="environment" label="环境" width="90">
          <template #default="{ row }">
            <el-tag :type="row.environment === 'test' ? 'warning' : 'success'" size="small">
              {{ row.environment === 'test' ? '测试' : '生产' }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="status" label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="row.status === 'enabled' ? 'success' : 'info'" size="small">
              {{ row.status || '—' }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="pools" label="关联池" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.pools.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="members" label="成员（IP#端口）" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ row.members.join('、') || '—' }}</template>
        </DataColumn>
        <DataColumn prop="devices" label="部署设备" min-width="170" show-overflow-tooltip>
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
.vs-params { margin-bottom: 8px; max-width: 900px; }
.pool-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.member-table { max-width: 900px; margin-bottom: 6px; }

.mono { font-family: Menlo, Consolas, monospace; font-size: 12px; }
.strong { font-weight: 600; }
.muted { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
