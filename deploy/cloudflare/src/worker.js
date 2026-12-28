/**
 * tsb-box：box.adep.top 的 Cloudflare 壳（反代）。
 *
 * - 全路径透传到 ORIGIN（adep Hub 网关 → TorrentSeedBox Service），Host 重写为源站域名，
 *   Hub 按 Host/SNI 路由，其余头（含 Cookie / Origin / WebSocket Upgrade）原样转发。
 * - WebSocket（/ws 实时快照）由 Workers 原生 101 透传，无需额外配置。
 * - 源站被封时：改 ORIGIN 重新 `wrangler deploy` 即可；对外 workers.dev 地址不变。
 */
const ORIGIN = 'https://box.adep.top'

export default {
  async fetch(request) {
    const url = new URL(request.url)
    const origin = new URL(ORIGIN)
    url.protocol = origin.protocol
    url.host = origin.host

    const headers = new Headers(request.headers)
    headers.set('Host', origin.host)

    return fetch(new Request(url.toString(), request), { headers })
  },
}