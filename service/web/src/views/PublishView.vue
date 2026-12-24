<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">目录发布</h1>
        <p class="page-sub">对外发布与 TorrentShopNX 兼容的目录整包与 catalog_diff.json（ETag / 304 / 墓碑 / 可选访问令牌）</p>
      </div>
      <div class="toolbar">
        <n-button v-if="canWrite" type="primary" :loading="rebuilding" @click="rebuild">重建发布</n-button>
        <n-button secondary :loading="loading" @click="load">刷新</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：发布配置仅可查看，不能切换或保存；如需调整请联系管理员。" />

    <div v-if="rebuildReport" class="panel">
      <h2 class="panel-title">最近一次重建结果</h2>
      <div class="meta-row">
        <span>内容变化：{{ rebuildReport.changed ? '是' : '否' }}</span>
        <span>目录版本：{{ rebuildReport.catalog_version }}</span>
        <span>墓碑数：{{ (rebuildReport.tombstones || []).length }}</span>
      </div>
      <div
        v-for="(info, lang) in rebuildReport.languages || {}"
        :key="lang"
        class="url-row"
        style="margin-top: 4px"
      >
        <n-tag :type="info.changed ? 'success' : 'default'" size="small" :bordered="false">
          {{ info.changed ? '已更新' : '未变化' }}
        </n-tag>
        <strong>{{ lang }}</strong>
        <span class="muted">{{ info.file_name }} · {{ info.item_count }} 条 · ETag {{ info.etag }}</span>
      </div>
    </div>

    <div class="panel">
      <h2 class="panel-title">发布配置</h2>
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">启用对外发布</span>
          <n-switch v-model:value="cfg.enabled"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">聚合变化后自动发布</span>
          <n-switch v-model:value="cfg.auto_publish"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">启用访问令牌前缀（/c/{token}/...）</span>
          <n-switch v-model:value="cfg.access_token_enabled"  :disabled="!canWrite" />
        </div>
        <div class="form-row">
          <span class="form-label">公开地址前缀</span>
          <n-input v-model:value="cfg.public_base_url" placeholder="https://box.example.com"  :disabled="!canWrite" />
        </div>
        <div class="form-row full">
          <span class="form-label">发布语言（可添加自定义语言标签，如 zh_hans / en / ru）</span>
          <n-select
            v-model:value="cfg.languages"
            :options="langOptions"
            multiple
            filterable
            tag
            placeholder="选择发布语言"
           :disabled="!canWrite" />
        </div>
      </div>
      <div class="toolbar" style="margin-top: 12px">
        <n-button v-if="canWrite" type="primary" :loading="saving" @click="save">保存配置</n-button>
        <n-button v-if="canWrite" secondary :loading="rotating" @click="rotateToken">轮换访问令牌</n-button>
        <span v-if="publish && publish.catalog" class="muted">
          聚合目录：v{{ publish.catalog.catalog_version }} · {{ publish.catalog.item_count }} 条 · 构建于 {{ fmtTime(publish.catalog.built_at) }}
        </span>
      </div>
      <div v-if="publish" class="url-row" style="margin-top: 8px">
        <span class="form-label">访问令牌</span>
        <code>{{ maskedToken(publish.access_token) }}</code>
        <n-button v-if="publish.access_token" size="small" @click="copy(publish.access_token)">复制</n-button>
        <span class="muted">默认关闭令牌；开启后仅带令牌路径可访问，轮换后旧令牌立即失效。</span>
      </div>
    </div>

    <template v-if="publish">
      <div v-for="item in publish.items || []" :key="item.lang" class="publish-card">
        <div class="publish-head">
          <div>
            <div class="source-name">{{ item.lang }} · {{ item.file_name }}</div>
            <div class="meta-row" style="margin-top: 4px">
              <span>
                <n-tag :type="item.published ? 'success' : 'warning'" size="small" :bordered="false">
                  {{ item.published ? '已发布' : '尚未发布' }}
                </n-tag>
              </span>
              <span>条目数 {{ item.item_count }}</span>
              <span>目录版本 {{ item.catalog_version }}</span>
              <span>发布时间 {{ fmtTime(item.published_at) }}</span>
            </div>
          </div>
          <div class="toolbar">
            <n-button size="small" secondary @click="loadPreview(item.lang)">预览</n-button>
          </div>
        </div>
        <div v-if="item.published" class="meta-row" style="margin-top: 6px">
          <span>整包 ETag：<code>{{ etagExpanded ? item.etag : shortEtag(item.etag) }}</code></span>
          <span>diff ETag：<code>{{ etagExpanded ? item.diff_etag : shortEtag(item.diff_etag) }}</code></span>
          <a class="ux-hash" href="#" @click.prevent="etagExpanded = !etagExpanded">
            {{ etagExpanded ? '收起 ETag' : '展开 ETag' }}
          </a>
        </div>
        <div class="url-row">
          <span class="form-label" style="min-width: 64px">整包地址</span>
          <a :href="item.client_url" target="_blank" rel="noopener">{{ item.client_url }}</a>
          <n-button size="small" @click="copy(item.client_url)">复制</n-button>
        </div>
        <div class="url-row">
          <span class="form-label" style="min-width: 64px">增量地址</span>
          <a :href="item.diff_url" target="_blank" rel="noopener">{{ item.diff_url }}</a>
          <n-button size="small" @click="copy(item.diff_url)">复制</n-button>
        </div>
        <div v-if="item.direct_client_url" class="url-row">
          <span class="form-label" style="min-width: 64px">IPv6 直连</span>
          <a :href="item.direct_client_url" target="_blank" rel="noopener">{{ item.direct_client_url }}</a>
          <n-button size="small" @click="copy(item.direct_client_url)">复制</n-button>
        </div>
      </div>
    </template>
    <div v-else-if="!loading" class="empty">加载发布状态失败或尚无发布配置</div>

    <div class="panel">
      <h2 class="panel-title">发布历史版本（保留最近 N 版，可回滚）</h2>
      <div v-if="releases.length === 0" class="muted">暂无历史版本；下次目录内容变化并重建发布会自动生成快照。</div>
      <div v-for="rel in releases" :key="rel.id" class="url-row" style="margin-top: 8px; flex-wrap: wrap">
        <n-tag :type="rel.active ? 'success' : 'default'" size="small" :bordered="false">
          {{ rel.active ? '当前生效' : '历史' }}
        </n-tag>
        <strong>#{{ rel.id }} · {{ rel.lang }}</strong>
        <span class="muted">{{ fmtTime(rel.published_at) }} · {{ rel.item_count }} 条</span>
        <span class="muted">+{{ rel.added_count }} / ~{{ rel.updated_count }} / -{{ rel.deleted_count }}</span>
        <code>{{ String(rel.etag || '').replace(/"/g, '').slice(0, 12) }}</code>
        <n-button
          v-if="canWrite && !rel.active"
          size="small"
          type="warning"
          secondary
          :loading="rollingBack === rel.id"
          @click="rollbackRelease(rel)"
        >
          回滚到此版本
        </n-button>
      </div>
      <p class="muted" style="margin-bottom: 0">
        增 / 改 / 删统计相对于上一版本；回滚会恢复该版本的整包、增量文件、ETag 与已发布 topic 记录。
      </p>
    </div>

    <n-modal v-model:show="previewShow" preset="card" :title="`发布预览 · ${previewLang}`" style="width: 720px; max-width: 94vw">
      <template v-if="preview">
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">可发布条目</div><div class="kv-value">{{ preview.item_count }}</div></div>
          <div class="kv-item"><div class="kv-label">文件名</div><div class="kv-value mono">{{ preview.file_name }}</div></div>
          <div class="kv-item"><div class="kv-label">是否在发布语言中</div><div class="kv-value">{{ preview.configured ? '是' : '否' }}</div></div>
          <div class="kv-item"><div class="kv-label">缺失字段（title/magnet/size/btih）</div><div class="kv-value">{{ preview.fields.title_missing }} / {{ preview.fields.magnet_missing }} / {{ preview.fields.size_missing }} / {{ preview.fields.btih_missing }}</div></div>
        </div>
        <div class="divider"></div>
        <div class="form-label" style="margin-bottom: 6px">样例条目</div>
        <div v-if="!preview.samples || preview.samples.length === 0" class="muted">无样例条目</div>
        <div v-for="sample in preview.samples || []" :key="sample.topic_id" class="url-row">
          <code>{{ sample.topic_id }}</code>
          <span>{{ sample.title }}</span>
          <span class="muted">{{ sample.size }}</span>
        </div>
        <div class="actions-row" style="margin-top: 14px">
          <n-button @click="previewShow = false">关闭</n-button>
        </div>
      </template>
      <div v-else class="empty">加载中…</div>
    </n-modal>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { apiGet, apiPost, apiPut, copyText, fmtTime } from '../api'
import { dialog, message } from '../ui'
import { canWrite } from '../auth'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const publish = ref(null)
const loading = ref(false)
const etagExpanded = ref(false)

function shortEtag(value) {
  const text = String(value || '').replace(/"/g, '')
  return text.length > 18 ? `${text.slice(0, 18)}…` : text || '—'
}
const saving = ref(false)
const rebuilding = ref(false)
const rotating = ref(false)
const rebuildReport = ref(null)
const releases = ref([])
const rollingBack = ref(null)

const cfg = reactive({
  enabled: true,
  auto_publish: true,
  access_token_enabled: false,
  public_base_url: window.location.origin,
  languages: ['zh_hans'],
})

const previewShow = ref(false)
const previewLang = ref('')
const preview = ref(null)

const langOptions = [
  'zh_hans',
  'zh_hant',
  'en',
  'ru',
  'es',
  'fr',
  'de',
  'it',
  'pt_br',
].map((value) => ({ label: value, value }))

function maskedToken(token) {
  if (!token) return '（尚未生成）'
  const value = String(token)
  if (value.length <= 10) return '••••••••'
  return `${value.slice(0, 4)}••••••••${value.slice(-4)}`
}

function syncForm(data) {
  cfg.enabled = Boolean(data.enabled)
  cfg.auto_publish = Boolean(data.auto_publish)
  cfg.access_token_enabled = Boolean(data.access_token_enabled)
  cfg.public_base_url = data.public_base_url || ''
  cfg.languages = Array.isArray(data.languages) ? [...data.languages] : ['zh_hans']
}

async function load() {
  loading.value = true
  try {
    const [data, releaseData] = await Promise.all([
      apiGet('/api/publish'),
      apiGet('/api/publish/releases?limit=50'),
    ])
    publish.value = data
    releases.value = releaseData.items || []
    syncForm(data)
  } catch (cause) {
    if (cause.status !== 401) message.error(cause.message || '加载发布状态失败')
  } finally {
    loading.value = false
  }
}

function rollbackRelease(rel) {
  if (!canWrite.value) return
  dialog.warning({
    title: '回滚发布版本',
    content: `确认将 ${rel.lang} 目录回滚到 #${rel.id}（${fmtTime(rel.published_at)}，${rel.item_count} 条）？恢复后对外整包与 diff 将立即切换到该版本。`,
    positiveText: '确认回滚',
    negativeText: '取消',
    async onPositiveClick() {
      rollingBack.value = rel.id
      try {
        await apiPost(`/api/publish/releases/${rel.id}/rollback`, {})
        message.success(`已回滚到版本 #${rel.id}`)
        await load()
      } catch (cause) {
        message.error(cause.message || '回滚失败')
      } finally {
        rollingBack.value = null
      }
    },
  })
}

async function save() {
  if (!canWrite.value) return
  if (!cfg.public_base_url.trim()) {
    message.warning('请填写公开地址前缀')
    return
  }
  if (!cfg.languages || cfg.languages.length === 0) {
    message.warning('至少选择一个发布语言')
    return
  }
  saving.value = true
  try {
    const data = await apiPut('/api/publish/settings', {
      enabled: Boolean(cfg.enabled),
      auto_publish: Boolean(cfg.auto_publish),
      access_token_enabled: Boolean(cfg.access_token_enabled),
      public_base_url: cfg.public_base_url.trim(),
      languages: cfg.languages,
    })
    publish.value = data
    syncForm(data)
    message.success('发布配置已保存')
  } catch (cause) {
    message.error(cause.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function rebuild() {
  if (!canWrite.value) return
  rebuilding.value = true
  try {
    const res = await apiPost('/api/publish/rebuild', {})
    rebuildReport.value = res.rebuild
    if (res.publish) {
      publish.value = res.publish
      syncForm(res.publish)
    }
    message.success(res.rebuild && res.rebuild.changed ? '发布文件已更新' : '内容未变化，ETag 保持不变')
  } catch (cause) {
    message.error(cause.message || '重建失败')
  } finally {
    rebuilding.value = false
  }
}

function rotateToken() {
  if (!canWrite.value) return
  dialog.warning({
    title: '轮换访问令牌',
    content: '轮换后旧令牌立即失效；若已开启令牌前缀，客户端需更新为新地址。确认继续？',
    positiveText: '确认轮换',
    negativeText: '取消',
    onPositiveClick: async () => {
      rotating.value = true
      try {
        const data = await apiPost('/api/publish/access-token/rotate', {})
        publish.value = data
        syncForm(data)
        message.success('访问令牌已轮换')
      } catch (cause) {
        message.error(cause.message || '轮换失败')
      } finally {
        rotating.value = false
      }
    },
  })
}

async function loadPreview(lang) {
  previewLang.value = lang
  preview.value = null
  previewShow.value = true
  try {
    preview.value = await apiGet(`/api/publish/preview/${encodeURIComponent(lang)}?limit=5`)
  } catch (cause) {
    previewShow.value = false
    message.error(cause.message || '加载预览失败')
  }
}

async function copy(text) {
  const ok = await copyText(text)
  if (ok) message.success('已复制')
  else message.warning('复制失败，请手动复制')
}

onMounted(load)
</script>
