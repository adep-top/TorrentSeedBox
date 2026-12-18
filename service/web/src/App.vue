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
          <template v-if="live.system">
            <span class="pill">↓ {{ fmtRate(live.system.dl_rate) }}</span>
            <span class="pill">↑ {{ fmtRate(live.system.ul_rate) }}</span>
            <span class="pill">剩余 {{ fmtBytes(live.system.free_space) }}</span>
          </template>
          <span class="pill" :class="live.connected ? 'dot-ok' : 'dot-off'">
            {{ live.connected ? '实时' : '轮询' }}
          </span>
          <span v-if="me" class="pill hide-sm">{{ me.email }}</span>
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
        <div v-if="authError" class="auth-banner">
          未登录或会话已失效：请通过 Hub 登录后刷新本页。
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
            <span v-if="me" class="muted">{{ me.email }}</span>
          </template>
        </n-drawer-content>
      </n-drawer>
    </div>
  </n-config-provider>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { darkTheme } from 'naive-ui'
import { apiGet, fmtBytes, fmtRate } from './api'
import { live, startWs, stopWs } from './ws'

const route = useRoute()
const router = useRouter()
const drawerOpen = ref(false)
const authError = ref(false)
const me = ref(null)

const navItems = [
  { path: '/games', label: '游戏目录', badge: '游' },
  { path: '/tasks', label: '任务', badge: '任' },
  { path: '/shares', label: '分享', badge: '享' },
  { path: '/sources', label: '上游源', badge: '源' },
  { path: '/publish', label: '目录发布', badge: '布' },
  { path: '/settings', label: '设置', badge: '设' },
]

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

function onAuthRequired() {
  authError.value = true
}

async function checkMe() {
  try {
    me.value = await apiGet('/api/me')
    authError.value = false
    startWs()
  } catch (cause) {
    if (cause.status === 401) {
      authError.value = true
    }
    // 直连 18080 或未登录时等待 Hub 登录后刷新
  }
}

watch(
  () => route.path,
  () => {
    drawerOpen.value = false
  }
)

onMounted(() => {
  window.addEventListener('tsb-auth-required', onAuthRequired)
  checkMe()
})

onBeforeUnmount(() => {
  window.removeEventListener('tsb-auth-required', onAuthRequired)
  stopWs()
})
</script>
