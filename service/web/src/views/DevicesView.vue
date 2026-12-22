<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设备接入</h1>
        <p class="page-sub">平台预配配置 → 复制到 Switch SD 卡 → 重启自动上线；设备主动出站心跳，平台不主动回连</p>
      </div>
      <div class="toolbar">
        <n-button v-if="canWrite" type="primary" @click="openCreate">添加 Switch 设备</n-button>
        <n-button size="small" secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：可查看设备在线与机器状态，不能添加、重置 Token、下载配置或下发任务。" />

    <!-- 接入教程 + 设备端文件下载：无设备时默认展开，有设备时可折叠 -->
    <div class="panel device-guide">
      <div class="device-guide-head">
        <div>
          <h2 class="panel-title">接入教程</h2>
          <span class="muted">没有设备也可以先添加一台 Switch，平台会生成专属 token 与 remote.conf</span>
        </div>
        <n-button v-if="devices.length > 0" size="small" quaternary @click="guideOpen = !guideOpen">
          {{ guideOpen ? '收起教程' : '展开教程' }}
        </n-button>
      </div>
      <div v-show="guideOpen || devices.length === 0" class="device-guide-body">
        <ol class="guide-steps">
          <li>
            <strong>添加设备：</strong>点右上角「添加 Switch 设备」，填写名称，平台生成 <code>device_id</code> 与专属 token。
          </li>
          <li>
            <strong>拿配置和固件：</strong>在设备行点「下载部署包」，一次拿到专属 <code>remote.conf</code> 与设备端文件；只想拿配置时点「复制配置」/「下载配置」。
          </li>
          <li v-if="canWrite">
            <strong>解压拖进 SD 卡：</strong>解压下载的 <code>tsb-switch-&lt;device_id&gt;.zip</code>，把里面的 <code>atmosphere</code> 与
            <code>switch</code> 两个文件夹整个拖到 SD 卡根目录（已有同名目录时选「合并」）；
            空文件 <code>flags/boot2.flag</code>、<code>awake.flag</code> 与 <code>remote.conf</code> 已在包里摆好，不用改名、不用新建。
          </li>
          <li v-else>
            <strong>解压拖进 SD 卡：</strong>把部署包里的 <code>atmosphere</code> 与 <code>switch</code> 两个文件夹拖到 SD 卡根目录，插回 Switch 重启。
          </li>
          <li>
            <strong>重启上线：</strong>插回 SD 卡重启 Switch，约 15 秒内设备会从「待接入」变为「已连接」，并显示空闲 / 游戏中 / 安装中等机器状态。
          </li>
        </ol>

        <template v-if="canWrite">
          <div class="device-asset-row">
            <span class="form-label">设备端文件</span>
            <div v-if="assets.length" class="device-asset-list">
              <n-button
                v-for="item in assets"
                :key="item.file"
                size="small"
                secondary
                @click="downloadAsset(item)"
              >
                {{ assetButtonLabel(item.file) }}
                <span v-if="item.version" class="muted">（{{ item.version }}）</span>
              </n-button>
            </div>
            <span v-else class="muted">{{ assetsHint || '暂未挂载设备端产物文件' }}</span>
          </div>
          <div v-if="assets.length" class="meta-row device-asset-meta">
            <span v-for="item in assets" :key="item.file">
              {{ item.file }} · {{ fmtBytes(item.size) }}
              <template v-if="item.version"> · {{ item.version }}</template>
              · sha256 <code>{{ item.sha256.slice(0, 8) }}…</code>
            </span>
          </div>
        </template>
      </div>
    </div>

    <div class="panel stats-panel">
      <div class="device-guide-head">
        <h2 class="panel-title">运维统计</h2>
        <span class="muted">在线率 · 离线原因 · 传输成功/失败/取消与字节数</span>
      </div>
      <div v-if="statsLoading && !stats" class="muted">统计加载中…</div>
      <div v-else-if="!stats || stats.devices.total === 0" class="empty-inline">
        还没有设备与传输记录，接入后这里展示在线率与传输统计。
      </div>
      <div v-else class="stats-grid">
        <div class="stat-item">
          <span class="stat-label">在线率</span>
          <span class="stat-value">{{ fmtPct(stats.devices.online_rate) }}</span>
          <span class="muted">{{ stats.devices.online }}/{{ stats.devices.total }} 在线 · {{ stats.devices.offline }} 离线</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">离线原因</span>
          <span v-if="reasonEntries.length" class="muted">
            <span v-for="reason in reasonEntries" :key="reason.key" class="reason-chip">
              {{ reasonLabel(reason.key) }} {{ reason.count }}
            </span>
          </span>
          <span v-else class="muted">暂无离线记录</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">传输结果</span>
          <span class="muted">
            成功 {{ stateCount('done') }} · 失败 {{ stateCount('failed') }} · 取消 {{ stateCount('canceled') }}
          </span>
          <span class="muted">共 {{ fmtBytes(stats.transfers.total.bytes) }}</span>
        </div>
        <div class="stat-item">
          <span class="stat-label">平均耗时</span>
          <span class="stat-value">{{ fmtDuration(stats.transfers.avg_duration_sec) }}</span>
        </div>
      </div>
    </div>

    <div v-if="devices.length === 0 && !loading" class="empty">
      还没有添加 Switch 设备：点击右上角「添加 Switch 设备」创建第一台，然后按上面的教程把配置放进 Switch SD 卡。
    </div>

    <div v-for="dev in devices" :key="dev.device_id" class="share-card device-card">
      <div class="share-head">
        <div>
          <div class="device-title-row">
            <span class="task-title">{{ dev.display_name }}</span>
            <n-button v-if="canWrite" size="tiny" tertiary @click="openRename(dev)">重命名</n-button>
          </div>
          <div class="meta-row" style="margin-top: 4px">
            <span>device_id <code>{{ dev.device_id }}</code></span>
            <span v-if="dev.firmware">固件 {{ dev.firmware }}</span>
            <span v-if="dev.token_hint">token <code>{{ dev.token_hint }}</code></span>
            <span v-if="dev.source === 'self'">自注册设备</span>
          </div>
        </div>
        <div class="tag-row">
          <n-tag :type="linkType(dev.link_state)" size="small" :bordered="false">
            {{ linkLabel(dev.link_state) }}
          </n-tag>
          <n-tag
            v-if="dev.link_state === 'online'"
            :type="machineType(dev.machine_state)"
            size="small"
            :bordered="false"
          >
            {{ machineLabel(dev) }}
          </n-tag>
          <n-tag
            v-if="dev.link_state === 'online' && dev.sd_mounted === 0"
            type="error"
            size="small"
            :bordered="false"
          >
            SD 未挂载
          </n-tag>
          <n-tag
            v-else-if="dev.link_state === 'online' && dev.sd_mounted === 1"
            type="success"
            size="small"
            :bordered="false"
          >
            SD 已挂载
          </n-tag>
          <n-tag v-for="cap in dev.capabilities" :key="cap" size="small" :bordered="false">{{ cap }}</n-tag>
        </div>
      </div>

      <div class="meta-row device-status-row">
        <span>最近心跳 {{ relTime(dev.last_seen_at) }}</span>
        <span v-if="dev.source === 'provisioned' && dev.link_state === 'pending'">
          等待 Switch 携带配置上线（把 remote.conf 放到 switch/agent/ 并重启）
        </span>
        <template v-if="dev.link_state === 'online'">
          <span v-if="dev.battery !== null && dev.battery !== undefined">
            电量 {{ dev.battery }}%{{ dev.charging ? ' 充电中' : '' }}
          </span>
          <span v-if="sdSpace(dev) !== null && sdSpace(dev) !== undefined">
            SD 剩余 {{ fmtBytes(sdSpace(dev)) }}
          </span>
          <span v-if="dev.sd_mounted === 0" class="sd-warn">SD 卡未挂载，上传/下载将被拒绝</span>
          <span v-if="dev.uptime_s !== null && dev.uptime_s !== undefined">
            已运行 {{ fmtDuration(dev.uptime_s) }}
          </span>
          <span v-if="dev.machine_state === 'in_game' && dev.foreground_title_id">
            前台 <code>{{ dev.foreground_title_id }}</code>
            <template v-if="dev.foreground_title"> {{ dev.foreground_title }}</template>
          </span>
        </template>
        <span v-else-if="dev.link_state === 'offline'">
          离线 · 最后状态：{{ machineLabel(dev) }}（{{ relTime(dev.state_updated_at || dev.last_seen_at) }}）
        </span>
      </div>

      <div v-if="canWrite" class="actions-row device-actions">
        <template v-if="dev.has_config">
          <n-button size="small" secondary @click="copyConfig(dev)">复制配置</n-button>
          <n-button size="small" secondary @click="downloadConfig(dev)">下载配置</n-button>
          <n-button size="small" secondary @click="downloadBundle(dev)">下载部署包</n-button>
        </template>
        <n-button size="small" secondary :loading="rotatingId === dev.device_id" @click="rotateToken(dev)">
          {{ dev.has_config ? '重置 Token' : '重置 Token 并生成配置' }}
        </n-button>
        <n-button size="small" type="error" secondary @click="openDelete(dev)">删除</n-button>
      </div>

      <!-- 远程控制台 -->
      <SwitchRemotePanel v-if="canWrite" :dev="dev" :can-write="canWrite" @updated="load({ silent: true })" />

      <!-- 磁力推送任务 -->
      <div v-if="canWrite && jobsOf(dev.device_id).length" class="panel" style="margin-top: 10px">
        <h2 class="panel-title">磁力推送任务（{{ jobsOf(dev.device_id).length }}）</h2>
        <div
          v-for="job in jobsOf(dev.device_id)"
          :key="job.id"
          style="padding: 7px 0; border-top: 1px solid rgba(255, 255, 255, 0.06)"
        >
          <div class="meta-row">
            <n-tag :type="jobStateType(job.state)" size="small" :bordered="false">{{ jobStateLabel(job.state) }}</n-tag>
            <span>{{ job.title || `任务 #${job.torrent_task_id}` }}</span>
            <span v-if="job.file_name" class="mono">{{ job.file_name }}</span>
            <span class="muted">平台下载 {{ fmtPct(job.progress) }} · {{ fmtBytes(job.downloaded_bytes) }} / {{ fmtBytes(job.total_size) }}</span>
            <span class="muted">{{ fmtTime(job.updated_at) }}</span>
          </div>
          <div v-if="job.convert_state === 'converting'" class="meta-row" style="margin-top: 2px">
            <span class="muted">
              转换 {{ fmtPct(job.convert_progress) }} · {{ fmtBytes(job.convert_bytes) }} / {{ fmtBytes(job.convert_total) }}<template v-if="job.convert_eta_sec != null"> · 约 {{ fmtDuration(job.convert_eta_sec) }}</template>
            </span>
          </div>
          <n-progress
            v-if="job.state !== 'failed'"
            type="line"
            style="margin-top: 4px"
            :percentage="Math.round((job.progress || 0) * 1000) / 10"
            :height="5"
            :show-indicator="false"
            :status="job.state === 'done' ? 'success' : undefined"
          />
          <div v-if="job.error" class="error-text" style="margin-top: 4px">{{ job.error }}</div>
        </div>
      </div>

      <!-- 最近活动（重要事件时间线，非原始任务流水账） -->
      <div v-if="activityOf(dev.device_id).length" class="panel" style="margin-top: 10px">
        <h2 class="panel-title">最近活动（{{ activityOf(dev.device_id).length }}）</h2>
        <div
          v-for="event in activityOf(dev.device_id)"
          :key="event.id"
          class="activity-row"
          :class="{ expanded: expandedActivity.has(event.id) }"
        >
          <div class="meta-row activity-main" @click="toggleActivity(event.id)">
            <n-tag :type="eventType(event.event_type)" size="small" :bordered="false">
              {{ eventLabel(event.event_type) }}
            </n-tag>
            <span class="activity-message">{{ event.message }}</span>
            <span class="muted">{{ deliveryLabel(event.delivery) }}</span>
            <span class="muted">{{ relTime(event.created_at) }}</span>
            <n-button size="tiny" quaternary @click.stop="toggleActivity(event.id)">
              {{ expandedActivity.has(event.id) ? '收起' : '详情' }}
            </n-button>
          </div>
          <div
            v-if="expandedActivity.has(event.id) && event.detail && Object.keys(event.detail).length"
            class="activity-detail"
          >
            <pre>{{ JSON.stringify(event.detail, null, 2) }}</pre>
          </div>
        </div>
      </div>

      </div>

    <!-- 添加设备 -->
    <n-modal v-model:show="createShow" preset="card" title="添加 Switch 设备" style="width: 620px; max-width: 94vw">
      <template v-if="!created">
        <p class="muted" style="margin-top: 0">
          填写这台 Switch 的名称。创建后平台会生成专属 device_id 与 token，并可立即复制配置或下载部署包。
        </p>
        <div class="form-grid">
          <div class="form-row full">
            <span class="form-label">Switch 名称</span>
            <n-input
              v-model:value="createName"
              maxlength="64"
              placeholder="如：客厅 Switch"
              @keyup.enter="submitCreate"
            />
          </div>
        </div>
        <div class="actions-row" style="margin-top: 16px">
          <n-button type="primary" :loading="creating" @click="submitCreate">创建</n-button>
          <n-button @click="createShow = false">取消</n-button>
        </div>
      </template>
      <template v-else>
        <div class="device-created-head">
          <n-tag type="success" size="small" :bordered="false">已创建</n-tag>
          <strong>{{ created.device.display_name }}</strong>
          <code>{{ created.device.device_id }}</code>
        </div>
        <div class="device-token-box">
          <div class="device-token-label">设备 Token（请妥善保存，可随时在此页重新复制）</div>
          <div class="device-token-row">
            <code class="device-token-value">{{ tokenVisible ? created.token : maskToken(created.token) }}</code>
            <n-button size="small" secondary @click="tokenVisible = !tokenVisible">
              {{ tokenVisible ? '隐藏' : '显示' }}
            </n-button>
            <n-button size="small" type="primary" @click="copyCreatedToken">复制 Token</n-button>
            <n-button size="small" secondary @click="createdDownloadConfig">下载 remote.conf</n-button>
          </div>
        </div>
        <div class="actions-row" style="margin-top: 10px">
          <n-button size="small" secondary @click="copyCreatedConfig">复制配置</n-button>
          <n-button size="small" secondary @click="createdDownloadBundle">下载一键部署包</n-button>
        </div>
        <div class="panel" style="margin-top: 14px">
          <h2 class="panel-title">接下来</h2>
          <ol class="guide-steps" style="margin-bottom: 0">
            <li>点「下载一键部署包」拿到 <code>tsb-switch-&lt;device_id&gt;.zip</code>，解压后里面有 <code>atmosphere</code> 与 <code>switch</code> 两个文件夹。</li>
            <li>把这两个文件夹整个拖到 SD 卡根目录（已有同名目录时选「合并」）；<code>remote.conf</code>、<code>boot2.flag</code>、<code>awake.flag</code> 已在包里摆好。</li>
            <li>插卡重启 Switch，约 15 秒后回到本页，设备会变为「已连接」。</li>
          </ol>
        </div>
        <div class="actions-row" style="margin-top: 14px">
          <n-button @click="createShow = false">完成</n-button>
        </div>
      </template>
    </n-modal>

    <!-- 重命名 -->
    <n-modal v-model:show="renameShow" preset="card" title="重命名设备" style="width: 460px; max-width: 94vw">
      <div class="form-grid">
        <div class="form-row full">
          <span class="form-label">Switch 名称</span>
          <n-input v-model:value="renameName" maxlength="64" placeholder="如：客厅 Switch" @keyup.enter="submitRename" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="renaming" @click="submitRename">保存</n-button>
        <n-button @click="renameShow = false">取消</n-button>
      </div>
    </n-modal>

    <!-- 删除确认 -->
    <n-modal v-model:show="deleteShow" preset="card" title="删除 Switch 设备" style="width: 500px; max-width: 94vw">
      <p class="muted" style="margin-top: 0">
        删除后该设备的 token 立即失效、任务历史一并清理，且不可恢复。请输入完整 device_id 以确认：
      </p>
      <div class="url-row">
        <code>{{ deleteTarget ? deleteTarget.device_id : '' }}</code>
      </div>
      <div class="form-grid" style="margin-top: 10px">
        <div class="form-row full">
          <span class="form-label">确认 device_id</span>
          <n-input v-model:value="deleteConfirm" :placeholder="deleteTarget ? deleteTarget.device_id : ''" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="error" :loading="deleting" @click="submitDelete">确认删除</n-button>
        <n-button @click="deleteShow = false">取消</n-button>
      </div>
    </n-modal>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { apiDelete, apiGet, apiPatch, apiPost, copyText, fmtBytes, fmtDuration, fmtPct, fmtTime } from '../api'
import { canWrite } from '../auth'
import { dialog, message } from '../ui'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'
import SwitchRemotePanel from '../components/SwitchRemotePanel.vue'

const devices = ref([])
const jobMap = ref({})
const activityMap = ref({})
const expandedActivity = ref(new Set())
const loading = ref(false)
const rotatingId = ref(null)
const guideOpen = ref(false)

const assets = ref([])
const assetsHint = ref('')

const stats = ref(null)
const statsLoading = ref(false)

const OFFLINE_REASON_LABELS = {
  heartbeat_timeout: '心跳超时',
  unknown: '未知',
}
const TRANSFER_STATE_LABELS = {
  done: '成功',
  failed: '失败',
  canceled: '取消',
  queued: '排队中',
  downloading: '下载中',
  uploading: '上传中',
}
function reasonLabel(key) {
  return OFFLINE_REASON_LABELS[key] || key
}
function stateCount(state) {
  return stats.value?.transfers?.by_state?.[state]?.count || 0
}
const reasonEntries = computed(() =>
  Object.entries(stats.value?.offline_reasons || {}).map(([key, count]) => ({ key, count }))
)

const createShow = ref(false)
const createName = ref('')
const creating = ref(false)
const created = ref(null)
const tokenVisible = ref(false)

const renameShow = ref(false)
const renameTarget = ref(null)
const renameName = ref('')
const renaming = ref(false)

const deleteShow = ref(false)
const deleteTarget = ref(null)
const deleteConfirm = ref('')
const deleting = ref(false)

const jobLabels = {
  downloading: '平台下载中',
  dispatching: '准备推送',
  dispatched: '等待 Switch 安装',
  done: '已完成',
  failed: '失败',
}
const jobTypes = {
  downloading: 'info',
  dispatching: 'warning',
  dispatched: 'warning',
  done: 'success',
  failed: 'error',
}
const jobStateLabel = (state) => jobLabels[state] || state
const jobStateType = (state) => jobTypes[state] || 'default'

const EVENT_LABELS = {
  install_done: '安装完成',
  install_failed: '安装失败',
  device_online: '设备上线',
  device_offline: '设备离线',
  transfer_done: '传输完成',
  transfer_failed: '传输失败',
  screenshot_failed: '截图失败',
  auto_action: '自动动作',
  notify_test: '测试通知',
}
const EVENT_TYPES = {
  install_done: 'success',
  install_failed: 'error',
  device_online: 'success',
  device_offline: 'warning',
  transfer_done: 'success',
  transfer_failed: 'warning',
  screenshot_failed: 'warning',
  auto_action: 'info',
}
const DELIVERY_LABELS = {
  sent: '已推送',
  failed: '推送失败',
  skipped: '未订阅',
  disabled: '通知关闭',
  unconfigured: '未配置',
  deduped: '重复去重',
  rate_limited: '限流',
  pending: '待投递',
}
const eventLabel = (type) => EVENT_LABELS[type] || type
const eventType = (type) => EVENT_TYPES[type] || 'default'
const deliveryLabel = (state) => DELIVERY_LABELS[state] || state

function toggleActivity(id) {
  const next = new Set(expandedActivity.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedActivity.value = next
}

const ASSET_BUTTON_LABELS = {
  'tseed-sysmodule.nsp': '下载 sysmodule',
  'tseed-bridge.nro': '下载 tseed-bridge',
  'install_sdcard.py': '下载安装脚本',
  'SHA256SUMS.txt': '下载 SHA256SUMS',
}
function assetButtonLabel(file) {
  return ASSET_BUTTON_LABELS[file] || `下载 ${file}`
}

function linkLabel(state) {
  if (state === 'online') return '已连接'
  if (state === 'offline') return '离线'
  return '待接入'
}
function linkType(state) {
  if (state === 'online') return 'success'
  if (state === 'offline') return 'default'
  return 'warning'
}
function machineLabel(dev) {
  const state = dev.machine_state
  if (state === 'idle') return '空闲'
  if (state === 'in_game') return `游戏中${dev.foreground_title ? ` · ${dev.foreground_title}` : ''}`
  if (state === 'installing') return '安装中'
  if (state === 'sleeping') return '休眠'
  return '未知'
}
function machineType(state) {
  if (state === 'idle') return 'success'
  if (state === 'in_game') return 'info'
  if (state === 'installing') return 'warning'
  return 'default'
}
function sdSpace(dev) {
  if (dev.sd_free !== null && dev.sd_free !== undefined) return dev.sd_free
  return dev.storage_free
}

function relTime(ts) {
  if (!ts) return '—'
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts))
  if (diff < 60) return `${diff} 秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  return fmtTime(ts)
}

function maskToken(token) {
  const text = String(token || '')
  if (text.length <= 14) return text
  return `${text.slice(0, 9)}…${text.slice(-4)}`
}

function jobsOf(deviceId) {
  return jobMap.value[deviceId] || []
}

function activityOf(deviceId) {
  return activityMap.value[deviceId] || []
}

async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    const data = await apiGet('/api/devices')
    devices.value = data.items || []
    await Promise.all(devices.value.flatMap((dev) => [loadJobs(dev.device_id), loadActivity(dev.device_id)]))
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设备失败')
  } finally {
    if (!silent) loading.value = false
  }
  loadStats().catch(() => {})
}

async function loadStats() {
  statsLoading.value = true
  try {
    const data = await apiGet('/api/devices/stats')
    stats.value = data.stats || null
  } catch {
    stats.value = null
  } finally {
    statsLoading.value = false
  }
}

async function loadAssets() {
  if (!canWrite.value) return
  try {
    const data = await apiGet('/api/device-assets')
    assets.value = data.items || []
    assetsHint.value = data.hint || ''
  } catch {
    assets.value = []
    assetsHint.value = '设备端文件列表加载失败（仅管理员可下载）'
  }
}

async function loadJobs(deviceId) {
  if (!canWrite.value) return
  try {
    const data = await apiGet(`/api/device-download-jobs?device_id=${encodeURIComponent(deviceId)}`)
    jobMap.value = { ...jobMap.value, [deviceId]: data.items || [] }
  } catch {
    jobMap.value = { ...jobMap.value, [deviceId]: [] }
  }
}

async function loadActivity(deviceId) {
  try {
    const data = await apiGet(`/api/devices/${encodeURIComponent(deviceId)}/activity?limit=20`)
    activityMap.value = { ...activityMap.value, [deviceId]: data.items || [] }
  } catch {
    activityMap.value = { ...activityMap.value, [deviceId]: [] }
  }
}

function openCreate() {
  createName.value = '我的 Switch'
  created.value = null
  tokenVisible.value = false
  createShow.value = true
}

async function submitCreate() {
  const name = createName.value.trim()
  if (!name) {
    message.warning('请填写 Switch 名称')
    return
  }
  creating.value = true
  try {
    const result = await apiPost('/api/devices', { name })
    created.value = result
    tokenVisible.value = true
    message.success('设备已创建，可以复制配置或下载部署包了')
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '创建设备失败')
  } finally {
    creating.value = false
  }
}

async function copyCreatedToken() {
  if (!created.value) return
  const ok = await copyText(created.value.token)
  message[ok ? 'success' : 'error'](ok ? 'Token 已复制到剪贴板' : '复制失败，请手动选择复制')
}

async function copyCreatedConfig() {
  if (!created.value) return
  const ok = await copyText(created.value.config)
  message[ok ? 'success' : 'error'](
    ok ? '配置已复制，请粘贴到 SD 卡 switch/agent/remote.conf' : '复制失败，请改用下载配置'
  )
}

function createdDownloadConfig() {
  if (!created.value) return
  downloadText(created.value.config, 'remote.conf')
}

function createdDownloadBundle() {
  if (!created.value) return
  downloadDeviceFile(created.value.device.device_id, 'bundle')
}

async function copyConfig(dev) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(dev.device_id)}/config`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载配置失败（HTTP ${resp.status}）`)
    const text = await resp.text()
    const ok = await copyText(text)
    message[ok ? 'success' : 'error'](
      ok ? '配置已复制，请粘贴到 SD 卡 switch/agent/remote.conf' : '复制失败，请改用下载配置'
    )
  } catch (cause) {
    message.error(cause.message || '复制配置失败')
  }
}

async function downloadConfig(dev) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(dev.device_id)}/config`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载配置失败（HTTP ${resp.status}）`)
    const text = await resp.text()
    downloadText(text, 'remote.conf')
  } catch (cause) {
    message.error(cause.message || '下载配置失败')
  }
}

async function downloadDeviceFile(deviceId, kind) {
  try {
    const resp = await fetch(`/api/devices/${encodeURIComponent(deviceId)}/${kind}`, {
      credentials: 'same-origin',
    })
    if (!resp.ok) throw new Error(`下载失败（HTTP ${resp.status}）`)
    const blob = await resp.blob()
    const filename = `tsb-switch-${deviceId}.zip`
    triggerDownload(blob, filename)
  } catch (cause) {
    message.error(cause.message || '下载部署包失败')
  }
}

function downloadBundle(dev) {
  return downloadDeviceFile(dev.device_id, 'bundle')
}

async function downloadAsset(item) {
  try {
    const resp = await fetch(item.url, { credentials: 'same-origin' })
    if (!resp.ok) throw new Error(`下载失败（HTTP ${resp.status}）`)
    triggerDownload(await resp.blob(), item.file)
  } catch (cause) {
    message.error(cause.message || '下载文件失败')
  }
}

function downloadText(text, filename) {
  triggerDownload(new Blob([text], { type: 'text/plain;charset=utf-8' }), filename)
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function rotateToken(dev) {
  dialog.warning({
    title: '重置 Token',
    content: `重置后「${dev.display_name}」的旧配置立即失效，设备需重新使用新配置才能上线。确定继续？`,
    positiveText: '确定重置',
    negativeText: '取消',
    onPositiveClick: async () => {
      rotatingId.value = dev.device_id
      try {
        const result = await apiPost(`/api/devices/${encodeURIComponent(dev.device_id)}/token/rotate`, {})
        message.success('Token 已重置，请重新复制配置到 Switch')
        created.value = result
        tokenVisible.value = true
        createName.value = dev.display_name
        createShow.value = true
        await load({ silent: true })
      } catch (cause) {
        message.error(cause.message || '重置 Token 失败')
      } finally {
        rotatingId.value = null
      }
    },
  })
}

function openRename(dev) {
  renameTarget.value = dev
  renameName.value = dev.display_name || ''
  renameShow.value = true
}

async function submitRename() {
  const name = renameName.value.trim()
  if (!name) {
    message.warning('请填写设备名称')
    return
  }
  renaming.value = true
  try {
    await apiPatch(`/api/devices/${encodeURIComponent(renameTarget.value.device_id)}`, { name })
    message.success('已重命名')
    renameShow.value = false
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '重命名失败')
  } finally {
    renaming.value = false
  }
}

function openDelete(dev) {
  deleteTarget.value = dev
  deleteConfirm.value = ''
  deleteShow.value = true
}

async function submitDelete() {
  const target = deleteTarget.value
  if (!target) return
  if (deleteConfirm.value.trim() !== target.device_id) {
    message.warning('请输入完整的 device_id 以确认删除')
    return
  }
  deleting.value = true
  try {
    await apiDelete(`/api/devices/${encodeURIComponent(target.device_id)}`, {
      confirm: deleteConfirm.value.trim(),
    })
    message.success('设备已删除')
    deleteShow.value = false
    await load({ silent: true })
  } catch (cause) {
    message.error(cause.message || '删除失败')
  } finally {
    deleting.value = false
  }
}

let pollTimer = null

onMounted(() => {
  load()
  loadAssets()
  pollTimer = setInterval(() => load({ silent: true }), 8000)
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>
