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
    // 不再用前端 `hubLoginUrl` 兜底：它按 `window.location.origin` 拼 callbackURL，壳域地址会被
    // Hub 登录页拒绝并落到 /dashboard。后端未返回地址时交回页面本地收尾（见 App.vue finishLogout）。
    const redirectUrl = (result && (result.redirect_url || result.login_url)) || ''
    return { redirectUrl, nextPath: next, hubUrl: (result && result.hub_url) || '' }
  }
  try {
    await apiPost('/api/auth/logout', {})
  } finally {
    markGuest()
  }
  return { redirectUrl: '' }
}

export function goLogin(next = '/tasks') {
  const path =
    typeof next === 'string' &&
    next.startsWith('/') &&
    !next.startsWith('//') &&
    !next.startsWith('/\\') &&
    next !== '/login' &&
    !next.startsWith('/login?')
      ? next
      : '/tasks'
  if (auth.mode === 'standalone') {
    window.location.href = `/login?redirect=${encodeURIComponent(path)}`
    return
  }
  // adep 网关模式：直接访问受保护路径，由网关按**当前访问来源**生成登录回跳——
  // 直连源站时回 `box.<域>`；经 Cloudflare 壳（如 `tsb-box.*.workers.dev`）访问时走 Hub 引导端点
  // 换发壳域 host-only 会话 Cookie，登录后回到壳域。不要在前端用 `window.location.origin`
  // 拼 Hub 登录 callbackURL：Hub 登录页只放行同源与 `box.<当前域>`，壳域地址会被丢弃落到 /dashboard。
  window.location.href = path
}

/**
 * 网关模式登出后的整页跳转目标。
 *
 * 后端返回的 `login_url` 用源站公网地址（`box.adep.top`）拼 `callbackURL`；若浏览器当前在壳域
 * （Cloudflare 壳 / 其它已登记来源），直接跳过去会在重新登录后回到源站，用户在壳域拿不到会话。
 * 此时改跳当前源站的受保护路径，让网关按当前来源重新发起「Hub 登录 → 壳域换票」链路。
 * 同源（直连源站）或 IdP 登出地址（无 `callbackURL`）保持原跳转。
 */
export function resolveGatewayLogoutTarget(redirectUrl, nextPath = '/games', hubUrl = '') {
  if (!redirectUrl || typeof window === 'undefined') return redirectUrl || ''
  try {
    const target = new URL(redirectUrl, window.location.origin)
    const callback = target.searchParams.get('callbackURL')
    if (callback) {
      const callbackUrl = new URL(callback, target.origin)
      if (callbackUrl.host !== window.location.host) {
        // 仅当浏览器当前来源不在 Hub 同域族（如 `*.workers.dev` 壳域）时才改走网关引导；
        // 直连源站及其 `box.<域>` 同域族别名保持旧跳转（Hub 登录后回 box.<域> 正常可用）。
        let hubHost = ''
        try {
          hubHost = new URL(hubUrl || redirectUrl).hostname.toLowerCase()
        } catch {
          hubHost = ''
        }
        const currentHost = window.location.hostname.toLowerCase()
        const sameHubFamily =
          hubHost !== '' && (currentHost === hubHost || currentHost.endsWith(`.${hubHost}`))
        if (!sameHubFamily) {
          const safeNext =
            typeof nextPath === 'string' &&
            nextPath.startsWith('/') &&
            !nextPath.startsWith('//') &&
            !nextPath.startsWith('/\\')
              ? nextPath
              : '/games'
          return safeNext === '/games' ? '/tasks' : safeNext
        }
      }
    }
    return redirectUrl
  } catch {
    return redirectUrl
  }
}
