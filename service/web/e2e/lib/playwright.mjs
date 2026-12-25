/**
 * Playwright 寻源与缺依赖兜底（`readonly-audit.mjs` / `health-panel-visual.mjs` 共用）。
 *
 * 模块解析顺序（本机 `node_modules` 优先）：
 *   1. `PLAYWRIGHT_MODULE` 环境变量指向的 `index.mjs`（显式覆盖，调试用）；
 *   2. 本机 `service/web/node_modules` 解析裸包名 `playwright`（`bun install` 后的标准位置）；
 *   3. 本机 adep 仓库的 pnpm 缓存（**遗留兜底**：仅为兼容历史开发机，新机器应走 `bun install`，
 *      不要在新环境依赖这条绝对路径）。
 *
 * 缺依赖 / 缺浏览器二进制时的行为：
 *   - 默认（硬失败）：打印可直接复制的安装命令，进程退出码 1；
 *   - `TSB_E2E_ALLOW_SKIP=1`（仅本地应急 / CI 可选步骤）：stdout 打印大写 `SKIP: <原因>`，
 *     退出码 0；原因由调用方写进 `report.json` / CI 日志，绝不允许「什么都不说就 exit 0」。
 *
 * 环境变量：
 *   - `PLAYWRIGHT_MODULE`：覆盖 playwright 模块入口（index.mjs 绝对路径）
 *   - `TSB_E2E_CHROME`：复用本机已装 Chrome 的可执行文件路径（免下载自带 Chromium）
 *   - `TSB_E2E_ALLOW_SKIP=1`：缺依赖/缺浏览器时 skip 而非硬失败
 */

import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

/** 与 `service/web/package.json` devDependencies 锁定的 playwright 版本保持一致。 */
export const PLAYWRIGHT_PINNED_VERSION = '1.65.1'

/** 寻源/浏览器缺失时抛出的结构化错误，`kind` 用于区分缺模块还是缺浏览器二进制。 */
export class PlaywrightUnavailable extends Error {
  constructor(kind, message) {
    super(message)
    this.name = 'PlaywrightUnavailable'
    this.kind = kind // 'module' | 'browser'
    this.reason = message
  }
}

/** 本机 Chrome / Chromium 候选路径；`TSB_E2E_CHROME` 显式指定优先。 */
export function findChrome() {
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

function candidateList() {
  const candidates = []
  if (process.env.PLAYWRIGHT_MODULE) candidates.push(process.env.PLAYWRIGHT_MODULE)
  // 本机 node_modules（bun/npm 安装后的标准解析位置，优先）
  candidates.push('playwright')
  // 遗留兜底：历史开发机上 playwright 装在 adep 仓库的 pnpm 缓存里；新机器请走 `bun install`
  const adepPnpm = path.join(os.homedir(), 'works', 'adep', 'node_modules', '.pnpm')
  if (fs.existsSync(adepPnpm)) {
    for (const entry of fs.readdirSync(adepPnpm)) {
      if (entry.startsWith('playwright@')) {
        candidates.push(path.join(adepPnpm, entry, 'node_modules', 'playwright', 'index.mjs'))
      }
    }
  }
  return candidates
}

/**
 * 按候选顺序解析 playwright 模块，返回 `{ chromium, source }`。
 * 全部失败时抛 `PlaywrightUnavailable('module', ...)`，带可复制修复命令。
 */
export async function resolveChromium() {
  let lastError = null
  for (const candidate of candidateList()) {
    try {
      const target = candidate.startsWith('/') ? pathToFileURL(candidate).href : candidate
      const mod = await import(target)
      const chromium = mod.chromium || (mod.default && mod.default.chromium)
      if (chromium) return { chromium, source: candidate }
    } catch (error) {
      lastError = error
    }
  }
  throw new PlaywrightUnavailable(
    'module',
    `未找到 Playwright 模块（${lastError?.message || 'import 失败'}）：service/web 尚未安装 playwright 依赖，` +
      '或 PLAYWRIGHT_MODULE 指向的路径不存在。'
  )
}

/** 检测浏览器二进制是否可用：本机 Chrome（显式或候选路径）或 Playwright 自带 Chromium 任一在位即可。 */
export function browserBinaryMissing(chromium, chromePath) {
  if (chromePath && fs.existsSync(chromePath)) return false
  try {
    if (fs.existsSync(chromium.executablePath())) return false
  } catch {
    // executablePath 不可用时按缺失处理
  }
  return true
}

/** 缺模块 / 缺浏览器时打印的可复制修复命令。 */
export function installHints() {
  return [
    '修复命令（在 service/web 目录执行）：',
    '  bun install                      # 安装 devDependencies 里锁定的 playwright（1.65.1）',
    '  npx playwright install chromium  # 下载 Playwright 自带 Chromium（浏览器约百兆，首次需联网）',
    '或复用本机已装 Chrome，免下载浏览器：',
    '  TSB_E2E_CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" node e2e/<脚本>.mjs',
  ].join('\n')
}

/**
 * 把 launch 阶段的「浏览器未下载 / 可执行文件不存在」错误归类为缺浏览器；
 * 其它错误（页面断言、夹具超时等）原样抛出，不掩盖真实失败。
 */
export function classifyLaunchError(error) {
  const text = String(error?.message || error)
  if (/Executable doesn't exist|has not been downloaded|browserType\.launch|ExecutablePath/i.test(text)) {
    return new PlaywrightUnavailable(
      'browser',
      `浏览器二进制不可用：${text}。既无本机 Chrome/Chromium，Playwright 自带 Chromium 也未下载。`
    )
  }
  return error
}

/**
 * 缺依赖 / 缺浏览器时的统一收口：
 * - `TSB_E2E_ALLOW_SKIP=1`：stdout 打印 `SKIP: <原因>`，把原因交 `report` 回调落盘，exit 0；
 * - 否则：stderr 打印原因 + 可复制修复命令，exit 1。
 *
 * `report(fields)` 可选：调用方在这里把 skip/error 原因写进 report.json。
 */
export function failOrSkip(error, { report } = {}) {
  const reason = `[${error.kind || 'unknown'}] ${error.reason || error.message}`
  if (process.env.TSB_E2E_ALLOW_SKIP === '1') {
    console.log(`SKIP: ${reason}`)
    if (typeof report === 'function') report({ skip_reason: reason, kind: error.kind || 'unknown' })
    process.exit(0)
  }
  console.error(`[e2e] ${reason}`)
  console.error(installHints())
  if (typeof report === 'function') report({ error: reason })
  process.exit(1)
}
