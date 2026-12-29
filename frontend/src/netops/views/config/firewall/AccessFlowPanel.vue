<script setup lang="ts">
import DataTable from '@/components/DataTable.vue'
import DataColumn from '@/components/DataColumn.vue'
import { TABLE_KEYS } from '@/constants/tableKeys'
import DataPagination from '@/components/DataPagination.vue'
import { useCrudApi } from '@/composables/useCrudApi'
import api from '@/api/index'
import type { AccessFlowItem, AccessFlowPolicyFilter, FlowAuditFlags, FlowContext } from '@/types'

/**
 * 访问流面板：策略展开后的业务流审计视图（数据源 `/api/analysis/access-flows/`，只读）。
 *
 * 与「策略列表」是两个视角：这里一行 = 一条 (源, 目的, 服务, 动作) 访问流，
 * `contexts` 列展开命中它的全部设备/策略；同一行出现
 * - 同设备多条策略 → 「设备内重复」（重复/多开）
 * - （action 进唯一键后 allow/deny 已分行，「动作冲突」只可能是历史数据——
 *   auditFlags 保留该分支作兼容，新数据恒为 false）
 *
 * 过滤：与策略列表共用页面顶部的统一过滤器（设备 / 源地址 / 目的地址 / 服务端口 / 搜索），
 * 另加访问流专属的策略（`?policy=`，从策略列表「展开」带入）与动作（`?action=allow|deny`）。
 */
const props = defineProps<{
  /** 从策略列表带过来的策略过滤条件；null 表示不按策略过滤 */
  policyFilter?: AccessFlowPolicyFilter | null
  /** 统一过滤器：设备（'' 表示未选） */
  device?: number | ''
  /** 统一过滤器：源地址 / 目的地址 / 服务端口输入框（空串表示不过滤） */
  src?: string
  dst?: string
  service?: string
  /** 统一过滤器：搜索关键词 */
  search?: string
  /** 访问流专属：行级动作筛选（'' 表示全部） */
  action?: '' | 'allow' | 'deny'
}>()

const {
  data: flows,
  loading,
  page,
  pageSize,
  total,
  fetchData,
  refetch,
  pageParams,
  resetAndFetch,
} = useCrudApi<AccessFlowItem>()

const fetchAll = () =>
  fetchData(() =>
    api.get('/api/analysis/access-flows/', {
      params: pageParams({
        device: props.device || undefined,
        policy: props.policyFilter?.id,
        action: props.action || undefined,
        src: props.src || undefined,
        dst: props.dst || undefined,
        service: props.service || undefined,
        search: props.search || undefined,
      }),
    }),
  )

// 过滤条件变化回到第一页（统一过滤器在父页，变化通过 props 下传）；搜索输入防抖 300ms
watch(
  () => [props.device, props.src, props.dst, props.service, props.action, props.policyFilter?.id],
  () => resetAndFetch(),
)
let searchTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => props.search,
  () => {
    if (searchTimer) clearTimeout(searchTimer)
    searchTimer = setTimeout(() => resetAndFetch(), 300)
  },
)
onUnmounted(() => {
  if (searchTimer) clearTimeout(searchTimer)
})
onMounted(fetchAll)

// —— 展示辅助：只接收行的属性（不接收 row 本身，Element Plus 插槽的 row 是 DefaultRow）——

/** any 哨兵：归一固定成 0.0.0.0/0（与显式的 0.0.0.0/0 子网同键） */
const isAnyAddr = (ip: string, prefix: number) => ip === '0.0.0.0' && prefix === 0

/** 目的地址可能是域名；IP 文本才拼前缀/范围 */
const isIpText = (value: string) => /^\d+\.\d+\.\d+\.\d+$/.test(value) || value.includes(':')

/** 地址三段 → 展示串：any / 域名 / `10.1.1.1-10.1.1.9`（范围）/ `10.0.0.0/24`（前缀） */
const addrLabel = (ip: string, prefix: number, rangeEnd: string) => {
  if (isAnyAddr(ip, prefix)) return 'any'
  if (!isIpText(ip)) return ip
  if (rangeEnd) return `${ip} - ${rangeEnd}`
  return `${ip}/${prefix}`
}

/** 服务展示串：占位服务（配置里只有服务名）优先显示服务名；其余 `tcp/80` / 无端口只给协议 */
const serviceLabel = (protocol: string, port: string, port2: string, serviceName: string) => {
  if (serviceName) return serviceName
  if (!port) return protocol
  return port2 ? `${protocol}/${port}-${port2}` : `${protocol}/${port}`
}

const actionLabel = (action: string) => (action === 'allow' ? '允许' : '拒绝')

const auditFlags = (contexts: Record<string, FlowContext> | undefined): FlowAuditFlags => {
  const list = Object.values(contexts ?? {})
  const perDevice = new Map<number, number>()
  let allow = false
  let deny = false
  for (const ctx of list) {
    perDevice.set(ctx.device_id, (perDevice.get(ctx.device_id) ?? 0) + 1)
    if (ctx.action === 'deny') deny = true
    else if (ctx.action === 'allow') allow = true
  }
  return {
    dupDevices: [...perDevice.values()].some((count) => count > 1),
    conflict: allow && deny,
    devices: perDevice.size,
    policies: list.length,
  }
}
</script>

<template>
  <div class="flow-panel">
    <div class="table-wrapper">
      <DataTable :table-key="TABLE_KEYS.accessFlows" :data="flows" :loading="loading">
        <DataColumn label="源地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ addrLabel(row.src_ip, row.src_prefix, row.src_range_end) }}</template>
        </DataColumn>
        <DataColumn label="目的地址" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ addrLabel(row.dst_ip, row.dst_prefix, row.dst_range_end) }}</template>
        </DataColumn>
        <DataColumn label="服务" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">{{ serviceLabel(row.protocol, row.port, row.port2, row.service_name) }}</template>
        </DataColumn>
        <DataColumn label="动作" width="80" align="center">
          <template #default="{ row }">
            <el-tag :type="row.action === 'deny' ? 'danger' : 'success'" size="small">
              {{ actionLabel(row.action) }}
            </el-tag>
          </template>
        </DataColumn>
        <DataColumn label="命中" width="110" align="center">
          <template #default="{ row }">
            {{ auditFlags(row.contexts).devices }} 台 / {{ auditFlags(row.contexts).policies }} 条
          </template>
        </DataColumn>
        <DataColumn label="审计" width="110" align="center">
          <template #default="{ row }">
            <el-tag v-if="auditFlags(row.contexts).conflict" type="danger" size="small">动作冲突</el-tag>
            <el-tag v-else-if="auditFlags(row.contexts).dupDevices" type="warning" size="small">设备内重复</el-tag>
            <el-tag v-else type="success" size="small">正常</el-tag>
          </template>
        </DataColumn>
        <DataColumn label="命中明细（设备 · 策略）" min-width="300">
          <template #default="{ row }">
            <div class="ctx-list">
              <el-tag
                v-for="(ctx, key) in row.contexts"
                :key="String(key)"
                :type="ctx.action === 'deny' ? 'danger' : 'success'"
                size="small"
                effect="plain"
              >
                {{ ctx.hostname }} · {{ ctx.policy_id }}{{ ctx.name && ctx.name !== ctx.policy_id ? `(${ctx.name})` : '' }}
                · {{ actionLabel(ctx.action) }}
              </el-tag>
            </div>
          </template>
        </DataColumn>
      </DataTable>
    </div>

    <DataPagination v-model:page="page" v-model:page-size="pageSize" :total="total" @change="refetch" />
  </div>
</template>

<style scoped>
.flow-panel {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.table-wrapper {
  flex: 1;
  min-height: 0;
}
.ctx-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
