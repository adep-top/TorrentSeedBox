import { createRouter, createWebHistory } from 'vue-router'
import GamesView from './views/GamesView.vue'
import TasksView from './views/TasksView.vue'
import SharesView from './views/SharesView.vue'
import SourcesView from './views/SourcesView.vue'
import PublishView from './views/PublishView.vue'
import LibraryView from './views/LibraryView.vue'
import SettingsView from './views/SettingsView.vue'
import AuditView from './views/AuditView.vue'
import DevicesView from './views/DevicesView.vue'
import LoginView from './views/LoginView.vue'
import { auth, loadMe } from './auth'

const routes = [
  { path: '/', redirect: '/games' },
  { path: '/games', name: 'games', component: GamesView, meta: { title: '游戏目录' } },
  { path: '/login', name: 'login', component: LoginView, meta: { title: '登录' } },
  { path: '/library', name: 'library', component: LibraryView, meta: { title: '发布游戏', requiresAuth: true } },
  { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '任务', requiresAuth: true } },
  { path: '/shares', name: 'shares', component: SharesView, meta: { title: '分享', requiresAuth: true } },
  { path: '/sources', name: 'sources', component: SourcesView, meta: { title: '上游源', requiresAuth: true } },
  { path: '/publish', name: 'publish', component: PublishView, meta: { title: '目录发布', requiresAuth: true } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置', requiresAuth: true } },
  { path: '/devices', name: 'devices', component: DevicesView, meta: { title: '设备接入', requiresAuth: true } },
  { path: '/audit', name: 'audit', component: AuditView, meta: { title: '操作日志', requiresAuth: true } },
  { path: '/:pathMatch(.*)*', redirect: '/games' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  if (!auth.ready) {
    await loadMe()
  }
  if (to.path === '/login') {
    if (auth.mode === 'standalone' && auth.authenticated) return { path: '/tasks' }
    return true
  }
  if (!(to.meta && to.meta.requiresAuth)) return true
  if (!auth.authenticated) {
    await loadMe()
  }
  if (!auth.authenticated) {
    if (auth.mode === 'standalone') {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
    return { path: '/games' }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta && to.meta.title ? `${to.meta.title} · TorrentSeedBox` : 'TorrentSeedBox'
})

export default router