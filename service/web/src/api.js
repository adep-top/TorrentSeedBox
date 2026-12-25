import { permissionState } from './permission'

const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])
// 登录/退出登录是只读账号也必须能做的会话操作，不受只读写拦截约束。
const READONLY_ALLOWED_WRITE_PATHS = new Set(['/api/auth/login', '/api/auth/logout'])

export async function api(path, options = {}) {
  const opts = { credentials: 'same-origin', ...options, headers: { ...(options.headers || {}) } }
  const method = String(opts.method || 'GET').toUpperCase()
  const cleanPath = String(path).split('?')[0]
  // 页面级只读兜底：新页面即使漏了禁用控件/按钮守卫，也不会真正把写请求发到后端。
  if (
    WRITE_METHODS.has(method) &&
    cleanPath.startsWith('/api/') &&
    !READONLY_ALLOWED_WRITE_PATHS.has(cleanPath) &&
    permissionState.known &&
    !permissionState.canWrite
  ) {
    const error = new Error('当前账号为只读，仅管理员可执行写操作（TSB_FORBIDDEN_READONLY）')
    error.status = 403
    error.code = 'TSB_FORBIDDEN_READONLY'
    throw error
  }
  if (opts.body !== undefined && opts.body !== null && !(opts.body instanceof FormData) && typeof opts.body !== 'string') {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(opts.body)
  }
  let response
  try {
    response = await fetch(path, opts)
  } catch (cause) {
    throw new Error(`网络请求失败：${cause.message || cause}`)
  }
  let data = null
  const contentType = response.headers.get('content-type') || ''
  if (contentType.includes('application/json')) {
    try {
      data = await response.json()
    } catch (cause) {
      data = null
    }
  }
  if (!response.ok) {
    if (response.status === 401) {
      window.dispatchEvent(new CustomEvent('tsb-auth-required'))
    }
    const envelope = data && data.error ? data.error : null
    const text = envelope && envelope.message ? envelope.message : `HTTP ${response.status}`
    const code = envelope && envelope.code ? `（${envelope.code}）` : ''
    const error = new Error(text + code)
    error.status = response.status
    error.code = envelope ? envelope.code : null
    throw error
  }
  return data
}

export const apiGet = (path) => api(path)
export const apiPost = (path, body) => api(path, { method: 'POST', body: body === undefined ? {} : body })
export const apiPut = (path, body) => api(path, { method: 'PUT', body: body === undefined ? {} : body })
export const apiPatch = (path, body) => api(path, { method: 'PATCH', body: body === undefined ? {} : body })
export const apiDelete = (path, body) => api(path, { method: 'DELETE', body: body === undefined ? undefined : body })

// F3 定时维护与巡检（docs/17 §F F3）
export const getMaintenanceStatus = () => apiGet('/api/maintenance/status')
export const previewMaintenanceCleanup = () => apiPost('/api/maintenance/cleanup/preview')
export const runMaintenanceCleanup = (body) => apiPost('/api/maintenance/cleanup/run', body)
export const checkMaintenanceInspection = () => apiPost('/api/maintenance/inspect/check', {})

// J1 相册定时增量自动同步（docs/17 §J J1）
export const getMediaAutoSyncStatus = () => apiGet('/api/media-auto-sync/status')

// §S S1 SQLite 在线备份（docs/17 §S）
export const getBackupStatus = () => apiGet('/api/backups/status')
export const runBackupNow = (body) => apiPost('/api/backups/run', body)
export const verifyBackup = (name) => apiPost(`/api/backups/${encodeURIComponent(name)}/verify`, {})

function _throwHttp(resp, data) {
  if (resp.ok) return
  if (resp.status === 401) window.dispatchEvent(new CustomEvent('tsb-auth-required'))
  const envelope = data && data.error ? data.error : null
  const text = envelope && envelope.message ? envelope.message : `HTTP ${resp.status}`
  const code = envelope && envelope.code ? `（${envelope.code}）` : ''
  const error = new Error(text + code)
  error.status = resp.status
  error.code = envelope ? envelope.code : null
  throw error
}

// 二进制下载（设备已上传到平台的文件）：返回 Blob，由调用侧触发浏览器保存。
export async function apiFetchBlob(path) {
  const resp = await fetch(path, { credentials: 'same-origin' })
  const data = await resp.json().catch(() => null)
  _throwHttp(resp, data)
  return resp.blob()
}

// 原始字节分片上传（平台→设备暂存）：绕过 JSON 序列化，只读账号在请求侧拦截。
export async function apiPutRaw(path, body) {
  if (permissionState.known && !permissionState.canWrite) {
    const error = new Error('当前账号为只读，仅管理员可执行写操作（TSB_FORBIDDEN_READONLY）')
    error.status = 403
    error.code = 'TSB_FORBIDDEN_READONLY'
    throw error
  }
  const resp = await fetch(path, {
    method: 'PUT',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/octet-stream' },
    body,
  })
  const data = await resp.json().catch(() => null)
  _throwHttp(resp, data)
  return data
}

// 触发浏览器保存 Blob。
export function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function fmtBytes(value) {
  let amount = Number(value || 0)
  if (!Number.isFinite(amount) || amount < 0) amount = 0
  if (amount < 1024) return `${Math.round(amount)} B`
  const units = ['KiB', 'MiB', 'GiB', 'TiB', 'PiB']
  let index = -1
  do {
    amount /= 1024
    index += 1
  } while (amount >= 1024 && index < units.length - 1)
  return `${amount >= 100 ? amount.toFixed(0) : amount.toFixed(1)} ${units[index]}`
}

export function fmtRate(value) {
  return `${fmtBytes(value)}/s`
}

export function fmtPct(value) {
  const percent = Math.max(0, Math.min(1, Number(value || 0))) * 100
  return `${percent.toFixed(1)}%`
}

export function fmtTime(ts) {
  if (!ts) return '—'
  const date = new Date(Number(ts) * 1000)
  if (Number.isNaN(date.getTime())) return '—'
  const pad = (n) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

export function fmtDuration(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds || 0)))
  const h = Math.floor(value / 3600)
  const m = Math.floor((value % 3600) / 60)
  const s = value % 60
  if (h > 0) return `${h}h${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m${String(s).padStart(2, '0')}s`
  return `${s}s`
}

export async function copyText(text, okMessage = '已复制') {
  const value = String(text ?? '')
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value)
      return true
    }
  } catch (cause) {
    // fall through to textarea fallback
  }
  try {
    const area = document.createElement('textarea')
    area.value = value
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    area.remove()
    return ok
  } catch (cause) {
    return false
  }
}

export const TASK_STATE_LABELS = {
  queued: '排队中',
  fetching_metadata: '获取元数据',
  downloading: '下载中',
  seeding: '做种中',
  paused: '已暂停',
  checking: '校验中',
  error: '错误',
}

export function taskStateType(state) {
  if (state === 'seeding') return 'success'
  if (state === 'error') return 'error'
  if (state === 'downloading' || state === 'fetching_metadata') return 'info'
  if (state === 'paused' || state === 'queued') return 'warning'
  return 'default'
}

export function mediaUrl(url, width = 360) {
  const value = String(url || '').trim()
  if (!value) return ''
  if (!/^https?:\/\//i.test(value)) return value
  return `/api/media/image?u=${encodeURIComponent(value)}&w=${encodeURIComponent(width)}`
}

export const TASK_PRIORITY_LABELS = { 0: '低优先级', 1: '普通优先级', 2: '高优先级' }

export const AUTO_PAUSE_REASONS = {
  seed_slot: '等待做种槽位',
  seed_lifecycle: '达到做种分享率/时长上限',
  low_space: '磁盘空间不足（恢复后自动继续）',
  slow_metadata: '获取元数据超时已降级（需手动恢复）',
  download_slot: '等待下载槽位',
}

export function autoPauseLabel(task) {
  if (!task || !task.auto_paused) return ''
  return AUTO_PAUSE_REASONS[task.auto_paused_reason] || '自动暂停'
}
