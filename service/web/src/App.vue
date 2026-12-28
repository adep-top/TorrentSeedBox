<template>
  <n-config-provider :theme="darkTheme" :theme-overrides="themeOverrides">
    <div class="app-shell">
      <header class="topbar">
        <div class="brand" @click="go('/games')">
          <span class="brand-mark">TSB</span>
          <div>
            <strong>TorrentSeedBox</strong>
            <small>下载 · 做种 · 分享 · 目录</small>
          </div>
        </div>
        <div class="top-stats">
          <n-button size="small" quaternary class="funnel-btn" @click="funnelOpen = true">最新地址</n-button>
          <n-tooltip trigger="hover" placement="bottom-end" :delay="150">
            <template #trigger>
              <a
                class="repo-link"
                :href="REPO_URL"
                target="_blank"
                rel="noopener noreferrer"
                :aria-label="repoAria"
              >
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
                  <path
                    fill="currentColor"
                    d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z"
                  />
                </svg>
                <span class="repo-link-text">开源</span>
                <span v-if="repoStarsText" class="repo-stars">
                  <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
                    <path
                      fill="currentColor"
                      d="M8 1.6l1.9 3.85 4.25.62-3.08 3 .73 4.23L8 11.3l-3.8 2-.73-4.23-3.08-3 4.25-.62L8 1.6Z"
                    />
                  </svg>
                  {{ repoStarsText }}
                </span>
              </a>
            </template>
            <div class="repo-tip">
              <strong>喜欢就点个 Star ⭐</strong>
              <span v-if="repoStars === 0">还没有人点 Star，欢迎你来做第一个。</span>
              <span v-else-if="repoStarsText">已有 {{ repoStarsText }} 个 Star。</span>
              <span>如果云驿柯站帮到了你，去 GitHub 点一下 Star，给作者一点继续维护的动力。</span>
            </div>
          </n-tooltip>
          <template v-if="auth.authenticated">
            <template v-if="live.system">
              <span class="pill">↓ {{ fmtRate(live.system.dl_rate) }}</span>
              <span class="pill">↑ {{ fmtRate(live.system.ul_rate) }}</span>
              <span class="pill">剩余 {{ fmtBytes(live.system.free_space) }}</span>
            </template>
            <span class="pill" :class="live.connected ? 'dot-ok' : 'dot-off'">
              {{ live.connected ? '实时' : '轮询' }}
            </span>
            <n-popover
              v-if="auth.me"
              v-model:show="userMenuOpen"
              trigger="click"
              placement="bottom-end"
              :delay="0"
              :show-arrow="false"
            >
              <template #trigger>
                <button
                  type="button"
                  class="user-chip hide-sm"
                  :aria-label="`账号信息：${displayName}`"
                >
                  <span class="user-avatar">{{ avatarInitial }}</span>
                  <span class="user-chip-name">{{ displayName }}</span>
                  <span v-if="isReadonly" class="role-badge">只读</span>
                </button>
              </template>
              <div class="account-card">
                <div class="account-card-head">
                  <span class="user-avatar lg">{{ avatarInitial }}</span>
                  <div class="account-card-id">
                    <strong>{{ displayName }}</strong>
                    <span class="muted small">{{ auth.me.email || '未提供邮箱' }}</span>
                  </div>
                </div>
                <div class="account-tags">
                  <n-tag size="small" :type="isReadonly ? 'warning' : 'success'" :bordered="false">
                    {{ roleShortLabel }}
                  </n-tag>
                  <n-tag size="small" :bordered="false">{{ authModeLabel }}</n-tag>
                </div>
                <div class="account-actions">
                  <n-button size="small" secondary block @click="openAccountModal">账号信息</n-button>
                  <n-button size="small" secondary block :loading="authBusy" @click="handleSwitchAccount">
                    切换账号
                  </n-button>
                  <n-button size="small" secondary block :loading="authBusy" @click="handleLogout">
                    退出登录
                  </n-button>
                </div>
              </div>
            </n-popover>
          </template>
          <n-button v-else-if="auth.ready" size="small" secondary @click="goLogin()">登录</n-button>
          <n-button quaternary size="small" class="menu-btn" @click="drawerOpen = true">菜单</n-button>
        </div>
      </header>

      <aside class="sidebar">
        <nav>
          <router-link
            v-for="item in navItems"
            :key="item.path"
            :to="item.path"
            class="nav-item"
            active-class="active"
          >
            <span class="nav-badge">{{ item.badge }}</span>
            <span>{{ item.label }}</span>
          </router-link>
        </nav>
      </aside>

      <main class="content">
        <div v-if="sessionExpired" class="auth-banner">
          登录状态已失效，当前为访客浏览模式。请
          <a class="auth-link" href="/login" @click.prevent="goLogin()">重新登录</a>
          后使用任务、分享等管理功能。
        </div>
        <router-view />
      </main>

      <footer class="app-footer">
        <a class="footer-repo" :href="REPO_URL" target="_blank" rel="noopener">
          <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
            <path
              fill="currentColor"
              d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z"
            />
          </svg>
          <span>源码已开源 · GitHub</span>
        </a>
      </footer>

      <n-drawer v-model:show="drawerOpen" placement="left" :width="250">
        <n-drawer-content title="导航">
          <nav class="drawer-nav">
            <router-link
              v-for="item in navItems"
              :key="item.path"
              :to="item.path"
              class="nav-item"
              active-class="active"
              @click="drawerOpen = false"
            >
              <span class="nav-badge">{{ item.badge }}</span>
              <span>{{ item.label }}</span>
            </router-link>
          </nav>
          <template #footer>
            <template v-if="auth.authenticated && auth.me">
              <div class="drawer-account">
                <span class="user-avatar">{{ avatarInitial }}</span>
                <div class="drawer-account-text">
                  <strong>{{ displayName }}</strong>
                  <span class="muted small">{{ roleShortLabel }} · {{ authModeShortLabel }}</span>
                </div>
              </div>
              <div class="drawer-account-actions">
                <n-button size="small" secondary block :loading="authBusy" @click="handleSwitchAccount">
                  切换账号
                </n-button>
                <n-button size="small" secondary block :loading="authBusy" @click="handleLogout">
                  退出登录
                </n-button>
              </div>
            </template>
            <n-button v-else-if="auth.ready" size="small" secondary block @click="goLogin()">登录</n-button>
          </template>
        </n-drawer-content>
      </n-drawer>

      <n-modal
        v-model:show="accountModalOpen"
        preset="card"
        title="账号信息"
        :style="{ maxWidth: '480px' }"
        :bordered="false"
      >
        <div v-if="auth.me" class="account-detail">
          <div class="detail-row">
            <span class="muted">显示名称</span>
            <span>{{ displayName }}</span>
          </div>
          <div class="detail-row">
            <span class="muted">邮箱</span>
            <span>{{ auth.me.email || '—' }}</span>
          </div>
          <div class="detail-row">
            <span class="muted">账号 ID</span>
            <span class="mono">{{ auth.me.user_id || '—' }}</span>
          </div>
          <div class="detail-row">
            <span class="muted">角色权限</span>
            <span>{{ roleLabel }}</span>
          </div>
          <div class="detail-row">
            <span class="muted">登录方式</span>
            <span>{{ authModeLabel }}</span>
          </div>
          <div class="detail-row">
            <span class="muted">鉴权服务</span>
            <span>{{ auth.me.service || '—' }}</span>
          </div>
          <div v-if="auth.mode === 'gateway' && auth.me.hub_url" class="detail-row">
            <span class="muted">登录中心</span>
            <a :href="auth.me.hub_url" target="_blank" rel="noopener noreferrer">{{ auth.me.hub_url }}</a>
          </div>
        </div>
        <p class="muted small account-hint">{{ authHint }}</p>
        <template #footer>
          <div class="account-modal-actions">
            <n-button secondary :loading="authBusy" @click="handleSwitchAccount">切换账号</n-button>
            <n-button secondary type="error" :loading="authBusy" @click="handleLogout">退出登录</n-button>
          </div>
        </template>
      </n-modal>

      <WechatFunnelModal v-model:show="funnelOpen" />
    </div>
  </n-config-provider>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { darkTheme } from 'naive-ui'
import { fmtBytes, fmtRate } from './api'
import {
  auth,
  canWrite,
  goLogin,
  loadMe,
  logout,
  markGuest,
  resolveGatewayLogoutTarget,
} from './auth'
import WechatFunnelModal from './components/WechatFunnelModal.vue'
import { live, startWs, stopWs } from './ws'
import { message } from './ui'

const route = useRoute()
const router = useRouter()
const drawerOpen = ref(false)
const sessionExpired = ref(false)
const userMenuOpen = ref(false)
const accountModalOpen = ref(false)
const funnelOpen = ref(false)
const authBusy = ref(false)

const displayName = computed(() => {
  const me = auth.me || {}
  return me.name || me.email || (auth.mode === 'standalone' ? '管理员' : '已登录用户')
})
const avatarInitial = computed(() => {
  const text = String(displayName.value || '?').trim()
  return text ? text.slice(0, 1).toUpperCase() : '?'
})
const isReadonly = computed(() => !canWrite.value)
const roleShortLabel = computed(() => (isReadonly.value ? '只读' : '管理员'))
const roleLabel = computed(() =>
  isReadonly.value ? '只读账号（仅可浏览与下载，不能修改）' : '管理员（可管理任务、分享与设置）'
)
const authModeLabel = computed(() =>
  auth.mode === 'standalone' ? '独立部署 · 密码登录' : 'adep Hub 统一登录'
)
const authModeShortLabel = computed(() => (auth.mode === 'standalone' ? '独立部署' : 'Hub 登录'))
const authHint = computed(() =>
  auth.mode === 'standalone'
    ? '登录状态保存在当前浏览器的安全 Cookie 中；切换账号会退出当前登录并进入登录页。'
    : '登录状态由 adep Hub 统一管理；退出或切换账号会同步结束 Hub 会话，并跳转到 Hub 登录页重新登录。'
)

// 开源仓库入口（顶栏常驻按钮）
const REPO_URL = 'https://github.com/adep-top/TorrentSeedBox'
const REPO_API = 'https://api.github.com/repos/adep-top/TorrentSeedBox'
const REPO_STARS_CACHE = 'tsb.repo.stars.v1'
const REPO_STARS_TTL = 6 * 60 * 60 * 1000

const repoStars = ref(null)
const repoStarsText = computed(() => {
  const n = repoStars.value
  if (typeof n !== 'number') return ''
  if (n < 1000) return String(n)
  return `${(n / 1000).toFixed(n < 10000 ? 1 : 0).replace(/\.0$/, '')}k`
})
const repoAria = computed(() =>
  repoStarsText.value
    ? `GitHub 开源仓库（${repoStarsText.value} 个 Star）`
    : 'GitHub 开源仓库'
)

// Star 数只用于展示，取不到就静默隐藏，不影响按钮跳转
async function loadRepoStars() {
  try {
    const cached = JSON.parse(localStorage.getItem(REPO_STARS_CACHE) || 'null')
    if (cached && typeof cached.count === 'number' && Date.now() - cached.at < REPO_STARS_TTL) {
      repoStars.value = cached.count
      return
    }
  } catch {
    /* 缓存损坏按未命中处理 */
  }
  try {
    const resp = await fetch(REPO_API, {
      headers: { accept: 'application/vnd.github+json' },
    })
    if (!resp.ok) return
    const data = await resp.json()
    if (typeof data.stargazers_count === 'number') {
      repoStars.value = data.stargazers_count
      localStorage.setItem(
        REPO_STARS_CACHE,
        JSON.stringify({ count: data.stargazers_count, at: Date.now() })
      )
    }
  } catch {
    /* 无网络 / GitHub 不可达：保持隐藏 */
  }
}

const allNavItems = [
  { path: '/games', label: '游戏目录', badge: '游' },
  { path: '/library', label: '发布游戏', badge: '发' },
  { path: '/tasks', label: '任务', badge: '任' },
  { path: '/shares', label: '分享', badge: '享' },
  { path: '/sources', label: '上游源', badge: '源' },
  { path: '/publish', label: '目录发布', badge: '布' },
  { path: '/devices', label: '设备接入', badge: '机' },
  { path: '/settings', label: '设置', badge: '设' },
  { path: '/audit', label: '操作日志', badge: '志' },
]

// 访客仅可访问游戏目录，管理入口登录后可见
const navItems = computed(() =>
  auth.authenticated ? allNavItems : allNavItems.filter((item) => item.path === '/games')
)

const themeOverrides = {
  common: {
    primaryColor: '#4f8cff',
    primaryColorHover: '#6aa1ff',
    primaryColorPressed: '#3b7ae0',
    primaryColorSuppl: '#4f8cff',
    borderRadius: '8px',
    bodyColor: '#0f1419',
    cardColor: '#151b23',
    modalColor: '#151b23',
    popoverColor: '#1a222c',
    tableColor: '#151b23',
  },
}

function go(path) {
  router.push(path)
}

async function initAuth() {
  await loadMe()
  if (auth.authenticated) {
    sessionExpired.value = false
    startWs()
  } else {
    stopWs()
  }
}

function openAccountModal() {
  userMenuOpen.value = false
  accountModalOpen.value = true
}

async function finishLogout(nextPath, { switching }) {
  if (authBusy.value) return
  authBusy.value = true
  userMenuOpen.value = false
  accountModalOpen.value = false
  drawerOpen.value = false
  try {
    const result = await logout({ next: nextPath })
    if (result && result.redirectUrl) {
      // 网关模式：整页跳到 Hub（或 IdP）登录/登出页，由 Hub 完成会话销毁与重新登录。
      // 壳域场景下后端拼的 callbackURL 指向源站，改为跳当前源站受保护路径，让网关按当前来源
      // 重新走「Hub 登录 → 壳域换票」，否则登录后会回到源站引流页。
      window.location.href = resolveGatewayLogoutTarget(
        result.redirectUrl,
        nextPath,
        result.hubUrl
      )
      return
    }
    stopWs()
    if (switching) {
      message.success('已退出当前账号，请使用其他账号登录')
      router.replace({ path: '/login', query: { redirect: nextPath, switch: '1' } })
      return
    }
    message.success('已退出登录')
    if (route.meta && route.meta.requiresAuth) {
      router.replace('/games')
    }
  } catch (cause) {
    message.error(cause?.message || '退出登录失败，请稍后重试')
  } finally {
    authBusy.value = false
  }
}

function handleLogout() {
  return finishLogout('/games', { switching: false })
}

function handleSwitchAccount() {
  const nextPath = route.meta && route.meta.requiresAuth ? route.fullPath : '/games'
  return finishLogout(nextPath, { switching: true })
}

function onAuthRequired() {
  if (auth.authenticated) {
    sessionExpired.value = true
  }
  markGuest()
  stopWs()
  if (route.meta && route.meta.requiresAuth) {
    router.replace('/games')
  }
}

watch(
  () => route.path,
  () => {
    drawerOpen.value = false
  }
)

watch(
  () => auth.authenticated,
  (authenticated) => {
    if (authenticated) {
      sessionExpired.value = false
      startWs()
    } else {
      stopWs()
    }
  }
)

onMounted(() => {
  window.addEventListener('tsb-auth-required', onAuthRequired)
  initAuth()
  loadRepoStars()
})

onBeforeUnmount(() => {
  window.removeEventListener('tsb-auth-required', onAuthRequired)
  stopWs()
})
</script>
