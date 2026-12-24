<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">分享</h1>
        <p class="page-sub">分享页地址稳定为 Hub 域名；直连地址由 Hub 按节点最新 IPv6 动态生成</p>
      </div>
      <div class="toolbar">
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <div v-if="items.length === 0 && !loading" class="empty">
      暂无分享，可在「任务」中为任务创建分享链接。
      <a href="/tasks" class="ux-anchor is-active" style="margin-left: 8px">去任务页创建分享</a>
    </div>

    <div v-for="share in items" :key="share.id" class="share-card">
      <div class="share-head">
        <div>
          <div class="task-title">{{ share.task_title || `任务 #${share.task_id}` }}</div>
          <div class="meta-row" style="margin-top: 4px">
            <span>创建于 {{ fmtTime(share.created_at) }}</span>
            <span>{{ share.expires_at ? `到期 ${fmtTime(share.expires_at)}` : '永久有效' }}</span>
            <span>{{ share.max_downloads == null ? '不限次数' : `下载 ${share.download_count}/${share.max_downloads}` }}</span>
            <span>流量 {{ fmtBytes(share.traffic_bytes) }}</span>
          </div>
        </div>
        <div class="tag-row">
          <n-tag :type="statusType(share.status)" size="small" :bordered="false">{{ statusLabel(share.status) }}</n-tag>
          <n-tag v-if="share.password_required" type="warning" size="small" :bordered="false">密码保护</n-tag>
          <n-tag v-if="share.download_limit" size="small" :bordered="false">限速 {{ fmtRate(share.download_limit) }}</n-tag>
          <n-button v-if="canWrite && share.enabled" size="small" type="error" secondary class="ux-danger-gap" @click="revoke(share)">撤销</n-button>
        </div>
      </div>
      <div class="url-row">
        <span class="form-label" style="min-width: 64px">分享页</span>
        <a :href="share.page_url" target="_blank" rel="noopener">{{ share.page_url }}</a>
        <n-button size="small" @click="copy(share.page_url)">复制</n-button>
      </div>
      <div class="url-row">
        <span class="form-label" style="min-width: 64px">直连</span>
        <template v-if="share.direct_url">
          <a :href="share.direct_url" target="_blank" rel="noopener">{{ share.direct_url }}</a>
          <n-button size="small" @click="copy(share.direct_url)">复制</n-button>
        </template>
        <span v-else class="muted">当前请求无有效 IPv6 直连基地址</span>
      </div>
      <div class="meta-row" style="margin-top: 6px">
        <span>令牌：<code>{{ share.token }}</code></span>
        <span v-if="share.last_access_at">最近访问 {{ fmtTime(share.last_access_at) }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { apiDelete, apiGet, copyText, fmtBytes, fmtRate, fmtTime } from '../api'
import { dialog, message } from '../ui'
import { canWrite } from '../auth'

const items = ref([])
const loading = ref(false)

const statusLabels = { active: '有效', revoked: '已撤销', expired: '已过期', exhausted: '已用完' }
const statusTypes = { active: 'success', revoked: 'default', expired: 'error', exhausted: 'warning' }
const statusLabel = (status) => statusLabels[status] || status
const statusType = (status) => statusTypes[status] || 'default'

async function load() {
  loading.value = true
  try {
    const data = await apiGet('/api/shares')
    items.value = data.items || []
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载分享失败')
  } finally {
    loading.value = false
  }
}

async function copy(text) {
  const ok = await copyText(text)
  if (ok) message.success('已复制')
  else message.warning('复制失败，请手动复制')
}

function revoke(share) {
  dialog.warning({
    title: '撤销分享',
    content: `确认撤销「${share.task_title || `任务 #${share.task_id}`}」的分享？撤销后链接立即失效。`,
    positiveText: '确认撤销',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiDelete(`/api/shares/${share.id}`, { confirmed: true })
        message.success('分享已撤销')
        await load()
      } catch (cause) {
        message.error(cause.message || '撤销失败')
      }
    },
  })
}

onMounted(load)
</script>
