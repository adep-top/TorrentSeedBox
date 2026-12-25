#!/usr/bin/env node
/**
 * 权限矩阵三身份 E2E（docs/17 §R R2；矩阵口径见 docs/21-permission-matrix.md）。
 *
 * 在隔离临时库 + 本地 gateway 夹具（`e2e/serve_permission_fixture.py`，FakeTorrentEngine，
 * 不连真机、不读生产库）上，用三种身份打真实 HTTP 接口并断言状态码与审计落库行：
 *
 * - **匿名**（无网关身份头）：公开路由 2xx；其余 `/api/*` 期望 401（TSB_AUTH_*）。
 * - **只读**（guest@e2e.test，非管理员白名单）：读接口 2xx；写 / 危险写期望 403
 *   （TSB_FORBIDDEN_READONLY / TSB_FORBIDDEN_DEVICE）；浏览器页面层不出现写请求。
 * - **管理员**（admin@e2e.test）：写与危险写 2xx；代表性动作断言 `audit_logs` 落库
 *   （action / actor_email / actor_role / target 与请求路径一致）。
 *
 * 断言打在真实 HTTP 状态码与审计行上，不只看按钮是否隐藏。缺依赖 / 缺浏览器硬失败
 * （`TSB_E2E_ALLOW_SKIP=1` 才允许跳过，兜底口径与 `lib/playwright.mjs` 一致）。
 *
 * 用法：`cd service/web && bun run e2e:permission`
 * 环境变量：`TSB_E2E_PYTHON`、`TSB_E2E_CHROME`、`PLAYWRIGHT_MODULE`、`TSB_E2E_KEEP`、
 * `TSB_E2E_ARTIFACTS`、`TSB_E2E_ALLOW_SKIP`。
 */

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  resolveChromium,
  findChrome,
  browserBinaryMissing,
  classifyLaunchError,
  failOrSkip,
  PlaywrightUnavailable,
} from './lib/playwright.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const WEB_DIR = path.resolve(__dirname, '..')
const SERVICE_DIR = path.resolve(WEB_DIR, '..')
const DIST_DIR = path.join(WEB_DIR, 'dist')
const FIXTURE_SCRIPT = path.join(__dirname, 'serve_permission_fixture.py')
const SECRET = 'e2e-gateway-secret-0123456789'
const ADMIN_EMAIL = 'admin@e2e.test'
const READONLY_EMAIL = 'guest@e2e.test'
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

function log(message) {
  console.log(`[permission-matrix] ${message}`)
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      server.close(() => resolve(address.port))
    })
  })
}

function signHeaders(method, pathWithQuery, email) {
  const userId = email === ADMIN_EMAIL ? 'e2e-admin' : 'e2e-guest'
  const ts = String(Math.floor(Date.now() / 1000))
  const message = `${method.toUpperCase()}\n${pathWithQuery}\n${userId}\n${ts}`
  const signature = crypto.createHmac('sha256', SECRET).update(message).digest('hex')
  return {
    'X-Adep-User-Id': userId,
    'X-Adep-Email': email,
    'X-Adep-Service': 'e2e/torrentseedbox',
    'X-Adep-Ts': ts,
    'X-Adep-Signature': signature,
  }
}

async function waitForHealth(baseUrl, child, logs) {
  const deadline = Date.now() + 30000
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`夹具服务提前退出（code=${child.exitCode}）：\n${logs.join('')}`)
    }
    try {
      const response = await fetch(`${baseUrl}/healthz`)
      if (response.ok) return
    } catch {
      // not ready yet
    }
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw new Error(`夹具服务启动超时：\n${logs.join('')}`)
}

/** 期望值匹配：expected 为数字或数字数组；额外可要求错误码前缀。 */
function matchStatus(actual, expected) {
  const allowed = Array.isArray(expected) ? expected : [expected]
  return allowed.includes(actual)
}

async function main() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, 'index.html')), '请先构建前端：cd service/web && bun run build')
  const python = process.env.TSB_E2E_PYTHON || path.join(SERVICE_DIR, '.venv', 'bin', 'python')
  assert.ok(fs.existsSync(python), `缺少 Python 环境：${python}`)

  // 缺依赖/缺浏览器在此 fail-fast：硬失败（默认）或按 TSB_E2E_ALLOW_SKIP=1 记 SKIP 退出 0
  let chromium = null
  let chromePath = null
  try {
    ({ chromium } = await resolveChromium())
    chromePath = findChrome()
    if (browserBinaryMissing(chromium, chromePath)) {
      throw new PlaywrightUnavailable(
        'browser',
        '未找到可用浏览器二进制：既无本机 Chrome/Chromium，Playwright 自带 Chromium 也未下载'
      )
    }
  } catch (error) {
    if (error instanceof PlaywrightUnavailable) failOrSkip(error)
    throw error
  }

  const port = await freePort()
  const baseUrl = `http://127.0.0.1:${port}`
  const stamp = new Date().toISOString().replace(/[:.]/g, '-')
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tsb-e2e-perm-'))
  const artifactsDir = process.env.TSB_E2E_ARTIFACTS
    ? path.resolve(process.env.TSB_E2E_ARTIFACTS)
    : path.join(dataRoot, 'artifacts')
  fs.mkdirSync(artifactsDir, { recursive: true })

  const logs = []
  const cases = []
  const failures = []
  const summary = {
    started_at: stamp,
    base_url: baseUrl,
    fixture: 'serve_permission_fixture.py',
    cases: [],
    failures,
  }
  const writeReport = () => {
    summary.finished_at = new Date().toISOString()
    summary.totals = {
      cases: cases.length,
      passed: cases.filter((c) => c.pass).length,
      failed: cases.filter((c) => !c.pass).length,
    }
    try {
      fs.writeFileSync(path.join(artifactsDir, 'report.json'), JSON.stringify(summary, null, 2))
    } catch {
      // 落盘失败不阻断主流程
    }
  }

  const child = spawn(python, [FIXTURE_SCRIPT, String(port), dataRoot, DIST_DIR], {
    env: { ...process.env, TSB_E2E_SECRET: SECRET, PYTHONUNBUFFERED: '1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  child.stdout.on('data', (chunk) => logs.push(String(chunk)))
  child.stderr.on('data', (chunk) => logs.push(String(chunk)))

  let browser = null
  let failed = false
  // 运行期由 admin 流程种出的对象 id，供后续用例拼路径
  const ids = { task: null, source: null, share: null, libraryGame: null, device: null, aclEntry: null, backupFile: null }
  let deviceId = ''

  try {
    await waitForHealth(baseUrl, child, logs)
    log(`夹具服务已启动：${baseUrl}`)

    async function api(method, pathWithQuery, { email, body, raw } = {}) {
      const headers = email ? { ...signHeaders(method, pathWithQuery, email) } : {}
      if (body !== undefined) headers['Content-Type'] = 'application/json'
      const response = await fetch(`${baseUrl}${pathWithQuery}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      })
      const text = await response.text()
      let data = null
      try {
        data = text ? JSON.parse(text) : null
      } catch {
        data = text
      }
      return { status: response.status, data }
    }

    // 夹具预配设备 id 由服务端生成，先经管理员列表读取首条作为设备级用例目标
    const seedDevices = await api('GET', '/api/devices', { email: ADMIN_EMAIL })
    assert.equal(seedDevices.status, 200, `读取夹具设备失败：${JSON.stringify(seedDevices.data)}`)
    deviceId = seedDevices.data.items[0].device_id
    log(`夹具设备：${deviceId}`)

    /** 登记一条 case 并比对实际状态；失败记入 failures 并继续。 */
    function record(caseSpec, role, expected, actual, extra = {}) {
      const pass = matchStatus(actual.status, expected)
      const code = actual.data?.error?.code || ''
      const entry = {
        id: caseSpec.id,
        method: caseSpec.method,
        path: caseSpec.path,
        role,
        category: caseSpec.category,
        expected,
        actual: actual.status,
        error_code: code,
        pass,
        ...extra,
      }
      cases.push(entry)
      summary.cases.push(entry)
      if (!pass) {
        failures.push({ ...entry, body: actual.data })
        log(`FAIL ${role} ${caseSpec.method} ${caseSpec.path}: 期望 ${expected}，实际 ${actual.status} ${code}`)
      }
      return entry
    }

    // —— 1. 公开路由：匿名 2xx（不要求身份头） ——
    const publicCases = [
      { id: 'public-healthz', method: 'GET', path: '/healthz', expected: 200 },
      { id: 'public-landing', method: 'GET', path: '/', expected: 200 },
      { id: 'public-spa-games', method: 'GET', path: '/games', expected: 200 },
      { id: 'public-catalog-games', method: 'GET', path: '/api/catalog/games', expected: 200 },
      { id: 'public-catalog-collections', method: 'GET', path: '/api/catalog/collections', expected: 200 },
      // 媒体代理缺 u 参数 400，但已通过鉴权层（不是 401）
      { id: 'public-media-image', method: 'GET', path: '/api/media/image', expected: 400 },
    ]
    for (const item of publicCases) {
      const res = await api(item.method, item.path)
      record({ ...item, category: 'public' }, 'anon', item.expected, res)
    }

    // —— 2. 受保护读接口：匿名 401 / 只读 200 / 管理员 200 ——
    const readCases = [
      { id: 'read-me', method: 'GET', path: '/api/me' },
      { id: 'read-tasks', method: 'GET', path: '/api/tasks' },
      { id: 'read-shares', method: 'GET', path: '/api/shares' },
      { id: 'read-sources', method: 'GET', path: '/api/catalog/sources' },
      { id: 'read-publish', method: 'GET', path: '/api/publish' },
      { id: 'read-publish-releases', method: 'GET', path: '/api/publish/releases' },
      { id: 'read-library-games', method: 'GET', path: '/api/library/games' },
      { id: 'read-settings', method: 'GET', path: '/api/settings' },
      { id: 'read-settings-notify', method: 'GET', path: '/api/settings/notify' },
      { id: 'read-system-stats', method: 'GET', path: '/api/system/stats' },
      { id: 'read-system-alerts', method: 'GET', path: '/api/system/alerts' },
      { id: 'read-system-media-health', method: 'GET', path: '/api/system/media-health' },
      { id: 'read-audit-logs', method: 'GET', path: '/api/audit-logs' },
      { id: 'read-devices', method: 'GET', path: '/api/devices' },
      { id: 'read-device-stats', method: 'GET', path: '/api/devices/stats' },
      { id: 'read-device-metrics', method: 'GET', path: '/api/devices/metrics' },
      { id: 'read-device-alerts', method: 'GET', path: '/api/devices/alerts' },
      { id: 'read-maintenance-status', method: 'GET', path: '/api/maintenance/status' },
      { id: 'read-media-auto-sync-status', method: 'GET', path: '/api/media-auto-sync/status' },
      { id: 'read-onboarding-template', method: 'GET', path: '/api/devices/onboarding/template' },
      { id: 'read-device-tasks', method: 'GET', path: `/api/devices/${deviceId}/tasks` },
      { id: 'read-device-apps', method: 'GET', path: `/api/devices/${deviceId}/apps` },
      { id: 'read-device-app-library', method: 'GET', path: `/api/devices/${deviceId}/apps/library` },
      { id: 'read-device-app-export', method: 'GET', path: `/api/devices/${deviceId}/apps/export?format=json` },
      { id: 'read-device-activity', method: 'GET', path: `/api/devices/${deviceId}/activity` },
      { id: 'read-device-transfers', method: 'GET', path: `/api/devices/${deviceId}/transfers` },
      { id: 'read-device-media-sync', method: 'GET', path: `/api/devices/${deviceId}/media-sync` },
      { id: 'read-device-bundles', method: 'GET', path: `/api/devices/${deviceId}/bundles` },
      { id: 'read-device-onboarding', method: 'GET', path: `/api/devices/${deviceId}/onboarding` },
    ]
    for (const item of readCases) {
      const anon = await api(item.method, item.path)
      record({ ...item, category: 'read' }, 'anon', 401, anon)
      const ro = await api(item.method, item.path, { email: READONLY_EMAIL })
      record({ ...item, category: 'read' }, 'readonly', 200, ro)
      const admin = await api(item.method, item.path, { email: ADMIN_EMAIL })
      record({ ...item, category: 'read' }, 'admin', 200, admin)
    }

    // —— 3. 仅管理员可见的读接口：匿名 401 / 只读 403 / 管理员 200 ——
    const adminReadCases = [
      { id: 'admin-read-health-panel', method: 'GET', path: '/api/health-panel' },
      { id: 'admin-read-device-assets', method: 'GET', path: '/api/device-assets' },
      { id: 'admin-read-download-jobs', method: 'GET', path: '/api/device-download-jobs' },
      { id: 'admin-read-device-config', method: 'GET', path: `/api/devices/${deviceId}/config` },
      { id: 'admin-read-device-bundle', method: 'GET', path: `/api/devices/${deviceId}/bundle` },
      { id: 'admin-read-onboarding-conf', method: 'GET', path: `/api/devices/${deviceId}/onboarding/conf` },
      { id: 'admin-read-device-acl', method: 'GET', path: `/api/devices/${deviceId}/acl` },
      { id: 'admin-read-diagnostic-pack', method: 'GET', path: `/api/devices/${deviceId}/diagnostic-pack?format=json` },
      { id: 'admin-read-diag-log-refresh', method: 'GET', path: `/api/devices/${deviceId}/diagnostic-pack/log-refresh` },
      { id: 'admin-read-backups-status', method: 'GET', path: '/api/backups/status' },
    ]
    for (const item of adminReadCases) {
      const anon = await api(item.method, item.path)
      record({ ...item, category: 'admin_read' }, 'anon', 401, anon)
      const ro = await api(item.method, item.path, { email: READONLY_EMAIL })
      record({ ...item, category: 'admin_read' }, 'readonly', 403, ro)
      const admin = await api(item.method, item.path, { email: ADMIN_EMAIL })
      record({ ...item, category: 'admin_read' }, 'admin', 200, admin)
    }

    // —— 4. 写 / 危险写：先打匿名 401、只读 403，再由管理员在隔离库里真实执行 ——
    // 每条用例：anon/readonly 预检只断言鉴权门禁；admin 执行在 flow 中按依赖顺序跑。
    async function auditRow(action, { target = '', pathContains = '', actor = ADMIN_EMAIL } = {}) {
      const res = await api('GET', `/api/audit-logs?action=${encodeURIComponent(action)}&limit=50`, {
        email: ADMIN_EMAIL,
      })
      assert.equal(res.status, 200, `查询审计日志失败：${JSON.stringify(res.data)}`)
      const rows = res.data.items || []
      return rows.find(
        (row) =>
          row.actor_email === actor &&
          row.actor_role === 'admin' &&
          (target === '' || row.target === target) &&
          (pathContains === '' || row.path.includes(pathContains))
      )
    }

    async function assertAudit(action, { target = '', pathContains = '', label } = {}) {
      await new Promise((resolve) => setTimeout(resolve, 60))
      const row = await auditRow(action, { target, pathContains })
      assert.ok(row, `缺少审计行：action=${action} target=${target} path=${pathContains}`)
      assert.equal(row.status_code >= 200 && row.status_code < 300, true, `审计行状态码非 2xx：${JSON.stringify(row)}`)
      log(`审计落库：${label || action} → ${row.method} ${row.path} target=${row.target}`)
      return row
    }

    // 4.1 任务链路：创建 → 改字段 → 暂停 → 恢复 → 重校验 → 分享 → 撤销分享 → 删除
    const taskAnon = await api('POST', '/api/tasks', { body: { magnet: `magnet:?xt=urn:btih:${'e'.repeat(40)}&dn=perm` } })
    record({ id: 'write-task-create', method: 'POST', path: '/api/tasks', category: 'write' }, 'anon', 401, taskAnon)
    const taskRo = await api('POST', '/api/tasks', { email: READONLY_EMAIL, body: { magnet: `magnet:?xt=urn:btih:${'e'.repeat(40)}&dn=perm` } })
    record({ id: 'write-task-create', method: 'POST', path: '/api/tasks', category: 'write' }, 'readonly', 403, taskRo)
    const taskAdmin = await api('POST', '/api/tasks', {
      email: ADMIN_EMAIL,
      body: { magnet: `magnet:?xt=urn:btih:${'e'.repeat(40)}&dn=e2e-perm-task`, title: 'E2E 权限任务' },
    })
    record({ id: 'write-task-create', method: 'POST', path: '/api/tasks', category: 'write' }, 'admin', [200, 201], taskAdmin)
    assert.ok([200, 201].includes(taskAdmin.status), `管理员创建任务失败：${JSON.stringify(taskAdmin.data)}`)
    ids.task = taskAdmin.data.task.id
    await assertAudit('task.create', { pathContains: '/api/tasks', label: '创建下载任务' })

    const taskOps = [
      { id: 'write-task-update', method: 'PATCH', build: (id) => `/api/tasks/${id}`, body: { priority: 1 }, action: 'task.update' },
      { id: 'write-task-pause', method: 'POST', build: (id) => `/api/tasks/${id}/pause`, body: {}, action: 'task.pause' },
      { id: 'write-task-resume', method: 'POST', build: (id) => `/api/tasks/${id}/resume`, body: {}, action: 'task.resume' },
      { id: 'write-task-recheck', method: 'POST', build: (id) => `/api/tasks/${id}/recheck`, body: {}, action: 'task.recheck' },
    ]
    for (const op of taskOps) {
      const p = op.build(ids.task)
      const anon = await api(op.method, p)
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'anon', 401, anon)
      const ro = await api(op.method, p, { email: READONLY_EMAIL, body: op.body })
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'readonly', 403, ro)
      const admin = await api(op.method, p, { email: ADMIN_EMAIL, body: op.body })
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'admin', 200, admin)
      assert.ok(admin.status === 200, `管理员 ${op.id} 失败：${JSON.stringify(admin.data)}`)
      await assertAudit(op.action, { target: String(ids.task), label: op.id })
    }

    const sharePath = `/api/tasks/${ids.task}/share`
    const shareAnon = await api('POST', sharePath)
    record({ id: 'write-share-create', method: 'POST', path: sharePath, category: 'write' }, 'anon', 401, shareAnon)
    const shareRo = await api('POST', sharePath, { email: READONLY_EMAIL, body: {} })
    record({ id: 'write-share-create', method: 'POST', path: sharePath, category: 'write' }, 'readonly', 403, shareRo)
    const shareAdmin = await api('POST', sharePath, { email: ADMIN_EMAIL, body: {} })
    record({ id: 'write-share-create', method: 'POST', path: sharePath, category: 'write' }, 'admin', [200, 201], shareAdmin)
    assert.ok([200, 201].includes(shareAdmin.status), `管理员创建分享失败：${JSON.stringify(shareAdmin.data)}`)
    ids.share = shareAdmin.data.id
    await assertAudit('share.create', { target: String(ids.task), label: '创建分享' })

    if (ids.share != null) {
      const revokePath = `/api/shares/${ids.share}`
      const revokeAnon = await api('DELETE', revokePath)
      record({ id: 'danger-share-revoke', method: 'DELETE', path: revokePath, category: 'danger' }, 'anon', 401, revokeAnon)
      const revokeRo = await api('DELETE', revokePath, { email: READONLY_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-share-revoke', method: 'DELETE', path: revokePath, category: 'danger' }, 'readonly', 403, revokeRo)
      const revokeAdmin = await api('DELETE', revokePath, { email: ADMIN_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-share-revoke', method: 'DELETE', path: revokePath, category: 'danger' }, 'admin', 200, revokeAdmin)
      await assertAudit('share.revoke', { target: String(ids.share), label: '撤销分享' })
    }

    // 4.2 上游源链路：创建 → 测试 → 同步 → 修改 → 删除
    const sourceAnon = await api('POST', '/api/catalog/sources', {})
    record({ id: 'write-source-create', method: 'POST', path: '/api/catalog/sources', category: 'write' }, 'anon', 401, sourceAnon)
    const sourceRo = await api('POST', '/api/catalog/sources', { email: READONLY_EMAIL, body: {} })
    record({ id: 'write-source-create', method: 'POST', path: '/api/catalog/sources', category: 'write' }, 'readonly', 403, sourceRo)
    const sourceAdmin = await api('POST', '/api/catalog/sources', {
      email: ADMIN_EMAIL,
      body: { name: 'E2E 权限源', type: 'local_file', url: 'local/permission.json', lang: 'zh_hans', priority: 100 },
    })
    record({ id: 'write-source-create', method: 'POST', path: '/api/catalog/sources', category: 'write' }, 'admin', 201, sourceAdmin)
    assert.equal(sourceAdmin.status, 201, `管理员创建源失败：${JSON.stringify(sourceAdmin.data)}`)
    ids.source = sourceAdmin.data.source.id
    await assertAudit('source.create', { pathContains: '/api/catalog/sources', label: '新增上游源' })

    const sourceOps = [
      { id: 'write-source-test', method: 'POST', build: (id) => `/api/catalog/sources/${id}/test`, action: 'source.test' },
      { id: 'write-source-sync', method: 'POST', build: (id) => `/api/catalog/sources/${id}/sync`, action: 'source.sync' },
      { id: 'write-source-update', method: 'PUT', build: (id) => `/api/catalog/sources/${id}`, body: { name: 'E2E 权限源（改）' }, action: 'source.update' },
    ]
    for (const op of sourceOps) {
      const p = op.build(ids.source)
      const anon = await api(op.method, p)
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'anon', 401, anon)
      const ro = await api(op.method, p, { email: READONLY_EMAIL, body: op.body || {} })
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'readonly', 403, ro)
      const admin = await api(op.method, p, { email: ADMIN_EMAIL, body: op.body || {} })
      record({ id: op.id, method: op.method, path: p, category: 'write' }, 'admin', 200, admin)
      assert.ok(admin.status === 200, `管理员 ${op.id} 失败：${JSON.stringify(admin.data)}`)
      await assertAudit(op.action, { target: String(ids.source), label: op.id })
    }

    const deleteSourcePath = `/api/catalog/sources/${ids.source}`
    const delSourceAnon = await api('DELETE', deleteSourcePath)
    record({ id: 'danger-source-delete', method: 'DELETE', path: deleteSourcePath, category: 'danger' }, 'anon', 401, delSourceAnon)
    const delSourceRo = await api('DELETE', deleteSourcePath, { email: READONLY_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-source-delete', method: 'DELETE', path: deleteSourcePath, category: 'danger' }, 'readonly', 403, delSourceRo)
    const delSourceAdmin = await api('DELETE', deleteSourcePath, { email: ADMIN_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-source-delete', method: 'DELETE', path: deleteSourcePath, category: 'danger' }, 'admin', 200, delSourceAdmin)
    await assertAudit('source.delete', { target: String(ids.source), label: '删除上游源' })

    // 4.3 自建游戏：创建 → 删除
    const gameAnon = await api('POST', '/api/library/games', {})
    record({ id: 'write-library-game-create', method: 'POST', path: '/api/library/games', category: 'write' }, 'anon', 401, gameAnon)
    const gameRo = await api('POST', '/api/library/games', { email: READONLY_EMAIL, body: {} })
    record({ id: 'write-library-game-create', method: 'POST', path: '/api/library/games', category: 'write' }, 'readonly', 403, gameRo)
    const gameAdmin = await api('POST', '/api/library/games', { email: ADMIN_EMAIL, body: { title: 'E2E 权限自建游戏' } })
    record({ id: 'write-library-game-create', method: 'POST', path: '/api/library/games', category: 'write' }, 'admin', [200, 201], gameAdmin)
    assert.ok([200, 201].includes(gameAdmin.status), `管理员创建自建游戏失败：${JSON.stringify(gameAdmin.data)}`)
    ids.libraryGame = gameAdmin.data.id
    await assertAudit('library.game.create', { pathContains: '/api/library/games', label: '新建自建游戏' })

    if (ids.libraryGame != null) {
      const delGamePath = `/api/library/games/${ids.libraryGame}`
      const delGameAnon = await api('DELETE', delGamePath)
      record({ id: 'danger-library-game-delete', method: 'DELETE', path: delGamePath, category: 'danger' }, 'anon', 401, delGameAnon)
      const delGameRo = await api('DELETE', delGamePath, { email: READONLY_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-library-game-delete', method: 'DELETE', path: delGamePath, category: 'danger' }, 'readonly', 403, delGameRo)
      const delGameAdmin = await api('DELETE', delGamePath, { email: ADMIN_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-library-game-delete', method: 'DELETE', path: delGamePath, category: 'danger' }, 'admin', 200, delGameAdmin)
      await assertAudit('library.game.delete', { target: String(ids.libraryGame), label: '删除自建游戏' })
    }

    // 4.4 平台配置 / 告警 / 维护 / 令牌轮换（写与危险写门禁 + 审计）
    const settingCases = [
      { id: 'write-settings', method: 'PUT', path: '/api/settings', body: { settings: { 'bt.max_active_downloads': 2 } }, action: 'settings.update' },
      { id: 'write-alerts-check', method: 'POST', path: '/api/system/alerts/check', body: {}, action: 'alerts.check' },
      { id: 'write-device-alerts-check', method: 'POST', path: '/api/devices/alerts/check', body: {}, action: null },
      { id: 'write-maintenance-preview', method: 'POST', path: '/api/maintenance/cleanup/preview', body: {}, action: 'maintenance.cleanup_preview' },
      { id: 'write-maintenance-inspect', method: 'POST', path: '/api/maintenance/inspect/check', body: {}, action: 'maintenance.inspect_check' },
      { id: 'danger-maintenance-run', method: 'POST', path: '/api/maintenance/cleanup/run', body: { dry_run: true, confirmed: true }, action: 'maintenance.cleanup_run' },
      { id: 'danger-backup-run', method: 'POST', path: '/api/backups/run', body: { confirmed: true }, action: 'backup.run' },
      { id: 'danger-publish-token-rotate', method: 'POST', path: '/api/publish/access-token/rotate', body: {}, action: 'publish.token.rotate' },
    ]
    for (const item of settingCases) {
      const anon = await api(item.method, item.path)
      record({ id: item.id, method: item.method, path: item.path, category: 'danger' }, 'anon', 401, anon)
      const ro = await api(item.method, item.path, { email: READONLY_EMAIL, body: item.body })
      record({ id: item.id, method: item.method, path: item.path, category: 'danger' }, 'readonly', 403, ro)
      const admin = await api(item.method, item.path, { email: ADMIN_EMAIL, body: item.body })
      record({ id: item.id, method: item.method, path: item.path, category: 'danger' }, 'admin', 200, admin)
      assert.ok(admin.status === 200, `管理员 ${item.id} 失败：${JSON.stringify(admin.data)}`)
      if (item.action) await assertAudit(item.action, { label: item.id })
      if (item.action === 'backup.run') ids.backupFile = admin.data.file
    }

    // 4.4b 备份文件校验：匿名 401 / 只读 403 / 管理员 200（只读校验上一步生成的备份，不改库不删文件）
    const verifyPath = ids.backupFile ? `/api/backups/${ids.backupFile}/verify` : '/api/backups/app-test.db/verify'
    const verifyAnon = await api('POST', verifyPath)
    record({ id: 'write-backup-verify', method: 'POST', path: verifyPath, category: 'danger' }, 'anon', 401, verifyAnon)
    const verifyRo = await api('POST', verifyPath, { email: READONLY_EMAIL, body: {} })
    record({ id: 'write-backup-verify', method: 'POST', path: verifyPath, category: 'danger' }, 'readonly', 403, verifyRo)
    const verifyAdmin = await api('POST', verifyPath, { email: ADMIN_EMAIL, body: {} })
    record({ id: 'write-backup-verify', method: 'POST', path: verifyPath, category: 'danger' }, 'admin', 200, verifyAdmin)
    assert.ok(verifyAdmin.status === 200, `管理员校验备份失败：${JSON.stringify(verifyAdmin.data)}`)
    assert.equal(verifyAdmin.data.ok, true, `备份校验结论非 ok：${JSON.stringify(verifyAdmin.data)}`)
    await assertAudit('backup.verify', { target: ids.backupFile || '', label: '校验备份完整性' })

    // 4.5 设备管理：预配 → 重命名 → 重置 Token → 回滚 → 下发只读任务 → ACL 授权/撤销 → 删除
    const createDevicePath = '/api/devices'
    const createDevAnon = await api('POST', createDevicePath, {})
    record({ id: 'danger-device-create', method: 'POST', path: createDevicePath, category: 'danger' }, 'anon', 401, createDevAnon)
    const createDevRo = await api('POST', createDevicePath, { email: READONLY_EMAIL, body: {} })
    record({ id: 'danger-device-create', method: 'POST', path: createDevicePath, category: 'danger' }, 'readonly', 403, createDevRo)
    const createDevAdmin = await api('POST', createDevicePath, { email: ADMIN_EMAIL, body: { name: 'E2E 权限临时设备' } })
    record({ id: 'danger-device-create', method: 'POST', path: createDevicePath, category: 'danger' }, 'admin', 201, createDevAdmin)
    assert.equal(createDevAdmin.status, 201, `管理员预配设备失败：${JSON.stringify(createDevAdmin.data)}`)
    ids.device = createDevAdmin.data.device.device_id
    await assertAudit('device.create', { pathContains: '/api/devices', label: '添加 Switch 设备' })

    const renamePath = `/api/devices/${ids.device}`
    const renameAnon = await api('PATCH', renamePath)
    record({ id: 'danger-device-rename', method: 'PATCH', path: renamePath, category: 'danger' }, 'anon', 401, renameAnon)
    const renameRo = await api('PATCH', renamePath, { email: READONLY_EMAIL, body: { name: 'x' } })
    record({ id: 'danger-device-rename', method: 'PATCH', path: renamePath, category: 'danger' }, 'readonly', 403, renameRo)
    const renameAdmin = await api('PATCH', renamePath, { email: ADMIN_EMAIL, body: { name: 'E2E 权限临时设备（改名）' } })
    record({ id: 'danger-device-rename', method: 'PATCH', path: renamePath, category: 'danger' }, 'admin', 200, renameAdmin)
    await assertAudit('device.rename', { target: ids.device, label: '重命名设备' })

    const rotatePath = `/api/devices/${ids.device}/token/rotate`
    const rotateAnon = await api('POST', rotatePath)
    record({ id: 'danger-token-rotate', method: 'POST', path: rotatePath, category: 'danger' }, 'anon', 401, rotateAnon)
    const rotateRo = await api('POST', rotatePath, { email: READONLY_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-token-rotate', method: 'POST', path: rotatePath, category: 'danger' }, 'readonly', 403, rotateRo)
    const rotateAdmin = await api('POST', rotatePath, { email: ADMIN_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-token-rotate', method: 'POST', path: rotatePath, category: 'danger' }, 'admin', 200, rotateAdmin)
    await assertAudit('device.token.rotate', { target: ids.device, label: '重置设备 Token' })

    const revertPath = `/api/devices/${ids.device}/token/rotate/revert`
    const revertAnon = await api('POST', revertPath)
    record({ id: 'danger-token-revert', method: 'POST', path: revertPath, category: 'danger' }, 'anon', 401, revertAnon)
    const revertRo = await api('POST', revertPath, { email: READONLY_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-token-revert', method: 'POST', path: revertPath, category: 'danger' }, 'readonly', 403, revertRo)
    const revertAdmin = await api('POST', revertPath, { email: ADMIN_EMAIL, body: { confirmed: true } })
    record({ id: 'danger-token-revert', method: 'POST', path: revertPath, category: 'danger' }, 'admin', 200, revertAdmin)
    await assertAudit('device.token.revert', { target: ids.device, label: '回滚设备 Token' })

    const dispatchPath = `/api/devices/${ids.device}/dispatch`
    const dispatchAnon = await api('POST', dispatchPath)
    record({ id: 'danger-dispatch-power-info', method: 'POST', path: dispatchPath, category: 'danger' }, 'anon', 401, dispatchAnon)
    const dispatchRo = await api('POST', dispatchPath, { email: READONLY_EMAIL, body: { action: 'reboot', confirmed: true } })
    record({ id: 'danger-dispatch-power-info', method: 'POST', path: dispatchPath, category: 'danger' }, 'readonly', 403, dispatchRo)
    const dispatchAdmin = await api('POST', dispatchPath, { email: ADMIN_EMAIL, body: { action: 'power_info' } })
    record({ id: 'danger-dispatch-power-info', method: 'POST', path: dispatchPath, category: 'danger' }, 'admin', [200, 201], dispatchAdmin)
    assert.ok([200, 201].includes(dispatchAdmin.status), `管理员下发任务失败：${JSON.stringify(dispatchAdmin.data)}`)
    await assertAudit('device.dispatch', { target: ids.device, label: '向设备下发任务' })

    const aclPath = `/api/devices/${ids.device}/acl`
    const aclAnon = await api('PUT', aclPath)
    record({ id: 'danger-acl-update', method: 'PUT', path: aclPath, category: 'danger' }, 'anon', 401, aclAnon)
    const aclRo = await api('PUT', aclPath, { email: READONLY_EMAIL, body: {} })
    record({ id: 'danger-acl-update', method: 'PUT', path: aclPath, category: 'danger' }, 'readonly', 403, aclRo)
    const aclAdmin = await api('PUT', aclPath, {
      email: ADMIN_EMAIL,
      body: { actor_kind: 'email', actor_key: READONLY_EMAIL, permissions: ['view'] },
    })
    record({ id: 'danger-acl-update', method: 'PUT', path: aclPath, category: 'danger' }, 'admin', 200, aclAdmin)
    ids.aclEntry = aclAdmin.data.entry?.id
    await assertAudit('device.acl.update', { target: ids.device, label: '修改设备 ACL' })

    if (ids.aclEntry != null) {
      const aclDeletePath = `${aclPath}/${ids.aclEntry}`
      const aclDelAnon = await api('DELETE', aclDeletePath)
      record({ id: 'danger-acl-revoke', method: 'DELETE', path: aclDeletePath, category: 'danger' }, 'anon', 401, aclDelAnon)
      const aclDelRo = await api('DELETE', aclDeletePath, { email: READONLY_EMAIL })
      record({ id: 'danger-acl-revoke', method: 'DELETE', path: aclDeletePath, category: 'danger' }, 'readonly', 403, aclDelRo)
      const aclDelAdmin = await api('DELETE', aclDeletePath, { email: ADMIN_EMAIL })
      record({ id: 'danger-acl-revoke', method: 'DELETE', path: aclDeletePath, category: 'danger' }, 'admin', 200, aclDelAdmin)
      await assertAudit('device.acl.revoke', { target: ids.device, label: '撤销设备 ACL' })
    }

    const deleteDevicePath = `/api/devices/${ids.device}`
    const delDevAnon = await api('DELETE', deleteDevicePath)
    record({ id: 'danger-device-delete', method: 'DELETE', path: deleteDevicePath, category: 'danger' }, 'anon', 401, delDevAnon)
    const delDevRo = await api('DELETE', deleteDevicePath, { email: READONLY_EMAIL, body: { confirm: true } })
    record({ id: 'danger-device-delete', method: 'DELETE', path: deleteDevicePath, category: 'danger' }, 'readonly', 403, delDevRo)
    const delDevAdmin = await api('DELETE', deleteDevicePath, { email: ADMIN_EMAIL, body: { confirm: ids.device } })
    record({ id: 'danger-device-delete', method: 'DELETE', path: deleteDevicePath, category: 'danger' }, 'admin', 200, delDevAdmin)
    await assertAudit('device.delete', { target: ids.device, label: '删除 Switch 设备' })

    // 4.6 任务删除（危险写，二次确认门禁）
    if (ids.task != null) {
      const delTaskPath = `/api/tasks/${ids.task}`
      const delTaskAnon = await api('DELETE', delTaskPath)
      record({ id: 'danger-task-delete', method: 'DELETE', path: delTaskPath, category: 'danger' }, 'anon', 401, delTaskAnon)
      const delTaskRo = await api('DELETE', delTaskPath, { email: READONLY_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-task-delete', method: 'DELETE', path: delTaskPath, category: 'danger' }, 'readonly', 403, delTaskRo)
      const delTaskAdmin = await api('DELETE', delTaskPath, { email: ADMIN_EMAIL, body: { confirmed: true } })
      record({ id: 'danger-task-delete', method: 'DELETE', path: delTaskPath, category: 'danger' }, 'admin', 200, delTaskAdmin)
      await assertAudit('task.delete', { target: String(ids.task), label: '删除任务' })
    }

    // —— 5. 浏览器层：只读身份访问管理页，不产生写请求；写按钮不出现 ——
    browser = await chromium.launch({
      headless: true,
      ...(chromePath ? { executablePath: chromePath } : {}),
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    })
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
    const writes = []
    const pageErrors = []
    await context.route('**/api/**', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const pathWithQuery = `${url.pathname}${url.search}`
      const method = request.method().toUpperCase()
      if (WRITE_METHODS.has(method)) writes.push({ method, path: pathWithQuery })
      await route.continue({ headers: { ...request.headers(), ...signHeaders(method, pathWithQuery, READONLY_EMAIL) } })
    })
    const page = await context.newPage()
    page.on('pageerror', (error) => pageErrors.push(String(error)))

    for (const [pathname, apiSuffix] of [
      ['/devices', '/api/devices'],
      ['/tasks', '/api/tasks'],
      ['/settings', '/api/settings'],
    ]) {
      const resp = page.waitForResponse(
        (r) => r.url().includes(apiSuffix) && r.status() < 500,
        { timeout: 15000 }
      ).catch(() => null)
      await page.goto(`${baseUrl}${pathname}`, { waitUntil: 'domcontentloaded' })
      await resp
      await page.waitForTimeout(300)
    }
    assert.deepEqual(pageErrors, [], `页面出现未捕获异常：${JSON.stringify(pageErrors)}`)
    assert.deepEqual(writes, [], `只读身份浏览管理页产生了写请求：${JSON.stringify(writes)}`)
    log('只读浏览器层：/devices、/tasks、/settings 未发出写请求')

    writeReport()
    if (failures.length) {
      failed = true
      const shot = path.join(artifactsDir, 'permission-matrix-failed.png')
      await page.screenshot({ path: shot, fullPage: true }).catch(() => {})
      log(`失败截图：${shot}`)
    } else {
      log('权限矩阵 E2E 全部通过')
    }
  } catch (error) {
    failed = true
    console.error(`[permission-matrix] 失败：${error?.stack || error}`)
    if (logs.length) console.error(`[permission-matrix] 夹具日志：\n${logs.join('')}`)
  } finally {
    try {
      if (browser) await browser.close()
    } catch {
      // ignore
    }
    try {
      child.kill('SIGTERM')
    } catch {
      // ignore
    }
    writeReport()
    if (process.env.TSB_E2E_KEEP !== '1') {
      try {
        fs.rmSync(dataRoot, { recursive: true, force: true })
      } catch {
        // ignore
      }
    } else {
      log(`保留临时目录：${dataRoot}`)
    }
  }
  if (failed) process.exitCode = 1
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
