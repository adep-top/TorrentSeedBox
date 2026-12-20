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