<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设备接入</h1>
        <p class="page-sub">已接入的 Switch 设备与远程下发任务；设备主动出站轮询领取安装任务，结果回写可查</p>
      </div>
      <div class="toolbar">
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <div v-if="devices.length === 0 && !loading" class="empty">暂无已接入设备。设备端启动后会主动出站注册到平台。</div>

    <div v-for="dev in devices" :key="dev.device_id" class="share-card">
      <div class="share-head">
        <div>
          <div class="task-title">{{ dev.hostname || dev.device_id }}</div>
          <div class="meta-row" style="margin-top: 4px">
            <span>设备 <code>{{ dev.device_id }}</code></span>
            <span v-if="dev.firmware">固件 {{ dev.firmware }}</span>
            <span>最近在线 {{ fmtTime(dev.last_seen_at) }}</span>
          </div>
        </div>
        <div class="tag-row">
          <n-tag :type="dev.status === 'online' ? 'success' : 'default'" size="small" :bordered="false">
            {{ dev.status === 'online' ? '在线' : '离线' }}
          </n-tag>
          <n-tag v-for="cap in dev.capabilities" :key="cap" size="small" :bordered="false">{{ cap }}</n-tag>
        </div>
      </div>

      <div class="panel" style="margin-top: 10px">
        <h2 class="panel-title">下发任务（{{ tasksOf(dev.device_id).length }}）</h2>
        <div v-if="tasksOf(dev.device_id).length === 0" class="muted" style="padding: 6px 0">暂无任务记录。</div>
        <div v-for="task in tasksOf(dev.device_id)" :key="task.id" class="meta-row" style="padding: 6px 0; border-top: 1px solid rgba(255,255,255,0.06)">
          <n-tag :type="stateType(task.state)" size="small" :bordered="false">{{ stateLabel(task.state) }}</n-tag>
          <span>{{ actionLabel(task.action) }}</span>
          <span v-if="task.title">{{ task.title }}</span>
          <span v-if="task.title_id">TitleID <code>{{ task.title_id }}</code></span>
          <span v-if="task.result_code !== 0">rc={{ task.result_code }}</span>
          <span v-if="task.result_msg" class="muted">{{ task.result_msg }}</span>
          <span class="muted">{{ fmtTime(task.updated_at) }}</span>
        </div>
      </div>

      <div v-if="canWrite" class="panel" style="margin-top: 10px">
        <h2 class="panel-title">下发安装任务</h2>
        <div class="form-grid">
          <div class="form-row">
            <span class="form-label">动作</span>
            <n-select v-model:value="form.action" :options="actionOptions" />
          </div>
          <div class="form-row">
            <span class="form-label">TitleID（可选）</span>
            <n-input v-model:value="form.title_id" placeholder="如 010081a00ee62000" />
          </div>
          <div class="form-row">
            <span class="form-label">标题（可选）</span>
            <n-input v-model:value="form.title" placeholder="游戏名，便于辨识" />
          </div>
          <div class="form-row full">
            <span class="form-label">{{ form.action === 'install' ? 'NSP 直链（http/https）' : '备注内容' }}</span>
            <n-input
              v-if="form.action === 'install'"
              v-model:value="form.nsp_url"
              type="textarea"
              :rows="2"
              placeholder="https://box.adep.top/s/{token}/{path}.nsp"
            />
            <n-input v-else v-model:value="form.nsp_url" placeholder="随 note 下发的文本" />
          </div>
          <div class="form-row" style="justify-content: flex-end">
            <span class="form-label">&nbsp;</span>
            <n-button type="primary" :loading="dispatching" @click="dispatch(dev.device_id)">下发</n-button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { apiGet, apiPost, fmtTime } from '../api'
import { message } from '../ui'
import { canWrite } from '../auth'

const devices = ref([])
const taskMap = ref({})
const loading = ref(false)
const dispatching = ref(false)

const actionOptions = [
  { label: 'install（下载并安装 NSP）', value: 'install' },
  { label: 'note（仅备注记录）', value: 'note' },
]

const stateLabels = {
  dispatched: '已下发',
  downloading: '下载中',
  installing: '安装中',
  done: '完成',
  failed: '失败',
}
const stateTypes = {
  dispatched: 'info',
  downloading: 'info',
  installing: 'warning',
  done: 'success',
  failed: 'error',
}
const stateLabel = (state) => stateLabels[state] || state
const stateType = (state) => stateTypes[state] || 'default'
const actionLabel = (action) => (action === 'install' ? '安装' : '备注')

const form = reactive({ action: 'install', title_id: '', title: '', nsp_url: '' })

function tasksOf(deviceId) {
  return taskMap.value[deviceId] || []
}

async function load() {
  loading.value = true
  try {
    const data = await apiGet('/api/devices')
    devices.value = data.items || []
    await Promise.all(devices.value.map((dev) => loadTasks(dev.device_id)))
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设备失败')
  } finally {
    loading.value = false
  }
}

async function loadTasks(deviceId) {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId)}/tasks`)
    taskMap.value = { ...taskMap.value, [deviceId]: data.items || [] }
  } catch (cause) {
    taskMap.value = { ...taskMap.value, [deviceId]: [] }
  }
}

async function dispatch(deviceId) {
  const action = form.action
  const nspUrl = form.nsp_url.trim()
  if (action === 'install') {
    if (!nspUrl) {
      message.warning('install 任务须提供 NSP 直链')
      return
    }
    if (!/^https?:\/\//i.test(nspUrl)) {
      message.warning('NSP 直链须为 http/https 地址')
      return
    }
  }
  dispatching.value = true
  try {
    await apiPost(`/api/devices/${encodeURIComponent(deviceId)}/dispatch`, {
      action,
      title_id: form.title_id.trim(),
      title: form.title.trim(),
      nsp_url: nspUrl,
    })
    message.success('任务已下发')
    form.title_id = ''
    form.title = ''
    form.nsp_url = ''
    await loadTasks(deviceId)
  } catch (cause) {
    message.error(cause.message || '下发失败')
  } finally {
    dispatching.value = false
  }
}

onMounted(load)
</script>
