/**
 * tsb-box：box.adep.top 的 Cloudflare 壳（反代）。
 *
 * - 全路径透传到 ORIGIN（adep Hub 网关 → TorrentSeedBox Service），Host 重写为源站域名，
 *   Hub 按 Host/SNI 路由，其余头（含 Cookie / Origin / WebSocket Upgrade）原样转发。
 * - 注入壳标记 `x-tsb-shell: 1`：adep box 网关据此放行经壳的页面导航；直连
 *   box.adep.top 的页面请求不带该标记，网关统一回「关注服务号云柯驿、发 tsb 取最新地址」
 *   的引流门页（见 adep `server/domains/gateway/tsb-funnel.ts`）。本壳自身内容不变。
 *   注意：客户端自带的同名头会被覆盖，不能借此伪造（标记仅为软门，不是安全边界）。
 * - 注入壳域来源 `x-tsb-shell-origin: <浏览器地址栏 origin>`（如
 *   `https://tsb-box.842269153.workers.dev`，覆盖客户端伪造值）：adep 网关把 Host 改写成
 *   `box.adep.top` 后无法从 Host 判断用户实际所在域；该头配合网关白名单
 *   `BOX_GATEWAY_SHELL_ORIGINS` 生成登录回跳与壳域会话 Cookie，使用户登录后回到壳域并正常
 *   获取身份（直连源站不带本头，不触发该链路）。
 * - WebSocket（/ws 实时快照）由 Workers 原生 101 透传，无需额外配置。
 * - 源站被封时：改 ORIGIN 重新 `wrangler deploy` 即可；对外 workers.dev 地址不变。
 */
const ORIGIN = 'https://box.adep.top'

export default {
  async fetch(request) {
    const url = new URL(request.url)
    // 浏览器地址栏所在 origin（改写前保存）：登录回跳与壳域会话 Cookie 都以它为准。
    const requestOrigin = url.origin
    const origin = new URL(ORIGIN)
    url.protocol = origin.protocol
    url.host = origin.host

    const headers = new Headers(request.headers)
    headers.set('Host', origin.host)
    headers.set('x-tsb-shell', '1')
    headers.set('x-tsb-shell-origin', requestOrigin)

    return fetch(new Request(url.toString(), request), { headers })
  },
}
