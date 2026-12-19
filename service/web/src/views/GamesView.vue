<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">游戏目录</h1>
        <p class="page-sub">聚合自多个上游目录源 · 共 {{ total }} 条 · 搜索、筛选并一键加入下载/做种任务</p>
      </div>
    </div>

    <div class="panel">
      <div class="form-grid">
        <div class="form-row" style="grid-column: span 2; min-width: 220px">
          <span class="form-label">关键词搜索（标题/开发商/类型/简介）</span>
          <div class="toolbar">
            <n-input
              v-model:value="filters.q"
              placeholder="如：塞尔达 / Zelda / Keeper"
              clearable
              style="flex: 1; min-width: 170px"
              @keydown.enter="search"
            />
            <n-button type="primary" :loading="loading" @click="search">搜索</n-button>
          </div>
        </div>
        <div class="form-row">
          <span class="form-label">类型（genre，精确匹配）</span>
          <n-input v-model:value="filters.genre" placeholder="如 Role-Playing" clearable @keydown.enter="search" />
        </div>
        <div class="form-row">
          <span class="form-label">语言（目录语言或接口语言标签）</span>
          <n-select
            v-model:value="filters.lang"
            :options="langOptions"
            clearable
            filterable
            tag
            placeholder="全部"
          />
        </div>
        <div class="form-row">
          <span class="form-label">最小大小（GB）</span>
          <n-input-number v-model:value="filters.minGb" :min="0" :show-button="false" placeholder="不限" clearable />
        </div>
        <div class="form-row">
          <span class="form-label">最大大小（GB）</span>
          <n-input-number v-model:value="filters.maxGb" :min="0" :show-button="false" placeholder="不限" clearable />
        </div>
        <div class="form-row">
          <span class="form-label">任务状态</span>
          <n-select v-model:value="filters.hasTask" :options="hasTaskOptions" />
        </div>
        <div class="form-row">
          <span class="form-label">排序</span>
          <n-select v-model:value="filters.sort" :options="sortOptions" />
        </div>
        <div class="form-row">
          <span class="form-label">每页条数</span>
          <n-select v-model:value="filters.pageSize" :options="pageSizeOptions" />
        </div>
      </div>
      <div class="toolbar" style="margin-top: 12px">
        <n-button type="primary" :loading="loading" @click="search">搜索</n-button>
        <n-button @click="resetFilters">重置</n-button>
        <span v-if="error" class="error-text">{{ error }}</span>
      </div>
    </div>

    <div v-if="loading && items.length === 0" class="empty">加载中…</div>
    <div v-else-if="!loading && items.length === 0" class="empty">没有匹配的游戏</div>
    <div v-else class="card-grid">
      <div v-for="game in items" :key="game.id" class="game-card">
        <div class="cover">
          <span class="cover-fallback">NO COVER</span>
          <img
            v-if="game.cover && !coverFailed[game.id]"
            :src="game.cover"
            :alt="game.title_clean || game.title"
            loading="lazy"
            referrerpolicy="no-referrer"
            @error="coverFailed[game.id] = true"
          />
        </div>
        <div class="game-body">
          <div class="game-title" :title="game.title">{{ game.title_clean || game.title }}</div>
          <div class="meta-row">
            <span>{{ game.size || '—' }}</span>
            <span v-if="game.genre">{{ game.genre }}</span>
            <span v-if="game.year">{{ game.year }}</span>
          </div>
          <div class="meta-row">
            <span v-if="game.developer">{{ game.developer }}</span>
            <span v-if="game.interface_lang">{{ game.interface_lang }}</span>
          </div>
          <div class="tag-row">
            <n-tag v-if="game.has_task" type="success" size="small" :bordered="false">已有任务</n-tag>
            <n-tag v-if="!game.publishable" type="warning" size="small" :bordered="false">无合法磁力</n-tag>
            <n-tag v-if="game.lang" size="small" :bordered="false">{{ game.lang }}</n-tag>
          </div>
          <div class="card-actions">
            <n-button size="small" secondary @click="openDetail(game)">详情</n-button>
            <n-button
              size="small"
              type="primary"
              :disabled="!game.publishable"
              :loading="addingId === game.id"
              @click="addTask(game)"
            >
              加入任务
            </n-button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="totalPages > 1" class="pagination-row">
      <n-pagination
        :page="page"
        :page-count="totalPages"
        :page-slot="5"
        :show-quick-jumper="false"
        @update:page="onPage"
      />
    </div>

    <n-modal v-model:show="detailShow" preset="card" title="游戏详情" style="width: 780px; max-width: 94vw">
      <template v-if="detail">
        <h3 style="margin: 0 0 8px">{{ detail.game.title }}</h3>
        <div class="tag-row" style="margin-bottom: 12px">
          <n-tag size="small" :bordered="false">{{ detail.game.lang }}</n-tag>
          <n-tag v-if="detail.game.genre" size="small" :bordered="false">{{ detail.game.genre }}</n-tag>
          <n-tag v-if="detail.game.has_task" type="success" size="small" :bordered="false">
            已有任务 #{{ detail.game.task_id }}（{{ detail.game.task_state }}）
          </n-tag>
          <n-tag v-if="!detail.game.publishable" type="warning" size="small" :bordered="false">无合法磁力，不可下载/发布</n-tag>
        </div>
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">大小</div><div class="kv-value">{{ detail.game.size || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">年份</div><div class="kv-value">{{ detail.game.year || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">开发商</div><div class="kv-value">{{ detail.game.developer || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">发行商</div><div class="kv-value">{{ detail.game.publisher || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">接口语言</div><div class="kv-value">{{ detail.game.interface_lang || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">语音语言</div><div class="kv-value">{{ detail.game.voice_lang || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">格式</div><div class="kv-value">{{ detail.game.image_format || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">多人</div><div class="kv-value">{{ detail.game.multiplayer || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">topic_id</div><div class="kv-value mono">{{ detail.game.exported_topic_id }}</div></div>
          <div class="kv-item"><div class="kv-label">btih</div><div class="kv-value mono">{{ detail.game.btih || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">语言字段</div><div class="kv-value">{{ detail.game.languages || '—' }}</div></div>
          <div class="kv-item"><div class="kv-label">title_id / version</div><div class="kv-value">{{ detail.game.title_id || '—' }} / {{ detail.game.version || '—' }}</div></div>
        </div>
        <div class="divider"></div>
        <div class="form-label">磁力链接</div>
        <div class="url-row">
          <code style="flex: 1">{{ detail.game.magnet || '（无）' }}</code>
          <n-button v-if="detail.game.magnet" size="small" @click="copy(detail.game.magnet)">复制</n-button>
        </div>
        <template v-if="detail.game.screenshots && detail.game.screenshots.length">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">截图</div>
          <div class="screenshot-list">
            <img
              v-for="(shot, index) in detail.game.screenshots"
              :key="index"
              :src="shot"
              alt="screenshot"
              loading="lazy"
              referrerpolicy="no-referrer"
            />
          </div>
        </template>
        <template v-if="detail.game.description">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">简介</div>
          <div class="desc">{{ detail.game.description }}</div>
        </template>
        <div class="actions-row" style="margin-top: 16px">
          <n-button
            type="primary"
            :disabled="!detail.game.publishable"
            :loading="addingId === detail.game.id"
            @click="addTask(detail.game)"
          >
            加入下载任务
          </n-button>
          <n-button @click="detailShow = false">关闭</n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref, watch } from 'vue'
import { apiGet, apiPost, copyText } from '../api'
import { message } from '../ui'

const items = ref([])
const total = ref(0)
const totalPages = ref(0)
const page = ref(1)
const loading = ref(false)
const error = ref('')
const addingId = ref(null)
const coverFailed = reactive({})
const detail = ref(null)
const detailShow = ref(false)

const filters = reactive({
  q: '',
  genre: '',
  lang: null,
  minGb: null,
  maxGb: null,
  hasTask: '',
  sort: 'updated',
  pageSize: 24,
})

const langOptions = [
  { label: '中文目录 (zh_hans)', value: 'zh_hans' },
  { label: 'English (en)', value: 'en' },
  { label: 'Русский (ru)', value: 'ru' },
  { label: '繁體中文 (zh_hant)', value: 'zh_hant' },
  { label: '接口语言 ENG', value: 'ENG' },
  { label: '接口语言 RUS', value: 'RUS' },
]
const hasTaskOptions = [
  { label: '全部', value: '' },
  { label: '已有任务', value: 'true' },
  { label: '无任务', value: 'false' },
]
const sortOptions = [
  { label: '最近更新', value: 'updated' },
  { label: '相关度', value: 'relevance' },
  { label: '大小降序', value: 'size_desc' },
  { label: '大小升序', value: 'size_asc' },
]
const pageSizeOptions = [24, 48, 96].map((value) => ({ label: `${value} 条/页`, value }))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const params = new URLSearchParams()
    params.set('page', String(page.value))
    params.set('page_size', String(filters.pageSize))
    params.set('sort', filters.sort)
    if (filters.q.trim()) params.set('q', filters.q.trim())
    if (filters.genre.trim()) params.set('genre', filters.genre.trim())
    if (filters.lang) params.set('lang', filters.lang)
    if (filters.hasTask) params.set('has_task', filters.hasTask)
    if (filters.minGb !== null && filters.minGb !== undefined && Number(filters.minGb) > 0) {
      params.set('min_size', String(Math.round(Number(filters.minGb) * 1024 ** 3)))
    }
    if (filters.maxGb !== null && filters.maxGb !== undefined && Number(filters.maxGb) > 0) {
      params.set('max_size', String(Math.round(Number(filters.maxGb) * 1024 ** 3)))
    }
    const data = await apiGet(`/api/catalog/games?${params.toString()}`)
    items.value = data.items || []
    total.value = data.total || 0
    totalPages.value = data.total_pages || 0
    page.value = data.page || 1
  } catch (cause) {
    error.value = cause.message || String(cause)
  } finally {
    loading.value = false
  }
}

function search() {
  page.value = 1
  load()
}

function resetFilters() {
  filters.q = ''
  filters.genre = ''
  filters.lang = null
  filters.minGb = null
  filters.maxGb = null
  filters.hasTask = ''
  filters.sort = 'updated'
  filters.pageSize = 24
  search()
}

function onPage(value) {
  page.value = value
  load()
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

async function addTask(game) {
  if (!game || !game.publishable) {
    message.warning('该条目缺少合法磁力链接，无法创建任务')
    return
  }
  addingId.value = game.id
  try {
    const result = await apiPost('/api/tasks', { game_id: game.id })
    const task = result.task
    if (result.duplicate) {
      message.success(`任务已存在（#${task.id}）`)
    } else if (task.state === 'queued') {
      message.success(`活跃下载已满，已加入排队 #${task.id}${task.queue_position ? `（第 ${task.queue_position} 位）` : ''}`)
    } else {
      message.success(`已加入任务 #${task.id}`)
    }
    game.has_task = true
    game.task_id = task.id
    game.task_state = task.state
    if (detail.value && detail.value.game && detail.value.game.id === game.id) {
      detail.value.game.has_task = true
      detail.value.game.task_id = task.id
      detail.value.game.task_state = task.state
    }
  } catch (cause) {
    message.error(cause.message || '创建任务失败')
  } finally {
    addingId.value = null
  }
}

async function openDetail(game) {
  try {
    const data = await apiGet(`/api/catalog/games/${game.id}`)
    detail.value = data
    detailShow.value = true
  } catch (cause) {
    message.error(cause.message || '加载详情失败')
  }
}

async function copy(text) {
  const ok = await copyText(text)
  if (ok) message.success('已复制')
  else message.warning('复制失败，请手动复制')
}

watch(
  () => [filters.lang, filters.hasTask, filters.sort, filters.pageSize],
  () => search()
)

onMounted(load)
</script>
