import { createRouter, createWebHistory } from 'vue-router'
import GamesView from './views/GamesView.vue'
import TasksView from './views/TasksView.vue'
import SharesView from './views/SharesView.vue'
import SourcesView from './views/SourcesView.vue'
import PublishView from './views/PublishView.vue'
import SettingsView from './views/SettingsView.vue'

const routes = [
  { path: '/', redirect: '/games' },
  { path: '/games', name: 'games', component: GamesView, meta: { title: '游戏目录' } },
  { path: '/tasks', name: 'tasks', component: TasksView, meta: { title: '任务' } },
  { path: '/shares', name: 'shares', component: SharesView, meta: { title: '分享' } },
  { path: '/sources', name: 'sources', component: SourcesView, meta: { title: '上游源' } },
  { path: '/publish', name: 'publish', component: PublishView, meta: { title: '目录发布' } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置' } },
  { path: '/:pathMatch(.*)*', redirect: '/games' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = to.meta && to.meta.title ? `${to.meta.title} · TorrentSeedBox` : 'TorrentSeedBox'
})

export default router
