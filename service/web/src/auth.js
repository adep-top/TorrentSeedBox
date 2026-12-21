import { reactive, computed } from 'vue'
import { apiGet, apiPost } from './api'
import { canWrite, clearPermissions, syncPermissions } from './permission'

// 认证状态：已登录管理员（独立部署会话 / adep 网关注入身份）或匿名访客（仅可浏览游戏目录与复制磁力）
export const auth = reactive({
  ready: false,
  authenticated: false,
  me: null,
  mode: 'gateway',
})

// 是否具备管理（写）权限：standalone 登录即管理员；gateway 仅白名单邮箱可写，其余只读。
// 权限状态集中在 permission.js，便于 api.js 在请求层做只读兜底拦截。
export { canWrite }

// 网关模式下的 Hub 登录基址（由 /api/me 返回，后端按 box.<域> 推导或 TSB_AUTH_HUB_URL 覆盖）。
export const authHubUrl = computed(() => (auth.me && auth.me.hub_url) || '')

export function hubLoginUrl(nextPath = '/tasks') {
  const base = authHubUrl.value
  if (!base) return ''
  const path = typeof nextPath === 'string' && nextPath.startsWith('/') ? nextPath : '/tasks'
  return `${base}/login?callbackURL=${encodeURIComponent(window.location.origin + path)}`
}

let pending = null

export function loadMe(force = false) {
  if (pending && !force) return pending
  pending = apiGet('/api/me')
    .then((me) => {
      auth.me = me
      auth.mode = (me && me.auth_mode) || auth.mode
      auth.authenticated = Boolean(me && me.authenticated !== false)
      if (auth.authenticated) syncPermissions(me)
      else clearPermissions()
      return auth
    })
    .catch(() => {
      auth.me = null
      auth.authenticated = false
      clearPermissions()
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
  clearPermissions()
}

export async function login(password) {
  await apiPost('/api/auth/login', { password })
  await loadMe(true)
  return auth
}

// 退出登录 / 切换账号：
// - standalone：清除本站会话 Cookie，返回空 redirectUrl，由页面内跳转到 /login；
// - gateway：由后端调用 Hub 登出结束 Hub 会话，返回 Hub 登录页（或 IdP 登出页）地址，整页跳转。
export async function logout(options = {}) {
  const next =
    typeof options.next === 'string' && options.next.startsWith('/') ? options.next : '/games'
  if (auth.mode === 'gateway') {
    const result = await apiPost('/api/auth/logout', { redirect: next })
    markGuest()
    const redirectUrl =
      (result && (result.redirect_url || result.login_url)) || hubLoginUrl(next) || ''
    return { redirectUrl }
  }
  try {
    await apiPost('/api/auth/logout', {})
  } finally {
    markGuest()
  }
  return { redirectUrl: '' }
}

export function goLogin(next = '/tasks') {
  const path = typeof next === 'string' && next.startsWith('/') ? next : '/tasks'
  if (auth.mode === 'standalone') {
    window.location.href = `/login?redirect=${encodeURIComponent(path)}`
    return
  }
  const target = hubLoginUrl(path)
  if (target) {
    window.location.href = target
    return
  }
  // adep 网关模式：受保护页面不是网关公开路由，访问会 302 到 Hub 登录页并按该地址回跳
  window.location.href = path
}