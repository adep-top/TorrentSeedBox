<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">操作日志</h1>
        <p class="page-sub">记录管理员写操作与只读账号被拒绝的写请求（不保存请求体，令牌/密码等敏感内容不会入账）</p>
      </div>
      <div class="toolbar">
        <n-button secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <div class="panel">
      <div class="audit-filters">
        <n-select
          v-model:value="filters.action"
          :options="actionOptions"
          clearable
          filterable
          placeholder="全部操作类型"
          style="width: 220px"
          @update:value="load"
        />
        <n-select
          v-model:value="filters.result"
          :options="resultOptions"
          clearable
          placeholder="全部结果"
          style="width: 150px"
          @update:value="load"
        />
        <n-input
          v-model:value="filters.actor"
          clearable
          placeholder="按操作人邮箱筛选"
          style="width: 220px"
          @keyup.enter="load"
        />
        <n-button secondary :loading="loading" @click="load">查询</n-button>
        <span class="muted">共 {{ total }} 条，显示最近 {{ items.length }} 条</span>
      </div>

      <div v-if="!items.length && !loading" class="empty">暂无符合条件的操作记录。</div>

      <div v-else class="audit-table-wrap">
        <table class="audit-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>操作人</th>
              <th>角色</th>
              <th>操作</th>
              <th>对象</th>
              <th>结果</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in items" :key="row.id">
              <td class="audit-time">{{ fmtTime(row.created_at) }}</td>
              <td>
                <div class="audit-actor">{{ row.actor_email || '（未认证）' }}</div>
                <div v-if="row.actor_user_id" class="audit-sub mono">{{ row.actor_user_id }}</div>
              </td>
              <td>
                <n-tag
                  size="small"
                  :bordered="false"
                  :type="row.actor_role === 'admin' ? 'success' : row.actor_role === 'readonly' ? 'warning' : 'default'"
                >
                  {{ roleLabel(row.actor_role) }}
                </n-tag>
              </td>
              <td>
                <div>{{ row.action_label }}</div>
                <div class="audit-sub mono">{{ row.detail || row.path }}</div>
              </td>
              <td class="mono">{{ row.target ? `#${row.target}` : '—' }}</td>
              <td>
                <n-tag size="small" :bordered="false" :type="resultType(row.result)">
                  {{ resultLabel(row.result) }}
                </n-tag>
                <span class="audit-status muted">{{ row.status_code }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { apiGet, fmtTime } from '../api'
import { message } from '../ui'

const items = ref([])
const actions = ref([])
const total = ref(0)
const loading = ref(false)
const filters = reactive({
  action: null,
  result: null,
  actor: '',
})

const resultOptions = [
  { label: '成功', value: 'ok' },
  { label: '已拒绝', value: 'denied' },
  { label: '失败', value: 'error' },
]
const actionOptions = computed(() =>
  actions.value.map((item) => ({ label: item.label, value: item.value }))
)

function roleLabel(role) {
  if (role === 'admin') return '管理员'
  if (role === 'readonly') return '只读'
  return '未认证'
}

function resultLabel(result) {
  if (result === 'ok') return '成功'
  if (result === 'denied') return '已拒绝'
  return '失败'
}

function resultType(result) {
  if (result === 'ok') return 'success'
  if (result === 'denied') return 'warning'
  return 'error'
}

async function load() {
  loading.value = true
  try {
    const params = new URLSearchParams({ limit: '100' })
    if (filters.action) params.set('action', filters.action)
    if (filters.result) params.set('result', filters.result)
    const actor = String(filters.actor || '').trim()
    if (actor) params.set('actor', actor)
    const data = await apiGet(`/api/audit-logs?${params.toString()}`)
    items.value = data.items || []
    total.value = Number(data.total || 0)
    if (Array.isArray(data.actions)) actions.value = data.actions
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载操作日志失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>