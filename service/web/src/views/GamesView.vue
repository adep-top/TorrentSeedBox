<template>
  <div class="catalog-page">
    <div class="page-head">
      <div>
        <h1 class="page-title">游戏目录</h1>
        <p class="page-sub">
          聚合自多个上游目录源 · 共 {{ meta.total_games || total }} 条 · 按榜单与分类浏览，支持评分 / 热度排序与一键复制磁力
          <template v-if="auth.ready && !auth.authenticated"> · 访客模式：可浏览目录、复制磁力，登录后可加入下载任务</template>
        </p>
      </div>
    </div>

    <div class="catalog-layout">
      <!-- 左侧：板块与分类精选 -->
      <aside class="catalog-side">
        <div class="side-section">
          <div class="side-title">主要板块</div>
          <div class="side-list">
            <button
              v-for="section in mainSections"
              :key="section.id"
              type="button"
              class="side-item"
              :class="{ active: activeCollection === section.id }"
              @click="switchCollection(section.id)"
            >
              <span class="side-icon" :style="{ '--tone': section.tone }">{{ section.icon }}</span>
              <span class="side-label">{{ section.name }}</span>
              <span class="side-count">{{ section.count ?? '—' }}</span>
            </button>
          </div>
        </div>

        <div class="side-section">
          <div class="side-title">分类精选</div>
          <n-input
            v-model:value="genreQuery"
            size="tiny"
            clearable
            placeholder="筛选分类名称"
            class="genre-filter"
          />
          <div class="side-list">
            <button
              v-for="section in genreSections"
              :key="section.id"
              type="button"
              class="side-item"
              :title="section.name"
              :class="{ active: activeCollection === section.id }"
              @click="switchCollection(section.id)"
            >
              <span class="side-icon" :style="{ '--tone': section.tone }">{{ section.icon }}</span>
              <span class="side-label">{{ section.name }}</span>
              <span class="side-count">{{ section.count ?? 0 }}</span>
            </button>
            <div v-if="!genreSections.length" class="side-empty">无匹配分类</div>
          </div>
        </div>

        <div class="side-foot">
          <div class="side-foot-text">
            精选榜单与评分来自上游合集
            <template v-if="meta.fetched_at"> · 更新于 {{ formatTime(meta.fetched_at) }}</template>
          </div>
          <n-button
            v-if="canWrite"
            size="tiny"
            secondary
            :loading="refreshingCollections"
            @click="refreshCollections"
          >
            刷新榜单数据
          </n-button>
        </div>
      </aside>

      <!-- 右侧：横幅 + 工具栏 + 卡片列表 -->
      <section class="catalog-main">
        <div class="collection-banner" :style="{ '--tone': banner.tone }">
          <div class="banner-glow"></div>
          <div class="banner-body">
            <div class="banner-chips">
              <span v-for="chip in banner.chips" :key="chip" class="banner-chip">{{ chip }}</span>
            </div>
            <div class="banner-kicker">{{ banner.kicker }}</div>
            <div class="banner-title">{{ banner.title }}</div>
            <div class="banner-desc">{{ banner.desc }}</div>
          </div>
          <div class="banner-art">{{ banner.icon }}</div>
        </div>

        <div class="catalog-toolbar panel">
          <div class="toolbar catalog-search-row">
            <n-input
              v-model:value="filters.q"
              :placeholder="searchPlaceholder"
              clearable
              style="flex: 1; min-width: 200px"
              @keydown.enter="search"
            >
              <template #prefix>🔍</template>
            </n-input>
            <n-button type="primary" :loading="loading" @click="search">搜索</n-button>
            <n-select
              v-model:value="filters.sort"
              :options="sortOptions"
              style="width: 190px"
            />
          </div>
          <div class="toolbar catalog-filter-row">
            <n-select
              v-model:value="filters.language"
              :options="languageOptions"
              style="width: 132px"
            />
            <n-select
              v-model:value="filters.sizeRange"
              :options="sizeOptions"
              style="width: 142px"
            />
            <n-select
              v-if="canWrite"
              v-model:value="filters.hasTask"
              :options="hasTaskOptions"
              style="width: 132px"
            />
            <button
              type="button"
              class="filter-chip"
              :class="{ active: filters.rated }"
              @click="filters.rated = !filters.rated"
            >
              ★ 仅看有评分
            </button>
            <button
              v-if="hasActiveFilters"
              type="button"
              class="filter-chip clear"
              @click="resetFilters"
            >
              ✕ 重置筛选
            </button>
            <span v-if="error" class="error-text">{{ error }}</span>
          </div>
        </div>

        <div class="catalog-heading">
          <div>
            <span class="catalog-heading-title">{{ activeQuery ? '精确匹配' : '本板块游戏' }}</span>
            <span class="muted">共 {{ total }} 款 · 第 {{ page }} / {{ Math.max(totalPages, 1) }} 页</span>
          </div>
          <div class="toolbar">
            <n-pagination
              v-if="totalPages > 1"
              :page="page"
              :page-count="totalPages"
              :page-slot="3"
              :show-quick-jumper="false"
              size="small"
              @update:page="onPage"
            />
            <span class="muted">每页</span>
            <n-select v-model:value="filters.pageSize" :options="pageSizeOptions" size="small" style="width: 100px" />
          </div>
        </div>

        <div v-if="loading && items.length === 0" class="empty">加载中…</div>
        <div v-else-if="!loading && items.length === 0 && similarItems.length === 0 && activeCollection === 'favorites'" class="catalog-empty">
          <div class="catalog-empty-icon">☆</div>
          <div class="catalog-empty-title">还没有收藏的游戏</div>
          <div class="catalog-empty-sub">点击任意游戏封面右上角的星标即可收藏，收藏列表保存在当前浏览器</div>
        </div>
        <div v-else-if="!loading && items.length === 0 && similarItems.length === 0" class="catalog-empty">
          <div class="catalog-empty-icon">🔍</div>
          <div class="catalog-empty-title">没有匹配的游戏</div>
          <div class="catalog-empty-sub">换个关键词，或调整语言 / 大小 / 评分筛选试试</div>
          <n-button size="small" secondary @click="resetFilters">重置筛选</n-button>
        </div>
        <template v-else>
          <div v-if="!loading && activeQuery && items.length === 0 && similarItems.length > 0" class="catalog-no-exact">
            <span class="catalog-no-exact-icon">≈</span>
            <div>
              <div class="catalog-no-exact-title">没有精确匹配</div>
              <div class="catalog-no-exact-sub">已为你列出拼写相近的游戏，请确认是否为目标作品</div>
            </div>
          </div>
          <div class="catalog-grid">
          <article v-for="game in items" :key="game.id" class="cat-card">
            <div class="cat-cover" @click="openDetail(game)">
              <span class="cat-cover-fallback">暂无封面</span>
              <img
                v-if="coverSrc(game)"
                :src="coverSrc(game)"
                :alt="displayTitle(game)"
                loading="lazy"
                decoding="async"
                referrerpolicy="no-referrer"
                @error="onCoverError(game)"
              />
              <span
                v-if="game.metacritic !== null && game.metacritic !== undefined"
                class="cat-score"
                :class="scoreClass(game.metacritic)"
                title="Metacritic 评分"
              >
                {{ Math.round(game.metacritic) }}
              </span>
              <button
                type="button"
                class="cat-fav"
                :class="{ active: isFavorite(game.id) }"
                :title="isFavorite(game.id) ? '取消收藏' : '收藏'"
                @click.stop="toggleFavorite(game)"
              >
                {{ isFavorite(game.id) ? '★' : '☆' }}
              </button>
              <span
                v-if="langBadge(game)"
                class="cat-lang"
                :class="'lang-' + langBadgeTone(game)"
              >
                {{ langBadge(game) }}
              </span>
              <span v-if="game.is_port" class="cat-port">移植</span>
              <span v-if="game.is_custom" class="cat-custom-flag">自建</span>
              <span v-if="game.has_task" class="cat-task-flag">已入库</span>
            </div>
            <div class="cat-body">
              <h3 class="cat-title" :title="game.title" @click="openDetail(game)">
                {{ displayTitle(game) }}
              </h3>
              <div class="cat-meta">
                <span>{{ game.size || '—' }}</span>
                <template v-if="yearOf(game)">
                  <span class="dot">·</span>
                  <span>{{ yearOf(game) }}</span>
                </template>
              </div>
              <div class="cat-actions">
                <button type="button" class="cat-btn ghost" @click="openDetail(game)">详情</button>
                <button
                  type="button"
                  class="cat-btn copy"
                  :disabled="!game.magnet"
                  title="复制磁力链接"
                  @click="copyMagnet(game)"
                >
                  复制磁力
                </button>
                <button
                  v-if="canWrite"
                  type="button"
                  class="cat-btn primary"
                  :disabled="!game.publishable || game.has_task || addingId === game.id"
                  @click="addTask(game)"
                >
                  {{ addingId === game.id ? '加入中…' : game.has_task ? '已加入' : '加入任务' }}
                </button>
                <button
                  v-if="canWrite"
                  type="button"
                  class="cat-btn push"
                  :disabled="!game.magnet"
                  title="平台下载后自动推送到 Switch 安装"
                  @click="openPush(game)"
                >
                  推送 Switch
                </button>
              </div>
            </div>
          </article>
          </div>
        </template>

        <div v-if="totalPages > 1" class="pagination-row">
          <n-pagination
            :page="page"
            :page-count="totalPages"
            :page-slot="5"
            :show-quick-jumper="false"
            @update:page="onPage"
          />
        </div>

        <section v-if="activeQuery && similarItems.length" class="similar-section">
          <div class="catalog-heading similar-heading">
            <div>
              <span class="catalog-heading-title">相似匹配</span>
              <span class="muted">共 {{ similarTotal }} 款 · 拼写相近的容错结果</span>
            </div>
            <span class="similar-badge">容错搜索</span>
          </div>
          <div class="similar-grid">
            <article v-for="game in similarItems" :key="'similar-' + game.id" class="similar-card">
              <div class="similar-cover" @click="openDetail(game)">
                <span class="cat-cover-fallback">暂无封面</span>
                <img
                  v-if="similarCoverSrc(game)"
                  :src="similarCoverSrc(game)"
                  :alt="displayTitle(game)"
                  loading="lazy"
                  decoding="async"
                  referrerpolicy="no-referrer"
                  @error="onSimilarCoverError(game)"
                />
              </div>
              <div class="similar-body">
                <h3 class="similar-title" :title="game.title" @click="openDetail(game)">
                  {{ displayTitle(game) }}
                </h3>
                <div class="similar-meta">
                  <span v-if="game.metacritic !== null && game.metacritic !== undefined" class="similar-score" :class="scoreClass(game.metacritic)">
                    ★ {{ Math.round(game.metacritic) }}
                  </span>
                  <span>{{ game.size || '—' }}</span>
                  <span v-if="langBadge(game)">· {{ langBadge(game) }}</span>
                  <span v-if="game.is_port">· 移植</span>
                  <span v-if="game.has_task">· 已入库</span>
                </div>
                <div class="cat-actions">
                  <button type="button" class="cat-btn ghost" @click="openDetail(game)">详情</button>
                  <button type="button" class="cat-btn copy" :disabled="!game.magnet" @click="copyMagnet(game)">复制磁力</button>
                  <button
                    v-if="canWrite"
                    type="button"
                    class="cat-btn primary"
                    :disabled="!game.publishable || game.has_task || addingId === game.id"
                    @click="addTask(game)"
                  >
                    {{ addingId === game.id ? '加入中…' : game.has_task ? '已加入' : '加入任务' }}
                  </button>
                  <button
                    v-if="canWrite"
                    type="button"
                    class="cat-btn push"
                    :disabled="!game.magnet"
                    title="平台下载后自动推送到 Switch 安装"
                    @click="openPush(game)"
                  >
                    推送 Switch
                  </button>
                </div>
              </div>
            </article>
          </div>
        </section>
      </section>
    </div>

    <n-modal v-model:show="detailShow" preset="card" title="游戏详情" style="width: 820px; max-width: 94vw">
      <template v-if="detail">
        <div class="detail-head">
          <h3 class="detail-title">{{ detail.game.title }}</h3>
          <div v-if="detail.game.metacritic !== null && detail.game.metacritic !== undefined" class="detail-score" :class="scoreClass(detail.game.metacritic)">
            <span class="detail-score-value">{{ Math.round(detail.game.metacritic) }}</span>
            <span class="detail-score-label">Metacritic</span>
          </div>
        </div>
        <div class="tag-row" style="margin-bottom: 12px">
          <n-tag v-if="langBadge(detail.game)" size="small" :bordered="false">{{ langBadge(detail.game) }} · {{ detail.game.interface_lang || '—' }}</n-tag>
          <n-tag v-if="detail.game.genre" size="small" :bordered="false">{{ detail.game.genre }}</n-tag>
          <n-tag v-if="detail.game.is_port" type="info" size="small" :bordered="false">移植 / 同人</n-tag>
          <n-tag v-if="detail.game.is_custom" type="success" size="small" :bordered="false">自建游戏</n-tag>
          <n-tag v-for="cid in detail.game.collections" :key="cid" size="small" type="warning" :bordered="false">
            {{ collectionName(cid) }}
          </n-tag>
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
        </div>
        <details class="tech-details">
          <summary>技术信息（排障用）</summary>
          <div class="kv-grid">
            <div class="kv-item"><div class="kv-label">标题 ID / 版本</div><div class="kv-value">{{ detail.game.title_id || '—' }} / {{ detail.game.version || '—' }}</div></div>
            <div class="kv-item"><div class="kv-label">语言标签</div><div class="kv-value">{{ detail.game.languages || '—' }}</div></div>
            <div class="kv-item"><div class="kv-label">话题 ID</div><div class="kv-value mono">{{ detail.game.exported_topic_id }}</div></div>
            <div class="kv-item"><div class="kv-label">磁力哈希（BTIH）</div><div class="kv-value mono">{{ detail.game.btih || '—' }}</div></div>
          </div>
        </details>
        <div class="divider"></div>
        <div class="form-label">磁力链接</div>
        <div class="url-row">
          <code style="flex: 1">{{ detail.game.magnet || '（无）' }}</code>
          <n-button v-if="detail.game.magnet" size="small" type="primary" secondary @click="copy(detail.game.magnet)">
            复制磁力
          </n-button>
        </div>
        <template v-if="detail.game.variants && detail.game.variants.length > 1">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">版本 / ROM 选择（{{ detail.game.variants.length }}，romset 仅下载所选文件）</div>
          <div class="variant-list">
            <div v-for="variant in detail.game.variants" :key="variant.id" class="url-row variant-row">
              <div class="variant-main">
                <strong>{{ variant.label || variant.id }}</strong>
                <span v-if="variant.kind" class="muted">{{ variant.kind }}</span>
                <span v-if="variant.region" class="muted">{{ variant.region }}</span>
                <span v-if="variant.size" class="muted">{{ variant.size }}</span>
                <span v-if="variant.file_path" class="muted mono">{{ variant.file_path }}</span>
              </div>
              <div class="actions-row" style="margin-top: 0">
                <n-button size="small" secondary :disabled="!(variant.magnet || detail.game.magnet)" @click="copy(variant.magnet || detail.game.magnet)">
                  复制磁力
                </n-button>
                <n-button
                  v-if="canWrite"
                  size="small"
                  type="primary"
                  :disabled="!detail.game.publishable"
                  :loading="addingId === `${detail.game.id}:${variant.id}`"
                  @click="addTask(detail.game, variant)"
                >
                  加入任务
                </n-button>
                <n-button
                  v-if="canWrite"
                  size="small"
                  secondary
                  :disabled="!(variant.magnet || detail.game.magnet)"
                  @click="openPush(detail.game, variant)"
                >
                  推送 Switch
                </n-button>
              </div>
            </div>
          </div>
        </template>
        <template v-if="detail.game.screenshots && detail.game.screenshots.length">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">截图</div>
          <div class="screenshot-list">
            <img
              v-for="(shot, index) in detail.game.screenshots"
              :key="index"
              :src="mediaUrl(shot, 960)"
              alt="screenshot"
              loading="lazy"
              decoding="async"
              referrerpolicy="no-referrer"
              @error="onScreenshotError($event, shot)"
            />
          </div>
        </template>
        <template v-if="detail.game.description">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 6px">简介</div>
          <div class="desc">{{ detail.game.description }}</div>
        </template>
        <template v-if="detail.game.versions && detail.game.versions.length">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 8px">其他版本（{{ detail.game.versions.length }}）</div>
          <div class="related-list">
            <div v-for="item in detail.game.versions" :key="'version-' + item.id" class="related-item">
              <div class="related-cover" @click="openDetail(item)">
                <span class="cat-cover-fallback">暂无封面</span>
                <img v-if="item.cover" :src="mediaUrl(item.cover, 120)" :alt="displayTitle(item)" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="hideOnError" />
              </div>
              <div class="related-main">
                <div class="related-title" :title="item.title" @click="openDetail(item)">{{ displayTitle(item) }}</div>
                <div class="related-meta">
                  <span class="related-relation">{{ item.relation }}</span>
                  <span v-if="langBadge(item)">{{ langBadge(item) }}</span>
                  <span v-if="item.metacritic !== null && item.metacritic !== undefined">★ {{ Math.round(item.metacritic) }}</span>
                  <span>{{ item.size || '—' }}</span>
                  <span v-if="item.year">{{ item.year }}</span>
                  <span v-if="item.is_port">移植</span>
                </div>
              </div>
              <div class="related-actions">
                <button type="button" class="cat-btn ghost" @click="openDetail(item)">详情</button>
                <button type="button" class="cat-btn copy" :disabled="!item.magnet" @click="copyMagnet(item)">复制磁力</button>
                <button
                  v-if="canWrite"
                  type="button"
                  class="cat-btn primary"
                  :disabled="!item.publishable || item.has_task || addingId === item.id"
                  @click="addTask(item)"
                >
                  {{ addingId === item.id ? '加入中…' : item.has_task ? '已加入' : '加入任务' }}
                </button>
              </div>
            </div>
          </div>
        </template>
        <template v-if="detail.game.related && detail.game.related.length">
          <div class="divider"></div>
          <div class="form-label" style="margin-bottom: 8px">相关推荐</div>
          <div class="related-list">
            <div v-for="item in detail.game.related" :key="'related-' + item.id" class="related-item">
              <div class="related-cover" @click="openDetail(item)">
                <span class="cat-cover-fallback">暂无封面</span>
                <img v-if="item.cover" :src="mediaUrl(item.cover, 120)" :alt="displayTitle(item)" loading="lazy" decoding="async" referrerpolicy="no-referrer" @error="hideOnError" />
              </div>
              <div class="related-main">
                <div class="related-title" :title="item.title" @click="openDetail(item)">{{ displayTitle(item) }}</div>
                <div class="related-meta">
                  <span class="related-relation">{{ item.relation }}</span>
                  <span v-if="langBadge(item)">{{ langBadge(item) }}</span>
                  <span v-if="item.metacritic !== null && item.metacritic !== undefined">★ {{ Math.round(item.metacritic) }}</span>
                  <span>{{ item.size || '—' }}</span>
                  <span v-if="item.genre">{{ item.genre }}</span>
                </div>
              </div>
              <div class="related-actions">
                <button type="button" class="cat-btn ghost" @click="openDetail(item)">详情</button>
                <button type="button" class="cat-btn copy" :disabled="!item.magnet" @click="copyMagnet(item)">复制磁力</button>
                <button
                  v-if="canWrite"
                  type="button"
                  class="cat-btn primary"
                  :disabled="!item.publishable || item.has_task || addingId === item.id"
                  @click="addTask(item)"
                >
                  {{ addingId === item.id ? '加入中…' : item.has_task ? '已加入' : '加入任务' }}
                </button>
              </div>
            </div>
          </div>
        </template>
        <div class="actions-row" style="margin-top: 16px">
          <n-button
            v-if="canWrite"
            type="primary"
            :disabled="!detail.game.publishable || detail.game.has_task"
            :loading="addingId === detail.game.id"
            @click="addTask(detail.game)"
          >
            {{ detail.game.has_task ? '已在任务列表' : '加入下载任务' }}
          </n-button>
          <n-button
            v-if="canWrite"
            type="primary"
            secondary
            :disabled="!detail.game.magnet"
            @click="openPush(detail.game)"
          >
            下载并推送 Switch
          </n-button>
          <n-button secondary @click="toggleFavorite(detail.game)">
            {{ isFavorite(detail.game.id) ? '★ 已收藏' : '☆ 收藏' }}
          </n-button>
          <n-button @click="detailShow = false">关闭</n-button>
        </div>
      </template>
    </n-modal>

    <PushSwitchModal v-model:show="pushShow" :payload="pushPayload" />
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { apiGet, apiPost, copyText, mediaUrl } from '../api'
import { auth, canWrite } from '../auth'
import { message } from '../ui'
import PushSwitchModal from '../components/PushSwitchModal.vue'

const route = useRoute()
const initialQuery = typeof route.query.q === 'string' ? route.query.q : ''

const FAVORITES_KEY = 'tsb.games.favorites.v1'

const items = ref([])
const total = ref(0)
const totalPages = ref(0)
const page = ref(1)
const genreQuery = ref('')
const loading = ref(false)
const error = ref('')
const addingId = ref(null)

const pushShow = ref(false)
const pushPayload = ref(null)

function openPush(game, variant = null) {
  if (!canWrite.value) {
    message.warning('仅管理员可推送 Switch')
    return
  }
  if (!game || !game.magnet) {
    message.warning('该条目缺少合法磁力链接，无法推送 Switch')
    return
  }
  const baseTitle = game.title || displayTitle(game)
  const payload = {
    game_id: game.id,
    title: variant && (variant.label || variant.id) ? `${baseTitle} (${variant.label || variant.id})` : baseTitle,
  }
  if (game.title_id) payload.title_id = String(game.title_id)
  if (variant && variant.id !== undefined && variant.id !== null) payload.variant_id = variant.id
  pushPayload.value = payload
  pushShow.value = true
}
const coverStage = reactive({})
const similarCoverStage = reactive({})
const similarItems = ref([])
const similarTotal = ref(0)
const activeQuery = ref('')
const detail = ref(null)
const detailShow = ref(false)
const refreshingCollections = ref(false)

const collectionState = ref({ items: [], meta: {}, total_games: 0, rated_games: 0 })
const activeCollection = ref('all_games')
const favorites = ref(loadFavorites())

const filters = reactive({
  q: initialQuery,
  language: '',
  sizeRange: '',
  hasTask: '',
  rated: false,
  sort: 'hot',
  pageSize: 24,
})

const SECTION_VISUALS = {
  all_games: { icon: '🎮', tone: '#4f8cff' },
  ports_homebrew: { icon: '🕹️', tone: '#a97bff' },
  favorites: { icon: '⭐', tone: '#f2b84b' },
  new_release: { icon: '✨', tone: '#2fc2a5' },
  top_100: { icon: '🏆', tone: '#f5b335' },
  action_adventure: { icon: '⚔️', tone: '#ff7a59' },
  arcade: { icon: '👾', tone: '#e45cff' },
  horror: { icon: '👻', tone: '#8b6bff' },
  metroidvania: { icon: '🗺️', tone: '#3fb7ff' },
  party_multiplayer: { icon: '🎉', tone: '#ff5fa2' },
  platformers: { icon: '🦘', tone: '#4fd18b' },
  puzzles: { icon: '🧩', tone: '#f2c94c' },
  racing: { icon: '🏎️', tone: '#ff6b4a' },
  roguelike_roguelite: { icon: '🎲', tone: '#c46bff' },
  rpg_jrpg: { icon: '🛡️', tone: '#5b8cff' },
  shooters: { icon: '🎯', tone: '#ff5d5d' },
  simulation_cozy: { icon: '🌾', tone: '#7bd16b' },
  sports: { icon: '⚽', tone: '#5ac8fa' },
  strategy_tactics: { icon: '♟️', tone: '#b0b8c4' },
  visual_novels: { icon: '📖', tone: '#ff9f6b' },
}

const MAIN_ORDER = ['all_games', 'ports_homebrew', 'favorites', 'new_release', 'top_100']

const meta = computed(() => collectionState.value.meta || {})
const collectionMap = computed(() => {
  const map = {}
  for (const item of collectionState.value.items || []) map[item.id] = item
  return map
})

function decorateSection(item) {
  const visual = SECTION_VISUALS[item.id] || { icon: '📦', tone: '#6b7c93' }
  return {
    ...item,
    ...visual,
    count: item.id === 'favorites' ? favorites.value.length : item.count,
  }
}

const mainSections = computed(() => {
  const source = collectionState.value.items || []
  const byId = {}
  for (const item of source) byId[item.id] = item
  const ordered = []
  for (const id of MAIN_ORDER) {
    if (byId[id]) {
      ordered.push(decorateSection(byId[id]))
      delete byId[id]
    }
  }
  for (const item of source) {
    if (byId[item.id] && item.group === 'main') ordered.push(decorateSection(item))
  }
  return ordered
})

const genreSections = computed(() => {
  const q = String(genreQuery.value || '').trim().toLowerCase()
  return (collectionState.value.items || [])
    .filter((item) => item.group === 'genre' && (!q || String(item.name || '').toLowerCase().includes(q)))
    .map(decorateSection)
})

const activeMeta = computed(() => collectionMap.value[activeCollection.value] || null)

const banner = computed(() => {
  const id = activeCollection.value
  const info = activeMeta.value || {}
  const visual = SECTION_VISUALS[id] || { icon: '🎮', tone: '#4f8cff' }
  const count = id === 'favorites' ? favorites.value.length : info.count
  const chips = []
  if (id === 'all_games') {
    chips.push(`${info.count ?? collectionState.value.total_games ?? 0} 款游戏`)
    if (collectionState.value.rated_games) chips.push(`${collectionState.value.rated_games} 款含 Metacritic 评分`)
    const portCount = collectionMap.value.ports_homebrew && collectionMap.value.ports_homebrew.count
    if (portCount) chips.push(`${portCount} 款移植游戏`)
    return {
      icon: '🎮',
      tone: visual.tone,
      kicker: '完整目录',
      title: '全部游戏',
      desc: '按评分、热度、发售年份与大小自由排序，找到下一款想玩的游戏。',
      chips,
    }
  }
  if (id === 'favorites') {
    return {
      icon: '⭐',
      tone: visual.tone,
      kicker: '我的收藏',
      title: '我的收藏',
      desc: '收藏的游戏保存在当前浏览器，点击封面右上角星标即可添加或取消。',
      chips: [`${favorites.value.length} 款收藏`],
    }
  }
  if (id === 'top_100') {
    if (count) chips.push(`${count} 款游戏`)
    if (info.top_score) chips.push(`★ Metacritic ${Math.round(info.top_score)}`)
    return {
      icon: '🏆',
      tone: visual.tone,
      kicker: 'Metacritic 高分精选',
      title: 'Top 100 佳作',
      desc: '榜单内的经典高分作品，按 Metacritic 排名依次展示。',
      chips,
    }
  }
  if (id === 'new_release') {
    if (count) chips.push(`${count} 款游戏`)
    return {
      icon: '✨',
      tone: visual.tone,
      kicker: '新鲜上架',
      title: '最新发布',
      desc: '最近加入目录的新作，第一时间发现值得体验的游戏。',
      chips,
    }
  }
  if (id === 'ports_homebrew') {
    if (count) chips.push(`${count} 款游戏`)
    return {
      icon: '🕹️',
      tone: visual.tone,
      kicker: 'PC 移植与同人作品',
      title: '移植游戏',
      desc: '来自 PC 的移植版与独立同人游戏，掌机上也能畅玩。',
      chips,
    }
  }
  if (count) chips.push(`${count} 款游戏`)
  if (info.top_score) chips.push(`★ Metacritic ${Math.round(info.top_score)}`)
  return {
    icon: visual.icon,
    tone: visual.tone,
    kicker: '分类精选',
    title: info.name || '分类精选',
    desc: info.description || '按题材精选的游戏合集。',
    chips,
  }
})

const searchPlaceholder = computed(() => {
  const name = activeMeta.value && activeMeta.value.name
  if (activeCollection.value === 'favorites') return '在我的收藏中搜索标题 / 开发商 / 类型'
  return name && activeCollection.value !== 'all_games'
    ? `在「${name}」中搜索 标题 / 开发商 / 类型`
    : '搜索 标题 / 开发商 / 类型，如：塞尔达 / Keeper'
})

const languageOptions = [
  { label: '全部语言', value: '' },
  { label: '中文', value: 'zh' },
  { label: '英语', value: 'en' },
  { label: '俄语', value: 'ru' },
  { label: '日语', value: 'ja' },
  { label: '韩语', value: 'ko' },
]
const sizeOptions = [
  { label: '大小不限', value: '' },
  { label: '小于 1 GB', value: '0-1' },
  { label: '1 – 5 GB', value: '1-5' },
  { label: '5 – 15 GB', value: '5-15' },
  { label: '大于 15 GB', value: '15-' },
]
const hasTaskOptions = [
  { label: '任务状态不限', value: '' },
  { label: '已有任务', value: 'true' },
  { label: '未建任务', value: 'false' },
]
const pageSizeOptions = [24, 48, 96].map((value) => ({ label: `${value} 条`, value }))

const CURATED_COLLECTIONS = new Set([
  'new_release',
  'top_100',
  'ports_homebrew',
  'action_adventure',
  'arcade',
  'horror',
  'metroidvania',
  'party_multiplayer',
  'platformers',
  'puzzles',
  'racing',
  'roguelike_roguelite',
  'rpg_jrpg',
  'shooters',
  'simulation_cozy',
  'sports',
  'strategy_tactics',
  'visual_novels',
])

const sortOptions = computed(() => {
  const options = []
  if (CURATED_COLLECTIONS.has(activeCollection.value)) {
    options.push({
      label: activeCollection.value === 'top_100' ? 'Metacritic 排名' : '榜单推荐顺序',
      value: 'curated',
    })
  }
  options.push(
    { label: '综合热门', value: 'hot' },
    { label: 'Metacritic 评分最高', value: 'rating_desc' },
    { label: 'Metacritic 评分最低', value: 'rating_asc' },
    { label: '发售年份最新', value: 'year_desc' },
    { label: '名称 A–Z', value: 'name_asc' },
    { label: '大小：从大到小', value: 'size_desc' },
    { label: '大小：从小到大', value: 'size_asc' },
    { label: '最近更新', value: 'updated' },
    { label: '搜索相关度', value: 'relevance' }
  )
  return options
})

const hasActiveFilters = computed(
  () =>
    !!filters.q.trim() ||
    !!filters.language ||
    !!filters.sizeRange ||
    !!filters.hasTask ||
    filters.rated
)

function defaultSortFor(collectionId) {
  return CURATED_COLLECTIONS.has(collectionId) ? 'curated' : 'hot'
}

function isCuratedSort(sort) {
  return sort === 'curated' && CURATED_COLLECTIONS.has(activeCollection.value)
}

function loadFavorites() {
  try {
    const raw = window.localStorage.getItem(FAVORITES_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    if (!Array.isArray(parsed)) return []
    return parsed.map((value) => Number(value)).filter((value) => Number.isInteger(value) && value > 0)
  } catch {
    return []
  }
}

function saveFavorites() {
  try {
    window.localStorage.setItem(FAVORITES_KEY, JSON.stringify(favorites.value))
  } catch {
    // 忽略隐私模式下的存储失败
  }
}

function isFavorite(id) {
  return favorites.value.includes(id)
}

function toggleFavorite(game) {
  if (!game || !game.id) return
  if (isFavorite(game.id)) {
    favorites.value = favorites.value.filter((value) => value !== game.id)
    message.info('已取消收藏')
    if (activeCollection.value === 'favorites' && !favorites.value.length) {
      items.value = []
      total.value = 0
      totalPages.value = 0
      page.value = 1
    }
  } else {
    favorites.value = [...favorites.value, game.id]
    message.success('已收藏')
  }
  saveFavorites()
  if (activeCollection.value === 'favorites') {
    if (page.value > 1 && items.value.length <= 1) page.value -= 1
    load()
  }
}

function coverSrc(game) {
  if (!game || !game.cover) return ''
  const stage = coverStage[game.id] || 0
  if (stage >= 2) return ''
  return stage === 0 ? mediaUrl(game.cover, 360) : game.cover
}

function onCoverError(game) {
  if (!game) return
  const stage = coverStage[game.id] || 0
  coverStage[game.id] = stage === 0 ? 1 : 2
}

function similarCoverSrc(game) {
  if (!game || !game.cover) return ''
  const stage = similarCoverStage[game.id] || 0
  if (stage >= 2) return ''
  return stage === 0 ? mediaUrl(game.cover, 360) : game.cover
}

function onSimilarCoverError(game) {
  if (!game) return
  const stage = similarCoverStage[game.id] || 0
  similarCoverStage[game.id] = stage === 0 ? 1 : 2
}

function hideOnError(event) {
  if (event && event.target) event.target.style.display = 'none'
}

function onScreenshotError(event, shot) {
  const img = event && event.target
  if (!img) return
  if (img.dataset.fallback === '1') {
    img.style.display = 'none'
    return
  }
  img.dataset.fallback = '1'
  img.src = shot
}

function displayTitle(game) {
  const raw = String(game.title || game.title_clean || '')
  const cleaned = raw.replace(/\[[^\]]*\]/g, ' ').replace(/\s+/g, ' ').trim()
  return cleaned || raw
}

function scoreClass(score) {
  if (score >= 75) return 'score-good'
  if (score >= 50) return 'score-mid'
  return 'score-low'
}

function yearOf(game) {
  const matched = String(game.year || '').match(/\d{4}/)
  return matched ? matched[0] : ''
}

function langBadge(game) {
  const codes = Array.isArray(game.lang_codes) ? game.lang_codes : []
  const hasZh = codes.includes('zh')
  if (hasZh && codes.length >= 3) return '中文·多语'
  if (hasZh) return '中文'
  if (codes.includes('ja')) return '日文'
  if (codes.includes('ko')) return '韩文'
  if (codes.includes('ru') || game.lang_primary === 'ru') return 'RUS'
  if (codes.includes('en') || game.lang_primary === 'en') return 'ENG'
  if (codes.includes('es')) return 'ESP'
  if (codes.includes('fr')) return 'FRA'
  if (codes.includes('de')) return 'GER'
  if (codes.includes('it')) return 'ITA'
  if (codes.includes('pt')) return 'POR'
  return ''
}

function langBadgeTone(game) {
  const label = langBadge(game)
  if (label.startsWith('中文')) return label.includes('多语') ? 'multi' : 'zh'
  if (label === 'ENG') return 'en'
  if (label === 'RUS') return 'ru'
  if (label === '日文' || label === '韩文') return 'cjk'
  return 'other'
}

function collectionName(id) {
  const info = collectionMap.value[id]
  if (info) return info.name
  return id === 'ports_homebrew' ? '移植游戏' : id
}

function formatTime(ts) {
  if (!ts) return ''
  const date = new Date(ts * 1000)
  const pad = (value) => String(value).padStart(2, '0')
  return `${date.getMonth() + 1}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function buildParams() {
  const params = new URLSearchParams()
  params.set('page', String(page.value))
  params.set('page_size', String(filters.pageSize))
  let sort = filters.sort || defaultSortFor(activeCollection.value)
  if (sort === 'curated' && !isCuratedSort(sort)) sort = 'hot'
  params.set('sort', sort)
  if (filters.q.trim()) params.set('q', filters.q.trim())
  if (filters.language) params.set('language', filters.language)
  if (filters.hasTask && canWrite.value) params.set('has_task', filters.hasTask)
  if (filters.rated) params.set('rated', 'true')

  const [minText, maxText] = String(filters.sizeRange || '').split('-')
  const GIB = 1024 ** 3
  if (minText) params.set('min_size', String(Math.round(Number(minText) * GIB)))
  if (maxText) {
    const maxBytes = Math.round(Number(maxText) * GIB) - 1
    if (maxBytes > 0) params.set('max_size', String(maxBytes))
  }

  if (activeCollection.value === 'favorites') {
    if (favorites.value.length) params.set('ids', favorites.value.join(','))
  } else if (activeCollection.value !== 'all_games') {
    params.set('collection', activeCollection.value)
  }
  return params
}

async function load() {
  error.value = ''
  activeQuery.value = filters.q.trim()
  if (activeCollection.value === 'favorites' && favorites.value.length === 0) {
    items.value = []
    total.value = 0
    totalPages.value = 0
    similarItems.value = []
    similarTotal.value = 0
    page.value = 1
    loading.value = false
    return
  }
  loading.value = true
  try {
    const params = buildParams()
    const data = await apiGet(`/api/catalog/games?${params.toString()}`)
    items.value = data.items || []
    total.value = data.total || 0
    totalPages.value = data.total_pages || 0
    page.value = data.page || 1
    similarItems.value = data.similar_items || []
    similarTotal.value = data.similar_total || 0
  } catch (cause) {
    error.value = cause.message || String(cause)
    similarItems.value = []
    similarTotal.value = 0
  } finally {
    loading.value = false
  }
}

async function loadCollections() {
  try {
    const data = await apiGet('/api/catalog/collections')
    collectionState.value = data
  } catch (cause) {
    error.value = cause.message || String(cause)
  }
}

async function refreshCollections() {
  if (!canWrite.value) {
    message.warning('仅管理员可刷新榜单')
    return
  }
  refreshingCollections.value = true
  try {
    const data = await apiPost('/api/catalog/collections/refresh')
    if (data && data.collections) collectionState.value = data.collections
    const summary = data && data.summary
    if (summary && summary.ok) {
      message.success(`榜单已更新，共匹配 ${summary.matched_total} 条`)
    } else if (summary) {
      message.warning('部分榜单刷新失败，已沿用本地缓存')
    }
    await load()
  } catch (cause) {
    message.error(cause.message || '刷新榜单失败')
  } finally {
    refreshingCollections.value = false
  }
}

function switchCollection(id) {
  if (activeCollection.value === id) return
  activeCollection.value = id
  filters.sort = defaultSortFor(id)
  page.value = 1
  load()
}

function search() {
  page.value = 1
  load()
}

function resetFilters() {
  filters.q = ''
  filters.language = ''
  filters.sizeRange = ''
  filters.hasTask = ''
  filters.rated = false
  filters.pageSize = 24
  search()
}

function onPage(value) {
  page.value = value
  load()
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

async function addTask(game, variant = null) {
  if (!canWrite.value) {
    message.warning('仅管理员可加入下载任务')
    return
  }
  if (!game || !game.publishable) {
    message.warning('该条目缺少合法磁力链接，无法创建任务')
    return
  }
  const addingKey = variant ? `${game.id}:${variant.id}` : game.id
  addingId.value = addingKey
  try {
    const body = { game_id: game.id }
    if (variant && variant.id !== undefined && variant.id !== null) body.variant_id = variant.id
    const result = await apiPost('/api/tasks', body)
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
    const listItem = items.value.find((item) => item.id === game.id)
    if (listItem) {
      listItem.has_task = true
      listItem.task_id = task.id
      listItem.task_state = task.state
    }
    if (detail.value && detail.value.game && detail.value.game.id === game.id) {
      detail.value.game.has_task = true
      detail.value.game.task_id = task.id
      detail.value.game.task_state = task.state
      if (variant && task.selected_file) {
        const v = (detail.value.game.variants || []).find((entry) => String(entry.id) === String(variant.id))
        if (v) v.file_path = task.selected_file
      }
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

async function copyMagnet(game) {
  const magnet = String(game.magnet || '').trim()
  if (!magnet) {
    message.warning('该条目没有可复制的磁力链接')
    return
  }
  await copy(magnet)
}

watch(
  () => [filters.language, filters.sizeRange, filters.hasTask, filters.rated, filters.sort, filters.pageSize],
  () => search()
)

onMounted(async () => {
  await loadCollections()
  load()
})
</script>