import { reactive } from 'vue'
import { apiGet } from './api'

// 认证状态：登录用户（Hub 网关注入身份签名）或匿名访客（仅可浏览游戏目录与复制磁力）
export const auth = reactive({
  ready: false,
  authenticated: false,
  me: null,
})

let pending = null

export function loadMe(force = false) {
  if (pending && !force) return pending
  pending = apiGet('/api/me')
    .then((me) => {
      auth.me = me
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

export function goLogin() {
  // /tasks 不是网关公开路由：经 Hub 网关访问会 302 到登录页，登录后回跳管理页
  window.location.href = '/tasks'
}