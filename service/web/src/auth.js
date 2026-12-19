import { reactive } from 'vue'
import { apiGet, apiPost } from './api'

// 认证状态：已登录管理员（独立部署会话 / adep 网关注入身份）或匿名访客（仅可浏览游戏目录与复制磁力）
export const auth = reactive({
  ready: false,
  authenticated: false,
  me: null,
  mode: 'gateway',
})

let pending = null

export function loadMe(force = false) {
  if (pending && !force) return pending
  pending = apiGet('/api/me')
    .then((me) => {
      auth.me = me
      auth.mode = (me && me.auth_mode) || auth.mode
      auth.authenticated = Boolean(me && me.authenticated !== false)
      return auth
    })
    .catch(() => {
      auth.me = null
      auth.authenticated = false
      return auth
    })
    .finally(() => {
      auth.ready = true
      pending = null
    })
  return pending
}

export function markGuest() {
  auth.me = null
  auth.authenticated = false
  auth.ready = true
}

export async function login(password) {
  await apiPost('/api/auth/login', { password })
  await loadMe(true)
  return auth
}

export async function logout() {
  try {
    await apiPost('/api/auth/logout', {})
  } finally {
    markGuest()
  }
}

export function goLogin() {
  if (auth.mode === 'standalone') {
    window.location.href = '/login'
    return
  }
  // adep 网关模式：/tasks 不是网关公开路由，访问会 302 到 Hub 登录页，登录后回跳管理页
  window.location.href = '/tasks'
}