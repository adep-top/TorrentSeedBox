<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">设置</h1>
        <p class="page-sub">可热生效设置：全局限速、做种开关、公共 tracker、磁盘阈值、并发上限、目录同步间隔与分享默认项</p>
      </div>
      <div class="toolbar">
        <n-button secondary :loading="loading" @click="load">重新读取</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：以下配置仅可查看，不能修改或保存；如需调整请联系管理员。" />

    <div class="panel">
      <h2 class="panel-title">下载 / 做种与存储</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.downloadKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">全局上传限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.uploadKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">数据卷最小剩余空间（GB，低于阈值暂停新任务）</span>
          <n-input-number v-model:value="form.minFreeGb" :min="0" :max="1000000" :show-button="false" placeholder="如 50"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">新任务自动做种</span>
          <n-switch v-model:value="form.seedAfter"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃下载任务数（0 = 不限，超出自动排队等待）</span>
          <n-input-number v-model:value="form.maxActiveDownloads" :min="0" :max="1000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">并发档位（当前容器 1 GiB 内存，建议 1–3，不建议拉满）</span>
          <div class="actions-row" style="margin-top: 0">
            <n-button
              v-for="preset in concurrencyPresets"
              :key="preset.value"
              size="small"
              :type="form.maxActiveDownloads === preset.value ? 'primary' : 'default'"
              secondary
              :disabled="!canWrite"
              @click="form.maxActiveDownloads = preset.value"
            >
              {{ preset.label }}
            </n-button>
          </div>
        </div>
        <div class="form-row">
          <span class="form-label">慢元数据降级阈值（小时，0 = 关闭；超时仍未拿到元数据则暂停并让出槽位，需手动恢复）</span>
          <n-input-number v-model:value="form.slowSkipHours" :min="0" :max="720" :show-button="false" placeholder="0 = 关闭"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃做种数（0 = 不限，超出自动暂停并排队等待槽位）</span>
          <n-input-number v-model:value="form.maxActiveSeeds" :min="0" :max="10000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">做种分享率上限（0 = 不限制；达到后自动暂停，需手动恢复或调高）</span>
          <n-input-number v-model:value="form.seedRatioLimit" :min="0" :max="100" :step="0.1" :show-button="false" placeholder="0 = 不限制"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">做种时长上限（小时，0 = 不限制；达到后自动暂停）</span>
          <n-input-number v-model:value="form.seedTimeLimitHours" :min="0" :max="100000" :show-button="false" placeholder="0 = 不限制"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">始终为磁力追加公共 tracker（关闭后仅在磁力无 tr= 或 DHT 关闭时追加）</span>
          <n-switch v-model:value="form.autoPublicTrackers"  :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">公共 tracker 列表（每行一个，http/https/udp/ws/wss，最多 20 个；追加到新任务并热补加到现有任务）</span>
          <n-input
            v-model:value="form.extraTrackersText"
            type="textarea"
            :autosize="{ minRows: 5, maxRows: 12 }"
            placeholder="https://tracker.example.org:443/announce"
           :disabled="!canWrite" />
        </div>
      </div>
    </div>

    <div class="panel">
      <h2 class="panel-title">目录同步与分享默认项</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">目录自动同步间隔（小时）</span>
          <n-input-number v-model:value="form.syncIntervalHours" :min="1" :max="720" :show-button="false" placeholder="如 12"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享默认有效期（天，0 = 永久）</span>
          <n-input-number v-model:value="form.shareDefaultExpireDays" :min="0" :max="3650" :show-button="false" placeholder="0 = 永久"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.shareLimitKiB" :min="0" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">分享全局同时下载人数上限（0 = 不限）</span>
          <n-input-number v-model:value="form.shareMaxConcurrent" :min="0" :max="1000" :show-button="false" placeholder="0 = 不限"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">目录发布历史保留版本数（1–20）</span>
          <n-input-number v-model:value="form.keepReleases" :min="1" :max="20" :show-button="false" placeholder="如 5"  :disabled="!canWrite" />
        </div>
      </div>
    </div>

    <div class="panel">
      <h2 class="panel-title">运行告警（飞书机器人）</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用告警评估与通知</span>
          <n-switch v-model:value="form.alertEnabled"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">同类告警冷却/重复提醒间隔（分钟）</span>
          <n-input-number v-model:value="form.alertCooldownMinutes" :min="1" :max="1440" :show-button="false" placeholder="如 15"  :disabled="!canWrite" />
        </div>
      </div>
      <div class="meta-row" style="margin-top: 12px">
        <span>Webhook：{{ alertsStatus.webhook_configured ? '已配置（环境变量 TSB_FEISHU_WEBHOOK 或 config.toml [alert].feishu_webhook）' : '未配置（仅在事件记录中标记 unconfigured，不会外发）' }}</span>
        <span>活跃告警：{{ alertsStatus.active_count ?? 0 }}</span>
        <span v-if="alertsStatus.last_check">最近检查：{{ fmtTime(alertsStatus.last_check) }}</span>
      </div>
      <div v-if="alertsStatus.active && Object.keys(alertsStatus.active).length" class="error-text" style="margin-top: 8px">
        <div v-for="(issue, key) in alertsStatus.active" :key="key">· [{{ issue.level }}] {{ key }}：{{ issue.message }}</div>
      </div>
      <div v-if="alertsStatus.events && alertsStatus.events.length" class="meta-row" style="margin-top: 10px; flex-direction: column; align-items: flex-start; gap: 4px">
        <span class="muted">最近告警事件</span>
        <span v-for="ev in alertsStatus.events.slice(0, 8)" :key="ev.created_at + ev.key + ev.kind">
          {{ fmtTime(ev.created_at) }} · {{ ev.kind }} · {{ ev.key }} · {{ ev.delivery }} · {{ ev.message }}
        </span>
      </div>
      <div class="actions-row" style="margin-top: 12px">
        <n-button v-if="canWrite" size="small" secondary :loading="checkingAlerts" @click="checkAlerts">立即检查并通知</n-button>
      </div>
      <div class="actions-row" style="margin-top: 14px">
        <n-button v-if="canWrite" type="primary" :loading="saving" @click="save">保存设置</n-button>
        <span class="muted">限速与下载/做种并发上限会立即应用到当前会话/任务槽位（调低时较新任务自动暂停排队，槽位释放或调高后按加入顺序恢复）；做种开关与磁盘阈值对后续新任务生效；监听端口等需在部署配置中修改。</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { apiGet, apiPost, apiPut, fmtTime } from '../api'
import { message } from '../ui'
import { canWrite } from '../auth'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const loading = ref(false)
const saving = ref(false)
const checkingAlerts = ref(false)
const alertsStatus = ref({})
const concurrencyPresets = [
  { label: '省资源 1', value: 1 },
  { label: '均衡 2', value: 2 },
  { label: '推荐 3', value: 3 },
  { label: '激进 5', value: 5 },
  { label: '不限 0', value: 0 },
]
const form = reactive({
  downloadKiB: 0,
  uploadKiB: 0,
  minFreeGb: 50,
  seedAfter: true,
  maxActiveDownloads: 3,
  maxActiveSeeds: 0,
  slowSkipHours: 6,
  seedRatioLimit: 0,
  seedTimeLimitHours: 0,
  keepReleases: 5,
  alertEnabled: true,
  alertCooldownMinutes: 15,
  autoPublicTrackers: true,
  extraTrackersText: '',
  syncIntervalHours: 12,
  shareDefaultExpireDays: 0,
  shareLimitKiB: 0,
  shareMaxConcurrent: 0,
})

function apply(settings) {
  form.downloadKiB = Math.round((settings['bt.global_download_limit'] || 0) / 1024)
  form.uploadKiB = Math.round((settings['bt.global_upload_limit'] || 0) / 1024)
  form.minFreeGb = Number(settings['bt.min_free_space_gb'] ?? 50)
  form.seedAfter = Boolean(settings['bt.seed_after_download'])
  form.maxActiveDownloads = Number(settings['bt.max_active_downloads'] ?? 3)
  form.maxActiveSeeds = Number(settings['bt.max_active_seeds'] ?? 0)
  form.slowSkipHours = Number(settings['bt.slow_skip_hours'] ?? 6)
  form.seedRatioLimit = Number(settings['bt.seed_ratio_limit'] ?? 0)
  form.seedTimeLimitHours = Number(settings['bt.seed_time_limit_hours'] ?? 0)
  form.keepReleases = Number(settings['publish.keep_releases'] ?? 5)
  form.alertEnabled = settings['alert.enabled'] !== false
  form.alertCooldownMinutes = Number(settings['alert.cooldown_minutes'] ?? 15)
  form.autoPublicTrackers = settings['bt.auto_public_trackers'] !== false
  form.extraTrackersText = Array.isArray(settings['bt.extra_trackers'])
    ? settings['bt.extra_trackers'].join('\n')
    : ''
  form.syncIntervalHours = Number(settings['catalog.sync_interval_hours'] ?? 12)
  form.shareDefaultExpireDays = Number(settings['share.default_expire_days'] ?? 0)
  form.shareLimitKiB = Math.round((settings['share.global_download_limit'] || 0) / 1024)
  form.shareMaxConcurrent = Number(settings['share.max_concurrent_downloads'] ?? 0)
}

async function loadAlerts() {
  try {
    alertsStatus.value = await apiGet('/api/system/alerts?limit=20')
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载告警状态失败')
  }
}

async function load() {
  loading.value = true
  try {
    const data = await apiGet('/api/settings')
    apply(data.settings || {})
    await loadAlerts()
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设置失败')
  } finally {
    loading.value = false
  }
}

async function save() {
  if (!canWrite.value) return
  saving.value = true
  try {
    const payload = {
      settings: {
        'bt.global_download_limit': Math.max(0, Math.round(Number(form.downloadKiB || 0) * 1024)),
        'bt.global_upload_limit': Math.max(0, Math.round(Number(form.uploadKiB || 0) * 1024)),
        'bt.min_free_space_gb': Math.max(0, Math.round(Number(form.minFreeGb || 0))),
        'bt.seed_after_download': Boolean(form.seedAfter),
        'bt.max_active_downloads': Math.max(0, Math.round(Number(form.maxActiveDownloads || 0))),
        'bt.max_active_seeds': Math.max(0, Math.round(Number(form.maxActiveSeeds || 0))),
        'bt.slow_skip_hours': Math.max(0, Math.round(Number(form.slowSkipHours || 0))),
        'bt.seed_ratio_limit': Math.max(0, Number(form.seedRatioLimit || 0)),
        'bt.seed_time_limit_hours': Math.max(0, Math.round(Number(form.seedTimeLimitHours || 0))),
        'bt.auto_public_trackers': Boolean(form.autoPublicTrackers),
        'bt.extra_trackers': String(form.extraTrackersText || '')
          .split('\n')
          .map((line) => line.trim())
          .filter((line) => line.length > 0),
        'catalog.sync_interval_hours': Math.max(1, Math.round(Number(form.syncIntervalHours || 12))),
        'share.default_expire_days': Math.max(0, Math.round(Number(form.shareDefaultExpireDays || 0))),
        'share.global_download_limit': Math.max(0, Math.round(Number(form.shareLimitKiB || 0) * 1024)),
        'share.max_concurrent_downloads': Math.max(0, Math.round(Number(form.shareMaxConcurrent || 0))),
        'publish.keep_releases': Math.max(1, Math.round(Number(form.keepReleases || 5))),
        'alert.enabled': Boolean(form.alertEnabled),
        'alert.cooldown_minutes': Math.max(1, Math.round(Number(form.alertCooldownMinutes || 15))),
      },
    }
    const data = await apiPut('/api/settings', payload)
    apply(data.settings || {})
    await loadAlerts()
    message.success('设置已保存并应用')
  } catch (cause) {
    message.error(cause.message || '保存设置失败')
  } finally {
    saving.value = false
  }
}

async function checkAlerts() {
  if (!canWrite.value) return
  checkingAlerts.value = true
  try {
    const data = await apiPost('/api/system/alerts/check', {})
    alertsStatus.value = data.status || {}
    message.success('已完成告警检查')
  } catch (cause) {
    message.error(cause.message || '告警检查失败')
  } finally {
    checkingAlerts.value = false
  }
}

onMounted(load)
</script>
