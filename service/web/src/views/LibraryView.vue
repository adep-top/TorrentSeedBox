<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">发布游戏</h1>
        <p class="page-sub">上传游戏或指定数据目录下的本地文件夹 → 生成磁力链接并开始做种 → 写入游戏目录，可编辑详情与截图</p>
      </div>
      <div class="toolbar">
        <button v-if="canWrite" type="button" class="lib-tab" :class="{ active: tab === 'publish' }" @click="tab = 'publish'">制作磁力</button>
        <button type="button" class="lib-tab" :class="{ active: tab === 'games' }" @click="switchGamesTab">
          自建游戏（{{ customGames.length }}）
        </button>
        <n-button size="small" secondary :loading="loading" @click="loadAll">刷新</n-button>
      </div>
    </div>

    <ReadonlyBanner text="当前账号为只读账号：可浏览自建游戏与复制磁力，不能制作磁力、新建、编辑或删除；如需调整请联系管理员。" />

    <!-- 制作磁力（写操作，只读账号不可见） -->
    <template v-if="tab === 'publish' && canWrite">
      <div class="panel">
        <h2 class="panel-title">1. 选择游戏来源</h2>
        <div class="lib-source-modes">
          <button
            type="button"
            class="lib-tab"
            :class="{ active: sourceMode === 'upload' }"
            @click="sourceMode = 'upload'"
          >上传文件 / 文件夹</button>
          <button
            type="button"
            class="lib-tab"
            :class="{ active: sourceMode === 'local' }"
            @click="sourceMode = 'local'"
          >服务器本地文件夹</button>
        </div>

        <template v-if="sourceMode === 'upload'">
          <input ref="folderInput" type="file" webkitdirectory multiple hidden @change="onPickFolder" />
          <input ref="filesInput" type="file" multiple hidden @change="onPickFiles" />
          <div class="toolbar" style="margin-bottom: 10px">
            <n-button secondary :disabled="publishing" @click="folderInput && folderInput.click()">选择文件夹</n-button>
            <n-button secondary :disabled="publishing" @click="filesInput && filesInput.click()">选择文件</n-button>
            <span class="muted">已选 {{ pickedFiles.length }} 个文件 · {{ fmtBytes(pickedTotal) }}</span>
            <n-button v-if="pickedFiles.length" size="small" secondary type="error" :disabled="publishing" @click="clearPicked">
              清空
            </n-button>
          </div>
          <div v-if="pickedFiles.length" class="lib-file-list">
            <div v-for="(item, index) in pickedFiles.slice(0, 8)" :key="index" class="lib-file-row">
              <span class="mono">{{ item.relPath }}</span>
              <span class="muted">{{ fmtBytes(item.size) }}</span>
            </div>
            <div v-if="pickedFiles.length > 8" class="muted" style="padding: 4px 0">
              … 以及其余 {{ pickedFiles.length - 8 }} 个文件
            </div>
          </div>
          <div class="form-grid">
            <div class="form-row">
              <span class="form-label">上传目标文件夹名（作为种子根目录）</span>
              <n-input
                v-model:value="uploadFolder"
                :disabled="publishing"
                placeholder="如 MyGame"
                @update:value="uploadFolderTouched = true"
              />
            </div>
            <div class="form-row">
              <span class="form-label">保存位置</span>
              <span class="muted lib-inline-path">data/library/{{ uploadFolder || '…' }}（上传完成后自动开始做种，大文件分片上传）</span>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="form-grid">
            <div class="form-row full">
              <span class="form-label">游戏文件夹 / 文件（须位于数据卷 data/ 下，例如通过 NAS/SMB 复制进来的目录）</span>
              <div class="toolbar" style="flex-wrap: nowrap">
                <n-input
                  v-model:value="localPath"
                  :disabled="publishing"
                  placeholder="data/Games/MyGame"
                  style="flex: 1; min-width: 180px"
                  @update:value="localSource = null"
                  @keydown.enter="inspectLocal"
                />
                <n-button secondary :disabled="publishing" @click="openBrowser">浏览目录</n-button>
                <n-button secondary :loading="inspecting" :disabled="publishing" @click="inspectLocal">检查</n-button>
              </div>
            </div>
          </div>
          <div v-if="localSource" class="lib-inspect">
            <div>
              <strong>{{ localSource.name }}</strong>
              · {{ localSource.file_count }} 个文件 · {{ localSource.size_text }}
              <span class="muted">（根目录作为种子名，保存路径 {{ localSource.save_path }}）</span>
            </div>
            <div class="muted lib-preview">{{ localSource.preview.join('、') }}</div>
          </div>
        </template>
      </div>

      <div class="panel">
        <h2 class="panel-title">2. 游戏信息</h2>
        <div class="form-grid">
          <div class="form-row">
            <span class="form-label">关联已有自建游戏（可选）</span>
            <n-select
              v-model:value="publishGameId"
              :options="customGameOptions"
              clearable
              :disabled="publishing"
              placeholder="不选则新建自建游戏"
            />
          </div>
          <div class="form-row">
            <span class="form-label">游戏标题</span>
            <n-input
              v-model:value="gameForm.title"
              :disabled="publishing || !!publishGameId"
              placeholder="留空则使用文件夹名"
            />
          </div>
          <div class="form-row">
            <span class="form-label">开发商</span>
            <n-input v-model:value="gameForm.developer" :disabled="publishing || !!publishGameId" placeholder="如 Nintendo" />
          </div>
          <div class="form-row">
            <span class="form-label">发行商</span>
            <n-input v-model:value="gameForm.publisher" :disabled="publishing || !!publishGameId" placeholder="如 Nintendo" />
          </div>
          <div class="form-row">
            <span class="form-label">类型（如 Action / RPG）</span>
            <n-input v-model:value="gameForm.genre" :disabled="publishing || !!publishGameId" placeholder="如 Action / RPG" />
          </div>
          <div class="form-row">
            <span class="form-label">年份</span>
            <n-input v-model:value="gameForm.year" :disabled="publishing || !!publishGameId" placeholder="2026" />
          </div>
          <div class="form-row">
            <span class="form-label">界面语言</span>
            <n-input v-model:value="gameForm.interface_lang" :disabled="publishing || !!publishGameId" placeholder="中文 / 英文" />
          </div>
          <div class="form-row">
            <span class="form-label">版本</span>
            <n-input v-model:value="gameForm.version" :disabled="publishing || !!publishGameId" placeholder="v1.0 / 最终版" />
          </div>
          <div class="form-row full">
            <span class="form-label">别名（每行一个，用于目录搜索）</span>
            <n-input
              v-model:value="gameForm.titlesText"
              type="textarea"
              :rows="2"
              :disabled="publishing || !!publishGameId"
              placeholder="每行一个别名"
            />
          </div>
          <div class="form-row full">
            <span class="form-label">简介</span>
            <n-input
              v-model:value="gameForm.description"
              type="textarea"
              :rows="3"
              :disabled="publishing || !!publishGameId"
              placeholder="游戏玩法、版本说明等"
            />
          </div>
        </div>
        <p class="muted" style="margin: 4px 0 10px">
          制种完成后会自动写入游戏目录（匿名可读，并随「目录发布」导出）；封面与截图可在保存后到
          <a href="#" class="ux-hash" @click.prevent="switchGamesTab">自建游戏</a>里上传编辑。
        </p>
        <div class="actions-row" style="margin-top: 0">
          <n-button type="primary" :loading="publishing" :disabled="publishing" @click="startPublish">
            {{ publishing ? '处理中…' : '制作磁力并开始做种' }}
          </n-button>
          <span class="muted">{{ publishingHint }}</span>
        </div>
        <n-progress
          v-if="publishing"
          style="margin-top: 10px"
          type="line"
          :percentage="Math.round(jobProgress * 10) / 10"
          :height="8"
          :show-indicator="true"
        />
        <div v-if="publishError" class="error-text" style="margin-top: 8px">{{ publishError }}</div>
      </div>

      <div v-if="result" class="panel lib-result">
        <h2 class="panel-title">3. 完成 · 分享下载</h2>
        <div class="kv-grid">
          <div class="kv-item">
            <div class="kv-label">游戏 / 种子名</div>
            <div class="kv-value">{{ result.name }}</div>
          </div>
          <div class="kv-item">
            <div class="kv-label">大小</div>
            <div class="kv-value">{{ result.size_text }} · {{ result.file_count }} 个文件</div>
          </div>
          <div class="kv-item">
            <div class="kv-label">做种状态</div>
            <div class="kv-value">
              {{ TASK_STATE_LABELS[result.task.state] || result.task.state }}
              <template v-if="result.duplicate_task">（复用已有任务）</template>
            </div>
          </div>
          <div class="kv-item">
            <div class="kv-label">BTIH</div>
            <div class="kv-value mono">{{ result.btih }}</div>
          </div>
        </div>
        <div class="form-row full" style="margin-top: 10px">
          <span class="form-label">磁力链接（发给好友即可下载）</span>
          <n-input :value="result.magnet" type="textarea" :rows="3" readonly />
        </div>
        <div class="actions-row">
          <n-button type="primary" @click="copy(result.magnet, '磁力链接已复制')">复制磁力链接</n-button>
          <a :href="result.torrent_url" target="_blank" rel="noopener" class="lib-link-btn">
            <n-button secondary>下载 .torrent</n-button>
          </a>
          <n-button secondary @click="goEditGame(result.game_id)">编辑详情 / 截图</n-button>
          <n-button secondary @click="openInCatalog(result.game)">查看目录条目</n-button>
        </div>
        <p class="muted" style="margin-bottom: 0">
          别人拿到磁力链接后需要能连到你（公网/IPv6 端口可达或同一局域网），并通过公共 tracker / DHT 发现节点；下载速度取决于你的上行带宽与做种时长。
        </p>
      </div>
    </template>

    <!-- 自建游戏管理 -->
    <template v-else>
      <div class="toolbar" style="margin-bottom: 12px">
        <n-button v-if="canWrite" type="primary" secondary @click="openCreateGame">新建自建游戏</n-button>
        <span class="muted">共 {{ customGames.length }} 个自建游戏；自建条目会被上游同步保留，并随目录发布一并导出</span>
      </div>
      <div v-if="!customGames.length && !loading" class="empty">
        还没有自建游戏。先到「制作磁力」上传/指定文件夹制种，或点击「新建自建游戏」手动录入。
      </div>
      <div class="lib-game-grid">
        <div v-for="game in customGames" :key="game.id" class="lib-game-card">
          <div class="lib-game-cover" :class="{ clickable: canWrite }" @click="canWrite && openEditGame(game)">
            <span class="cat-cover-fallback">暂无封面</span>
            <img v-if="game.cover" :src="game.cover" :alt="game.title" loading="lazy" decoding="async" />
            <span v-if="game.has_task" class="cat-task-flag">做种中</span>
          </div>
          <div class="lib-game-body">
            <div class="lib-game-title" :class="{ clickable: canWrite }" :title="game.title" @click="canWrite && openEditGame(game)">{{ game.title }}</div>
            <div class="cat-meta">
              <span>{{ game.size || '—' }}</span>
              <template v-if="game.year"><span class="dot">·</span><span>{{ game.year }}</span></template>
              <template v-if="game.genre"><span class="dot">·</span><span>{{ game.genre }}</span></template>
              <template v-if="game.developer"><span class="dot">·</span><span>{{ game.developer }}</span></template>
            </div>
            <div class="tag-row" style="margin: 8px 0">
              <n-tag v-if="game.has_task" :type="taskStateType(game.task_state)" size="small" :bordered="false">
                {{ TASK_STATE_LABELS[game.task_state] || game.task_state || '已入库' }}
              </n-tag>
              <n-tag v-if="!game.btih" size="small" :bordered="false">无磁力</n-tag>
              <n-tag v-if="game.screenshots && game.screenshots.length" size="small" type="info" :bordered="false">
                截图 {{ game.screenshots.length }}
              </n-tag>
            </div>
            <div class="actions-row" style="margin-top: 0">
              <n-button v-if="canWrite" size="small" type="primary" secondary @click="openEditGame(game)">编辑详情 / 截图</n-button>
              <n-button size="small" secondary :disabled="!game.magnet" @click="copy(game.magnet, '磁力链接已复制')">复制磁力</n-button>
              <a v-if="game.btih" :href="`/t/${game.btih}.torrent`" target="_blank" rel="noopener" class="lib-link-btn">
                <n-button size="small" secondary>种子</n-button>
              </a>
              <n-button v-if="canWrite" size="small" type="error" secondary @click="askDeleteGame(game)">删除</n-button>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 目录浏览弹窗 -->
    <n-modal v-model:show="browserShow" preset="card" title="选择服务器本地文件夹" style="width: 640px; max-width: 94vw">
      <div class="toolbar" style="margin-bottom: 10px">
        <n-button size="small" secondary :disabled="!browserData.parent || browserLoading" @click="browseTo(browserData.parent)">
          上一级
        </n-button>
        <span class="mono muted lib-browser-path">{{ browserData.path }}</span>
      </div>
      <n-spin :show="browserLoading">
        <div class="lib-browser-list">
          <button
            v-for="entry in browserData.entries"
            :key="entry.path"
            type="button"
            class="lib-browser-row"
            @click="chooseBrowserEntry(entry)"
          >
            <span class="lib-browser-icon">{{ entry.type === 'dir' ? '📁' : '📄' }}</span>
            <span class="lib-browser-name">{{ entry.name }}</span>
            <span v-if="entry.type === 'file'" class="muted">{{ fmtBytes(entry.size) }}</span>
            <span v-else class="muted">进入 ›</span>
          </button>
          <div v-if="!browserData.entries.length && !browserLoading" class="empty" style="padding: 20px">
            当前目录为空
          </div>
        </div>
      </n-spin>
      <template #footer>
        <div class="toolbar" style="justify-content: flex-end">
          <n-button secondary @click="browserShow = false">取消</n-button>
          <n-button type="primary" :disabled="!browserData.path || browserData.path === 'data'" @click="chooseCurrentFolder">
            选择当前文件夹
          </n-button>
        </div>
      </template>
    </n-modal>

    <!-- 自建游戏编辑 / 新建弹窗 -->
    <n-modal
      v-model:show="editShow"
      preset="card"
      :title="editMode === 'create' ? '新建自建游戏' : '编辑游戏详情与截图'"
      style="width: 820px; max-width: 94vw"
    >
      <div class="form-grid">
        <div class="form-row">
          <span class="form-label">标题 *</span>
          <n-input v-model:value="editForm.title" placeholder="游戏名称" />
        </div>
        <div class="form-row">
          <span class="form-label">开发商</span>
          <n-input v-model:value="editForm.developer" placeholder="如 Nintendo" />
        </div>
        <div class="form-row">
          <span class="form-label">发行商</span>
          <n-input v-model:value="editForm.publisher" placeholder="如 Nintendo" />
        </div>
        <div class="form-row">
          <span class="form-label">类型</span>
          <n-input v-model:value="editForm.genre" placeholder="Action / RPG" />
        </div>
        <div class="form-row">
          <span class="form-label">年份</span>
          <n-input v-model:value="editForm.year" placeholder="2026" />
        </div>
        <div class="form-row">
          <span class="form-label">界面语言</span>
          <n-input v-model:value="editForm.interface_lang" placeholder="中文 / 英文" />
        </div>
        <div class="form-row">
          <span class="form-label">语音语言</span>
          <n-input v-model:value="editForm.voice_lang" placeholder="如 中文 / 英文" />
        </div>
        <div class="form-row">
          <span class="form-label">版本</span>
          <n-input v-model:value="editForm.version" placeholder="v1.0 / 最终版" />
        </div>
        <div v-if="editMode === 'create'" class="form-row full">
          <span class="form-label">磁力链接（可选，也可之后用「制作磁力」生成）</span>
          <n-input v-model:value="editForm.magnet" type="textarea" :rows="2" placeholder="magnet:?xt=urn:btih:..." />
        </div>
        <div class="form-row full">
          <span class="form-label">别名（每行一个，用于目录搜索）</span>
          <n-input v-model:value="editForm.titlesText" type="textarea" :rows="2" placeholder="每行一个别名" />
        </div>
        <div class="form-row full">
          <span class="form-label">简介</span>
          <n-input v-model:value="editForm.description" type="textarea" :rows="4" placeholder="游戏玩法、版本说明等" />
        </div>
      </div>

      <template v-if="editMode === 'edit' && editGame">
        <n-divider style="margin: 16px 0 12px">封面与截图</n-divider>
        <input ref="coverInput" type="file" accept="image/*" hidden @change="onCoverPicked" />
        <input ref="shotInput" type="file" accept="image/*" multiple hidden @change="onShotsPicked" />

        <div class="lib-media-block">
          <div class="form-label">封面</div>
          <div class="lib-cover-row">
            <div class="lib-cover-preview">
              <img v-if="editGame.cover" :src="editGame.cover" alt="封面" />
              <span v-else class="muted">暂无封面</span>
            </div>
            <div class="actions-row" style="margin-top: 0">
              <n-button size="small" type="primary" secondary :loading="mediaBusy" @click="coverInput && coverInput.click()">
                {{ editGame.cover ? '更换封面' : '上传封面' }}
              </n-button>
              <n-button v-if="editGame.cover" size="small" type="error" secondary :loading="mediaBusy" @click="removeCover">
                移除封面
              </n-button>
              <span class="muted">上传后自动压缩为 WebP（最大 12 MB）</span>
            </div>
          </div>
        </div>

        <div class="lib-media-block">
          <div class="toolbar" style="margin-bottom: 8px">
            <span class="form-label" style="margin: 0">游戏截图（{{ (editGame.screenshots || []).length }}/{{ MAX_SCREENSHOTS }}）</span>
            <n-button size="small" type="primary" secondary :loading="mediaBusy" @click="shotInput && shotInput.click()">
              上传截图（可多选）
            </n-button>
          </div>
          <div v-if="!(editGame.screenshots || []).length" class="muted">还没有截图，点击上方按钮添加。</div>
          <div v-else class="lib-shot-grid">
            <div v-for="(url, index) in editGame.screenshots" :key="url" class="lib-shot-card">
              <img :src="url" :alt="`截图 ${index + 1}`" loading="lazy" />
              <div class="lib-shot-actions">
                <n-button size="tiny" secondary :disabled="index === 0 || mediaBusy" @click="moveShot(index, -1)">←</n-button>
                <n-button size="tiny" secondary :disabled="index === editGame.screenshots.length - 1 || mediaBusy" @click="moveShot(index, 1)">→</n-button>
                <n-button size="tiny" secondary :disabled="mediaBusy" @click="setCoverFromShot(url)">设为封面</n-button>
                <n-button size="tiny" type="error" secondary :disabled="mediaBusy" @click="removeShot(url)">移除</n-button>
              </div>
            </div>
          </div>
        </div>
      </template>

      <template #footer>
        <div class="toolbar" style="justify-content: flex-end">
          <n-button secondary @click="editShow = false">关闭</n-button>
          <n-button type="primary" :loading="editSaving" @click="saveEdit">
            {{ editMode === 'create' ? '创建自建游戏' : '保存详情' }}
          </n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  TASK_STATE_LABELS,
  apiDelete,
  apiGet,
  apiPost,
  apiPut,
  copyText,
  fmtBytes,
  taskStateType,
} from '../api'
import { dialog, message } from '../ui'
import { canWrite } from '../auth'
import ReadonlyBanner from '../components/ReadonlyBanner.vue'

const UPLOAD_CHUNK = 8 * 1024 * 1024
const MAX_SCREENSHOTS = 24

const router = useRouter()
const tab = ref(canWrite.value ? 'publish' : 'games')
const loading = ref(false)
const customGames = ref([])

const sourceMode = ref('upload')
const folderInput = ref(null)
const filesInput = ref(null)
const pickedFiles = ref([])
const uploadFolder = ref('')
const uploadFolderTouched = ref(false)
const pickedTotal = computed(() => pickedFiles.value.reduce((sum, item) => sum + item.size, 0))

const localPath = ref('')
const localSource = ref(null)
const inspecting = ref(false)

const browserShow = ref(false)
const browserLoading = ref(false)
const browserData = ref({ path: 'data', parent: null, entries: [] })

const publishGameId = ref(null)
const gameForm = reactive({
  title: '',
  developer: '',
  publisher: '',
  genre: '',
  year: '',
  interface_lang: '',
  voice_lang: '',
  version: '',
  titlesText: '',
  description: '',
})
const publishing = ref(false)
const publishingHint = ref('')
const jobProgress = ref(0)
const publishError = ref('')
const result = ref(null)

const editShow = ref(false)
const editMode = ref('create')
const editSaving = ref(false)
const editGame = ref(null)
const mediaBusy = ref(false)
const coverInput = ref(null)
const shotInput = ref(null)
const editForm = reactive({
  title: '',
  developer: '',
  publisher: '',
  genre: '',
  year: '',
  interface_lang: '',
  voice_lang: '',
  version: '',
  titlesText: '',
  description: '',
  magnet: '',
})

const customGameOptions = computed(() =>
  customGames.value.map((game) => ({
    label: `${game.title}${game.btih ? '' : '（无磁力）'}`,
    value: game.id,
  }))
)

function sanitizeFolder(raw, fallback = 'game') {
  let value = String(raw || '')
    .replace(/[\\/:*?"<>|\x00-\x1f]/g, '_')
    .replace(/^\.+/, '')
    .trim()
    .replace(/\s+/g, ' ')
  if (!value) value = fallback
  return value.slice(0, 80)
}

function stripExt(name) {
  return String(name || '').replace(/\.[^.]+$/, '')
}

function clearPicked() {
  pickedFiles.value = []
}

function onPickFolder(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  if (!files.length) return
  const firstPath = files[0].webkitRelativePath || files[0].name
  const root = firstPath.includes('/') ? firstPath.split('/')[0] : ''
  const list = []
  for (const file of files) {
    const full = file.webkitRelativePath || file.name
    let rel = full
    if (root && full.startsWith(`${root}/`)) rel = full.slice(root.length + 1)
    if (!rel) continue
    const segments = rel.split('/')
    if (
      segments.some((seg) => !seg || seg === '.' || seg === '..' || seg.startsWith('.')) ||
      file.name === 'Thumbs.db' ||
      file.name === 'desktop.ini'
    ) {
      continue
    }
    list.push({ file, relPath: rel, size: file.size })
  }
  pickedFiles.value = list
  if (root) {
    uploadFolder.value = sanitizeFolder(root)
    uploadFolderTouched.value = true
  }
  if (!list.length) message.warning('所选文件夹没有可用文件')
}

function onPickFiles(event) {
  const files = Array.from(event.target.files || []).filter(
    (file) => !file.name.startsWith('.') && file.name !== 'Thumbs.db' && file.name !== 'desktop.ini'
  )
  event.target.value = ''
  if (!files.length) return
  pickedFiles.value = files.map((file) => ({ file, relPath: file.name, size: file.size }))
  if (!uploadFolderTouched.value || !uploadFolder.value) {
    uploadFolder.value = sanitizeFolder(stripExt(files[0].name))
  }
}

async function uploadOneFile(item, folder, addBytes) {
  const start = await apiPost('/api/library/uploads', {
    filename: item.file.name,
    relative_path: item.relPath,
    folder,
    total_size: item.size,
  })
  let offset = 0
  try {
    while (offset < item.size) {
      const chunk = item.file.slice(offset, offset + UPLOAD_CHUNK)
      const path = `/api/library/uploads/${start.upload_id}/chunk?offset=${offset}`
      const response = await fetch(path, {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: chunk,
      })
      if (!response.ok) {
        let text = `上传失败（HTTP ${response.status}）`
        try {
          const data = await response.json()
          if (data && data.error && data.error.message) text = data.error.message
        } catch (cause) {
          // ignore
        }
        throw new Error(text)
      }
      offset += chunk.size
      addBytes(chunk.size)
    }
    await apiPost(`/api/library/uploads/${start.upload_id}/complete`, {})
  } catch (cause) {
    try {
      await apiDelete(`/api/library/uploads/${start.upload_id}`, { confirmed: true })
    } catch (cleanupCause) {
      // ignore cleanup failure
    }
    throw cause
  }
}

async function waitJob(jobId) {
  for (;;) {
    const job = await apiGet(`/api/library/jobs/${jobId}`)
    jobProgress.value = Math.max(0, Math.min(100, Number(job.progress || 0)))
    publishingHint.value = job.stage || '处理中…'
    if (job.status === 'done') return job
    if (job.status === 'error') throw new Error(job.error || '制种失败')
    await new Promise((resolve) => setTimeout(resolve, 400))
  }
}

function buildGamePayload() {
  return {
    title: gameForm.title.trim(),
    developer: gameForm.developer.trim(),
    publisher: gameForm.publisher.trim(),
    genre: gameForm.genre.trim(),
    year: gameForm.year.trim(),
    interface_lang: gameForm.interface_lang.trim(),
    voice_lang: gameForm.voice_lang.trim(),
    version: gameForm.version.trim(),
    titles: gameForm.titlesText,
    description: gameForm.description.trim(),
  }
}

async function startPublish() {
  if (publishing.value) return
  publishing.value = true
  publishError.value = ''
  result.value = null
  jobProgress.value = 0
  try {
    let targetPath = ''
    if (sourceMode.value === 'upload') {
      if (!pickedFiles.value.length) throw new Error('请先选择要上传的文件或文件夹')
      const folder = sanitizeFolder(uploadFolder.value || 'game')
      uploadFolder.value = folder
      const total = pickedTotal.value
      let uploaded = 0
      publishingHint.value = '准备上传…'
      jobProgress.value = 0
      for (const item of pickedFiles.value) {
        publishingHint.value = `上传中 ${fmtBytes(uploaded)} / ${fmtBytes(total)} · ${item.relPath}`
        await uploadOneFile(item, folder, (delta) => {
          uploaded += delta
          jobProgress.value = total > 0 ? Math.min(99, (uploaded / total) * 100) : 0
        })
      }
      targetPath = `data/library/${folder}`
      pickedFiles.value = []
      uploadFolderTouched.value = false
    } else {
      targetPath = localPath.value.trim()
      if (!targetPath) throw new Error('请填写或浏览选择 data/ 下的游戏文件夹')
    }
    publishingHint.value = '提交制种任务…'
    jobProgress.value = 0
    const payload = { path: targetPath }
    if (publishGameId.value) {
      payload.game_id = publishGameId.value
    } else {
      payload.game = buildGamePayload()
    }
    const started = await apiPost('/api/library/publish', payload)
    const job = await waitJob(started.job_id)
    result.value = job.result
    await loadCustomGames()
    message.success('制作完成，已生成磁力链接并开始做种')
    if (sourceMode.value === 'local') localSource.value = null
  } catch (cause) {
    publishError.value = cause.message || '操作失败'
  } finally {
    publishing.value = false
    publishingHint.value = ''
  }
}

async function loadCustomGames() {
  const data = await apiGet('/api/library/games')
  customGames.value = data.items || []
}

async function loadAll() {
  loading.value = true
  try {
    await loadCustomGames()
  } catch (cause) {
    message.error(cause.message || '加载自建游戏失败')
  } finally {
    loading.value = false
  }
}

async function switchGamesTab() {
  tab.value = 'games'
  try {
    await loadCustomGames()
  } catch (cause) {
    message.error(cause.message || '加载自建游戏失败')
  }
}

function openBrowser() {
  browserShow.value = true
  browseTo('data')
}

async function browseTo(path) {
  browserLoading.value = true
  try {
    browserData.value = await apiGet(`/api/library/browse?path=${encodeURIComponent(path)}`)
  } catch (cause) {
    message.error(cause.message || '目录读取失败')
  } finally {
    browserLoading.value = false
  }
}

function chooseBrowserEntry(entry) {
  if (entry.type === 'dir') {
    browseTo(entry.path)
  } else {
    selectLocalPath(entry.path)
  }
}

function chooseCurrentFolder() {
  if (!browserData.value.path || browserData.value.path === 'data') return
  selectLocalPath(browserData.value.path)
}

function selectLocalPath(path) {
  localPath.value = path
  browserShow.value = false
  localSource.value = null
  inspectLocal()
}

async function inspectLocal() {
  const path = localPath.value.trim()
  if (!path) {
    message.warning('请先填写或选择游戏目录')
    return
  }
  inspecting.value = true
  try {
    const data = await apiGet(`/api/library/inspect?path=${encodeURIComponent(path)}`)
    localSource.value = data.source
  } catch (cause) {
    localSource.value = null
    message.error(cause.message || '目录检查失败')
  } finally {
    inspecting.value = false
  }
}

async function copy(text, okMessage = '已复制') {
  const ok = await copyText(text)
  if (ok) message.success(okMessage)
  else message.warning('复制失败，请手动复制')
}

function openInCatalog(game) {
  router.push({ path: '/games', query: { q: game && game.title ? game.title : '' } })
}

async function goEditGame(gameId) {
  try {
    const game = await apiGet(`/api/library/games/${gameId}`)
    await loadCustomGames()
    tab.value = 'games'
    openEditGame(game)
  } catch (cause) {
    message.error(cause.message || '加载游戏失败')
  }
}

function fillEditForm(game) {
  editForm.title = game ? game.title || '' : ''
  editForm.developer = game ? game.developer || '' : ''
  editForm.publisher = game ? game.publisher || '' : ''
  editForm.genre = game ? game.genre || '' : ''
  editForm.year = game ? game.year || '' : ''
  editForm.interface_lang = game ? game.interface_lang || '' : ''
  editForm.voice_lang = game ? game.voice_lang || '' : ''
  editForm.version = game ? game.version || '' : ''
  editForm.titlesText = game && Array.isArray(game.titles) ? game.titles.join('\n') : ''
  editForm.description = game ? game.description || '' : ''
  editForm.magnet = game ? game.magnet || '' : ''
}

function openCreateGame() {
  if (!canWrite.value) return
  editMode.value = 'create'
  editGame.value = null
  fillEditForm(null)
  editShow.value = true
}

function openEditGame(game) {
  if (!canWrite.value) return
  editMode.value = 'edit'
  editGame.value = game
  fillEditForm(game)
  editShow.value = true
}

function editPayload(includeMagnet) {
  const payload = {
    title: editForm.title.trim(),
    developer: editForm.developer.trim(),
    publisher: editForm.publisher.trim(),
    genre: editForm.genre.trim(),
    year: editForm.year.trim(),
    interface_lang: editForm.interface_lang.trim(),
    voice_lang: editForm.voice_lang.trim(),
    version: editForm.version.trim(),
    titles: editForm.titlesText,
    description: editForm.description.trim(),
  }
  if (includeMagnet) {
    const magnet = editForm.magnet.trim()
    if (magnet) payload.magnet = magnet
  }
  return payload
}

async function saveEdit() {
  if (!canWrite.value || editSaving.value) return
  if (!editForm.title.trim()) {
    message.warning('请填写游戏标题')
    return
  }
  editSaving.value = true
  try {
    if (editMode.value === 'create') {
      const saved = await apiPost('/api/library/games', editPayload(true))
      await loadCustomGames()
      editShow.value = false
      message.success(`已创建自建游戏「${saved.title}」`)
    } else {
      const saved = await apiPut(`/api/library/games/${editGame.value.id}`, editPayload(false))
      await afterMediaUpdate(saved)
      message.success('游戏详情已保存')
    }
  } catch (cause) {
    message.error(cause.message || '保存失败')
  } finally {
    editSaving.value = false
  }
}

async function afterMediaUpdate(saved) {
  const index = customGames.value.findIndex((item) => item.id === saved.id)
  if (index >= 0) customGames.value.splice(index, 1, saved)
  editGame.value = saved
}

async function uploadGameImage(gameId, kind, file) {
  const path = `/api/library/games/${gameId}/images?kind=${kind}&filename=${encodeURIComponent(file.name)}`
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': file.type || 'application/octet-stream' },
    body: file,
  })
  let data = null
  try {
    data = await response.json()
  } catch (cause) {
    data = null
  }
  if (!response.ok) {
    throw new Error((data && data.error && data.error.message) || `上传失败（HTTP ${response.status}）`)
  }
  return data
}

async function onCoverPicked(event) {
  const file = (event.target.files || [])[0]
  event.target.value = ''
  if (!file || !editGame.value) return
  mediaBusy.value = true
  try {
    const saved = await uploadGameImage(editGame.value.id, 'cover', file)
    await afterMediaUpdate(saved)
    message.success('封面已更新')
  } catch (cause) {
    message.error(cause.message || '封面上传失败')
  } finally {
    mediaBusy.value = false
  }
}

async function onShotsPicked(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  if (!files.length || !editGame.value) return
  mediaBusy.value = true
  try {
    let last = null
    for (const file of files) {
      last = await uploadGameImage(editGame.value.id, 'screenshot', file)
      await afterMediaUpdate(last)
    }
    message.success(`已上传 ${files.length} 张截图`)
  } catch (cause) {
    message.error(cause.message || '截图上传失败')
  } finally {
    mediaBusy.value = false
  }
}

async function setCoverFromShot(url) {
  if (!editGame.value) return
  mediaBusy.value = true
  try {
    const saved = await apiPut(`/api/library/games/${editGame.value.id}`, { cover: url })
    await afterMediaUpdate(saved)
    message.success('已设为封面')
  } catch (cause) {
    message.error(cause.message || '设置封面失败')
  } finally {
    mediaBusy.value = false
  }
}

async function removeCover() {
  if (!editGame.value || !editGame.value.cover) return
  mediaBusy.value = true
  try {
    const url = editGame.value.cover
    const saved = await apiDelete(
      `/api/library/games/${editGame.value.id}/images?kind=cover&url=${encodeURIComponent(url)}`,
      { confirmed: true }
    )
    await afterMediaUpdate(saved)
    message.success('封面已移除')
  } catch (cause) {
    message.error(cause.message || '移除封面失败')
  } finally {
    mediaBusy.value = false
  }
}

async function removeShot(url) {
  if (!editGame.value) return
  mediaBusy.value = true
  try {
    const saved = await apiDelete(
      `/api/library/games/${editGame.value.id}/images?url=${encodeURIComponent(url)}`,
      { confirmed: true }
    )
    await afterMediaUpdate(saved)
    message.success('截图已移除')
  } catch (cause) {
    message.error(cause.message || '移除截图失败')
  } finally {
    mediaBusy.value = false
  }
}

async function moveShot(index, delta) {
  if (!editGame.value) return
  const shots = [...(editGame.value.screenshots || [])]
  const target = index + delta
  if (target < 0 || target >= shots.length) return
  const [moved] = shots.splice(index, 1)
  shots.splice(target, 0, moved)
  mediaBusy.value = true
  try {
    const saved = await apiPut(`/api/library/games/${editGame.value.id}`, { screenshots: shots })
    await afterMediaUpdate(saved)
  } catch (cause) {
    message.error(cause.message || '调整顺序失败')
  } finally {
    mediaBusy.value = false
  }
}

function askDeleteGame(game) {
  dialog.warning({
    title: '删除自建游戏',
    content: `确认从游戏目录移除「${game.title}」？做种任务不会被自动删除；如需停止做种请到「任务」页删除对应任务。`,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await apiDelete(`/api/library/games/${game.id}`, { confirmed: true })
        message.success('已删除自建游戏')
        await loadCustomGames()
      } catch (cause) {
        message.error(cause.message || '删除失败')
      }
    },
  })
}

onMounted(() => {
  loadAll()
})
</script>