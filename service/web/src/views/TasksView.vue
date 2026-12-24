<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">任务</h1>
        <p class="page-sub">下载 / 做种任务实时状态 · {{ autoRefresh ? (live.connected ? '实时更新中' : '轮询中') : '已暂停自动刷新' }}（更新于 {{ lastUpdated ? fmtTime(lastUpdated) : '—' }}）</p>
      </div>
      <div class="toolbar">
        <n-button size="small" tertiary @click="toggleAutoRefresh">
          {{ autoRefresh ? '停止自动刷新' : '开启自动刷新' }}
        </n-button>
        <n-button v-if="canWrite" size="small" type="primary" secondary @click="openImport">导入已有数据</n-button>
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <div class="stat-grid">
      <div class="stat-card">
        <div class="stat-value">{{ fmtRate(system.dl_rate) }}</div>
        <div class="stat-label">下载速率</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{{ fmtRate(system.ul_rate) }}</div>
        <div class="stat-label">上传速率</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{{ fmtBytes(system.free_space) }}</div>
        <div class="stat-label">数据卷剩余空间</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{{ system.engine_ready ? '就绪' : '未就绪' }}</div>
        <div class="stat-label">引擎 · 监听端口 {{ system.listen_port || '—' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{{ tasks.length }}</div>
        <div class="stat-label">
          任务总数 · 做种 {{ system.task_counts && system.task_counts.seeding ? system.task_counts.seeding : 0 }}
          <template v-if="system.task_counts && system.task_counts.queued"> · 排队 {{ system.task_counts.queued }}</template>
        </div>
      </div>
    </div>

    <div v-if="canWrite" class="panel">
      <div class="ux-scroll-head" style="margin: 0">
        <h2 class="panel-title" style="margin: 0">添加磁力任务</h2>
        <n-button size="tiny" quaternary @click="addFormOpen = !addFormOpen">
          {{ addFormOpen ? '收起表单' : '展开表单' }}
        </n-button>
      </div>
      <div v-show="addFormOpen" class="form-grid" style="margin-top: 12px">
        <div class="form-row full">
          <span class="form-label">磁力链接（magnet:?xt=urn:btih:...）</span>
          <n-input v-model:value="magnet" type="textarea" :rows="2" placeholder="粘贴磁力链接" />
        </div>
        <div class="form-row">
          <span class="form-label">标题（可选）</span>
          <n-input v-model:value="title" placeholder="留空则元数据就绪后使用种子名" />
        </div>
        <div class="form-row">
          <span class="form-label">优先级（高优先级优先占用下载槽位）</span>
          <n-select v-model:value="addPriority" :options="priorityOptions" />
        </div>
        <div class="form-row" style="justify-content: flex-end">
          <span class="form-label">&nbsp;</span>
          <n-button type="primary" :loading="adding" @click="addMagnet">添加任务</n-button>
        </div>
      </div>
    </div>

    <div v-if="tasks.length === 0 && !loading" class="empty">
      暂无任务，可在「游戏目录」选择游戏或上方粘贴磁力创建。
    </div>

    <div v-if="tasks.length > 0" class="ux-scroll-head" style="flex-wrap: wrap">
      <div class="ux-anchor-row">
        <a
          v-for="tab in stateTabs"
          :key="tab.value"
          class="ux-anchor"
          :class="{ 'is-active': stateTab === tab.value }"
          :href="`#tasks-${tab.value}`"
          @click.prevent="stateTab = tab.value"
        >
          {{ tab.label }} {{ tab.count }}
        </a>
      </div>
      <n-input v-model:value="taskQuery" size="small" clearable placeholder="搜索任务标题或 btih" style="width: 240px" />
    </div>

    <div v-if="tasks.length > 0 && visibleTasks.length === 0" class="empty">
      当前筛选下没有匹配的任务。
    </div>

    <div v-for="task in visibleTasks" :key="task.id" class="task-card">
      <div class="task-head">
        <div class="task-title">{{ taskTitle(task) }}</div>
        <div class="tag-row">
          <n-tag :type="taskStateType(task.state)" size="small" :bordered="false">
            {{ TASK_STATE_LABELS[task.state] || task.state }}
          </n-tag>
          <n-tag v-if="task.state === 'queued' && !task.auto_paused" type="warning" size="small" :bordered="false">
            等待下载槽位{{ task.queue_position ? ` #${task.queue_position}` : '' }}
          </n-tag>
          <n-tag v-if="task.auto_paused" type="warning" size="small" :bordered="false">
            {{ autoPauseLabel(task) }}
          </n-tag>
          <n-tag v-if="task.priority === 2" type="error" size="small" :bordered="false">高优先级</n-tag>
          <n-tag v-else-if="task.priority === 0" type="default" size="small" :bordered="false">低优先级</n-tag>
          <n-tag v-if="task.notes && String(task.notes).startsWith('import:')" type="default" size="small" :bordered="false">
            导入
          </n-tag>
          <n-tag v-if="task.notes && String(task.notes).startsWith('library:')" type="success" size="small" :bordered="false">
            自建做种
          </n-tag>
          <n-tag v-if="task.active_share_count > 0" type="info" size="small" :bordered="false">
            分享 {{ task.active_share_count }}
          </n-tag>
          <n-tag v-if="!task.seeding" size="small" :bordered="false">仅下载</n-tag>
        </div>
      </div>
      <div class="task-progress">
        <n-progress
          type="line"
          :percentage="Math.round((task.progress || 0) * 1000) / 10"
          :height="8"
          :show-indicator="false"
          :status="task.state === 'seeding' ? 'success' : task.state === 'error' ? 'error' : undefined"
        />
      </div>
      <div class="meta-row">
        <span>{{ fmtPct(task.progress) }} · {{ fmtBytes(task.downloaded_bytes) }} / {{ fmtBytes(task.total_size) }}</span>
        <span>↓ {{ fmtRate(task.dl_rate) }}</span>
        <span>↑ {{ fmtRate(task.ul_rate) }}</span>
        <span>分享率 {{ Number(task.ratio || 0).toFixed(2) }}</span>
        <span>Peers {{ task.num_peers }} / Seeds {{ task.num_seeds }}</span>
        <span v-if="task.download_limit || task.upload_limit">
          限速 {{ task.download_limit ? fmtRate(task.download_limit) : '不限' }} / {{ task.upload_limit ? fmtRate(task.upload_limit) : '不限' }}
        </span>
        <span>添加于 {{ fmtTime(task.added_at) }}</span>
      </div>
      <div v-if="task.selected_file" class="meta-row">
        <span>单文件选择：{{ task.selected_file }}{{ task.selection_applied ? '（已应用）' : '（等待元数据后应用）' }}</span>
      </div>
      <div v-if="task.error" class="error-text" style="margin-top: 6px">{{ task.error }}</div>
      <div class="actions-row">
        <template v-if="canWrite">
          <n-button v-if="task.state === 'queued'" size="small" secondary @click="action(task, 'pause')">取消排队</n-button>
          <n-button v-else-if="task.state === 'paused'" size="small" type="primary" @click="action(task, 'resume')">恢复</n-button>
          <n-button v-else size="small" secondary @click="action(task, 'pause')">暂停</n-button>
          <n-button size="small" type="primary" @click="openShare(task)">创建分享</n-button>
          <n-button size="small" type="primary" secondary @click="openPush(task)">推送至 Switch</n-button>
          <span class="ux-divider" />
          <n-button size="small" secondary @click="action(task, 'recheck')">重校验</n-button>
          <n-button size="small" secondary @click="openLimits(task)">限速 / 做种</n-button>
        </template>
        <n-button size="small" secondary @click="copy(taskMagnet(task))">复制磁力</n-button>
        <n-button v-if="canWrite" size="small" type="error" secondary class="ux-danger-gap" @click="openDelete(task)">删除</n-button>
        <span class="ux-hash mono" :title="expandedHashes.has(task.id) ? task.btih : '点击展开完整 btih'" @click="toggleHash(task.id)">
          {{ expandedHashes.has(task.id) ? task.btih : `${String(task.btih || '').slice(0, 10)}…` }}
        </span>
      </div>
    </div>

    <n-modal v-model:show="importShow" preset="card" title="导入已有数据做种" style="width: 560px; max-width: 94vw">
      <p class="muted" style="margin-top: 0">
        数据目录须位于数据卷 <code>data/</code> 下（相对数据根，如 <code>data/imports/MyGame</code>）。未填磁力时按目录名 infohash（40 位 hex / 32 位 base32）匹配目录库；也可手动填写磁力或游戏。
      </p>
      <div class="form-grid">
        <div class="form-row full">
          <span class="form-label">批量扫描父目录</span>
          <n-switch v-model:value="importForm.batch" />
        </div>
        <div class="form-row full">
          <span class="form-label">{{ importForm.batch ? '父目录（相对数据根，扫描其下子目录）' : '已有数据目录（相对数据根）' }}</span>
          <n-input v-model:value="importForm.path" :placeholder="importForm.batch ? 'data/imports' : 'data/imports/MyGame'" />
        </div>
        <template v-if="!importForm.batch">
          <div class="form-row full">
            <span class="form-label">磁力链接（可选，留空按目录名 infohash 匹配）</span>
            <n-input v-model:value="importForm.magnet" type="textarea" :rows="2" placeholder="magnet:?xt=urn:btih:..." />
          </div>
          <div class="form-row">
            <span class="form-label">标题（可选）</span>
            <n-input v-model:value="importForm.title" placeholder="留空则用目录库标题或种子名" />
          </div>
        </template>
        <div class="form-row">
          <span class="form-label">快速做种（跳过哈希校验）</span>
          <n-switch v-model:value="importForm.seedMode" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="importing" @click="submitImport">
          {{ importForm.batch ? '扫描并批量导入' : '导入并做种' }}
        </n-button>
        <n-button @click="importShow = false">取消</n-button>
      </div>
    </n-modal>

    <n-modal v-model:show="limitShow" preset="card" title="任务限速与做种" style="width: 480px; max-width: 94vw">
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">下载限速（KiB/s，0 = 跟随全局）</span>
          <n-input-number v-model:value="limitForm.downloadKiB" :min="0" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">上传限速（KiB/s，0 = 跟随全局）</span>
          <n-input-number v-model:value="limitForm.uploadKiB" :min="0" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">允许做种</span>
          <n-switch v-model:value="limitForm.seeding" />
        </div>
        <div class="form-row">
          <span class="form-label">任务优先级</span>
          <n-select v-model:value="limitForm.priority" :options="priorityOptions" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="savingLimits" @click="saveLimits">保存</n-button>
        <n-button @click="limitShow = false">取消</n-button>
      </div>
    </n-modal>

    <n-modal v-model:show="shareShow" preset="card" title="创建分享" style="width: 600px; max-width: 94vw">
      <template v-if="!shareResult">
        <p class="muted" style="margin-top: 0">任务：{{ shareTarget && shareTarget.title }}</p>
        <div class="form-grid">
          <div class="form-row">
            <span class="form-label">有效天数（0 = 永久；留空使用系统默认）</span>
            <n-input-number v-model:value="shareForm.expires" :min="0" :max="3650" :show-button="false" />
          </div>
          <div class="form-row">
            <span class="form-label">最大下载次数（留空不限）</span>
            <n-input-number v-model:value="shareForm.maxDownloads" :min="1" :show-button="false" placeholder="不限" clearable />
          </div>
          <div class="form-row">
            <span class="form-label">访问密码（可选，留空不设密码）</span>
            <n-input
              v-model:value="shareForm.password"
              type="password"
              show-password-on="click"
              placeholder="留空则无需密码"
            />
          </div>
          <div class="form-row">
            <span class="form-label">单分享下载限速（KiB/s，0 = 跟随全局）</span>
            <n-input-number v-model:value="shareForm.downloadKiB" :min="0" :show-button="false" />
          </div>
          <div class="form-row">
            <span class="form-label">同时下载人数上限（0 = 跟随全局/不限）</span>
            <n-input-number v-model:value="shareForm.maxConcurrent" :min="0" :max="1000" :show-button="false" />
          </div>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button type="primary" :loading="sharing" @click="createShare">创建分享</n-button>
          <n-button @click="shareShow = false">取消</n-button>
        </div>
      </template>
      <template v-else>
        <n-tag type="success" size="small" :bordered="false">分享已创建</n-tag>
        <div class="form-label" style="margin-top: 12px">稳定分享页</div>
        <div class="url-row">
          <a :href="shareResult.page_url" target="_blank" rel="noopener">{{ shareResult.page_url }}</a>
          <n-button size="small" @click="copy(shareResult.page_url)">复制</n-button>
        </div>
        <div class="form-label" style="margin-top: 10px">IPv6 直连地址（当前请求可用时）</div>
        <div class="url-row">
          <template v-if="shareResult.direct_url">
            <a :href="shareResult.direct_url" target="_blank" rel="noopener">{{ shareResult.direct_url }}</a>
            <n-button size="small" @click="copy(shareResult.direct_url)">复制</n-button>
          </template>
          <span v-else class="muted">无有效直连基地址（Hub 网关会按节点最新 IPv6 动态给出）</span>
        </div>
        <div class="meta-row" style="margin-top: 10px">
          <span>令牌：<code>{{ shareResult.token }}</code></span>
          <span>状态：{{ shareResult.status }}</span>
          <span>{{ shareResult.expires_at ? `到期 ${fmtTime(shareResult.expires_at)}` : '永久有效' }}</span>
          <span>{{ shareResult.max_downloads ? `限 ${shareResult.max_downloads} 次` : '不限次数' }}</span>
          <span v-if="shareResult.password_required">已设置访问密码</span>
          <span>{{ shareResult.download_limit ? `限速 ${fmtRate(shareResult.download_limit)}` : '限速跟随全局' }}</span>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button type="primary" @click="shareShow = false">完成</n-button>
          <n-button secondary @click="shareResult = null">再创建一个</n-button>
        </div>
      </template>
    </n-modal>

    <n-modal v-model:show="deleteShow" preset="card" title="删除任务" style="width: 460px; max-width: 94vw">
      <p style="margin-top: 0">确认删除任务「{{ deleteTarget && deleteTarget.title }}」？相关分享链接会同时失效。</p>
      <n-checkbox v-model:checked="deleteData">同时删除已下载的数据文件（不可恢复）</n-checkbox>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="error" :loading="deleting" @click="confirmDelete">确认删除</n-button>
        <n-button @click="deleteShow = false">取消</n-button>
      </div>
    </n-modal>

    <PushSwitchModal v-model:show="pushShow" :payload="pushPayload" @pushed="load(true)" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  TASK_STATE_LABELS,
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  copyText,
  fmtBytes,
  fmtPct,
  fmtRate,
  fmtTime,
  taskStateType,
  autoPauseLabel,
} from '../api'
import { message } from '../ui'
import { live } from '../ws'
import { canWrite } from '../auth'
import PushSwitchModal from '../components/PushSwitchModal.vue'

const tasks = ref([])
const system = ref({})
const loading = ref(false)
const adding = ref(false)
const addFormOpen = ref(false)
const autoRefresh = ref(true)
const lastUpdated = ref(null)
const stateTab = ref('all')
const taskQuery = ref('')
const expandedHashes = ref(new Set())

const stateTabs = computed(() => {
  const all = tasks.value
  const count = (fn) => all.filter(fn).length
  return [
    { value: 'all', label: '全部', count: all.length },
    { value: 'active', label: '下载中', count: count((t) => ['downloading', 'fetching_metadata', 'checking'].includes(t.state)) },
    { value: 'seeding', label: '做种中', count: count((t) => t.state === 'seeding') },
    { value: 'queued', label: '排队', count: count((t) => t.state === 'queued') },
    { value: 'paused', label: '已暂停', count: count((t) => t.state === 'paused') },
    { value: 'error', label: '异常', count: count((t) => t.state === 'error' || t.error) },
  ]
})

const visibleTasks = computed(() => {
  const q = String(taskQuery.value || '').trim().toLowerCase()
  return tasks.value.filter((t) => {
    if (stateTab.value === 'active' && !['downloading', 'fetching_metadata', 'checking'].includes(t.state)) return false
    if (stateTab.value === 'seeding' && t.state !== 'seeding') return false
    if (stateTab.value === 'queued' && t.state !== 'queued') return false
    if (stateTab.value === 'paused' && t.state !== 'paused') return false
    if (stateTab.value === 'error' && t.state !== 'error' && !t.error) return false
    if (q && !`${t.title || ''} ${t.btih || ''}`.toLowerCase().includes(q)) return false
    return true
  })
})

function toggleAutoRefresh() {
  autoRefresh.value = !autoRefresh.value
  if (autoRefresh.value) load(true)
}

function toggleHash(id) {
  const next = new Set(expandedHashes.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedHashes.value = next
}
const magnet = ref('')
const title = ref('')
const addPriority = ref(1)
const priorityOptions = [
  { label: '低（0）', value: 0 },
  { label: '普通（1）', value: 1 },
  { label: '高（2）', value: 2 },
]

const META_PENDING_STATES = ['queued', 'fetching_metadata', 'downloading']

function taskTitle(task) {
  const raw = task.title || task.btih || ''
  const pending = META_PENDING_STATES.includes(task.state)
  // 尚未拿到元数据、标题退化为 btih 哈希时，显示可读过渡态文案，避免一长串哈希占满标题。
  if (pending && (!task.title || task.title === task.btih)) return '正在获取元数据…'
  return raw
}

const importShow = ref(false)
const importing = ref(false)
const importForm = reactive({ path: '', magnet: '', title: '', seedMode: false, batch: false })

const limitShow = ref(false)
const limitTarget = ref(null)
const savingLimits = ref(false)
const limitForm = reactive({ downloadKiB: 0, uploadKiB: 0, seeding: true, priority: 1 })

const shareShow = ref(false)
const shareTarget = ref(null)
const sharing = ref(false)
const shareResult = ref(null)
const shareForm = reactive({ expires: 0, maxDownloads: null, password: '', downloadKiB: 0, maxConcurrent: 0 })

const deleteShow = ref(false)
const deleteTarget = ref(null)
const deleteData = ref(false)
const deleting = ref(false)

const pushShow = ref(false)
const pushPayload = ref(null)

function openPush(task) {
  pushPayload.value = {
    magnet: taskMagnet(task),
    title: taskTitle(task),
  }
  pushShow.value = true
}

let pollTimer = null

async function load(silent = false) {
  if (!silent) loading.value = true
  try {
    const [list, stats] = await Promise.all([apiGet('/api/tasks'), apiGet('/api/system/stats')])
    tasks.value = list.items || []
    system.value = stats || {}
    lastUpdated.value = Math.floor(Date.now() / 1000)
  } catch (cause) {
    if (!silent && cause.status !== 401) message.error(cause.message || '加载任务失败')
  } finally {
    if (!silent) loading.value = false
  }
}

async function addMagnet() {
  if (!magnet.value.trim()) {
    message.warning('请填写磁力链接')
    return
  }
  adding.value = true
  try {
    const body = { magnet: magnet.value.trim(), priority: addPriority.value }
    if (title.value.trim()) body.title = title.value.trim()
    const result = await apiPost('/api/tasks', body)
    const task = result.task
    if (result.duplicate) {
      message.success(`任务已存在（#${task.id}）`)
    } else if (task.state === 'queued') {
      message.success(`活跃下载已满，已加入排队（#${task.id}${task.queue_position ? `，第 ${task.queue_position} 位` : ''}）`)
    } else {
      message.success(`任务已创建（#${task.id}）`)
    }
    magnet.value = ''
    title.value = ''
    addPriority.value = 1
    await load()
  } catch (cause) {
    message.error(cause.message || '添加任务失败')
  } finally {
    adding.value = false
  }
}

function openImport() {
  importForm.path = ''
  importForm.magnet = ''
  importForm.title = ''
  importForm.seedMode = false
  importForm.batch = false
  importShow.value = true
}

async function submitImport() {
  if (!importForm.path.trim()) {
    message.warning(importForm.batch ? '请填写父目录' : '请填写已有数据目录')
    return
  }
  importing.value = true
  try {
    if (importForm.batch) {
      const body = { parent_path: importForm.path.trim() }
      if (importForm.seedMode) body.seed_mode = true
      const result = await apiPost('/api/tasks/import/batch', body)
      message.success(
        `扫描 ${result.total} 个：新导入 ${result.imported} · 已存在 ${result.duplicate} · 跳过 ${result.skipped}` +
        (result.failed ? ` · 失败 ${result.failed}` : '')
      )
    } else {
      const body = { path: importForm.path.trim() }
      if (importForm.magnet.trim()) body.magnet = importForm.magnet.trim()
      if (importForm.title.trim()) body.title = importForm.title.trim()
      if (importForm.seedMode) body.seed_mode = true
      const result = await apiPost('/api/tasks/import', body)
      const task = result.task
      message.success(result.duplicate ? `任务已存在（#${task.id}）` : `已导入并开始做种（#${task.id}）`)
    }
    importShow.value = false
    await load(true)
  } catch (cause) {
    message.error(cause.message || '导入失败')
  } finally {
    importing.value = false
  }
}

async function action(task, name) {
  try {
    await apiPost(`/api/tasks/${task.id}/${name}`, {})
    message.success('已提交操作')
    await load(true)
  } catch (cause) {
    message.error(cause.message || '操作失败')
  }
}

function openLimits(task) {
  limitTarget.value = task
  limitForm.downloadKiB = Math.round((task.download_limit || 0) / 1024)
  limitForm.uploadKiB = Math.round((task.upload_limit || 0) / 1024)
  limitForm.seeding = Boolean(task.seeding)
  limitForm.priority = Number(task.priority ?? 1)
  limitShow.value = true
}

async function saveLimits() {
  if (!limitTarget.value) return
  savingLimits.value = true
  try {
    const body = {
      download_limit: Math.max(0, Math.round(Number(limitForm.downloadKiB || 0) * 1024)),
      upload_limit: Math.max(0, Math.round(Number(limitForm.uploadKiB || 0) * 1024)),
      seeding: Boolean(limitForm.seeding),
      priority: Number(limitForm.priority),
    }
    await apiPatch(`/api/tasks/${limitTarget.value.id}`, body)
    message.success('已保存')
    limitShow.value = false
    await load(true)
  } catch (cause) {
    message.error(cause.message || '保存失败')
  } finally {
    savingLimits.value = false
  }
}

function openShare(task) {
  shareTarget.value = task
  shareForm.expires = 0
  shareForm.maxDownloads = null
  shareForm.password = ''
  shareForm.downloadKiB = 0
  shareForm.maxConcurrent = 0
  shareResult.value = null
  shareShow.value = true
}

async function createShare() {
  if (!shareTarget.value) return
  sharing.value = true
  try {
    const body = {}
    if (shareForm.expires !== null && shareForm.expires !== undefined) {
      body.expires_in_days = Number(shareForm.expires)
    }
    if (shareForm.maxDownloads !== null && shareForm.maxDownloads !== undefined && Number(shareForm.maxDownloads) > 0) {
      body.max_downloads = Number(shareForm.maxDownloads)
    }
    if (shareForm.password && String(shareForm.password).length > 0) {
      body.password = String(shareForm.password)
    }
    if (shareForm.downloadKiB !== null && shareForm.downloadKiB !== undefined && Number(shareForm.downloadKiB) > 0) {
      body.download_limit = Math.round(Number(shareForm.downloadKiB) * 1024)
    }
    if (shareForm.maxConcurrent !== null && shareForm.maxConcurrent !== undefined && Number(shareForm.maxConcurrent) > 0) {
      body.max_concurrent = Number(shareForm.maxConcurrent)
    }
    shareResult.value = await apiPost(`/api/tasks/${shareTarget.value.id}/share`, body)
    message.success('分享已创建')
    await load(true)
  } catch (cause) {
    message.error(cause.message || '创建分享失败')
  } finally {
    sharing.value = false
  }
}

function openDelete(task) {
  deleteTarget.value = task
  deleteData.value = false
  deleteShow.value = true
}

async function confirmDelete() {
  if (!deleteTarget.value) return
  deleting.value = true
  try {
    await apiDelete(`/api/tasks/${deleteTarget.value.id}?delete_data=${deleteData.value ? 'true' : 'false'}`, { confirmed: true })
    message.success('任务已删除')
    deleteShow.value = false
    await load(true)
  } catch (cause) {
    message.error(cause.message || '删除失败')
  } finally {
    deleting.value = false
  }
}

function taskMagnet(task) {
  const magnet = String(task.magnet || '').trim()
  if (magnet) return magnet
  return `magnet:?xt=urn:btih:${task.btih}`
}

async function copy(text) {
  const ok = await copyText(text)
  if (ok) message.success('已复制')
  else message.warning('复制失败，请手动复制')
}

watch(
  () => live.snapshot,
  (snapshot) => {
    if (!snapshot || !autoRefresh.value || document.visibilityState !== 'visible') return
    tasks.value = Array.isArray(snapshot.tasks) ? snapshot.tasks : []
    if (snapshot.system) system.value = snapshot.system
    lastUpdated.value = Math.floor(Date.now() / 1000)
  }
)

onMounted(() => {
  load()
  pollTimer = setInterval(() => {
    if (!autoRefresh.value || document.visibilityState !== 'visible') return
    if (!live.connected) load(true)
  }, 4000)
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>
