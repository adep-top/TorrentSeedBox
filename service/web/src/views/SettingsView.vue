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

    <div class="panel">
      <h2 class="panel-title">下载 / 做种与存储</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.downloadKiB" :min="0" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">全局上传限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.uploadKiB" :min="0" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">数据卷最小剩余空间（GB，低于阈值暂停新任务）</span>
          <n-input-number v-model:value="form.minFreeGb" :min="0" :max="1000000" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">新任务自动做种</span>
          <n-switch v-model:value="form.seedAfter" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃下载任务数（0 = 不限，超出自动排队等待）</span>
          <n-input-number v-model:value="form.maxActiveDownloads" :min="0" :max="1000" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">最大活跃做种数（0 = 不限，超出自动暂停并排队等待槽位）</span>
          <n-input-number v-model:value="form.maxActiveSeeds" :min="0" :max="10000" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">始终为磁力追加公共 tracker（关闭后仅在磁力无 tr= 或 DHT 关闭时追加）</span>
          <n-switch v-model:value="form.autoPublicTrackers" />
        </div>
        <div class="form-row full">
          <span class="form-label">公共 tracker 列表（每行一个，http/https/udp/ws/wss，最多 20 个；追加到新任务并热补加到现有任务）</span>
          <n-input
            v-model:value="form.extraTrackersText"
            type="textarea"
            :autosize="{ minRows: 5, maxRows: 12 }"
            placeholder="https://tracker.example.org:443/announce"
          />
        </div>
      </div>
    </div>

    <div class="panel">
      <h2 class="panel-title">目录同步与分享默认项</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">目录自动同步间隔（小时）</span>
          <n-input-number v-model:value="form.syncIntervalHours" :min="1" :max="720" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">分享默认有效期（天，0 = 永久）</span>
          <n-input-number v-model:value="form.shareDefaultExpireDays" :min="0" :max="3650" :show-button="false" />
        </div>
        <div class="form-row">
          <span class="form-label">分享全局下载限速（KiB/s，0 = 不限）</span>
          <n-input-number v-model:value="form.shareLimitKiB" :min="0" :show-button="false" />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 14px">
        <n-button type="primary" :loading="saving" @click="save">保存设置</n-button>
        <span class="muted">限速与下载/做种并发上限会立即应用到当前会话/任务槽位（调低时较新任务自动暂停排队，槽位释放或调高后按加入顺序恢复）；做种开关与磁盘阈值对后续新任务生效；监听端口等需在部署配置中修改。</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { apiGet, apiPut } from '../api'
import { message } from '../ui'

const loading = ref(false)
const saving = ref(false)
const form = reactive({
  downloadKiB: 0,
  uploadKiB: 0,
  minFreeGb: 50,
  seedAfter: true,
  maxActiveDownloads: 3,
  maxActiveSeeds: 0,
  autoPublicTrackers: true,
  extraTrackersText: '',
  syncIntervalHours: 12,
  shareDefaultExpireDays: 0,
  shareLimitKiB: 0,
})

function apply(settings) {
  form.downloadKiB = Math.round((settings['bt.global_download_limit'] || 0) / 1024)
  form.uploadKiB = Math.round((settings['bt.global_upload_limit'] || 0) / 1024)
  form.minFreeGb = Number(settings['bt.min_free_space_gb'] ?? 50)
  form.seedAfter = Boolean(settings['bt.seed_after_download'])
  form.maxActiveDownloads = Number(settings['bt.max_active_downloads'] ?? 3)
  form.maxActiveSeeds = Number(settings['bt.max_active_seeds'] ?? 0)
  form.autoPublicTrackers = settings['bt.auto_public_trackers'] !== false
  form.extraTrackersText = Array.isArray(settings['bt.extra_trackers'])
    ? settings['bt.extra_trackers'].join('\n')
    : ''
  form.syncIntervalHours = Number(settings['catalog.sync_interval_hours'] ?? 12)
  form.shareDefaultExpireDays = Number(settings['share.default_expire_days'] ?? 0)
  form.shareLimitKiB = Math.round((settings['share.global_download_limit'] || 0) / 1024)
}

async function load() {
  loading.value = true
  try {
    const data = await apiGet('/api/settings')
    apply(data.settings || {})
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载设置失败')
  } finally {
    loading.value = false
  }
}

async function save() {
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
        'bt.auto_public_trackers': Boolean(form.autoPublicTrackers),
        'bt.extra_trackers': String(form.extraTrackersText || '')
          .split('\n')
          .map((line) => line.trim())
          .filter((line) => line.length > 0),
        'catalog.sync_interval_hours': Math.max(1, Math.round(Number(form.syncIntervalHours || 12))),
        'share.default_expire_days': Math.max(0, Math.round(Number(form.shareDefaultExpireDays || 0))),
        'share.global_download_limit': Math.max(0, Math.round(Number(form.shareLimitKiB || 0) * 1024)),
      },
    }
    const data = await apiPut('/api/settings', payload)
    apply(data.settings || {})
    message.success('设置已保存并应用')
  } catch (cause) {
    message.error(cause.message || '保存设置失败')
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>
