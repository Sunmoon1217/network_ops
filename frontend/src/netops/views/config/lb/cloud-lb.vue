/**
 * 云平台 SLB（/config/cloud-lb）：阿里云负载均衡的只读配置行。
 *
 * 一页四表：实例是主表，展开行里按实例取「监听 + 协议参数」与「服务器组 + 后端」；
 * 页面底部再给一张实例级修饰对象（ACL / 证书）清单——它们可跨实例复用，
 * 挂在某个实例的展开行里会重复展示。
 *
 * 数据全部只读：写入由后端 manage.py sync_aliyun_slb 负责。
 */
<script setup lang="ts">
import PageLayout from '@/components/PageLayout.vue'
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import DataPagination from '@/components/DataPagination.vue'
import FilterBar from '@/components/FilterBar.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import { useCrudApi } from '@/composables/useCrudApi'
import {
  getAliyunLbBackendServers,
  getAliyunLbListeners,
  getAliyunLbRules,
  getAliyunLbServerGroups,
  getAliyunLoadBalancers,
  getAliyunProfiles,
  getAliyunProtocols,
} from '@/api/config'
import type {
  AliyunLbBackendServer,
  AliyunLbListener,
  AliyunLbRule,
  AliyunLbServerGroup,
  AliyunLoadBalancer,
  AliyunProfile,
  AliyunProfileType,
  AliyunProtocol,
} from '@/types'

const { data: instances, loading, search, page, pageSize, total, fetchData, refetch, pageParams, resetAndFetch } =
  useCrudApi<AliyunLoadBalancer>()

// 实例详情按需加载：展开某一行时才拉它的监听 / 组 / 后端 / 转发规则（避免整页 N+1）
const listenerMap = ref<Record<number, AliyunLbListener[]>>({})
const protocolMap = ref<Record<string, AliyunProtocol>>({})
const groupMap = ref<Record<number, AliyunLbServerGroup[]>>({})
const backendMap = ref<Record<string, AliyunLbBackendServer[]>>({})
const ruleMap = ref<Record<number, AliyunLbRule[]>>({})
const detailLoading = ref<Record<number, boolean>>({})

// 修饰对象是账号级清单，单独一表
const profiles = ref<AliyunProfile[]>([])
const profilesLoading = ref(false)

const PROFILE_LABEL: Record<AliyunProfileType, string> = {
  acl: '访问控制列表',
  server_certificate: '服务器证书',
}
const PROFILE_TAG: Record<AliyunProfileType, 'warning' | 'success'> = {
  acl: 'warning',
  server_certificate: 'success',
}

/** 监听 → 协议参数按「协议:端口」关联（AliyunProtocol 冗余了这两个字段） */
const protocolKey = (protocol: string, port: string) => `${(protocol || '').toUpperCase()}:${port}`

/** 后端标签配色：健康探测异常优先标红，其次备机标黄（health_status 是运行态，可能为空） */
const backendTagType = (backend: AliyunLbBackendServer): 'info' | 'warning' | 'danger' =>
  backend.health_status === 'abnormal' ? 'danger' : backend.is_backup ? 'warning' : 'info'

/** 转发规则的目标组名：从已加载的组清单里查，查不到就退回显示组 ID */
const groupNameOf = (instanceId: number, groupId: string) =>
  (groupMap.value[instanceId] || []).find((group) => group.server_group_id === groupId)?.name || groupId

const loadDetail = async (row: AliyunLoadBalancer) => {
  if (listenerMap.value[row.id] || detailLoading.value[row.id]) return
  detailLoading.value[row.id] = true
  try {
    const [listenerRes, groupRes, protocolRes, ruleRes] = await Promise.all([
      getAliyunLbListeners({ load_balancer: row.load_balancer_id, page_size: 200 }),
      getAliyunLbServerGroups({ load_balancer: row.load_balancer_id, page_size: 200 }),
      getAliyunProtocols({ load_balancer: row.load_balancer_id, page_size: 200 }),
      getAliyunLbRules({ load_balancer: row.load_balancer_id, page_size: 200 }),
    ])
    const listeners: AliyunLbListener[] = listenerRes.data?.results ?? []
    const groups: AliyunLbServerGroup[] = groupRes.data?.results ?? []
    const protocols: AliyunProtocol[] = protocolRes.data?.results ?? []
    listenerMap.value[row.id] = listeners
    groupMap.value[row.id] = groups
    ruleMap.value[row.id] = ruleRes.data?.results ?? []
    protocolMap.value = {
      ...protocolMap.value,
      ...Object.fromEntries(protocols.map((item) => [protocolKey(item.protocol, item.port), item])),
    }

    // 后端按服务器组批量取：每组的后端数很少，逐组一次查询即可
    const backendPairs = await Promise.all(
      groups.map((group) => getAliyunLbBackendServers({ server_group: group.server_group_id, page_size: 200 })),
    )
    const nextBackends = { ...backendMap.value }
    groups.forEach((group, index) => {
      nextBackends[group.server_group_id] = backendPairs[index].data?.results ?? []
    })
    backendMap.value = nextBackends
  } catch {
    ElMessage.error('加载实例详情失败')
  } finally {
    detailLoading.value[row.id] = false
  }
}

const loadProfiles = async () => {
  profilesLoading.value = true
  try {
    const res = await getAliyunProfiles({ page_size: 500 })
    profiles.value = res.data?.results ?? []
  } catch {
    ElMessage.error('加载修饰对象失败')
  } finally {
    profilesLoading.value = false
  }
}

const fetchAll = () => fetchData(() => getAliyunLoadBalancers(pageParams()))

const protocolOf = (listener: Record<string, any>) => protocolMap.value[protocolKey(listener.protocol, listener.port)]
const backendsOf = (group: Record<string, any>) => backendMap.value[group.server_group_id] ?? []

/** payload 摘要：不同类型取最能区分的那几个字段 */
const payloadSummary = (profile: Record<string, any>) => {
  const payload = profile.payload || {}
  if (profile.profile_type === 'acl') {
    const entries = (payload.entries as unknown[] | undefined)?.length ?? 0
    const version = (payload.entry_ip_version as string | undefined) || (payload.address_ip_version as string | undefined) || ''
    const rules = entries ? entries + ' 条规则' : ''
    return [version, rules].filter(Boolean).join(' · ')
  }
  const domain = (payload.domain as string | undefined) || ''
  const expire = (payload.expire_time as string | undefined) || ''
  const expiry = expire ? '到期 ' + expire : ''
  return [domain, expiry].filter(Boolean).join(' · ')
}

const statusTag = (status: string) => (status === 'active' || status === 'running' ? 'success' : 'info') as any

watch(search, resetAndFetch)
onMounted(() => {
  fetchAll()
  loadProfiles()
})
</script>

<template>
  <PageLayout title="云 LB 配置（阿里云）">
    <template #actions>
      <FilterBar
        v-model:search="search"
        :show-device="false"
        search-placeholder="搜索实例 ID / 名称 / 地址 / VPC"
        search-width="280px"
      />
    </template>

    <div class="table-wrapper">
      <DataTable
        :table-key="TABLE_KEYS.cloudLbInstances"
        :data="instances"
        :loading="loading"
        @expand-change="(row: AliyunLoadBalancer) => loadDetail(row)"
      >
        <DataColumn type="expand" label="">
          <template #default="{ row }">
            <div class="panel">
              <el-skeleton v-if="detailLoading[row.id]" :rows="3" animated />
              <template v-else>
                <div class="panel-title">监听（{{ (listenerMap[row.id] || []).length }}）</div>
                <el-table :data="listenerMap[row.id] || []" size="small" class="panel-table">
                  <el-table-column prop="port" label="前端端口" width="100" />
                  <el-table-column prop="protocol" label="协议" width="90" />
                  <el-table-column prop="status" label="状态" width="90">
                    <template #default="{ row: listener }">
                      <el-tag :type="statusTag(listener.status)" size="small">{{ listener.status || '—' }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="server_group_name" label="服务器组" min-width="150" show-overflow-tooltip />
                  <el-table-column label="调度 / 健康检查" min-width="180" show-overflow-tooltip>
                    <template #default="{ row: listener }">
                      <span>{{ protocolOf(listener)?.scheduler || '—' }}</span>
                      <span v-if="protocolOf(listener)?.health_check?.HealthCheck" class="muted">
                        · 健康检查 {{ protocolOf(listener)?.health_check?.HealthCheckType || 'on' }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="TLS / ACL" min-width="180" show-overflow-tooltip>
                    <template #default="{ row: listener }">
                      <span v-if="protocolOf(listener)?.tls_cipher_policy_id">{{ protocolOf(listener)?.tls_cipher_policy_id }}</span>
                      <span v-if="protocolOf(listener)?.acl_id" class="muted"> · ACL {{ protocolOf(listener)?.acl_id }}</span>
                      <span v-if="!protocolOf(listener)?.tls_cipher_policy_id && !protocolOf(listener)?.acl_id">—</span>
                    </template>
                  </el-table-column>
                </el-table>

                <div class="panel-title">服务器组（{{ (groupMap[row.id] || []).length }}）</div>
                <el-table :data="groupMap[row.id] || []" size="small" class="panel-table">
                  <el-table-column prop="name" label="组名" min-width="150" show-overflow-tooltip />
                  <el-table-column prop="group_type" label="类型" width="110">
                    <template #default="{ row: group }">
                      <el-tag :type="group.group_type === 'master_slave' ? 'warning' : 'info'" size="small">
                        {{ group.group_type === 'master_slave' ? '主备' : '普通' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="backend_count" label="后端数" width="90" />
                  <el-table-column label="后端" min-width="320">
                    <template #default="{ row: group }">
                      <span v-if="!backendsOf(group).length" class="muted">—</span>
                      <el-tag
                        v-for="backend in backendsOf(group)"
                        :key="backend.id"
                        size="small"
                        class="backend-tag"
                        :type="backendTagType(backend)"
                      >
                        {{ backend.address || backend.server_id }}:{{ backend.port }}
                        <template v-if="backend.is_backup">（备）</template>
                        <template v-if="backend.weight !== null"> · 权重 {{ backend.weight }}</template>
                        <template v-if="backend.health_status && backend.health_status !== 'normal'"> · {{ backend.health_status }}</template>
                      </el-tag>
                    </template>
                  </el-table-column>
                </el-table>

                <div class="panel-title">转发规则（{{ (ruleMap[row.id] || []).length }}）</div>
                <el-table :data="ruleMap[row.id] || []" size="small" class="panel-table">
                  <el-table-column label="监听" width="110">
                    <template #default="{ row: rule }">{{ (rule.listener_protocol || '').toUpperCase() }}:{{ rule.listener_port }}</template>
                  </el-table-column>
                  <el-table-column prop="domain" label="域名" min-width="180" show-overflow-tooltip>
                    <template #default="{ row: rule }">{{ rule.domain || '—' }}</template>
                  </el-table-column>
                  <el-table-column prop="url" label="路径" min-width="140" show-overflow-tooltip>
                    <template #default="{ row: rule }">{{ rule.url || '/' }}</template>
                  </el-table-column>
                  <el-table-column prop="rule_name" label="规则名" min-width="130" show-overflow-tooltip>
                    <template #default="{ row: rule }">{{ rule.rule_name || rule.rule_id }}</template>
                  </el-table-column>
                  <el-table-column label="目标服务器组" min-width="180" show-overflow-tooltip>
                    <template #default="{ row: rule }">{{ rule.server_group_id ? groupNameOf(row.id, rule.server_group_id) : '—' }}</template>
                  </el-table-column>
                </el-table>
              </template>
            </div>
          </template>
        </DataColumn>

        <DataColumn prop="load_balancer_id" label="实例 ID" width="200" show-overflow-tooltip />
        <DataColumn prop="load_balancer_name" label="名称" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.load_balancer_name || '—' }}</template>
        </DataColumn>
        <DataColumn prop="address" label="服务地址" width="150" show-overflow-tooltip />
        <DataColumn prop="load_balancer_status" label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTag(row.load_balancer_status)" size="small">{{ row.load_balancer_status || '—' }}</el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="address_type" label="地址类型" width="110">
          <template #default="{ row }">{{ row.address_type || '—' }}</template>
        </DataColumn>
        <DataColumn prop="account" label="账号" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">{{ row.account || '—' }}</template>
        </DataColumn>
        <DataColumn prop="vpc_id" label="VPC" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vpc_id || '—' }}</template>
        </DataColumn>
        <DataColumn prop="region_id" label="地域" width="120">
          <template #default="{ row }">{{ row.region_id || '—' }}</template>
        </DataColumn>
        <DataColumn prop="bandwidth" label="带宽" width="90">
          <template #default="{ row }">{{ row.bandwidth ?? '—' }}</template>
        </DataColumn>
      </DataTable>
    </div>
    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />

    <div class="table-wrapper profiles-wrapper">
      <div class="panel-title">修饰对象（{{ profiles.length }}）：访问控制列表 / 服务器证书（账号级清单，可跨实例复用）</div>
      <DataTable :table-key="TABLE_KEYS.cloudLbProfiles" :data="profiles" :loading="profilesLoading">
        <DataColumn prop="name" label="名称" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.name || row.profile_id }}</template>
        </DataColumn>
        <DataColumn prop="profile_type" label="类型" width="130">
          <template #default="{ row }">
            <el-tag :type="PROFILE_TAG[row.profile_type as AliyunProfileType]" size="small">
              {{ PROFILE_LABEL[row.profile_type as AliyunProfileType] || row.profile_type }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn prop="profile_id" label="对象 ID" width="200" show-overflow-tooltip />
        <DataColumn prop="payload" label="内容" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">{{ payloadSummary(row) || '—' }}</template>
        </DataColumn>
        <DataColumn prop="account" label="来源账号" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ row.account || '—' }}</template>
        </DataColumn>
      </DataTable>
    </div>
  </PageLayout>
</template>

<style scoped>
.table-wrapper {
  flex: 1;
  min-height: 0;
  background: var(--el-bg-color);
  border-radius: 8px;
  overflow: hidden;
}
.profiles-wrapper {
  margin-top: 12px;
  flex: 0 0 auto;
  max-height: 40%;
  overflow: auto;
  padding: 8px 12px 12px;
}
.panel {
  padding: 4px 8px 8px;
}
.panel-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--el-text-color-primary);
  margin: 8px 0 6px;
}
.panel-table {
  margin-bottom: 4px;
}
.muted {
  color: var(--el-text-color-secondary);
}
.backend-tag {
  margin: 2px 6px 2px 0;
}
</style>
