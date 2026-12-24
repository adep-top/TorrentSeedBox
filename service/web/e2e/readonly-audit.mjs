#!/usr/bin/env node
/**
 * 只读权限与操作日志 E2E 自动化回归（Playwright + 本地 gateway 夹具）。
 *
 * 覆盖：
 * 1. 只读身份访问 /settings、/publish、/sources、/library、/tasks、/shares、/games、/audit：
 *    - 配置页显示只读横幅，开关/输入/多选全部禁用，写操作按钮隐藏；强制点击禁用开关不会改变状态；
 *    - 整个浏览过程不产生任何写请求（前端请求层兜底）；
 * 2. 管理员身份访问同一批配置页：无只读横幅，控件可编辑，写按钮正常显示；
 * 3. /audit 页面展示管理员写操作与只读账号被拒记录。
 *
 * 运行前提：
 * - 已构建前端：`cd service/web && bun run build`（产出 service/web/dist）
 * - Python 依赖：`service/.venv/bin/python` 可用 uvicorn / fastapi
 * - Playwright 模块：通过 `PLAYWRIGHT_MODULE` 指定 index.mjs，或本机可解析 `playwright`，
 *   脚本也会尝试本机 adep 仓库的 pnpm 缓存路径；浏览器优先使用本机 Chrome。
 * 用法：`cd service/web && node e2e/readonly-audit.mjs`
 * 可用环境变量：TSB_E2E_PYTHON、TSB_E2E_CHROME、PLAYWRIGHT_MODULE、TSB_E2E_KEEP=1
 */

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const WEB_DIR = path.resolve(__dirname, '..')
const SERVICE_DIR = path.resolve(WEB_DIR, '..')
const REPO_DIR = path.resolve(SERVICE_DIR, '..')
const DIST_DIR = path.join(WEB_DIR, 'dist')
const FIXTURE_SCRIPT = path.join(__dirname, 'serve_fixture.py')
const SECRET = 'e2e-gateway-secret-0123456789'
const ADMIN_EMAIL = 'admin@e2e.test'
const READONLY_EMAIL = 'guest@e2e.test'
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

function log(message) {
  console.log(`[readonly-audit] ${message}`)
}

async function loadPlaywright() {
  const candidates = []
  if (process.env.PLAYWRIGHT_MODULE) candidates.push(process.env.PLAYWRIGHT_MODULE)
  candidates.push('playwright')
  const adepPnpm = path.join(os.homedir(), 'works', 'adep', 'node_modules', '.pnpm')
  if (fs.existsSync(adepPnpm)) {
    for (const entry of fs.readdirSync(adepPnpm)) {
      if (entry.startsWith('playwright@')) {
        candidates.push(path.join(adepPnpm, entry, 'node_modules', 'playwright', 'index.mjs'))
      }
    }
  }
  for (const candidate of candidates) {
    try {
      const target = candidate.startsWith('/') ? pathToFileURL(candidate).href : candidate
      const mod = await import(target)
      const chromium = mod.chromium || (mod.default && mod.default.chromium)
      if (chromium) return chromium
    } catch {
      // try next candidate
    }
  }
  throw new Error(
    '未找到 Playwright 模块：请设置 PLAYWRIGHT_MODULE=/path/to/playwright/index.mjs，或在 service/web 安装 playwright'
  )
}

function findChrome() {
  const explicit = process.env.TSB_E2E_CHROME
  if (explicit && fs.existsSync(explicit)) return explicit
  const candidates = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ]
  return candidates.find((item) => fs.existsSync(item)) || null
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

async function main() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, 'index.html')), '请先构建前端：cd service/web && bun run build')
  // D3 方案 C 回归：前端不得保留必失败的程序主动截屏触发入口
  const distJs = fs.readdirSync(path.join(DIST_DIR, 'assets'))
    .filter((name) => name.endsWith('.js'))
    .map((name) => fs.readFileSync(path.join(DIST_DIR, 'assets', name), 'utf8'))
    .join('\n')
  assert.ok(!distJs.includes('立即截屏'), '前端 bundle 仍包含必失败的截屏按钮入口（方案 C 下应移除）')
  assert.ok(!/runTask\(['"]screenshot['"]/.test(distJs), '前端仍在下发 screenshot 任务（方案 C 下应移除该触发路径）')
  assert.ok(distJs.includes('素材采集（方案 C）'), '前端缺少方案 C 素材采集引导文案')
  assert.ok(distJs.includes('运维统计'), '前端缺少运维统计面板')
  assert.ok(distJs.includes('/api/devices/stats'), '前端缺少设备统计接口调用')
  // E4 可观测性面板：只读聚合接口进 bundle；前端不直接触发告警评估 POST
  assert.ok(distJs.includes('运行指标与告警'), '前端缺少 E4 可观测性面板')
  assert.ok(distJs.includes('/api/devices/metrics'), '前端缺少设备指标聚合接口调用')
  assert.ok(distJs.includes('/api/devices/alerts'), '前端缺少设备告警状态接口调用')
  assert.ok(!distJs.includes('/api/devices/alerts/check'), '前端不应内置告警评估写接口调用')
  // I1 任务时间线：只读聚合接口进 bundle；重试按钮按安装权限显隐，不新增写路径
  assert.ok(distJs.includes('/api/device-download-jobs/'), '前端缺少 I1 任务时间线接口调用')
  assert.ok(distJs.includes('/timeline'), '前端缺少任务时间线端点路径')
  assert.ok(distJs.includes('时间线'), '前端缺少时间线面板文案')
  // I2 平台与设备健康面板：只读聚合接口进 bundle；面板本身无写入口
  assert.ok(distJs.includes('/api/health-panel'), '前端缺少健康面板接口调用')
  assert.ok(distJs.includes('平台与设备健康'), '前端缺少健康面板文案')
  // I3 多设备接入向导：模板/状态/模板 conf 接口进 bundle；向导下载入口按权限显隐
  assert.ok(distJs.includes('/api/devices/onboarding/template'), '前端缺少向导模板接口调用')
  assert.ok(distJs.includes('/onboarding/conf'), '前端缺少向导 conf 模板下载接口调用')
  assert.ok(distJs.includes('接入新设备向导'), '前端缺少向导标题文案')
  assert.ok(distJs.includes('连通性自检'), '前端缺少连通性自检文案')
  // F2 已安装应用库：库查询 / 导出接口进 bundle；导出为只读操作，只读身份可见
  assert.ok(distJs.includes('/apps/library'), '前端缺少应用库查询接口调用')
  assert.ok(distJs.includes('/apps/export'), '前端缺少应用清单导出接口调用')
  assert.ok(distJs.includes('导出 JSON'), '前端缺少应用清单 JSON 导出按钮')
  assert.ok(distJs.includes('导出 CSV'), '前端缺少应用清单 CSV 导出按钮')
  // G3 素材同步：状态/清单只读接口进 bundle；增量同步与清理为写操作，按钮按权限隐藏
  assert.ok(distJs.includes('/media-sync'), '前端缺少 G3 素材同步接口调用')
  assert.ok(distJs.includes('拉取新相册素材 / 增量同步'), '前端缺少 G3 增量同步按钮文案')
  assert.ok(distJs.includes('清理平台副本'), '前端缺少 G3 平台副本清理按钮文案')
  // H4 前端等待态与进度补全：消费 media-sync progress 字段；日志抓取等待态/失败重试文案进 bundle
  for (const field of [
    'dirs_enumerated',
    'dirs_queued',
    'current_subdir',
    'files_seen',
    'files_pulled',
    'bytes_pulled',
    'elapsed_sec',
    'dead_dirs',
    'failed_dirs',
  ]) {
    assert.ok(distJs.includes(field), `前端缺少素材同步进度字段 ${field}`)
  }
  assert.ok(distJs.includes('后台抓取中…已等待'), '前端缺少日志抓取等待态文案')
  assert.ok(distJs.includes('重试（同参数）'), '前端缺少素材同步失败重试入口')
  // F3 定时维护与巡检：状态只读接口进 bundle；预览/执行/巡检写接口仅管理员可见
  assert.ok(distJs.includes('定时维护与存储巡检'), '前端缺少 F3 维护巡检面板')
  assert.ok(distJs.includes('/api/maintenance/status'), '前端缺少维护巡检状态接口调用')
  assert.ok(distJs.includes('/api/maintenance/cleanup/preview'), '前端缺少清理 dry-run 预览接口调用')
  assert.ok(distJs.includes('/api/maintenance/cleanup/run'), '前端缺少清理执行接口调用')
  assert.ok(distJs.includes('/api/maintenance/inspect/check'), '前端缺少巡检评估接口调用')
  // J1 定时相册同步：状态只读接口进 bundle；写操作仅管理员可见
  assert.ok(distJs.includes('定时相册同步'), '前端缺少 J1 定时相册同步面板')
  assert.ok(distJs.includes('/api/media-auto-sync/status'), '前端缺少定时相册同步状态接口调用')
  // D4 重试收口回归：前端须保留限定范围 / 不回放历史 / 并发次数上限的风险提示
  assert.ok(distJs.includes('不会回放开启本开关之前已经失败的历史任务'), '前端缺少重试不回放历史风险提示')
  assert.ok(distJs.includes('在途重试并发上限'), '前端缺少重试并发上限配置文案')
  const python = process.env.TSB_E2E_PYTHON || path.join(SERVICE_DIR, '.venv', 'bin', 'python')
  assert.ok(fs.existsSync(python), `缺少 Python 环境：${python}`)

  const port = await freePort()
  const baseUrl = `http://127.0.0.1:${port}`
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tsb-e2e-readonly-'))
  const logs = []
  const child = spawn(python, [FIXTURE_SCRIPT, String(port), dataRoot, DIST_DIR], {
    env: { ...process.env, TSB_E2E_SECRET: SECRET, PYTHONUNBUFFERED: '1' },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  child.stdout.on('data', (chunk) => logs.push(String(chunk)))
  child.stderr.on('data', (chunk) => logs.push(String(chunk)))

  let browser = null
  let failed = false
  try {
    await waitForHealth(baseUrl, child, logs)
    log(`夹具服务已启动：${baseUrl}`)

    // —— 种入页面数据（上游源 / 任务 / 分享 / 自建游戏）与审计样本 ——
    async function api(method, pathWithQuery, body, email = ADMIN_EMAIL) {
      const headers = { ...signHeaders(method, pathWithQuery, email) }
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

    // 设备自鉴权调用：携带一次性设备 token，不走网关签名头。
    async function deviceApi(method, pathWithQuery, body, token) {
      const response = await fetch(`${baseUrl}${pathWithQuery}`, {
        method,
        headers: { 'Content-Type': 'application/json', 'X-Device-Token': token },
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

    const source = await api('POST', '/api/catalog/sources', {
      name: 'E2E 上游源',
      type: 'json_url',
      url: 'https://example.invalid/catalog.json',
      lang: 'zh_hans',
      priority: 100,
    })
    assert.equal(source.status, 201, `创建上游源失败：${JSON.stringify(source.data)}`)

    const task = await api('POST', '/api/tasks', {
      magnet: `magnet:?xt=urn:btih:${'a'.repeat(40)}&dn=E2E%20Demo`,
      title: 'E2E Demo',
    })
    assert.ok([200, 201].includes(task.status), `创建任务失败：${JSON.stringify(task.data)}`)
    const taskId = task.data.task.id

    const share = await api('POST', `/api/tasks/${taskId}/share`, {})
    assert.ok([200, 201].includes(share.status), `创建分享失败：${JSON.stringify(share.data)}`)

    const libraryGame = await api('POST', '/api/library/games', { title: 'E2E 自建游戏' })
    assert.ok([200, 201].includes(libraryGame.status), `创建自建游戏失败：${JSON.stringify(libraryGame.data)}`)

    const device = await api('POST', '/api/devices', { name: 'E2E Switch' })
    assert.equal(device.status, 201, `预配设备失败：${JSON.stringify(device.data)}`)
    assert.ok(device.data.token, '预配设备未返回 token')
    assert.ok(device.data.device.device_id.startsWith('sw-'), '预配设备 device_id 异常')
    assert.equal(device.data.device.link_state, 'pending')
    const fixtureDeviceId = device.data.device.device_id

    // F2 应用库夹具：上报一份含 2048 未匹配条目的 APP LIST 快照
    const appsDispatch = await api(
      'POST', `/api/devices/${fixtureDeviceId}/dispatch`,
      { action: 'app_list' }
    )
    assert.equal(appsDispatch.status, 201, `下发应用列表失败：${JSON.stringify(appsDispatch.data)}`)
    const appsTaskId = appsDispatch.data.task.id
    const appsReport = await deviceApi(
      'POST', `/api/devices/me/tasks/${appsTaskId}/report`,
      {
        state: 'done',
        result_code: 0,
        result_msg: 'A 01179E9B38A60000 v=0 st=nand type=80\nA 01004EA00DF70000 v=65536 st=sd type=80\nEND\n',
      },
      device.data.token,
    )
    assert.equal(appsReport.status, 200, `应用列表上报失败：${JSON.stringify(appsReport.data)}`)

    // F2 只读身份：应用库查看 / JSON / CSV 导出均为只读，应 200；无写请求
    const readonlyLib = await api(
      'GET', `/api/devices/${fixtureDeviceId}/apps/library`, undefined, READONLY_EMAIL
    )
    assert.equal(readonlyLib.status, 200, `只读应用库查询失败：${JSON.stringify(readonlyLib.data)}`)
    assert.equal(readonlyLib.data.total, 2, '应用库快照条数异常')
    assert.ok(
      readonlyLib.data.items.some((item) => item.title_id === '01179e9b38a60000'),
      '2048 未匹配条目应保留可见'
    )
    assert.ok(readonlyLib.data.data_limits.length >= 1, '应用库缺少数据限制提示')
    const readonlyJson = await api(
      'GET', `/api/devices/${fixtureDeviceId}/apps/export?format=json`, undefined, READONLY_EMAIL
    )
    assert.equal(readonlyJson.status, 200, `只读 JSON 导出失败：${JSON.stringify(readonlyJson.data)}`)
    const readonlyCsv = await api(
      'GET', `/api/devices/${fixtureDeviceId}/apps/export?format=csv`, undefined, READONLY_EMAIL
    )
    assert.equal(readonlyCsv.status, 200, `只读 CSV 导出失败：${JSON.stringify(readonlyCsv.data)}`)
    assert.ok(readonlyCsv.data.includes('TitleID'), 'CSV 导出缺少表头')
    // 管理员：应用库查询与导出同样 200
    const adminLib = await api('GET', `/api/devices/${fixtureDeviceId}/apps/library`)
    assert.equal(adminLib.status, 200, `管理员应用库查询失败：${JSON.stringify(adminLib.data)}`)
    // 未知设备：404
    const missingLib = await api('GET', '/api/devices/sw-missing/apps/library', undefined, READONLY_EMAIL)
    assert.equal(missingLib.status, 404, '未知设备应用库应 404')

    // G3 素材同步：只读可查看状态/清单；触发同步与清理为写操作，只读 403
    const readonlyMedia = await api(
      'GET', `/api/devices/${fixtureDeviceId}/media-sync`, undefined, READONLY_EMAIL
    )
    assert.equal(readonlyMedia.status, 200, `只读素材同步状态查询失败：${JSON.stringify(readonlyMedia.data)}`)
    const readonlyMediaRun = await api(
      'POST', `/api/devices/${fixtureDeviceId}/media-sync`, {}, READONLY_EMAIL
    )
    assert.equal(readonlyMediaRun.status, 403, `只读触发素材同步应 403：${JSON.stringify(readonlyMediaRun.data)}`)
    const readonlyMediaClean = await api(
      'POST', `/api/devices/${fixtureDeviceId}/media-sync/cleanup`, { confirmed: true }, READONLY_EMAIL
    )
    assert.equal(readonlyMediaClean.status, 403, `只读清理平台副本应 403：${JSON.stringify(readonlyMediaClean.data)}`)
    const adminMedia = await api('GET', `/api/devices/${fixtureDeviceId}/media-sync`)
    assert.equal(adminMedia.status, 200, `管理员素材同步状态查询失败：${JSON.stringify(adminMedia.data)}`)
    const missingMedia = await api('GET', '/api/devices/sw-missing/media-sync', undefined, READONLY_EMAIL)
    assert.equal(missingMedia.status, 404, '未知设备素材同步应 404')

    // I2 健康面板：仅管理员。只读 403、匿名 401、管理员 200；响应只含聚合段落
    const readonlyHealth = await api('GET', '/api/health-panel', undefined, READONLY_EMAIL)
    assert.equal(readonlyHealth.status, 403, `只读访问健康面板应 403：${JSON.stringify(readonlyHealth.data)}`)
    const adminHealth = await api('GET', '/api/health-panel')
    assert.equal(adminHealth.status, 200, `管理员健康面板失败：${JSON.stringify(adminHealth.data)}`)
    for (const section of ['version', 'migrations', 'devices', 'tasks', 'download_jobs', 'conversion', 'device_latency', 'storage', 'logs']) {
      assert.ok(adminHealth.data[section] !== undefined, `健康面板缺少段落 ${section}`)
    }
    const anonymousHealthStatus = await fetch(`${baseUrl}/api/health-panel`).then((r) => r.status)
    assert.equal(anonymousHealthStatus, 401, '匿名访问健康面板应 401')

    // I3 接入向导：模板只读（匿名 401 / 只读 200 / 管理员 200），模板为占位符不含真实 token
    const anonTemplate = await fetch(`${baseUrl}/api/devices/onboarding/template`).then((r) => r.status)
    assert.equal(anonTemplate, 401, '匿名访问向导模板应 401')
    const readonlyTemplate = await api('GET', '/api/devices/onboarding/template', undefined, READONLY_EMAIL)
    assert.equal(readonlyTemplate.status, 200, `只读向导模板失败：${JSON.stringify(readonlyTemplate.data)}`)
    assert.ok(readonlyTemplate.data.conf_template.includes('<DEVICE_TOKEN>'), '向导模板缺少 token 占位符')
    assert.ok(readonlyTemplate.data.sd_steps.length >= 1, '向导缺少 SD 写入步骤')
    assert.ok(readonlyTemplate.data.troubleshooting.some((item) => item.code === '401'), '向导缺少 401 排查项')
    const adminTemplate = await api('GET', '/api/devices/onboarding/template')
    assert.equal(adminTemplate.status, 200, `管理员向导模板失败：${JSON.stringify(adminTemplate.data)}`)

    // I3 向导状态：只读可看（200）、匿名 401、未知设备 404；状态来自真实心跳
    const onboardPath = `/api/devices/${fixtureDeviceId}/onboarding`
    const readonlyOnboard = await api('GET', onboardPath, undefined, READONLY_EMAIL)
    assert.equal(readonlyOnboard.status, 200, `只读向导状态失败：${JSON.stringify(readonlyOnboard.data)}`)
    assert.ok(['waiting', 'connected', 'failed'].includes(readonlyOnboard.data.onboarding.state), '向导自检状态异常')
    const anonOnboard = await fetch(`${baseUrl}${onboardPath}`).then((r) => r.status)
    assert.equal(anonOnboard, 401, '匿名访问向导状态应 401')
    const missingOnboard = await api('GET', '/api/devices/sw-missing/onboarding', undefined, READONLY_EMAIL)
    assert.equal(missingOnboard.status, 404, '未知设备向导状态应 404')

    // I3 向导 conf 模板下载：匿名 401 / 只读 403 / 管理员 200；内容为占位符，不落真实 token
    const onboardConfPath = `/api/devices/${fixtureDeviceId}/onboarding/conf`
    const anonOnboardConf = await fetch(`${baseUrl}${onboardConfPath}`).then((r) => r.status)
    assert.equal(anonOnboardConf, 401, '匿名下载向导 conf 应 401')
    const readonlyOnboardConf = await api('GET', onboardConfPath, undefined, READONLY_EMAIL)
    assert.equal(readonlyOnboardConf.status, 403, `只读下载向导 conf 应 403：${JSON.stringify(readonlyOnboardConf.data)}`)
    const adminOnboardConf = await api('GET', onboardConfPath)
    assert.equal(adminOnboardConf.status, 200, `管理员下载向导 conf 失败：${JSON.stringify(adminOnboardConf.data)}`)
    assert.ok(adminOnboardConf.data.includes('<DEVICE_TOKEN>'), '向导 conf 缺少 token 占位符')
    assert.ok(!adminOnboardConf.data.includes(device.data.token), '向导 conf 泄露真实 token')
    const missingOnboardConf = await api('GET', '/api/devices/sw-missing/onboarding/conf', undefined, ADMIN_EMAIL)
    assert.equal(missingOnboardConf.status, 404, '未知设备向导 conf 应 404')

    // H4 日志刷新：触发抓取为写操作，只读 403；管理员 GET 状态返回 idle/pending/success/failed
    const readonlyLogRefresh = await api(
      'POST', `/api/devices/${fixtureDeviceId}/diagnostic-pack/log-refresh`, {}, READONLY_EMAIL
    )
    assert.equal(readonlyLogRefresh.status, 403, `只读刷新日志应 403：${JSON.stringify(readonlyLogRefresh.data)}`)
    const adminLogStatus = await api('GET', `/api/devices/${fixtureDeviceId}/diagnostic-pack/log-refresh`)
    assert.equal(adminLogStatus.status, 200, `管理员日志刷新状态查询失败：${JSON.stringify(adminLogStatus.data)}`)
    assert.ok(
      ['idle', 'pending', 'success', 'failed'].includes(adminLogStatus.data.status),
      '日志刷新状态字段异常'
    )

    // —— D46：种入重试链路夹具（瞬时可重试 / 确定性失败 / 危险动作）——
    const retryReg = await api('POST', '/api/devices/register', { device_id: 'sw-e2e-retry', firmware: 'v44' })
    assert.equal(retryReg.status, 201, `注册重试夹具设备失败：${JSON.stringify(retryReg.data)}`)
    const retryToken = retryReg.data.token
    const retryableTask = await api('POST', '/api/devices/sw-e2e-retry/dispatch', {
      action: 'install', nsp_url: 'https://box.adep.top/s/x/a.nsp',
    })
    assert.equal(retryableTask.status, 201, `下发瞬时失败任务失败：${JSON.stringify(retryableTask.data)}`)
    const retryableTaskId = retryableTask.data.task.id
    const deterministicTask = await api('POST', '/api/devices/sw-e2e-retry/dispatch', {
      action: 'install', nsp_url: 'https://box.adep.top/s/x/b.nsp',
    })
    assert.equal(deterministicTask.status, 201, `下发确定性失败任务失败：${JSON.stringify(deterministicTask.data)}`)
    const deterministicTaskId = deterministicTask.data.task.id
    const dangerTask = await api('POST', '/api/devices/sw-e2e-retry/dispatch', {
      action: 'reboot', confirmed: true,
    })
    assert.equal(dangerTask.status, 201, `下发危险动作任务失败：${JSON.stringify(dangerTask.data)}`)
    const dangerTaskId = dangerTask.data.task.id

    const repRetryable = await deviceApi(
      'POST', `/api/devices/me/tasks/${retryableTaskId}/report`,
      { state: 'failed', result_code: 56, result_msg: 'http 206 rc=56 接收错误' }, retryToken,
    )
    assert.equal(repRetryable.status, 200, `瞬时失败上报失败：${JSON.stringify(repRetryable.data)}`)
    const repDeterministic = await deviceApi(
      'POST', `/api/devices/me/tasks/${deterministicTaskId}/report`,
      { state: 'failed', result_code: 403, result_msg: 'permission denied 权限不足' }, retryToken,
    )
    assert.equal(repDeterministic.status, 200, `确定性失败上报失败：${JSON.stringify(repDeterministic.data)}`)
    const repDanger = await deviceApi(
      'POST', `/api/devices/me/tasks/${dangerTaskId}/report`,
      { state: 'failed', result_code: 28, result_msg: 'timeout 超时' }, retryToken,
    )
    assert.equal(repDanger.status, 200, `危险动作失败上报失败：${JSON.stringify(repDanger.data)}`)

    // 管理员改设置（ok）+ 只读改设置（403 denied），供操作日志页展示
    const adminSetting = await api('PUT', '/api/settings', {
      settings: { 'bt.max_active_downloads': 2 },
    })
    assert.equal(adminSetting.status, 200, `管理员保存设置失败：${JSON.stringify(adminSetting.data)}`)
    const deniedSetting = await api(
      'PUT',
      '/api/settings',
      { settings: { 'bt.max_active_downloads': 9 } },
      READONLY_EMAIL
    )
    assert.equal(deniedSetting.status, 403, `只读写设置应为 403：${JSON.stringify(deniedSetting.data)}`)

    const chromium = await loadPlaywright()
    const chromePath = findChrome()
    browser = await chromium.launch({
      headless: true,
      ...(chromePath ? { executablePath: chromePath } : {}),
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    })
    const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
    let identity = READONLY_EMAIL
    let writes = []
    const pageErrors = []
    await context.route('**/api/**', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const pathWithQuery = `${url.pathname}${url.search}`
      const method = request.method().toUpperCase()
      if (WRITE_METHODS.has(method)) writes.push({ method, path: pathWithQuery, identity })
      const headers = { ...request.headers(), ...signHeaders(method, pathWithQuery, identity) }
      await route.continue({ headers })
    })
    const page = await context.newPage()
    page.on('pageerror', (error) => pageErrors.push(String(error)))
    page.on('request', (r) => console.error(`[net] -> ${r.method()} ${r.url()}`))
    page.on('response', (r) => console.error(`[net] <- ${r.status()} ${r.url()}`))

    async function gotoPage(pathname, apiSuffix) {
      const responsePromise = page.waitForResponse(
        (resp) => resp.url().includes(apiSuffix) && resp.status() < 500,
        { timeout: 15000 }
      )
      await page.goto(`${baseUrl}${pathname}`, { waitUntil: 'domcontentloaded' })
      await responsePromise
      await page.waitForTimeout(350)
    }

    async function collectControls() {
      return page.evaluate(() => {
        const root = document.querySelector('main.content') || document.body
        const disabled = (el) => {
          if (el.disabled) return true
          if (el.getAttribute('aria-disabled') === 'true') return true
          if (
            el.matches(
              '.n-button--disabled, .n-switch--disabled, .n-base-selection--disabled, .n-input--disabled, .n-input-number--disabled'
            )
          ) {
            return true
          }
          return Boolean(
            el.closest(
              '.n-switch--disabled, .n-base-selection--disabled, .n-input--disabled, .n-input-number--disabled, .n-button--disabled'
            )
          )
        }
        const nodes = root.querySelectorAll(
          'input:not([type=hidden]), textarea, select, button, [role=switch], .n-base-selection'
        )
        return [...nodes]
          .filter((el) => el.offsetParent !== null)
          .map((el) => ({
            tag: el.tagName.toLowerCase(),
            role: el.getAttribute('role') || '',
            text: (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '')
              .trim()
              .replace(/\s+/g, ' ')
              .slice(0, 50),
            disabled: disabled(el),
            switchDisabled: el.classList.contains('n-switch--disabled'),
            ariaChecked: el.getAttribute('aria-checked'),
          }))
      })
    }

    function assertOnlyAllowedEnabled(controls, allowedTexts, pageName) {
      const unexpected = controls.filter(
        (item) => !item.disabled && !allowedTexts.some((pattern) => pattern.test(item.text))
      )
      assert.deepEqual(
        unexpected,
        [],
        `${pageName} 出现未禁用/未隐藏的可写控件：${JSON.stringify(unexpected)}`
      )
    }

    function assertNoWriteButtons(controls, forbiddenLabels, pageName) {
      const found = controls.filter((item) =>
        forbiddenLabels.some((label) => item.text === label || item.text.includes(label))
      )
      assert.deepEqual(found, [], `${pageName} 仍显示写操作按钮：${JSON.stringify(found)}`)
    }

    // —— 1. 只读身份：各页面控件审计 ——
    identity = READONLY_EMAIL

    writes = []
    await gotoPage('/settings', '/api/settings')
    assert.equal(await page.locator('.readonly-banner').count(), 1, '/settings 缺少只读横幅')
    await page.waitForResponse((r) => r.url().includes('/api/health-panel'), { timeout: 3000 }).catch(() => {})
    assert.equal(await page.locator('.health-panel').count(), 0, '只读身份不应看到健康面板')
    let controls = await collectControls()
    assertOnlyAllowedEnabled(
      controls,
      [/^(重新读取|刷新|展开告警事件|收起告警事件|展开维护报告|收起维护报告)$/],
      '/settings'
    )
    assert.equal(await page.locator('.ux-sticky-bar').count(), 1, '/settings 缺少操作优先粘性保存条')
    const settingsSwitches = controls.filter((item) => item.role === 'switch')
    assert.ok(settingsSwitches.length >= 3, '/settings 开关数量异常')
    assert.ok(settingsSwitches.every((item) => item.disabled), '/settings 存在未禁用开关')
    assert.ok(
      controls.filter((item) => item.tag === 'input' || item.tag === 'textarea').every((item) => item.disabled),
      '/settings 存在未禁用输入框'
    )
    assertNoWriteButtons(controls, ['保存设置', '立即检查并通知', 'dry-run 预览清理', '执行清理', '立即巡检'], '/settings')
    // 强制点击禁用开关，状态不能变化
    const switchBefore = await page.locator('.panel .n-switch').first().getAttribute('aria-checked')
    await page.locator('.panel .n-switch').first().click({ force: true })
    await page.waitForTimeout(250)
    const switchAfter = await page.locator('.panel .n-switch').first().getAttribute('aria-checked')
    assert.equal(switchAfter, switchBefore, '/settings 只读账号强制点击开关后状态发生变化')
    assert.deepEqual(writes, [], `/settings 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /settings：开关/输入全部禁用，强制点击无效，无写请求')

    writes = []
    await gotoPage('/publish', '/api/publish/releases')
    assert.equal(await page.locator('.readonly-banner').count(), 1, '/publish 缺少只读横幅')
    controls = await collectControls()
    assertOnlyAllowedEnabled(controls, [/^(刷新|预览|复制|关闭)$/], '/publish')
    const publishSwitches = controls.filter((item) => item.role === 'switch')
    assert.ok(publishSwitches.length >= 3, '/publish 开关数量异常')
    assert.ok(publishSwitches.every((item) => item.disabled), '/publish 存在未禁用开关')
    assert.ok(
      controls.filter((item) => item.tag === 'input' || item.tag === 'textarea' || item.tag === 'select').every(
        (item) => item.disabled
      ),
      '/publish 存在未禁用输入控件'
    )
    assertNoWriteButtons(controls, ['保存配置', '轮换访问令牌', '重建发布', '回滚到此版本'], '/publish')
    const pubSwitchBefore = await page.locator('.panel .n-switch').first().getAttribute('aria-checked')
    await page.locator('.panel .n-switch').first().click({ force: true })
    await page.waitForTimeout(250)
    const pubSwitchAfter = await page.locator('.panel .n-switch').first().getAttribute('aria-checked')
    assert.equal(pubSwitchAfter, pubSwitchBefore, '/publish 只读账号强制点击开关后状态发生变化')
    assert.deepEqual(writes, [], `/publish 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /publish：开关/输入/多选全部禁用，强制点击无效，无写请求')

    writes = []
    await gotoPage('/sources', '/api/catalog/sources')
    assert.equal(await page.locator('.readonly-banner').count(), 1, '/sources 缺少只读横幅')
    controls = await collectControls()
    assertOnlyAllowedEnabled(controls, [/^刷新$/], '/sources')
    assertNoWriteButtons(controls, ['新增上游源', '立即同步全部', '编辑', '删除', '同步', '测试'], '/sources')
    assert.deepEqual(writes, [], `/sources 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /sources：写按钮全部隐藏，无写请求')

    writes = []
    await gotoPage('/library', '/api/library/games')
    assert.equal(await page.locator('.readonly-banner').count(), 1, '/library 缺少只读横幅')
    controls = await collectControls()
    assertOnlyAllowedEnabled(controls, [/^刷新$/, /^自建游戏（\d+）$/, /^复制磁力$/], '/library')
    assertNoWriteButtons(controls, ['制作磁力', '新建自建游戏', '编辑详情 / 截图', '删除'], '/library')
    assert.deepEqual(writes, [], `/library 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /library：写入口全部隐藏，无写请求')

    writes = []
    await gotoPage('/tasks', '/api/tasks')
    controls = await collectControls()
    assertOnlyAllowedEnabled(
      controls,
      [/^刷新$/, /^复制磁力$/, /^(停止自动刷新|开启自动刷新)$/, /^搜索任务标题或 btih$/],
      '/tasks'
    )
    assert.ok((await page.locator('.ux-anchor.is-active').count()) >= 1, '/tasks 缺少状态筛选条')
    assertNoWriteButtons(
      controls,
      ['导入已有数据', '添加任务', '暂停', '取消排队', '恢复', '重校验', '限速 / 做种', '创建分享', '删除'],
      '/tasks'
    )
    assert.deepEqual(writes, [], `/tasks 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /tasks：任务写操作全部隐藏，保留复制磁力，无写请求')

    writes = []
    await gotoPage('/shares', '/api/shares')
    controls = await collectControls()
    assertOnlyAllowedEnabled(controls, [/^刷新$/, /^复制$/], '/shares')
    assertNoWriteButtons(controls, ['撤销'], '/shares')
    assert.ok((await page.locator('.share-card').count()) >= 1, '/shares 未加载到夹具分享数据')
    assert.deepEqual(writes, [], `/shares 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /shares：撤销按钮隐藏，保留复制，无写请求')

    writes = []
    await gotoPage('/devices', '/api/devices')
    controls = await collectControls()
    assertNoWriteButtons(
      controls,
      [
        '添加 Switch 设备',
        '下发',
        '复制配置',
        '下载配置',
        '下载部署包',
        '重置 Token',
        '重置 Token 并生成配置',
        '删除',
        '重命名',
        '复制 Token',
        '下载 sysmodule',
        '下载 tseed-bridge',
        '下载安装脚本',
        '下载 SHA256SUMS',
        '导出诊断包',
        '刷新日志',
        '拉取新相册素材 / 增量同步',
        '清理平台副本',
        '下载配置模板',
        '下载 remote.conf（含 Token）',
      ],
      '/devices'
    )
    assert.ok((await page.locator('.share-card').count()) >= 1, '/devices 未加载到夹具设备')
    assert.ok((await page.locator('text=待接入').count()) >= 1, '/devices 未显示预配设备状态')
    assert.ok((await page.locator('text=接入教程').count()) >= 1, '/devices 缺少接入教程')
    assert.ok(await page.getByRole('button', { name: '接入新设备' }).isVisible(), '只读 /devices 缺少向导入口')
    assert.ok((await page.locator('.stats-panel').count()) === 1, '/devices 缺少运维统计面板')
    assert.ok((await page.locator('.obs-panel').count()) === 1, '/devices 缺少 E4 可观测性面板')
    assert.ok((await page.locator('text=在线率').count()) >= 1, '/devices 统计面板缺少在线率')
    assert.ok((await page.getByRole('button', { name: '重试' }).count()) === 0, '只读账号不应看到失败项重试按钮')
    assert.ok(
      await page.evaluate(() => {
        const card = document.querySelector('.device-card')
        const ops = document.querySelector('.ops-drawer-bar')
        return Boolean(card && ops && (card.compareDocumentPosition(ops) & Node.DOCUMENT_POSITION_FOLLOWING))
      }),
      '/devices 设备卡片应排在运维统计与日志面板之前'
    )
    assert.ok(await page.getByRole('button', { name: '展开运维面板' }).isVisible(), '/devices 运维日志默认应折叠')
    // I3 向导：只读可打开，可见步骤与说明；下载/生成入口全部隐藏
    await page.getByRole('button', { name: '接入新设备' }).click()
    await page.waitForTimeout(300)
    assert.ok((await page.locator('.onb-step-chip').count()) === 4, '向导步骤数量异常')
    await page.getByRole('button', { name: '下一步', exact: true }).click()
    await page.waitForTimeout(200)
    assert.ok((await page.getByRole('button', { name: '下载配置模板' }).count()) === 0, '只读向导不应显示配置模板下载')
    assert.ok((await page.getByRole('button', { name: '下载 remote.conf（含 Token）' }).count()) === 0, '只读向导不应显示真实配置下载')
    await page.getByRole('button', { name: '下一步', exact: true }).click()
    await page.waitForTimeout(200)
    await page.getByRole('button', { name: '下一步', exact: true }).click()
    await page.waitForTimeout(300)
    await page.getByRole('button', { name: '完成' }).click()
    await page.waitForTimeout(200)
    assert.deepEqual(writes, [], `/devices 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /devices：添加入口/配置下载/重置/删除/下发全部隐藏，无写请求')

    writes = []
    await gotoPage('/games', '/api/catalog/games')
    controls = await collectControls()
    assertNoWriteButtons(controls, ['加入任务', '加入下载任务'], '/games')
    assert.ok(
      controls.some((item) => item.tag === 'input' && !item.disabled),
      '/games 只读账号应仍可使用搜索框'
    )
    assert.deepEqual(writes, [], `/games 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /games：搜索等只读控件可用，写入口隐藏，无写请求')

    writes = []
    await gotoPage('/audit', '/api/audit-logs')
    const auditText = await page.locator('.audit-table').innerText()
    assert.ok(auditText.includes(ADMIN_EMAIL), '操作日志缺少管理员记录')
    assert.ok(auditText.includes(READONLY_EMAIL), '操作日志缺少只读账号被拒记录')
    assert.ok(auditText.includes('修改系统设置'), '操作日志缺少“修改系统设置”动作')
    assert.ok(auditText.includes('已拒绝'), '操作日志缺少“已拒绝”结果')
    controls = await collectControls()
    const auditUnexpected = controls.filter(
      (item) =>
        !item.disabled &&
        !(
          /^(刷新|查询|仅看失败|显示全部)$/.test(item.text) ||
          /^全部(操作类型|结果)$/.test(item.text) ||
          item.tag === 'input'
        )
    )
    assert.deepEqual(auditUnexpected, [], `/audit 出现未禁用/未隐藏的可写控件：${JSON.stringify(auditUnexpected)}`)
    assert.deepEqual(writes, [], `/audit 只读页面产生了写请求：${JSON.stringify(writes)}`)
    log('只读 /audit：可见管理员写操作与只读被拒记录')

    // —— 2. 管理员身份：同一批页面控件应可用 ——
    identity = ADMIN_EMAIL
    pageErrors.length = 0

    await gotoPage('/settings', '/api/settings')
    assert.equal(await page.locator('.readonly-banner').count(), 0, '管理员 /settings 不应出现只读横幅')
    await page.waitForResponse((r) => r.url().includes('/api/health-panel'), { timeout: 3000 }).catch(() => {})
    await page.locator('.health-panel').waitFor({ timeout: 5000 })
    assert.equal(await page.locator('.health-panel').count(), 1, '管理员 /settings 缺少健康面板')
    assert.ok(
      (await page.locator('.health-panel').textContent()).includes('平台与设备健康'),
      '健康面板标题缺失'
    )
    assert.ok(
      (await page.locator('.health-panel').textContent()).includes('迁移'),
      '健康面板缺少迁移状态段落'
    )
    controls = await collectControls()
    assert.ok(
      controls.filter((item) => item.role === 'switch').every((item) => !item.disabled),
      '管理员 /settings 开关未启用'
    )
    assert.ok(
      controls.filter((item) => item.tag === 'input' || item.tag === 'textarea').every((item) => !item.disabled),
      '管理员 /settings 输入框未启用'
    )
    assert.ok(await page.getByRole('button', { name: '保存设置' }).isVisible(), '管理员 /settings 缺少保存按钮')
    for (const label of ['dry-run 预览清理', '执行清理', '立即巡检']) {
      assert.ok(
        (await page.getByRole('button', { name: label }).count()) > 0,
        `管理员 /settings 缺少 F3 维护按钮：${label}`
      )
    }

    await gotoPage('/publish', '/api/publish/releases')
    assert.equal(await page.locator('.readonly-banner').count(), 0, '管理员 /publish 不应出现只读横幅')
    controls = await collectControls()
    assert.ok(
      controls.filter((item) => item.role === 'switch').length >= 3 &&
        controls.filter((item) => item.role === 'switch').every((item) => !item.disabled),
      '管理员 /publish 开关未启用'
    )
    assert.ok(await page.getByRole('button', { name: '保存配置' }).isVisible(), '管理员 /publish 缺少保存配置按钮')
    assert.ok(
      await page.getByRole('button', { name: '轮换访问令牌' }).isVisible(),
      '管理员 /publish 缺少轮换访问令牌按钮'
    )

    await gotoPage('/sources', '/api/catalog/sources')
    assert.equal(await page.locator('.readonly-banner').count(), 0, '管理员 /sources 不应出现只读横幅')
    for (const label of ['新增上游源', '立即同步全部', '编辑', '删除', '同步', '测试']) {
      assert.ok(
        (await page.getByRole('button', { name: label, exact: true }).count()) > 0,
        `管理员 /sources 缺少按钮：${label}`
      )
    }

    await gotoPage('/library', '/api/library/games')
    assert.equal(await page.locator('.readonly-banner').count(), 0, '管理员 /library 不应出现只读横幅')
    assert.ok((await page.getByRole('button', { name: '制作磁力', exact: true }).count()) > 0, '管理员 /library 缺少制作磁力入口')

    await gotoPage('/tasks', '/api/tasks')
    assert.ok((await page.getByRole('button', { name: '导入已有数据' }).count()) > 0, '管理员 /tasks 缺少导入已有数据')
    assert.ok((await page.getByRole('button', { name: '创建分享' }).count()) > 0, '管理员 /tasks 缺少创建分享')

    await gotoPage('/shares', '/api/shares')
    assert.ok((await page.getByRole('button', { name: '撤销' }).count()) > 0, '管理员 /shares 缺少撤销按钮')

    // 管理员设备页：添加设备 → 创建结果弹窗 → 卡片可操作
    writes = []
    await gotoPage('/devices', '/api/devices')
    assert.equal(await page.locator('.readonly-banner').count(), 0, '管理员 /devices 不应出现只读横幅')
    assert.ok((await page.locator('.obs-panel').count()) === 1, '管理员 /devices 缺少 E4 可观测性面板')
    assert.ok(await page.getByRole('button', { name: '添加 Switch 设备' }).isVisible(), '管理员 /devices 缺少添加按钮')
    assert.ok(await page.getByRole('button', { name: '接入新设备' }).isVisible(), '管理员 /devices 缺少向导入口')
    assert.ok((await page.getByRole('button', { name: '复制配置' }).count()) > 0, '管理员 /devices 缺少复制配置按钮')
    assert.ok((await page.getByRole('button', { name: '下载配置' }).count()) > 0, '管理员 /devices 缺少下载配置按钮')
    assert.ok((await page.getByRole('button', { name: '下载部署包' }).count()) > 0, '管理员 /devices 缺少下载部署包按钮')
    assert.ok((await page.getByRole('button', { name: '导出诊断包' }).count()) > 0, '管理员 /devices 缺少导出诊断包按钮')
    assert.ok((await page.getByRole('button', { name: '刷新日志' }).count()) > 0, '管理员 /devices 缺少刷新日志按钮')
    assert.ok((await page.getByRole('button', { name: '重置 Token' }).count()) > 0, '管理员 /devices 缺少重置 Token 按钮')

    // I1 任务时间线：种子已完成任务 → 展开任务面板 → 展开时间线，五阶段与汇总行渲染
    const seedCard = page.locator('#device-sw-e2e-job')
    await seedCard.waitFor({ state: 'visible', timeout: 5000 })
    const seedJobsToggle = seedCard.locator('.device-subpanel-head button', { hasText: '展开查看' }).first()
    if (await seedJobsToggle.count()) await seedJobsToggle.click()
    const seedJobRow = seedCard.locator('.job-row', { hasText: 'timeline-demo.nsp' })
    await seedJobRow.waitFor({ state: 'visible', timeout: 5000 })
    await seedJobRow.getByRole('button', { name: '时间线' }).click()
    const seedTimeline = seedJobRow.locator('.job-timeline')
    await seedTimeline.locator('.job-timeline-stage').first().waitFor({ state: 'visible', timeout: 5000 })
    for (const stageLabel of ['下载', '转换', '派发', '安装', '清理']) {
      assert.ok(
        await seedTimeline.locator('.stage-body', { hasText: stageLabel }).count() === 1,
        `时间线缺少阶段 ${stageLabel}`,
      )
    }
    assert.ok(await seedTimeline.getByText('总耗时').count() === 1, '时间线缺少汇总行')
    assert.ok(await seedJobRow.getByRole('button', { name: '重试' }).count() === 0, '已完成任务不应出现重试按钮')
    await page.getByRole('button', { name: '添加 Switch 设备' }).click()
    await page.waitForTimeout(200)
    const nameInput = page.locator('.n-modal input').first()
    await nameInput.fill('E2E 新 Switch')
    const createResp = page.waitForResponse(
      (resp) => resp.url().endsWith('/api/devices') && resp.request().method() === 'POST',
      { timeout: 10000 }
    )
    await page.getByRole('button', { name: '创建', exact: true }).click()
    const createdResp = await createResp
    assert.equal(createdResp.status(), 201, '创建 Switch 设备失败')
    await page.waitForTimeout(350)
    const dialog = page.getByRole('dialog')
    assert.ok(await dialog.getByRole('button', { name: '复制 Token' }).isVisible(), '创建结果弹窗缺少复制 Token')
    assert.ok(await dialog.getByRole('button', { name: '复制配置' }).isVisible(), '创建结果弹窗缺少复制配置')
    assert.ok(await dialog.getByRole('button', { name: '下载 remote.conf' }).isVisible(), '创建结果弹窗缺少下载 remote.conf')
    assert.ok(await dialog.getByRole('button', { name: '下载一键部署包' }).isVisible(), '创建结果弹窗缺少下载部署包')
    await dialog.getByRole('button', { name: '完成' }).click()
    await page.waitForTimeout(300)
    assert.ok((await page.locator('text=E2E 新 Switch').count()) >= 1, '新建设备未出现在列表')
    assert.ok(writes.some((item) => item.method === 'POST' && item.path === '/api/devices'), '未产生创建设备写请求')
    log('管理员 /devices：可添加设备并展示 token/配置/部署包操作')

    // —— D46：管理员重试链路浏览器回归（二次确认 → 重派 / 确定性失败拒绝 / 危险动作禁止）——
    assert.ok(await page.getByRole('button', { name: '展开运维面板' }).isVisible(), '运维面板默认应折叠')
    await page.getByRole('button', { name: '展开运维面板' }).click()
    const showAllRetryBtn = page.locator('#ops-retry .show-more-btn')
    if (await showAllRetryBtn.count()) await showAllRetryBtn.click()
    const retryableRow = page.locator('.retry-row', { hasText: `任务 #${retryableTaskId}` })
    assert.ok(await retryableRow.count() === 1, `未找到瞬时失败任务 #${retryableTaskId} 的重试入口`)
    await retryableRow.getByRole('button', { name: '重试' }).click()
    const positiveBtn = page.locator('.n-dialog__action .n-button--warning-type')
    await positiveBtn.waitFor({ state: 'visible', timeout: 5000 })
    const retryRespPromise = page.waitForResponse(
      (resp) => resp.url().includes(`/tasks/${retryableTaskId}/retry`) && resp.request().method() === 'POST',
      { timeout: 10000 }
    )
    await positiveBtn.click()
    const retryResp = await retryRespPromise
    assert.equal(retryResp.status(), 200, `瞬时失败任务重试应 200：${retryResp.status()}`)
    await page.waitForTimeout(300)
    // 重派后该任务不再出现在失败重试列表
    assert.ok(
      (await page.locator('.retry-row', { hasText: `任务 #${retryableTaskId}` }).count()) === 0,
      '重派后瞬时失败任务仍残留在重试列表'
    )

    const detRow = page.locator('.retry-row', { hasText: `任务 #${deterministicTaskId}` })
    assert.ok(await detRow.count() === 1, `未找到确定性失败任务 #${deterministicTaskId} 的重试入口`)
    await detRow.getByRole('button', { name: '重试' }).click()
    const detBtn = page.locator('.n-dialog__action .n-button--warning-type')
    await detBtn.waitFor({ state: 'visible', timeout: 5000 })
    const detRespPromise = page.waitForResponse(
      (resp) => resp.url().includes(`/tasks/${deterministicTaskId}/retry`) && resp.request().method() === 'POST',
      { timeout: 10000 }
    )
    await detBtn.click()
    const detResp = await detRespPromise
    assert.equal(detResp.status(), 400, `确定性失败任务重试应 400：${detResp.status()}`)
    await page.waitForTimeout(200)
    assert.ok(
      (await page.locator('.retry-row', { hasText: `任务 #${deterministicTaskId}` }).count()) === 1,
      '确定性失败任务被错误重派'
    )

    // 危险动作（reboot）后端强制拒绝，不进入重试白名单
    const dangerRetry = await api('POST', `/api/devices/sw-e2e-retry/tasks/${dangerTaskId}/retry`, { confirmed: true })
    assert.equal(dangerRetry.status, 400, `危险动作重试应 400：${dangerRetry.status}`)
    assert.equal(dangerRetry.data.error.code, 'TSB_ACTION_NOT_RETRYABLE')
    log('D46 管理员重试链路：瞬时失败二次确认后重派、确定性失败 400 拒绝、危险动作禁止重试')
    log('管理员身份：配置页无只读横幅，开关/输入/写按钮均可用')

    assert.deepEqual(pageErrors, [], `页面出现未捕获异常：${JSON.stringify(pageErrors)}`)
    log('E2E 全部通过')
  } catch (error) {
    failed = true
    console.error(`[readonly-audit] 失败：${error?.stack || error}`)
    if (logs.length) console.error(`[readonly-audit] 夹具日志：\n${logs.join('')}`)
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
    if (process.env.TSB_E2E_KEEP !== '1') {
      try {
        fs.rmSync(dataRoot, { recursive: true, force: true })
      } catch {
        // ignore
      }
    } else {
      log(`保留数据目录：${dataRoot}`)
    }
  }
  if (failed) process.exitCode = 1
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})