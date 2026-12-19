import { createRouter, createWebHistory } from 'vue-router'
import GamesView from './views/GamesView.vue'
import TasksView from './views/TasksView.vue'
import SharesView from './views/SharesView.vue'
import SourcesView from './views/SourcesView.vue'
import PublishView from './views/PublishView.vue'
import SettingsView from './views/SettingsView.vue'
import { auth, loadMe } from './auth'

const routes = [
  { path: '/', redirect: '/games' },
  { path: '/games', name: 'games', component: GamesView, meta: { title: '游戏目录' } },
  { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '任务', requiresAuth: true } },
  { path: '/shares', name: 'shares', component: SharesView, meta: { title: '分享', requiresAuth: true } },
  { path: '/sources', name: 'sources', component: SourcesView, meta: { title: '上游源', requiresAuth: true } },
  { path: '/publish', name: 'publish', component: PublishView, meta: { title: '目录发布', requiresAuth: true } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置', requiresAuth: true } },
  { path: '/:pathMatch(.*)*', redirect: '/games' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach(async (to) => {
  if (!(to.meta && to.meta.requiresAuth)) return true
  if (!auth.ready || !auth.authenticated) {
    await loadMe()
  }
  if (!auth.authenticated) {
    return { path: '/games' }
  }
  return true
})

router.afterEach((to) => {
  document.title = to.meta && to.meta.title ? `${to.meta.title} · TorrentSeedBox` : 'TorrentSeedBox'
})

export default router