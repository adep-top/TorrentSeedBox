<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">上游源</h1>
        <p class="page-sub">多上游目录同步与聚合 · 当前目录共 {{ totalGames }} 条 · 失败源不影响其他源</p>
      </div>
      <div class="toolbar">
        <n-button v-if="canWrite" type="primary" :loading="syncing" @click="syncAll">立即同步全部</n-button>
        <n-button v-if="canWrite" @click="openCreate">新增上游源</n-button>
        <n-button secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：上游源仅可查看，不能新增、编辑、删除、同步或测试；如需调整请联系管理员。" />

    <div v-if="report" class="panel">
      <h2 class="panel-title">最近一次同步结果</h2>
      <div class="meta-row" style="margin-bottom: 8px">
        <span>聚合条目：{{ report.aggregate ? report.aggregate.item_count : '—' }}</span>
        <span>目录版本：{{ report.aggregate ? report.aggregate.catalog_version : '—' }}</span>
        <span>内容变化：{{ report.aggregate && report.aggregate.changed ? '是' : '否' }}</span>
        <span>发布结果：{{ report.publish ? (report.publish.changed ? '已自动更新' : '内容未变') : '未触发' }}</span>
      </div>
      <div v-for="res in report.results || []" :key="res.source_id" class="url-row" style="margin-top: 4px">
        <n-tag :type="res.ok ? (res.status === 'not_modified' ? 'info' : 'success') : 'error'" size="small" :bordered="false">
          {{ res.ok ? (res.status === 'not_modified' ? '304 未变化' : '已同步') : '失败' }}
        </n-tag>
        <strong>{{ res.name || `源 #${res.source_id}` }}</strong>
        <span class="muted">
          {{ res.ok ? `条目 ${res.count} · 坏条目 ${res.bad_count || 0} · 无磁力 ${res.invalid_magnet_count || 0}` : res.error }}
        </span>
      </div>
    </div>

    <div v-if="sources.length === 0 && !loading" class="empty">尚未配置上游源，点击「新增上游源」添加。</div>

    <div v-for="source in sources" :key="source.id" class="source-card">
      <div class="source-head">
        <div>
          <div class="source-name">{{ source.name }}</div>
          <div class="tag-row" style="margin-top: 5px">
            <n-tag size="small" :bordered="false">{{ source.type }}</n-tag>
            <n-tag size="small" :bordered="false">语言 {{ source.lang }}</n-tag>
            <n-tag size="small" :bordered="false">优先级 {{ source.priority }}</n-tag>
            <n-tag :type="source.last_status === 'ok' ? 'success' : source.last_status === 'error' ? 'error' : 'default'" size="small" :bordered="false">
              {{ source.last_status === 'ok' ? '同步正常' : source.last_status === 'error' ? '同步失败' : '未同步' }}
            </n-tag>
            <n-tag v-if="!source.enabled" type="warning" size="small" :bordered="false">已停用</n-tag>
          </div>
        </div>
        <div class="toolbar">
          <template v-if="canWrite">
            <n-switch :value="source.enabled" size="small" @update:value="() => toggle(source)" />
            <n-button size="small" secondary :loading="testingId === source.id" @click="testOne(source)">测试</n-button>
            <n-button size="small" type="primary" :loading="syncingId === source.id" @click="syncOne(source)">同步</n-button>
            <n-button size="small" secondary @click="openEdit(source)">编辑</n-button>
            <span class="ux-divider" />
            <n-button size="small" type="error" secondary @click="remove(source)">删除</n-button>
          </template>
        </div>
      </div>
      <div class="url-row">
        <code style="flex: 1">{{ source.url }}</code>
      </div>
      <div v-if="source.mirrors && source.mirrors.length" class="url-row">
        <span class="muted">镜像 {{ source.mirrors.length }} 个：</span>
        <code v-for="mirror in source.mirrors" :key="mirror">{{ mirror }}</code>
      </div>
      <div class="meta-row" style="margin-top: 6px">
        <span>上次同步 {{ fmtTime(source.last_synced_at) }}</span>
        <span>条目数 {{ source.last_count }}</span>
        <span v-if="source.sync_interval_hours">间隔 {{ source.sync_interval_hours }}h</span>
        <span v-else>间隔跟随全局</span>
        <span v-if="source.etag">ETag {{ source.etag }}</span>
      </div>
      <div v-if="source.last_error" class="error-text" style="margin-top: 4px">{{ source.last_error }}</div>
    </div>

    <n-modal v-model:show="formShow" preset="card" :title="editingId ? '编辑上游源' : '新增上游源'" style="width: 680px; max-width: 94vw">
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">名称</span>
          <n-input v-model:value="form.name" placeholder="如：Gitea zh_hans" />
        </div>
        <div class="form-row">
          <span class="form-label">类型</span>
          <n-select v-model:value="form.type" :options="typeOptions" />
        </div>
        <div class="form-row full">
          <span class="form-label">主地址（URL 或数据根内相对路径）</span>
          <n-input v-model:value="form.url" placeholder="https://.../ZH_Hans_catalog.json 或 local/catalog.json" />
        </div>
        <div class="form-row full">
          <span class="form-label">备用镜像（每行一个，按顺序故障转移，可留空）</span>
          <n-input v-model:value="form.mirrorsText" type="textarea" :rows="2" placeholder="每行一个镜像地址" />
        </div>
        <div class="form-row">
          <span class="form-label">语言标签</span>
          <n-select v-model:value="form.lang" :options="langOptions" filterable tag />
        </div>
        <div class="form-row">
          <span class="form-label">优先级（越小越优先）</span>
          <n-input-number v-model:value="form.priority" :min="0" :max="100000" />
        </div>
        <div class="form-row">
          <span class="form-label">同步间隔（小时，留空跟随全局）</span>
          <n-input-number v-model:value="form.interval" :min="1" :max="720" clearable placeholder="跟随全局" />
        </div>
        <div class="form-row">
          <span class="form-label">启用（参与同步与聚合）</span>
          <n-switch v-model:value="form.enabled" />
        </div>
        <div class="form-row full">
          <span class="form-label">可选请求头（JSON 对象；敏感值返回时显示 ***，保留 *** 即不修改）</span>
          <n-input v-model:value="form.headersText" type="textarea" :rows="3" placeholder='{"Authorization": "Bearer ..."}' />
        </div>
      </div>
      <div class="actions-row" style="margin-top: 16px">
        <n-button type="primary" :loading="saving" @click="save">保存</n-button>
        <n-button @click="formShow = false">取消</n-button>
      </div>
    </n-modal>

    <n-modal v-model:show="testShow" preset="card" :title="`源测试 · ${testName}`" style="width: 620px; max-width: 94vw">
      <template v-if="testResult">
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">结果</div><div class="kv-value">{{ testResult.ok ? '解析成功' : '失败' }}</div></div>
          <div class="kv-item"><div class="kv-label">条目数</div><div class="kv-value">{{ testResult.count }}</div></div>
          <div class="kv-item"><div class="kv-label">坏条目</div><div class="kv-value">{{ testResult.bad_count }}</div></div>
          <div class="kv-item"><div class="kv-label">同源重复 topic</div><div class="kv-value">{{ testResult.duplicate_count }}</div></div>
          <div class="kv-item"><div class="kv-label">无合法磁力</div><div class="kv-value">{{ testResult.invalid_magnet_count }}</div></div>
          <div class="kv-item"><div class="kv-label">HTTP 状态 / 耗时</div><div class="kv-value">{{ testResult.http_status || '本地' }} / {{ testResult.duration_ms }} ms</div></div>
        </div>
        <div v-if="testResult.error" class="error-text" style="margin-top: 10px">{{ testResult.error }}</div>
        <template v-if="testResult.sample && testResult.sample.length">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">样例（前 {{ testResult.sample.length }} 条，未入库）</div>
          <div v-for="item in testResult.sample" :key="item.topic_id" class="url-row">
            <code>{{ item.topic_id }}</code>
            <span>{{ item.title }}</span>
            <span class="muted">{{ item.size }}</span>
          </div>
        </template>
        <div class="actions-row" style="margin-top: 14px">
          <n-button @click="testShow = false">关闭</n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { apiDelete, apiGet, apiPost, apiPut, fmtTime } from '../api'
import { dialog, message } from '../ui'
import { canWrite } from '../auth'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const sources = ref([])
const totalGames = ref(0)
const loading = ref(false)
const syncing = ref(false)
const syncingId = ref(null)
const testingId = ref(null)
const report = ref(null)

const formShow = ref(false)
const editingId = ref(null)
const saving = ref(false)
const form = reactive({
  name: '',
  type: 'json_url',
  url: '',
  mirrorsText: '',
  lang: 'zh_hans',
  priority: 100,
  interval: null,
  enabled: true,
  headersText: '{}',
})

const testShow = ref(false)
const testName = ref('')
const testResult = ref(null)

const typeOptions = [
  { label: 'json_url（远程 JSON 地址）', value: 'json_url' },
  { label: 'local_file（数据根内本地文件）', value: 'local_file' },
]
const langOptions = ['zh_hans', 'zh_hant', 'en', 'ru', 'es', 'fr', 'de', 'it', 'pt_br', 'auto'].map((value) => ({
  label: value,
  value,
}))

async function load() {
  loading.value = true
  try {
    const [list, games] = await Promise.all([
      apiGet('/api/catalog/sources'),
      apiGet('/api/catalog/games?page_size=1'),
    ])
    sources.value = list.items || []
    totalGames.value = games.total || 0
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载上游源失败')
  } finally {
    loading.value = false
  }
}

function resetForm() {
  form.name = ''
  form.type = 'json_url'
  form.url = ''
  form.mirrorsText = ''
  form.lang = 'zh_hans'
  form.priority = 100
  form.interval = null
  form.enabled = true
  form.headersText = '{}'
}

function openCreate() {
  if (!canWrite.value) return
  editingId.value = null
  resetForm()
  formShow.value = true
}

function openEdit(source) {
  if (!canWrite.value) return
  editingId.value = source.id
  form.name = source.name
  form.type = source.type
  form.url = source.url
  form.mirrorsText = (source.mirrors || []).join('\n')
  form.lang = source.lang
  form.priority = source.priority
  form.interval = source.sync_interval_hours
  form.enabled = Boolean(source.enabled)
  form.headersText = JSON.stringify(source.headers || {}, null, 2)
  formShow.value = true
}

async function save() {
  if (!canWrite.value) return
  if (!form.name.trim() || !form.url.trim()) {
    message.warning('请填写名称与主地址')
    return
  }
  let headers = {}
  const rawHeaders = (form.headersText || '').trim()
  if (rawHeaders) {
    try {
      headers = JSON.parse(rawHeaders)
    } catch (cause) {
      message.error('请求头须为合法 JSON 对象')
      return
    }
    if (!headers || typeof headers !== 'object' || Array.isArray(headers)) {
      message.error('请求头须为 JSON 对象')
      return
    }
  }
  const payload = {
    name: form.name.trim(),
    type: form.type,
    url: form.url.trim(),
    mirrors: (form.mirrorsText || '').split('\n').map((line) => line.trim()).filter(Boolean),
    lang: String(form.lang || 'zh_hans').trim().toLowerCase(),
    priority: Number(form.priority ?? 100),
    enabled: Boolean(form.enabled),
    sync_interval_hours:
      form.interval === null || form.interval === undefined || form.interval === '' ? null : Number(form.interval),
    headers,
  }
  saving.value = true
  try {
    if (editingId.value) {
      const res = await apiPut(`/api/catalog/sources/${editingId.value}`, payload)
      if (res.aggregate && res.aggregate.changed) {
        message.success('已保存并重新聚合同步')
      } else {
        message.success('已保存')
      }
    } else {
      await apiPost('/api/catalog/sources', payload)
      message.success('上游源已创建')
    }
    formShow.value = false
    await load()
  } catch (cause) {
    message.error(cause.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function toggle(source) {
  if (!canWrite.value) return
  try {
    await apiPut(`/api/catalog/sources/${source.id}`, { enabled: !source.enabled })
    message.success(source.enabled ? '已停用' : '已启用')
    await load()
  } catch (cause) {
    message.error(cause.message || '操作失败')
  }
}

async function syncOne(source) {
  if (!canWrite.value) return
  syncingId.value = source.id
  try {
    const res = await apiPost(`/api/catalog/sources/${source.id}/sync`, {})
    report.value = { aggregate: res.aggregate, publish: res.publish, results: [res.result] }
    if (res.ok) {
      message.success(res.result.status === 'not_modified' ? '源内容未变化（304）' : `同步完成：${res.result.count} 条`)
    } else {
      message.warning(`同步失败：${res.result.error || ''}`)
    }
    await load()
  } catch (cause) {
    message.error(cause.message || '同步失败')
  } finally {
    syncingId.value = null
  }
}

async function syncAll() {
  if (!canWrite.value) return
  syncing.value = true
  try {
    const res = await apiPost('/api/catalog/sync', {})
    report.value = { aggregate: res.aggregate, publish: res.publish, results: res.results || [] }
    if (res.ok) {
      message.success(`同步完成：聚合 ${res.aggregate ? res.aggregate.item_count : 0} 条`)
    } else {
      message.warning('部分源同步失败，其他源不受影响')
    }
    await load()
  } catch (cause) {
    message.error(cause.message || '同步失败')
  } finally {
    syncing.value = false
  }
}

async function testOne(source) {
  if (!canWrite.value) return
  testingId.value = source.id
  try {
    const res = await apiPost(`/api/catalog/sources/${source.id}/test`, {})
    testName.value = source.name
    testResult.value = res.result
    testShow.value = true
  } catch (cause) {
    message.error(cause.message || '测试失败')
  } finally {
    testingId.value = null
  }
}

function remove(source) {
  dialog.warning({
    title: '删除上游源',
    content: `确认删除「${source.name}」？删除后立即重新聚合，其贡献的条目会从目录与下次发布中移除。`,
    positiveText: '确认删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiDelete(`/api/catalog/sources/${source.id}`, { confirmed: true })
        message.success('上游源已删除')
        await load()
      } catch (cause) {
        message.error(cause.message || '删除失败')
      }
    },
  })
}

onMounted(load)
</script>
