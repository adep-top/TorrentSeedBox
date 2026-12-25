#!/usr/bin/env node
/**
 * 设备健康面板视觉 E2E（docs/17 §P P1）。
 *
 * 把 §O 一次性 QA 脚本沉淀成可复跑回归：隔离临时库 + 本地 gateway 夹具（
 * `e2e/serve_health_fixture.py` 种 4 类通道状态 + 时钟三档 + 旧固件 unknown 行），
 * Playwright headless 在 1440×1000 与 390×844 两视口、管理员与只读两身份下走查：
 *
 * 1. `/settings` 健康面板：面板存在；通道健康异常置顶顺序 suspect→backlog→sleeping→ok；
 *    固件分组当前固件置顶、历史 unknown 最后；窗口口径说明（window_note）可见；
 *    无横向溢出/文字截断；`console` 无 error、无未捕获异常；
 * 2. `/devices`：通道健康短提示存在且与面板结论一致；折叠子面板展开后不挤压、无截断；
 * 3. `/onboarding` 与设备详情入口可用；
 * 4. 只读身份：健康面板与其内部数据（轮询间隔/时钟偏差）不可见、不产生写请求。
 *
 * 运行前提：`cd service/web && bun run build`（产出 service/web/dist）与
 * `service/.venv/bin/python`（uvicorn/fastapi）。Playwright 依赖已随 `bun install` 安装
 * （devDependencies 锁定 1.65.1）；模块寻源与缺依赖兜底共用 `e2e/lib/playwright.mjs`：
 * `PLAYWRIGHT_MODULE` → 本机 node_modules → adep pnpm 缓存（遗留兜底）；浏览器优先本机 Chrome。
 *
 * 用法：`cd service/web && bun run e2e:health-panel`
 * 环境变量：
 * - `TSB_E2E_ARTIFACTS`：截图与摘要输出目录（缺省落临时目录；失败时保留并打印路径）
 * - `TSB_E2E_KEEP=1`：成功也保留临时库与截图（排查用）
 * - `TSB_E2E_PYTHON` / `TSB_E2E_CHROME` / `PLAYWRIGHT_MODULE`：覆盖解释器与浏览器路径
 * - `TSB_E2E_ALLOW_SKIP=1`：缺依赖/缺浏览器时打印 `SKIP: <原因>` 并 exit 0（默认硬失败 exit 1）
 * - `TSB_E2E_SINGLE_VIEWPORT=1`：降级为仅 1440×1000 单视口（CI 网络/磁盘受限时用；断言不删减）
 * - `TSB_E2E_ADMIN_ONLY=1`：降级为仅管理员身份（CI 受限时用；只读身份断言不在本次组合内）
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
const FIXTURE_SCRIPT = path.join(__dirname, 'serve_health_fixture.py')
const SECRET = 'e2e-gateway-secret-0123456789'
const ADMIN_EMAIL = 'admin@e2e.test'
const READONLY_EMAIL = 'guest@e2e.test'
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])
const ALL_VIEWPORTS = [
  { name: '1440x1000', width: 1440, height: 1000 },
  { name: '390x844', width: 390, height: 844 },
]
// CI 网络/磁盘受限时可用 TSB_E2E_SINGLE_VIEWPORT=1 降级为仅 1440×1000 单视口（断言不删减）
const VIEWPORTS = process.env.TSB_E2E_SINGLE_VIEWPORT === '1' ? [ALL_VIEWPORTS[0]] : ALL_VIEWPORTS
const ALL_ROLES = [
  { name: 'admin', email: ADMIN_EMAIL, writable: true },
  { name: 'guest', email: READONLY_EMAIL, writable: false },
]
// CI 受限时可用 TSB_E2E_ADMIN_ONLY=1 降级为仅管理员身份（只读组合断言不在本次运行内）
const ROLES = process.env.TSB_E2E_ADMIN_ONLY === '1' ? ALL_ROLES.slice(0, 1) : ALL_ROLES
// 通道健康异常置顶顺序（与 SettingsView 的 CHANNEL_STATE_ORDER 一致）
const STATE_ORDER = { suspect: 0, backlog: 1, sleeping: 2, ok: 3 }

function log(message) {
  console.log(`[health-panel-visual] ${message}`)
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
      // 还没起来
    }
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw new Error(`夹具服务启动超时：\n${logs.join('')}`)
}

/** 元素级截断/溢出检测：overflow 裁剪掉文字、或内容超出视口宽度都算问题。 */
async function collectClipped(page, selector) {
  return page.evaluate((rootSelector) => {
    const issues = []
    const root = document.querySelector(rootSelector)
    if (!root) return [{ kind: 'root-missing', selector: rootSelector }]
    const overflowX = (el) => {
      const style = getComputedStyle(el)
      return style.overflowX === 'hidden' || style.overflow === 'hidden'
    }
    for (const el of root.querySelectorAll('*')) {
      const text = (el.textContent || '').trim()
      if (!text) continue
      if (el.closest('.ux-scroll, .n-scrollbar-container, .channel-trend-scroll')) continue
      if (overflowX(el) && el.scrollWidth > el.clientWidth + 1) {
        issues.push({
          kind: 'text-clipped',
          tag: el.tagName.toLowerCase(),
          cls: String(el.className || ''),
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
          text: text.slice(0, 60),
        })
      }
      const rect = el.getBoundingClientRect()
      if (rect.width > 0 && rect.right > window.innerWidth + 1) {
        issues.push({
          kind: 'out-of-viewport',
          tag: el.tagName.toLowerCase(),
          cls: String(el.className || ''),
          right: Math.round(rect.right),
          viewport: window.innerWidth,
          text: text.slice(0, 60),
        })
      }
    }
    if (document.documentElement.scrollWidth > window.innerWidth + 1) {
      issues.push({
        kind: 'page-horizontal-overflow',
        scrollWidth: document.documentElement.scrollWidth,
        viewport: window.innerWidth,
      })
    }
    return issues
  }, selector)
}

const IGNORABLE_CONSOLE = [/favicon/i, /^Failed to load resource: the server responded with a status of 403/]

function isIgnorableConsoleError(text, url = '') {
  // 已知夹具限制：浏览器 WebSocket 握手无法携带网关签名头，/api/ws 在 gateway 模式下必然 403；
  // 这是夹具鉴权方式的限制（readonly-audit 同样不校验 console），不是界面缺陷。
  // 403 资源类控制台报错统一忽略，改为在 response 监听里逐个核对 403 的具体路径。
  if (url.includes('/api/ws')) return true
  if (/WebSocket connection to 'ws/i.test(text)) return true
  return IGNORABLE_CONSOLE.some((pattern) => pattern.test(text))
}

async function main() {
  assert.ok(fs.existsSync(path.join(DIST_DIR, 'index.html')), '请先构建前端：cd service/web && bun run build')
  const python = process.env.TSB_E2E_PYTHON || path.join(SERVICE_DIR, '.venv', 'bin', 'python')
  assert.ok(fs.existsSync(python), `缺少 Python 环境：${python}`)

  const port = await freePort()
  const baseUrl = `http://127.0.0.1:${port}`
  const stamp = new Date().toISOString().replace(/[:.]/g, '-')
  const dataRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tsb-e2e-health-'))
  const artifactsDir = process.env.TSB_E2E_ARTIFACTS
    ? path.resolve(process.env.TSB_E2E_ARTIFACTS)
    : path.join(dataRoot, 'artifacts')
  fs.mkdirSync(artifactsDir, { recursive: true })
  const logs = []
  const summary = {
    started_at: stamp,
    base_url: baseUrl,
    viewports: VIEWPORTS.map((v) => v.name),
    roles: ROLES.map((r) => r.name),
    steps: [],
    issues: [],
  }
  const reportSummary = (fields) => {
    Object.assign(summary, fields)
    summary.finished_at = new Date().toISOString()
    try {
      fs.writeFileSync(path.join(artifactsDir, 'report.json'), JSON.stringify(summary, null, 2))
    } catch {
      // 落盘失败不阻断 skip 路径
    }
  }

  // 缺依赖/缺浏览器在此 fail-fast：硬失败（默认）或按 TSB_E2E_ALLOW_SKIP=1 记 SKIP 并写 report.json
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
    if (error instanceof PlaywrightUnavailable) failOrSkip(error, { report: reportSummary })
    throw error
  }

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

    async function api(method, pathWithQuery, email = ADMIN_EMAIL) {
      const response = await fetch(`${baseUrl}${pathWithQuery}`, {
        method,
        headers: signHeaders(method, pathWithQuery, email),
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

    // —— 先核对服务端事实，浏览器断言据此比对（不写死期望值，避免夹具漂移） ——
    const panel = await api('GET', '/api/health-panel?window_min=30')
    assert.equal(panel.status, 200, `管理员读取健康面板失败：${JSON.stringify(panel.data)}`)
    const channel = panel.data.channel_health
    const latency = panel.data.device_latency
    const byId = Object.fromEntries(channel.devices.map((d) => [d.device_id, d.state]))
    assert.deepEqual(
      byId,
      { 'sw-e2e-ok': 'ok', 'sw-e2e-sleeping': 'sleeping', 'sw-e2e-suspect': 'suspect', 'sw-e2e-backlog': 'backlog' },
      `夹具通道分类与预期不符：${JSON.stringify(byId)}`
    )
    const expectedOrder = [...channel.devices]
      .sort((a, b) => {
        const oa = STATE_ORDER[a.state] ?? 9
        const ob = STATE_ORDER[b.state] ?? 9
        return oa !== ob ? oa - ob : String(a.device_id).localeCompare(String(b.device_id))
      })
      .map((d) => d.device_id)
    assert.deepEqual(expectedOrder.slice(0, 1), ['sw-e2e-suspect'], '样本未覆盖异常置顶场景')
    assert.equal(channel.window_min, 30)
    assert.ok(channel.window_note && channel.window_note.includes('30 分钟'), '接口缺少 window_note（§P P2）')
    assert.equal(latency.time_sync.status, 'notice', `时钟偏差等级应为 notice：${JSON.stringify(latency.time_sync)}`)

    // Q2 通道健康趋势：7 天桶齐全、份额自洽、时钟/轮询样本字段在位
    const trend = panel.data.channel_trend
    assert.ok(trend, '健康面板缺少 channel_trend')
    assert.equal(trend.days, 7)
    assert.equal(trend.timezone, 'Asia/Shanghai')
    assert.equal(trend.buckets.length, trend.days, '趋势日格数与 days 不符（夹具应每天都有样本）')
    for (const bucket of trend.buckets) {
      const shareSum = Object.values(bucket.shares).reduce((sum, v) => sum + (v ?? 0), 0)
      assert.ok(Math.abs(shareSum - 1) < 1e-3, `趋势日 ${bucket.day} 份额和不为 1：${shareSum}`)
      assert.ok(bucket.poll_gap && 'sample_count' in bucket.poll_gap, `趋势日 ${bucket.day} 缺 poll_gap`)
      assert.ok(bucket.time_sync && 'offset_sec' in bucket.time_sync, `趋势日 ${bucket.day} 缺 time_sync`)
    }
    log(`服务端事实：trend buckets=${trend.buckets.length} days=${trend.days}`)
    const fwKeys = Object.keys(latency.by_firmware || {})
    assert.ok(fwKeys.includes('unknown'), '夹具缺少历史未知固件分组')
    assert.ok(fwKeys.includes(latency.current_firmware), '夹具缺少当前固件分组')
    log(`服务端事实：states=${JSON.stringify(byId)} current_firmware=${latency.current_firmware} fw_groups=${fwKeys.join(',')}`)

    const wide = await api('GET', '/api/health-panel?window_min=1440')
    assert.equal(wide.status, 200)
    assert.equal(wide.data.channel_health.window_min, 1440)
    assert.ok(wide.data.channel_health.window_note.includes('1440'), '1440 窗口缺少窗口说明')
    assert.ok(wide.data.channel_health.baseline, '1440 窗口缺少 30 分钟基线对照')
    summary.windows = { narrow: channel.summary, wide: wide.data.channel_health.summary, baseline: wide.data.channel_health.baseline }

    // 只读身份不得读取健康面板（内部数据）
    const guestPanel = await api('GET', '/api/health-panel?window_min=30', READONLY_EMAIL)
    assert.equal(guestPanel.status, 403, `只读账号不应读到健康面板：${guestPanel.status}`)

    let launchError = null
    try {
      browser = await chromium.launch({
        headless: true,
        ...(chromePath ? { executablePath: chromePath } : {}),
        args: ['--no-sandbox', '--disable-dev-shm-usage'],
      })
    } catch (error) {
      launchError = classifyLaunchError(error)
      if (launchError instanceof PlaywrightUnavailable) failOrSkip(launchError, { report: reportSummary })
      throw launchError
    }

    for (const role of ROLES) {
      for (const viewport of VIEWPORTS) {
        const context = await browser.newContext({ viewport: { width: viewport.width, height: viewport.height } })
        const writes = []
        const consoleErrors = []
        const pageErrors = []
        await context.route('**/api/**', async (route) => {
          const request = route.request()
          const url = new URL(request.url())
          const pathWithQuery = `${url.pathname}${url.search}`
          const method = request.method().toUpperCase()
          if (WRITE_METHODS.has(method)) writes.push({ method, path: pathWithQuery })
          await route.continue({
            headers: { ...request.headers(), ...signHeaders(method, pathWithQuery, role.email) },
          })
        })
        const page = await context.newPage()
        page.on('console', (msg) => {
          if (msg.type() !== 'error') return
          const text = msg.text()
          const location = msg.location() || {}
          if (!isIgnorableConsoleError(text, location.url || '')) consoleErrors.push(text)
        })
        page.on('pageerror', (error) => pageErrors.push(String(error)))
        const forbidden = []
        page.on('response', (resp) => {
          if (resp.status() !== 403) return
          try {
            forbidden.push(new URL(resp.url()).pathname)
          } catch {
            forbidden.push(resp.url())
          }
        })

        const tag = `${role.name}-${viewport.name}`
        const shot = async (name, target) => {
          const file = path.join(artifactsDir, `${tag}-${name}.png`)
          if (target) {
            await target.screenshot({ path: file })
          } else {
            await page.screenshot({ path: file, fullPage: true })
          }
          return file
        }
        const goto = async (pathname, apiSuffix, status = 200) => {
          const waitResponse = page.waitForResponse(
            (resp) => resp.url().includes(apiSuffix) && resp.status() === status,
            { timeout: 20000 }
          )
          await page.goto(`${baseUrl}${pathname}`, { waitUntil: 'domcontentloaded' })
          await waitResponse
          await page.waitForTimeout(350)
        }

        if (role.writable) {
          await goto('/settings', '/api/health-panel')
          const panelEl = page.locator('.health-panel')
          await panelEl.waitFor({ state: 'visible', timeout: 10000 })
          await shot('settings-full')

          // 通道健康：异常置顶顺序
          const domOrder = await page.$$eval('.channel-health-item', (nodes) =>
            nodes.map((node) => ({
              deviceId: node.getAttribute('data-device-id'),
              state: node.getAttribute('data-state'),
            }))
          )
          assert.equal(domOrder.length, channel.devices.length, `通道健康卡片数量不符：${domOrder.length}`)
          assert.deepEqual(
            domOrder.map((item) => item.deviceId),
            expectedOrder,
            `通道健康未按异常置顶顺序渲染：${JSON.stringify(domOrder)}`
          )
          assert.equal(domOrder[0].state, 'suspect', '可疑设备未置顶')
          assert.equal(domOrder[domOrder.length - 1].state, 'ok', '正常设备未置底')

          // Q2 通道健康趋势：日格数=days、sparkline 有点、窄屏卡片内横向滚动
          const trendDayCount = await page.locator('.channel-trend-day').count()
          assert.equal(trendDayCount, trend.buckets.length, '趋势日格数与服务端不符')
          const sparkPoints = await page.locator('.channel-trend-spark circle').count()
          assert.ok(sparkPoints > 0, '时钟偏差 sparkline 无数据点')
          const trendScroll = await page.locator('.channel-trend-scroll').evaluate((el) => ({
            scrollWidth: el.scrollWidth,
            clientWidth: el.clientWidth,
          }))
          assert.ok(trendScroll.scrollWidth >= trendScroll.clientWidth - 1, '趋势条容器宽度异常')
          if (viewport.width < 500) {
            assert.ok(trendScroll.scrollWidth > trendScroll.clientWidth, '窄屏趋势条应在卡片内横向滚动')
          }

          // 固件分组：当前固件置顶、历史 unknown 最后
          const fwOrder = await page.$$eval('.latency-firmware-group', (nodes) =>
            nodes.map((node) => node.getAttribute('data-firmware-key'))
          )
          assert.ok(fwOrder.length >= 2, `固件分组未渲染：${JSON.stringify(fwOrder)}`)
          assert.equal(fwOrder[0], latency.current_firmware, `当前固件未置顶：${JSON.stringify(fwOrder)}`)
          assert.equal(fwOrder[fwOrder.length - 1], 'unknown', `历史未知固件未置底：${JSON.stringify(fwOrder)}`)

          // 窗口口径说明（§P P2）必须可见，避免大窗口结论被误读成故障
          const windowNote = await page.locator('.channel-window-note').first().innerText()
          assert.ok(windowNote.includes('窗口'), `窗口口径说明缺失：${windowNote}`)

          // 时钟偏差行（notice 档）+ 通道健康文案不互相矛盾
          const panelText = await panelEl.innerText()
          assert.ok(panelText.includes('设备时钟偏差'), '健康面板缺少设备时钟偏差行')
          assert.ok(panelText.includes('留意'), '时钟偏差 notice 标签未渲染')
          assert.ok(panelText.includes('休眠中'), '休眠设备标签未渲染')

          const clipped = await collectClipped(page, '.health-panel')
          assert.deepEqual(clipped, [], `健康面板存在截断/溢出：${JSON.stringify(clipped)}`)
          await shot('settings-health-panel', panelEl)
          summary.steps.push({ tag, page: '/settings', channel_order: domOrder.map((d) => d.state), fw_order: fwOrder })

          await goto('/devices', '/api/devices')
          await shot('devices-full')
          const hints = await page.locator('.device-channel-hint').count()
          assert.ok(hints >= 1, '/devices 缺少通道健康短提示')
          const hintText = await page.locator('.device-channel-hint').first().innerText()
          assert.ok(/时钟偏差|休眠|可疑|积压|正常/.test(hintText), `设备页短提示文案异常：${hintText}`)

          const expand = page.getByRole('button', { name: '展开查看' }).first()
          if ((await expand.count()) > 0) {
            await expand.click()
            await page.waitForTimeout(400)
            const subpanel = page.locator('.device-subpanel-body').first()
            await subpanel.waitFor({ state: 'visible', timeout: 5000 })
            const subpanelClipped = await collectClipped(page, '.device-subpanel-body')
            assert.deepEqual(subpanelClipped, [], `折叠子面板存在截断/溢出：${JSON.stringify(subpanelClipped)}`)
            await shot('devices-detail-expanded')
            await shot('devices-subpanel', subpanel)
          }

          // 接入向导（弹窗）：仅走查渲染，不触发下载/生成
          await page.getByRole('button', { name: '接入新设备' }).click()
          await page.waitForTimeout(400)
          assert.ok((await page.locator('.onb-step-chip').count()) >= 1, '接入向导未渲染步骤芯片')
          await shot('devices-onboarding-modal')
          await page.keyboard.press('Escape')
          await page.waitForTimeout(200)
          summary.steps.push({ tag, page: '/devices', hints, expanded: (await expand.count()) > 0 })
        } else {
          // 只读身份：健康面板与内部数据不可见，且不产生写请求
          await goto('/settings', '/api/settings')
          await page.waitForTimeout(500)
          assert.equal(await page.locator('.health-panel').count(), 0, '只读账号不应看到健康面板')
          assert.equal(await page.locator('.channel-health-item').count(), 0, '只读账号不应看到通道健康明细')
          assert.equal(await page.locator('.channel-trend-day').count(), 0, '只读账号不应看到通道趋势条')
          assert.equal(await page.locator('.channel-trend-spark circle').count(), 0, '只读账号不应看到趋势 sparkline')
          const guestText = await page.locator('main.content').innerText()
          assert.ok(!guestText.includes('轮询 p50'), '只读账号不应看到轮询间隔内部数据')
          assert.ok(!guestText.includes('设备时钟偏差'), '只读账号不应看到设备时钟偏差')
          await shot('settings-full')

          await goto('/devices', '/api/devices')
          assert.equal(await page.locator('.device-channel-hint').count(), 0, '只读账号不应看到通道健康提示')
          // 只读仍可看「最近活动」等只读折叠面板，但安装类折叠面板与写操作入口必须隐藏
          const jobPanels = await page.locator('.device-subpanel-title', { hasText: '磁力推送任务' }).count()
          assert.equal(jobPanels, 0, '只读账号不应看到磁力推送任务折叠面板')
          for (const name of ['重置 Token', '下载配置', '下载部署包', '重试']) {
            assert.equal(await page.getByRole('button', { name }).count(), 0, `只读账号不应看到写操作按钮：${name}`)
          }
          const guestDevicesClipped = await collectClipped(page, 'main.content')
          assert.deepEqual(guestDevicesClipped, [], `只读设备页存在截断/溢出：${JSON.stringify(guestDevicesClipped)}`)
          await shot('devices-full')
          summary.steps.push({
            tag,
            page: '/devices',
            readonly: true,
            readonly_panels: await page.locator('.device-subpanel').count(),
          })
        }

        assert.deepEqual(writes, [], `${tag} 页面产生了写请求：${JSON.stringify(writes)}`)
        const unexpectedForbidden = forbidden.filter((item) => {
          // /api/ws：夹具无法给 WebSocket 握手签名；/repos/*：顶栏 Star 徽标的同源代理在夹具里没有上游
          if (item === '/api/ws' || item.startsWith('/repos/')) return false
          if (role.writable) return true
          // 只读身份：健康面板 / 下载任务 / 备份状态接口本就拒绝（正是本轮要断言的权限边界）
          return item !== '/api/health-panel' && item !== '/api/device-download-jobs' && item !== '/api/backups/status'
        })
        assert.deepEqual(unexpectedForbidden, [], `${tag} 出现非预期 403 资源：${JSON.stringify(unexpectedForbidden)}`)
        assert.deepEqual(pageErrors, [], `${tag} 页面出现未捕获异常：${JSON.stringify(pageErrors)}`)
        assert.deepEqual(consoleErrors, [], `${tag} 控制台出现 error：${JSON.stringify(consoleErrors)}`)
        await context.close()
        log(`${tag}：通过`)
      }
    }

    summary.ok = true
    summary.finished_at = new Date().toISOString()
    fs.writeFileSync(path.join(artifactsDir, 'report.json'), JSON.stringify(summary, null, 2))
    log(`E2E 全部通过；截图与摘要：${artifactsDir}`)
  } catch (error) {
    failed = true
    summary.ok = false
    summary.error = String(error?.stack || error)
    summary.finished_at = new Date().toISOString()
    try {
      fs.writeFileSync(path.join(artifactsDir, 'report.json'), JSON.stringify(summary, null, 2))
    } catch {
      // ignore
    }
    console.error(`[health-panel-visual] 失败：${error?.stack || error}`)
    console.error(`[health-panel-visual] 截图与摘要保留在：${artifactsDir}`)
    if (logs.length) console.error(`[health-panel-visual] 夹具日志：\n${logs.join('')}`)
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
    // 不留垃圾：成功且未要求保留时删掉临时库与截图（TSB_E2E_ARTIFACTS 指定的目录除外）
    if (!failed && process.env.TSB_E2E_KEEP !== '1') {
      try {
        if (!process.env.TSB_E2E_ARTIFACTS) fs.rmSync(artifactsDir, { recursive: true, force: true })
        fs.rmSync(dataRoot, { recursive: true, force: true })
      } catch {
        // ignore
      }
    } else {
      log(`保留临时目录：${dataRoot}（截图：${artifactsDir}）`)
    }
  }
  if (failed) process.exitCode = 1
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
