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
          <a
            class="repo-link"
            :href="REPO_URL"
            target="_blank"
            rel="noopener noreferrer"
            title="GitHub 开源仓库 · adep-top/TorrentSeedBox"
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path
                fill="currentColor"
                d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z"
              />
            </svg>
            <span class="repo-link-text">开源</span>
          </a>
          <template v-if="auth.authenticated">
            <template v-if="live.system">
              <span class="pill">↓ {{ fmtRate(live.system.dl_rate) }}</span>
              <span class="pill">↑ {{ fmtRate(live.system.ul_rate) }}</span>
              <span class="pill">剩余 {{ fmtBytes(live.system.free_space) }}</span>
            </template>
            <span class="pill" :class="live.connected ? 'dot-ok' : 'dot-off'">
              {{ live.connected ? '实时' : '轮询' }}
            </span>
            <span v-if="auth.me" class="pill hide-sm">{{ auth.me.name || auth.me.email }}</span>
            <n-button
              v-if="auth.mode === 'standalone'"
              size="small"
              quaternary
              @click="handleLogout"
            >退出</n-button>
          </template>
          <n-button v-else-if="auth.ready" size="small" secondary @click="goLogin">登录</n-button>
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
          <a class="auth-link" href="/login" @click.prevent="goLogin">重新登录</a>
          后使用任务、分享等管理功能。
        </div>
        <router-view />
      </main>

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
              <span class="muted">{{ auth.me.name || auth.me.email }}</span>
              <n-button
                v-if="auth.mode === 'standalone'"
                size="small"
                secondary
                block
                style="margin-top: 8px"
                @click="handleLogout"
              >退出登录</n-button>
            </template>
            <n-button v-else-if="auth.ready" size="small" secondary block @click="goLogin">登录</n-button>
          </template>
        </n-drawer-content>
      </n-drawer>
    </div>
  </n-config-provider>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { darkTheme } from 'naive-ui'
import { fmtBytes, fmtRate } from './api'
import { auth, goLogin, loadMe, logout, markGuest } from './auth'
import { live, startWs, stopWs } from './ws'
import { message } from './ui'

const route = useRoute()
const router = useRouter()
const drawerOpen = ref(false)
const sessionExpired = ref(false)

// 开源仓库入口（顶栏常驻按钮）
const REPO_URL = 'https://github.com/adep-top/TorrentSeedBox'

const allNavItems = [
  { path: '/games', label: '游戏目录', badge: '游' },
  { path: '/library', label: '发布游戏', badge: '发' },
  { path: '/tasks', label: '任务', badge: '任' },
  { path: '/shares', label: '分享', badge: '享' },
  { path: '/sources', label: '上游源', badge: '源' },
  { path: '/publish', label: '目录发布', badge: '布' },
  { path: '/settings', label: '设置', badge: '设' },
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

async function handleLogout() {
  try {
    await logout()
    message.success('已退出登录')
  } catch (cause) {
    // 即使服务端退出失败也清理本地状态
  }
  stopWs()
  if (route.meta && route.meta.requiresAuth) {
    router.replace('/games')
  }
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
})

onBeforeUnmount(() => {
  window.removeEventListener('tsb-auth-required', onAuthRequired)
  stopWs()
})
</script>