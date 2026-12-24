# 07 里程碑与验收（v3，2026-12-19 审查修订）

> 本版按 2026-12-19 四轮审查决策重排（决策记录见 [10-review-and-decisions.md](10-review-and-decisions.md) §九）。
> 1a 单元详细证据已迁至 [12-implementation-progress.md](12-implementation-progress.md)，未验证项与清债要求见 [13-verification-debt.md](13-verification-debt.md)。
> 状态口径：**实现**（代码+单测）/ **已验证**（真实环境证据）/ **未验证**（仅假实现或本机）三态分列，禁止只写 `[x]`。

## Phase 0：实测验证门（已完成，2026-12-18）

- 结果见 [11-phase0-validation.md](11-phase0-validation.md)：阿里云出方向 ~3.6 Mbps、入方向 ≥10 Mbps；家宽上行 ≥28.7 Mbps、下行 ≥100 Mbps（镜像）；IPv6 外部 TCP 入站验证通过但地址动态；NAS amd64、buildx 0.85 s、`/vol1` 可用 395 GB；Hub available 内存约 656 MiB；GitHub raw/免费镜像不可用。
- 前置项（详见 11 §十）：路由器动态 IPv6 放行已安装（`tsb_nas6` set + `TSB-NAS-*` 规则，外部 TCPLab 实测 18080/6881 open）；Gitea 上游镜像 `a/switch-game-collection` 已发布（`zh_hans` 整包 21,832,563 B，NAS 下载 0.23 s）；两张证书均于 2026-12-18 续期成功并外部验证，有效期至 **2027-03-18**；`box.adep.top` 已解析到 Hub；`16881/tcp` 安全组已放行并实测端口可达（**现降级为实验项，见下**）。
- 定值：`ipv6_direct=true`（有条件）；Hub 大文件分享代理默认关闭；数据根 `/vol1/adep`；复用现有 adep-app + 1Panel OpenResty（不新增 Caddy）。
- 仍需：Agent 周期上报已实现（1a 单元 P），真实地址变化/路由器整机重启长期验证待做（D10）；任一 IPv6 条件未就绪时关闭 `ipv6_direct` 不阻塞其余 Phase 1。

## Phase 1：双线并行（2026-12-19 起）

**总目标**：在阿里云 Hub + 家里 NAS Agent 上跑通 TorrentSeedBox 的最小可用闭环；平台线只清 1a 联调阻塞与验证债，业务线按 S1–S6 完整拆分但先交付 M1 单游戏端到端切片。

**2026-12-19 已定边界**：
- BT 连通：Phase 1 只承诺 **出站做种 + IPv6 直连（6881 TCP/UDP、18080 HTTP）**；IPv4-only 用户无 HTTP 分享兜底、无 BT 入站兜底；阿里云 16881 TCP 中转降级为**实验项**（默认关闭、移出 1c 验收，Phase 2 先补 peer 发现机制再评估）。
- 分享：稳定 `page_url` = `https://box.adep.top/s/{token}`；`direct_url` 由 Hub 按节点最新 IPv6 动态生成，经 `X-Adep-Direct-Base` + 短签名头注入（含公开 `/s/*`）；直连 18080 用相对链接；接受明文 HTTP 与旧直连链接随地址变化失效。
- 鉴权：Phase 1a 共享密钥（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`）；Agent 仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入；缺失 fail loud；per-Service 生成/轮换 Phase 2。
- 业务源码：放独立 TSB 仓 `/Volumes/data/works/TorrentSeedBox/service/`；构建上下文由 adep CLI/脚本打包 tar 调 Hub build API；adep 仓只放平台扩展。

### 1a. 平台线：已实现单元 + 清债

**单元 A–R 已实现**（详细证据见 [12](12-implementation-progress.md)）；**单元 S（BT TCP 中转）转为实验项，不阻塞 Phase 1**。

| 单元 | 内容 | 实现 | 真实环境验证 | 对应债 |
| --- | --- | --- | --- | --- |
| A | Hub `nodes` 域 | ✅ | ⚠️ 单测/契约；PG 无实例 | — |
| B | WSS 隧道 + `@adep/agent` | ✅ | ⚠️ 本机 WSS e2e；NAS 容器 join 未测 | D3 |
| C | Agent Docker 适配层 | ✅ | ❌ 假 daemon | D3 |
| D | 本地目录卷管理 | ✅ | ❌ 临时目录单测 | D3 |
| E | Hub `services` 域 | ✅ | ⚠️ 单测 | D2 |
| F | Agent desired-current 对账器 | ✅ | ❌ 假 daemon | D1/D2/D3 |
| G | 隧道 desired/current 闭环 | ✅ | ⚠️ WSS e2e（假对账回调） | D3 |
| H | Agent 镜像/Dockerfile/Compose | ✅ | ⚠️ 本机 Docker 构建冒烟；NAS 未重建 | D3 |
| I | Agent buildx 执行器 | ✅ | ⚠️ 本机 buildx 冒烟；NAS 容器内未测 | D3 |
| J | 隧道多路复用流协议 | ✅ | ⚠️ WSS e2e；无流控 | D6 |
| K | Hub `builds` 域 | ✅ | ⚠️ 单测/契约 | D4 |
| L | 构建调度/执行链路 | ✅ | ⚠️ e2e 假 executor | D3/D9 |
| M | Agent 日志环形缓冲 + 采集器 | ✅ | ❌ 假 client | D3 |
| N | Service 日志按需拉取链路 | ✅ | ⚠️ e2e 假采集器 | D3 |
| O | service_instances / service_ports 域 | ✅ | ⚠️ 单测/e2e；实例清理未实现 | — |
| P | 主机快照 IPv6/磁盘 + 周期上报 | ✅ | ⚠️ 本机冒烟；NAS 未实测 | D10 |
| Q | volumes 域 | ✅ | ⚠️ e2e 假 Docker；NAS 未实测 | D3 |
| R | HTTP 网关 + `/ports` | ✅ | ⚠️ 本机 WSS e2e + 假上游；真实 Service 未测 | D1/D1b/D3 |
| S | BT TCP 中转（16881） | ⏸ 实验项 | — | E1（Phase 2） |

**平台线联调前必须清零（P0，见 13）**：
1. **D1 共享密钥注入 + 签名链路**：Hub/Agent 同值配置；Agent 按 `secretRefs` 注入 `ADEP_GATEWAY_SECRET`；Service 校验签名与时间窗；缺失 fail loud。（平台侧 adep `ff510a8d`；2026-12-19 S1 真机联调完成：本仓 Service 经 `box.adep.top` 登录 200、未登录 401、直连 18080 伪造签名/过期 401，容器注入 64 位密钥）
2. **D1b 公开分享页资源**：M1 分享页用独立 HTML；若走 SPA 则 `/assets/*` 进公开白名单。（网关白名单与直连基地址头 adep `ff510a8d`；2026-12-19 未登录 `/s/{token}` 200 并输出 `X-Adep-Direct-Base` 校验后的 IPv6 直连链接）
3. **D2 healthcheck + 生命周期**：Agent 本地 HTTP 探活（不转 Docker `HEALTHCHECK`）+ `stop/restart/delete` Service API 与 desired 对账联动（delete 软删保留 Volume）。（2026-12-19 平台侧完成 adep `4d59ef9e`；真实 NAS 冒烟在 D3）
4. **D3 真实 NAS 冒烟**：重建 `adep-agent:local`（含 A–R）；socket-proxy、容器、卷、IPv6 端口、日志、构建、卷删除回收全链路实测。（2026-12-19 NAS 实测已完成加入→上线→构建→部署→卷→IPv6 端口→日志→健康切换→stop/restart/delete→卷回收回收站；同日 TSB 真实项目 `torrentseedbox` 经 build API 构建 r4 并部署 Service `running`（classic builder）；**2026-12-19 决策（用户授权按推荐方案）**：Phase 1 保留 classic builder，不将 `docker.sock` 挂入 Agent（保持 socket-proxy 安全边界），buildx 已在 NAS 主机 D9 实测，Phase 2 再评估支持 HTTP/2 gRPC 的代理；D3 归 done，外部 IPv6 入站复测归 D10）
5. **D9 NAS 构建依赖源实测**：apt/pip/npm 镜像与 libtorrent 可用性；失败切预构建基础镜像兜底。（2026-12-19 NAS 实测完成：基础镜像 `python:3.11-slim-bookworm` + 清华 pip 装 `libtorrent==2.1.3` + npmmirror + `oven/bun:1.3.14-alpine` 前端 builder，两阶段 buildx 冒烟 16s，见 13/12）

**1a 收尾（1c 前，P1）**：D4 构建与全量门禁（**done 2026-12-19**：构建退出 0，`.output/app/main.js` 11.75 MB + build-stamp；typecheck/lint/prettier/validate:docs/validate:arch/audit:gate/test:contracts 通过；全量 vitest 1141 passed / 1 failed（既有 `appexport/integration.test.ts` 1s 超时，HEAD 同样复现）/ 2 skipped，覆盖率 94.55/86.98/96.65/95.98，涉及文件逐文件达标，沙箱 broker/负载差异与日志见 13 D4 与 12）；D5 PG 契约按 ADR-0038 冻结豁免并记录；D6 流控/背压记录（**done 2026-12-19**：未实现 per-stream credit 窗口，已知限制记录于 09 §4.4 / 13 D6；`tunnel.bun-e2e.ts` 8 MiB 大流期间心跳 1s 正常确认，`max_gap_ms=1001`，`tunnel-e2e.test.ts` + `tunnel.test.ts` 18 passed）；D10 IPv6 地址变化长期验证；D11 最小 CLI `adep services deploy/logs`（**done 2026-12-19**：adep `86ac8548` 新增 `adep services list/status/deploy/logs`，单测 23 passed + 真机 `deploy --wait`/`--image --wait` 通过；控制台面板后置 Phase 2，见下）。

### 1b. 业务线：TorrentSeedBox Service（完整拆分 S1–S6）

> 源码与 Dockerfile 落本仓 `service/`；adep 仓只放平台扩展。构建上下文由 adep CLI/脚本打包 tar 调 Hub `POST /api/v1/projects/:projectId/builds`（或最小 CLI 包装）。**S1–S6 全量拆分，但先交付 M1 单游戏端到端切片，再按序补齐。**

| 单元 | 内容 | 验收要点 | 状态 |
| --- | --- | --- | --- |
| **S1** 骨架与网关签名 | FastAPI 应用、配置加载、SQLite 初始化/迁移、`ADEP_GATEWAY_SECRET` 校验（`/api/*` HMAC+时间窗）、`/api/me`、`/healthz`、`X-Adep-Direct-Base` 读取与短签名校验、独立分享页 HTML（M1 用，不依赖 SPA assets） | 经 `box.adep.top` 登录访问；伪造/缺失签名 401；直连 `/api/*` 401；`/healthz` 200；容器缺 secret fail loud | done（2026-12-19 单测 33 passed；NAS 项目 `torrentseedbox`/Service `torrentseedbox`（镜像 r4）真机部署；`box.adep.top` 登录 200、未登录 401、直连 18080 401/伪造签名 401、分享页浏览器未登录完整渲染且输出 IPv6 直连链接；证据见 12） |
| **S2** 目录上游与聚合 | 上游源 CRUD（`json_url`/`local_file`、镜像列表、语言、优先级、启停）、单源测试/同步、条件请求、单源失败隔离、去重合并、FTS 搜索/筛选/分页 | Gitea `zh_hans` 主源同步 7,387 条；多源（含故意错误源）互不影响；搜索/分页/详情正确；坏条目计数 | done（2026-12-19 单测 62 passed；真实 Gitea `zh_hans` 同步 7,387 条，bad/duplicate/invalid_magnet 均 0；本地/HTTP 条件 304、镜像故障转移、多源去重补空、topic 冲突稳定前缀、故意错误源隔离、禁用/删除、搜索分页详情实测；真机经 `box.adep.top` 同步 1.61s、多源失败隔离、跨重启持久化；证据见 12 M2） |
| **S3** 目录发布 | 按语言导出 `ZH_Hans_catalog.json` + `catalog_diff.json`、ETag/304/HEAD、墓碑、令牌前缀 `/c/{token}/...`、原子替换 | TorrentShopNX 兼容；`If-None-Match` 304/200；撤销/令牌错误 404；路径穿越拒绝 | done（2026-12-19 流式导出整包 19,518,624 B + diff，强 ETag/304/HEAD/IMS、内容未变不改 ETag、墓碑增删、令牌轮换旧令牌立即失效、路径穿越/非法名 404、访问日志令牌脱敏；真机经 `box.adep.top` GET 整包 46.14s 且 SHA-256 与 ETag 一致、304；真实客户端/周期同步见 13 D13） |
| **S4** 引擎与任务 | libtorrent session、magnet 添加、状态机、自动做种、暂停/恢复/重校验/删除（可选删数据）、全局/任务限速、fastresume 持久化与重启恢复、磁盘阈值暂停新任务 | 小种子互传下载→自动做种；重启 Service/Agent 后任务与做种恢复；低于 50 GB 暂停新任务 | done（2026-12-19 M1 最小已落地；S6 增量：全局限速经 `session.apply_settings(dict)` 热应用、磁盘阈值暂停新任务 507、活跃下载上限 409、设置热读写；**r10–r12 真机修复 libtorrent 2.1 文件列表索引 API（过滤 pad）与 fastresume（告警流 + `save_info_dict` 含 info 字典；进入 seeding 即保存）**；真机 r12 用临时容器内 tracker(16969)+seeder(16882) 实测真实小种子 `D12 Real Sample` 2,097,292 B：tracker 发现→下载完成→`seeding`（0.18s）、`files` 2 项、分享页/直连 206/SHA-256 一致、Hub restart 后无 peer 仍由 fastresume 恢复元数据与数据回 `seeding`（1.33s）；单测 73 passed；**2026-12-19 r13 做种并发上限强制**：`bt.max_active_seeds` 超出时自动暂停较新做种任务（`auto_paused=1` 等待槽位），删除/暂停/调高上限自动恢复排队任务，手工恢复被 409 `TSB_MAX_ACTIVE_SEEDS` 拒绝，真机双种子实测通过（见 12「S4 做种并发上限」）；**2026-12-19 r14 导入已有数据做种**：`POST /api/tasks/import` 支持 `data/` 下已有目录（`magnet`/`game_id` 或目录名 infohash 匹配目录库）、默认全量校验与 `seed_mode` 快速做种，真机三场景（显式磁力校验、seed_mode、目录名匹配目录库）均进入 `seeding` 且分享 200/206 与 SHA-256 一致（单测 77 passed）；**2026-12-19 15:30 D12 补齐**：公网 IPv6 外部客户端经 SOCKS5 出口 `curl -r` 206、SOCKS5 UDP DHT ping 3/3；**批量目录扫描导入增强属 Phase 2**；证据见 12「S4 真实种子端到端」「S4 导入已有数据做种」「外部 IPv6 直连收官验证」） |
| **S5** 分享 | 令牌创建/撤销/过期/限次/可选密码、文件列表、Range/206/416/HEAD/If-Range、流量统计与限速、`direct_url` 由 Hub 注入 base 生成、直连路径相对链接 | Hub 分享页稳定可打开并给出当前 `direct_url`；IPv6 直连 `curl -r` 206；撤销 404/410；路径穿越拒绝；旧直连链接随 IPv6 变化失效 | done（2026-12-19 M1 最小已落地；S6 增量：分享默认有效期、分享全局下载限速流控、UI 分享创建/撤销；**S5 增强完成（r9）**：访问密码 PBKDF2-HMAC-SHA256 + HttpOnly 路径 Cookie 与令牌/密码 hash HMAC 绑定、验证页 `POST /s/{token}/verify`（form/JSON）、未验证下载 401、单分享下载限速 `download_limit` 与全局取小、`/assets/*` HEAD；真机：1 MiB@256 KiB/s=4.04s、全局更大仍 4.02s、Playwright 密码表单错误/正确流程、日志无口令/令牌；**r12 真实数据补充**：真实下载文件经分享页匿名可读，Hub Range 206/完整 2 MiB 与直连 `[::1]:18080` Range 206/完整下载 SHA-256 一致，`download_count/traffic_bytes` 精确增长；**2026-12-19 15:30 D12/D10 补齐**：外部 IPv6 客户端 `curl -r` 206、旧地址 96/96 失败；密码尝试速率限制属 Phase 2；证据见 12 S4「真实种子端到端」「外部 IPv6 直连收官验证」与 S5 增强） |
| **S6** 前端 SPA | Vue 3 + Vite + Naive UI：目录浏览 `/games`、任务、分享、上游源、目录发布、设置；WebSocket 实时刷新；构建产物由 Service 托管 | 经 Hub 登录使用全功能；`/assets/*` 公开白名单生效；WS 快照 1s 刷新；移动端可用 | done（2026-12-19 `service/web/` 六页面 + `/api/settings` + `/api/ws`；`Dockerfile` 两阶段 bun 构建；单测 66 passed；真机 r8：`/assets/*` 匿名 200 长缓存、未登录 HTML 302 登录、WS 经 box.adep.top 1s 快照（adep 网关修复 `336916a9`）、Playwright 全页面交互/移动端 390px/console error 0；令牌 UI 掩码；真实 OAuth 登录闭环与 S5 增强见 D14；证据见 12 S6） |

**业务线里程碑**：
- **M1（done，2026-12-19）**：S1 已完成联调；S4 最小（libtorrent 引擎/任务生命周期/fastresume/重启恢复）+ S5 最小（令牌/文件列表/Range/直连链接）+ 最小页面（`/` 独立 HTML：磁力输入、进度轮询、暂停/恢复/重校验/删除、创建/撤销分享；S2 未实现前不提供目录选择）+ 独立分享页扩展已落地并部署 `r4`；**2026-12-19 r12 真实小种子 `D12 Real Sample` 2,097,292 B 经 tracker 发现下载完成→自动做种、分享页 Range/完整下载 SHA-256 一致、Hub restart 后无 peer 仍由含元数据 fastresume 恢复 `seeding`**；单测 72 passed；同日 15:30 公网 IPv6 外部客户端直连 `curl -r` 206 与旧直连链接失效（D12/D10）已补齐；**不包含**多上游/聚合/发布/完整 SPA/分享密码与限速（后续 S2/S3/S5/S6 已完成）。
- **M2（done，2026-12-19）**：S2 + S3 已落地并部署 `r6`；真机配置 `Gitea zh_hans` 源同步 7,387 条并发布 `https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json`（19.5 MB，公网 46.14s，ETag/304 与 SHA-256 校验一致）；单测 62 passed；**2026-12-19 16:22 真实 TorrentShopNX Windows PC 客户端拉取（整包 200→diff 200→304）与调度模拟到期已补齐（D13 done）；12h 完整墙钟周期未等，属长期观察项**。
- **M3（进行中，2026-12-19）**：S6 完整 SPA + 设置/WS 已落地并部署 `r8`；S5 增强（密码分享、单分享限速、`/assets/*` HEAD）已落地并部署 `r9`；S4 真实种子下载→做种与重启恢复、D13 定时调度自动同步已在 `r12` 真机验证；S4 做种并发上限 `bt.max_active_seeds` 强制与 `auto_paused` 排队在 `r13` 真机验证；S4 导入已有数据做种（显式磁力校验 / `seed_mode` / 目录名 infohash 匹配目录库）在 `r14` 真机验证（单测 77 passed）；D11 最小 CLI `adep services` 已完成（adep `86ac8548`）；D4 构建与全量门禁、D6 流控/背压验证已收口（2026-12-19，见 12/13），1c 第 10 条安全抽查已通过；r16 下载排队等待、r17 libtorrent 2.1.3 status 字段、r18 累计上传/分享率、r19 磁力追加公共 tracker 均已部署（单测 94 passed）；当前生产 `adep/torrentseedbox:r19`（rev48 / desiredRevision49，box `/healthz` 200）；**2026-12-19 15:30–16:25 补齐 D12/D10/D13/D14，1c 十条全部通过，Phase 1 完成（tag `phase1-complete`）**（逐条对照见 12）。

### 1c. 端到端验收（全部通过才算 Phase 1 完成）

1. 阿里云 Hub 在现有 `/opt/adep`/OpenResty 上启动、HTTPS 正常（`*.adep.top` 证书有效期正常）；NAS 上 Agent（`/vol1/adep`）使用一次性令牌加入并显示 online；`docker-socket-proxy` 生效；Hub 扩展内存增量在预算内。
2. 从 Hub CLI/API 触发 TorrentSeedBox 构建：Agent 本地构建成功（amd64；Phase 1 按 2026-12-19 决策采用 classic builder，buildx 已在 NAS 主机 D9 实测），镜像/日志/digest 在 Hub 可见；构建不依赖公网不可达基础镜像（依赖源按 D9 结论）。
3. 部署 Service：Volume 创建在 NAS `/vol1/adep/volumes/...`，容器启动健康；阿里云磁盘无明显增长（游戏数据只在 NAS）。
4. 浏览器经 `https://box.adep.top` 登录 Hub 后可使用 TorrentSeedBox；未登录访问 `/api/*` 返回 401/redirect；伪造 `X-Adep-*` 头无效；**Service 校验 Hub 签名与时间窗（D1）**；**`X-Adep-Direct-Base` 短签名可验**；公开 `/s/*` 未登录可完整打开（D1b）；Hub 文件代理默认关闭。
5. 添加两个以上上游（至少一个可用 Gitea 镜像或 `local_file`，其中一个故意错误地址）互不影响完成聚合；中文目录同步成功；搜索并开始下载小体量种子；重启 Agent/Service 后任务与做种自动恢复。
6. 分享：`page_url` 稳定为 `https://box.adep.top/s/{token}`；经 Hub 分享页拿到当前 `direct_url`（Hub 注入 base）；用 `curl -r` 经 IPv6 直连验证 206；带 `If-None-Match` 验证目录整包与 diff 304/200；撤销/过期分享返回 404/410；路径穿越请求被拒绝；**IPv6 变化后旧直连链接失效、分享页给出新地址（D10）**。
7. 经 TorrentShopNX 客户端填 `https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json` 能拉取目录并触发增量更新（首次 ~48 s，第二次 304）。（2026-12-19 HTTP 级已验证：公网整包 46.14s、`If-None-Match` 304、diff 结构与客户端源码对齐；16:22 真实 TorrentShopNX Windows PC 客户端 v2.31 实测：空目录首次整包 ~45s → `parsed 7387 games`，模拟 diff 到期 `catalog_diff.json` 200 `updated=7387`，再到期 304，见 12 与 `docs/evidence/d13-client/`）
8. BT 连通：外部经 `[NAS IPv6]:6881` TCP/UDP 直连可用（路由器动态放行已安装，TCP 外部探测已通过，UDP 待 Service 实测）；**出站做种可用**；**不包含 16881 中转验收**（实验项默认关闭）；IPv6 条件未就绪时 `ipv6_direct` 可关闭且其余验收通过；IPv4-only 用户限制已在文档明示。
9. 断开 Hub（或停 Hub 容器）时 NAS 做种继续；恢复 Hub 后节点重连并对账；停掉 Agent 容器再启动，托管容器与做种恢复；NAS IPv6 地址变化后 Agent 上报、`ipv6_changed` 事件与分享直连地址刷新（动态防火墙脚本更新，不写死地址）。**2026-12-19 演练完成（停 Agent / 停 Hub）**：停 Agent 时 TSB 容器未重启（StartedAt 不变）且任务 30 下载继续（+3.3 MB）、`box` 网关 503 而直连 18080 仍 200；Agent 启动后隧道重连、对账 `revision 49, actions 1, failed 0`；停 Hub（06:40:47Z）期间 TSB 做种/下载继续（任务 30 +4.88 MB）、直连 18080 200；Hub 重启（06:41:21Z）后 Agent 自动重连对账 `failed 0`、`box` 网关恢复 200；剩余 IPv6 前缀变化未验（D10）。
10. 安全抽查：Service 容器非 privileged、无 host network；Agent 容器未挂宿主机业务目录；secret/令牌未出现在日志与仓库；路由器只放行固定端口，默认拒绝其他入站；共享密钥不写日志/不入库明文。**2026-12-19 抽查通过（r15 首查 + r19 复测）**：Service user 10001:10001 / privileged=false / readOnlyRootfs=true / capDrop=ALL / capAdd=null / no-new-privileges / adep-net / ipc=private / 仅 `torrentseedbox-data` RW 卷，端口仅 `[::]:6881` tcp+udp 与 `[::]:18080`；Agent 不挂 `docker.sock`（仅 docker-socket-proxy 只读挂载），`readOnlyRootfs`+capDrop ALL；Hub/Service/Agent 日志、app-data、Agent token 日志、TSB SQLite 中共享密钥/令牌命中计数均为 0（仅计数不打印值）；路由器 forward/input policy drop 且仅放行 `@tsb_nas6` 的 18080/tcp、6881/tcp、6881/udp；仓库仅 README 第 87 行 `dev-secret-0123456789` 与单测 `secret-value-123456` 占位假值；详见 12「1c 第 10 条安全抽查」。

> 逐条核对与缺口见 12「1c 十条验收逐条对照表」（2026-12-19 16:25 更新）：**第 1–10 条全部通过**。第 7 条已于 16:22 用实编译的 TorrentShopNX Windows PC 桌面版实测（整包 200→diff 200→304）；D10/D12/D13/D14 均 done。

## Phase 2：分布式与生产化增强

> 本仓可独立开发的 service 侧子项（批量扫描导入、分享密码尝试限速等）已拆到 [17-backlog.md](17-backlog.md) §A 跟踪；
> 设备端 v27/v28 回填阻塞于 devkitPro + 真机，见 [17](17-backlog.md) §B 与 [13](13-verification-debt.md) D15/D16；
> 平台层多节点/中转/卷/计费等归属 adep 仓，见 [17](17-backlog.md) §C。

1. 多节点调度（标签、资源、亲和、cordon/drain）、多 Agent 扩容、离线对账增强。
2. **BT TCP 中转实验项转正评估**：先补「IPv4 peer 如何发现并连接 16881」机制（自定义 tracker/端口通告/代理协议等）与单端口多 Service 映射，再决定是否实现；通用 L4 端口池与 UDP 中转（WSS 数据报封装，后续评估 QUIC）。
3. IPv6 地址自动 DDNS/变化上报、端口可达性探测与告警；独立大带宽 relay 安装包（`adep-hub-relay`）。
4. Volume driver 增强（project quota、ZFS/btrfs 快照、扩容、回收站策略）、用量与快照恢复。
5. Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）；指标面板与告警。
6. 计费/配额（节点资源、卷、Hub 中转流量限速与预算）。
7. 镜像分发增强：跨节点 `docker save/load` 或外部/自建 registry、rootless BuildKit/独立 buildkitd、构建出网白名单。
8. 导入已有数据做种增强（批量目录扫描/导入进度；单任务 `POST /api/tasks/import` 已在 Phase 1 后段 r14 实现）；分享限速/密码/并发控制增强；安全加固（per-Service secret 生成/轮换、容器隔离 gVisor/Kata、审计、socket-proxy 收敛）。
9. 控制台「工作节点 / 服务 / 存储卷 / 构建」管理面板（D11 后置部分；Phase 1 以 `adep services` CLI 与平台 API 承担）。

验收：两个 NAS Agent 分别跑不同 Volume 的 Service 并正常调度；拔掉一个节点网络时其容器继续做种、恢复后对账；Volume 快照恢复；UDP/中转在测试网络可用；per-Service 密钥轮换生效。

## Phase 3：平台化与体验

1. 多租户计费/配额与权限、管理员/普通用户角色。
2. Service 模板市场（TorrentSeedBox 一键模板：建卷、端口、HTTP 路由、节点选择）。
3. 独立大带宽 relay 安装包与文档；边缘节点 NAS 套件/安装脚本。
4. `adep export`/`adep serve` 支持 services/volumes 导出与本地运行。
5. 导出包与自托管形态完善；License/商业化能力（如需要）。
6. 多语言目录发布、RSS 自动订阅、上传量排行、移动端优化。

## Phase 4：Switch 远程管理能力扩展（2026-12-22 规划）

目标：在已接入真机「客厅 Switch」（`sw-qodznsrvkt`，sysmodule v35）基础上，把远程管理做成完整、精致、可验收的工作台能力。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §D。

| 方向 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| D1 SD 卡 / 相册上传下载与缩略图 | P0 | 设备传输票据、出站上传/下载、文件浏览器上传下载、相册缩略图/预览/批量导出 | done（r58/sysmodule v40；真机小文件上传/下载、40 MB + 248 MB 上传、100 MiB 下载 `done ok 104857600 B`（设备端 SHA-256 校验）、取消/进度均通过；D23 SD 会话泄漏已修复并真机闭环，见 13 D23 done） |
| D2 应用管理增强 | P1 | TitleID 反查游戏名/封面、退出当前游戏、卸载/删除二次确认与结果回显 | done（`/apps` 目录匹配 312 条 / 246 命中；`app_exit` 桌面态 `no_foreground` 与前台游戏 `exited` 均真机回传（任务 #32 `done`、`pgl_pid=0x86 pgl_term=0x0`、`status=exited`，主机弹「软件已关闭」按 OK 回桌面，`PING fg=0`）；`failed` 异常分支按代码/单测语义记录；见 13 D17） |
| D3 截图与录屏能力 | P2 | 伴生 applet/overlay 截图探针与实现、失败语义保持 failed、相册接入预览/下载 | done（方案 C 固化，带真机证据：用户在 hbmenu 手动运行 `sshots.nro` 两次均黑屏→「无法拍摄」→回 hbmenu，程序主动截屏在 sysmodule/applet 上下文均不可达；sysmodule `SHOT` 仍 `applet_rc=0x1159 capssu_init=0x66cce capssu_rc=0x1`；素材采集维持手柄截图/录制键落盘 + 相册搬运；前端必失败截屏入口已移除并改方案 C 引导 + e2e 断言，见 13 D19） |
| D4 通知与自动化 | P1 | Webhook/飞书通知、安装后自动关机/休眠、失败重试、超时清理、活动摘要 | done（飞书测试发送/真机事件/超时清理（#26）/失败重试（#26 retries=1→done）已真机验证；**r60 失败重试已收口为限定范围/可重试错误码/并发次数上限/二次确认+审计**；**2026-12-22 第七轮窗口自动关机真机全链路闭环**：install #37 done rc=0 → 平台自动下发 shutdown #38 → 审计 #74 `device.auto_shutdown` → 活动 #58 `auto_action` → 设备 `SHUTTING DOWN rc=0` 并离线（活动 #60 `device_offline`，8099 PING 超时）；关机确认后配置已恢复 `none` 并读回确认，其余基线未变。**设备现已关机，需用户手动开机**；证据见 12 第七轮窗口、13 D25、15 §13.26、17 §D4） |
| D5 在线稳定性与安全 | P2 | TLS 证书校验、轮询退避、保活 R&D、危险操作审计与凭据防护 | done（v38 已真机部署：`tls=on` 正常心跳/下载 200、自签/错域名证书 rc=60 被拒；空闲退避实测 ti 4→8→16→32、tri 5→20；安全加固 done；保活 R&D 结论与证据见 15 §13.16/§13.17） |
| D24 票据安全收紧 + 运维统计 | P1 | 下载/传输票据 TTL 缩短、绑定设备与任务、终态立即撤销脱敏；设备在线率/离线原因/传输统计只读 API + 前端展示；解锁后真机验证脚本清单；安全评估文档 | done（平台侧 r61 + 2026-12-22 第六轮真机回归通过）：TTL 下载 1 h / 传输 2 h；票据绑定 `device_id`+`device_task_id`；done/failed/超时/取消全终态撤销脱敏；`GET /api/devices/stats` + 设备页统计面板；`tools/verify_after_unlock.py`；`docs/19-security-assessment.md`。真机：传输 #9 4 MiB 下载 done 且设备文件 sha256 对账一致；job #4/任务 #36 NSP 安装 `rc=0`；DB 核对票据仅存哈希、终态 0 行、敏感列 `<redacted>`，旧票据重放 404；stats 计数/字节/耗时随传输更新；TTL 过期与跨设备/跨任务/超时撤销由单测覆盖。遗留：r61 前旧 install 任务 #7–#12 明文列未回刷；下载记录终态 sha256 列留空（见 15 §13.25、13 D24） |

| D6 NSZ/NCZ 安装包平台侧转换 | P0 | 目录大量本体/补丁为 NSZ（内含压缩 NCA 即 NCZ），内置安装器只吃标准 PFS0 NSP；第一版走平台侧预转换保底：BT 完成后平台离线转标准 NSP 入暂存，沿用现有 `PUSH` 链路；阶段 B 评估平台侧边下边转减双占；设备端 sysmodule 流式解压列为远期 R&D 不进 v1。格式调研、三路线对比、状态机/错误码/回退与安全边界见 `docs/15` §14；API 字段口径见 `docs/05` 设备安装包格式节 | **平台侧阶段 A 已落地（2026-12-22，迁移 020）**：格式识别、NSZ→NSP 转换器（整包 zstd + NCZBLOCK、AES-CTR 重加密、NCA SHA-256 校验、分块流式、失败清理/重试）、下载流水线集成；直通 NSP 不变。本机真实样本 Boomerang Fu 补丁 / Biped 2 转出 NSP，NCA 哈希与 nsz 参考一致。**第 3 步真机窗口（2026-12-22，r63 eea94be / rev 142）**：主包 NSZ `93.55 MB`→NSP `427.72 MB`，`1.881 s`，双 sha256 落库；夹具 `convert_failed` + `retry` 复位真机验证；产物推送安装**未闭环**（PUSH 36% 处 `ERR no response`，任务 #39 rc=1；未拿到 `rc=0`/`APP LIST` 命中/落盘证据，见 13 D26–D29）。代码 `af76c22`：选片 PATCH + 瞬时失败可重试；pytest **278 passed**、ruff 过。阶段 B 边下边转（2026-12-22 本地/单测级落地，迁移 021）：转换器按连续前缀增量重建、引擎顺序下载 + 前缀口径、后台线程不阻塞轮询、失败/超时/块表回退阶段 A；本机真实样本流式产物与阶段 A 整包产物 SHA-256 逐字节一致，pytest **296 passed**、ruff 过；真实 BT 在线重叠与大样本内存/耗时待节点恢复复测（13 D29）；`NCZBLOCK` 无样本；阶段 C 未立项。**2026-12-22 收尾**：用户确认 Boomerang Fu base+补丁可正常运行；主包（job #12/任务 #43）与补丁（job #13/任务 #44）NSZ→NSP→真机安装闭环，D26/B5/B6 done。状态 **done**（主链路闭环；D28 `NCZBLOCK` 样本、D29 阶段 B 真实顺序下载在线重叠与大样本性能调优单列残余，B7/D29 保持 partial，不得视为已完成） |

推进顺序：D1 → D2 → D4 → D3 → D5 → D6（D5 的 TLS/轮询退避可与 D1 并行；D6 平台侧转换不依赖设备端改动，可与其余 D 项并行起步）。验收口径：后端单测 + `ruff`、前端 `bun run build`、需要设备端的改动必须容器构建并真机验证；每项完成后同步 `docs/12`、`docs/15`、`docs/17` 与 `device-agent` 文档。

## Phase 5：Switch 远程管理体验与可靠性扩展（2026-12-23 规划）

目标：在 v43 sysmodule / r71 平台稳定基线上，进一步提升大样本转换性能、合集安装体验、设备升级与崩溃防护、可观测性、安全权限与阶段 C 预研。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §E；按 E1 → E2 → E3 → E4 → E5 → E6 逐项派发独立子代理落地并验收。E1/E2/E4/E5/E6 免设备重启；E3 是唯一可能需部署 sysmodule 并重启一次的任务（部署前向主代理报备，保留 v43 回滚产物）。全程禁止自动关机、禁止改 `on_install_done_action=none`、不得删除用户正式游戏。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| E1 大样本流式转换性能/内存优化 | P0 | 1.3 GB Biped2 及更大样本压测；前缀重复读取与 zstd 缓冲/内存上限；进度/ETA；阶段 A 一致性回归 | done（r72/rev 163，commit `578e657`：1.30GB 样本阶段 B RSS 1007MiB→150MiB、1.90GB 样本≈31MiB，A/B 产物逐字节一致；迁移 022 + `convert_eta_sec` + 前端 ETA；pytest 326/ruff/build/e2e 通过；未改设备） |
| E2 合集一键安装 base+patch+DLC | P0 | ContentMeta 解析 TitleID/版本/类型并排序，跳过已装同版本，逐项转换→票据→PUSH→安装→续传/重试/自动清理，前端合集入口与时间线；测试不动 Boomerang | done（r73/rev 165，commit `536cb4e`：迁移 023 + 7 条 API + 前端合集面板；pytest 346/ruff/build/e2e 通过；夹具/mock 验收、未触 Boomerang；D33 单件 base 真机合集闭环 2026-12-24 收口，多件合集真机口径列 docs/13 §15 D35 持续验证债；未改设备） |
| E3 设备升级与崩溃防护 | P1 | sysmodule v44 新增 RMDIR 清理空目录；升级前备份/失败回滚；上报 crash_reports/sys25.log 到平台事件与飞书告警；唯一可能需一次重启 | partial（r75/rev 169，commit `b667e66`：v44 一次重启升级成功 `PONG v44 sd=1 tls=on`、心跳 firmware=v44；RMDIR 清理 `tsb_v43_probe` rc=0、越界拒绝；TREE 不蓝屏；D31 并发 PING 无污染/任务 rc 一致；r74/r75 上线崩溃解析与去重；D39 失败回滚演练/D40 真机崩溃联调（含生产事件只读复核）done，D41 设备主动上报 open，详见 docs/13 §16；未关机） |
| E4 可观测性与告警面板 | P1 | 任务成功率/失败原因、传输速度、转换耗时/峰值内存、Switch 存储趋势、离线/崩溃时间线、一键重试 | done（r77/rev 173，commit `7a6e431`：只读 metrics/alerts API + 迁移 024 存储快照 + 可配置告警 + 前端指标面板；pytest 374/ruff/build/e2e 通过；线上巡检修复告警重复落库/离线倒计时刷屏并清理验证期噪音；D42–D46 持续验证债 open，详见 docs/13 §17；未操作 Switch） |
| E5 权限与安全加固 | P1 | 设备 token 轮换/重置界面、单设备 ACL、高风险接口限流、删除/卸载/关机二次确认+审计 | done（r89/rev 198，E5 `6b45860` + 冷却修复 `3288327` + D48 口径/采样收口与 D49 回滚安全网：迁移 025 ACL 分级写、Token 轮换确认门禁/旧失效/一次性明文、迁移 027 `prev_token_*` 与 revert 接口、限流 429、平台记录删除 confirmed 收口；pytest 438/ruff/build/e2e 通过；D48 closed 单实例口径+生产采样 0 次 429；D49 closed——2026-12-23 真机轮换/回滚闭环（旧 401/新 200、revert 恢复旧 200/新版 401、设备心跳 200），最终恢复原始 provisioned token；设备侧缓存留债已由 v46 热重载收口：sysmodule 轮询内重读 `remote.conf`，轮换/回滚免重启真机闭环，详见 docs/13 §18、docs/12 §22） |
| E6 阶段 C 设备端流式解压/边下边装 R&D | P2 | 技术可行性与风险/收益评估文档，不直接实施 | **评估 done（未实施）**（2026-12-23：基线 HEAD `3e75e58`/r79/v44；R&D 评估见 `docs/20`，结论摘要 `docs/12` §19、待验证假设 `docs/13` §19 E6-H1～H7；维持路线 ②+④，路线 ① 远期 R&D 不立项；PoC/实施仍 open，未改 sysmodule、未部署、未操作 Switch） |

## Phase 6：Switch 远程管理体验增强（2026-12-24 规划）

目标：在 Phase 5 收口后的稳定基线上，不重启设备、不改 `on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`、不删除用户游戏/数据的前提下，补齐设备诊断包、已安装应用库增强、定时维护与存储巡检三项体验能力。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §F；按 F1 → F2 → F3 顺序逐项派发独立子代理落地并验收，均优先免重启（0 重启），每项完成后跑门禁、必要时部署生产并核对 `/healthz`、回填文档与双远端同步。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| F1 设备一键诊断包 | P1 | 管理员导出脱敏 ZIP/JSON：PING/能力、APP LIST 快照、`sys25.log` 安全尾部、最近任务/事件/告警/审计摘要；前端设备工作台按钮；限制大小/超时、只读不改设备 | **done（2026-12-24，r93/`9a0208d`）**：`GET /api/devices/{id}/diagnostic-pack` 七分区脱敏聚合；16 例单测 + readonly e2e；生产 `/healthz` MATCH、settings 三项不变；只读身份生产 403 实测；管理员导出实拉留待 admin 会话复核（见 `docs/13` §21、`docs/12` §28） |
| F2 已安装应用库增强 | P1 | 基于完整 APP LIST 快照的搜索/排序/类型筛选、目录/任务元数据匹配名称与封面、来源/版本标记、JSON/CSV 导出、可更新/缺补丁提示（缺版本字段如实说明） | **done（2026-12-24，r94/`187bd40`）**：`/apps/library` + `/apps/export`（JSON/CSV BOM），目录 TitleID 精确匹配、未命中留空不造假；来源 task/bundle/unknown、更新恒 unknown、补丁配对标注；11 例单测 + readonly e2e；生产 698 条快照容器内只读复核通过；管理员视角 UI/导出实拉留待 admin 会话（见 `docs/13` §22、`docs/12` §29） |
| F3 定时维护与存储巡检 | P1 | 复用调度/设置框架定期清理终态临时产物/推送残留（dry-run、白名单、审计）、设备存储阈值与离线巡检告警（默认关闭或保守阈值、二次确认+审计）；不删用户游戏/数据 | **done（2026-12-24，r95/`6005176` + r96/`6b07584` 管理员线上复核收口）**：`/api/maintenance/status` 只读 + preview/run/inspect 三 admin 接口；白名单 `convert_products`/`cache_temp`，终态/过期/越界/符号链接/非白名单拒绝；10 键默认关闭或保守；12 例单测 + readonly e2e；生产 `/healthz` MATCH、settings 三项不变；生产 dry-run 0 候选 0 删除、巡检 active 0；管理员执行清理实拉留待 admin 会话（见 `docs/13` §23、`docs/12` §30） |

## Phase 7：Switch 远程管理增强二批（2026-12-24 规划）

目标：补齐 F1 诊断包设备日志实时抓取缺口、验证 F3 周期调度闭环，并评估/实现设备媒体素材增量同步最小闭环。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §G；按 G1 → G2 → G3 顺序逐项派发独立子代理落地，全程 0 重启设备、不改 automation 三项、不关机、不删除用户正式游戏与设备原文件；每项完成门禁、平台部署与 `/healthz` 核对、文档回填与双远端同步。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| G1 诊断包设备日志实时抓取 | P1 | 基于既有只读设备命令/任务/传输能力实时抓取 `/switch/agent/sys25.log` 尾部（16 KiB/200 行、8–10s 超时），失败降级 warning，脱敏入包；补单测与管理员真机复验 | **done（r100/`e483b7f`，2026-12-24，真机闭环 ✅）**：`await_log=true` 60s 长预算 + 管理员异步刷新后台沉淀脱敏缓存（`POST/GET .../log-refresh`，只读 403，审计 `device.diagnostic_log_refresh`）；pytest 563 passed、ruff/build/e2e 全过；真机 `available=true`、16,380 B/149–175 行、脱敏命中 0、审计落库、0 重启，详见 docs/12 §35、docs/13 §21 |
| G2 定时维护/巡检调度验证补强 | P1 | 验证 F3 三开关真实接入周期调度，用可控测试/时钟覆盖到期触发、dry-run/确认边界、冷却去重与审计；生产保持默认关闭 | **done（r98/`6dc3f5a`，2026-12-24）**：`_device_jobs_loop` 每轮调用 `run_scheduled`，三开关门控固化；定时 tick 强制 dry-run、巡检双关跳过；8 例 G2 单测、pytest 539 passed、ruff/build/e2e 全过；生产 healthz MATCH、三开关仍 false，详见 docs/12 §33、docs/13 §24 |
| G3 设备媒体素材增量同步 | P1 | 盘点现有相册/上传下载能力；未覆盖则实现按游标增量拉取新素材到平台可下载目录、清单与游标持久化、手动确认清理平台副本、不删设备原文件 | **done（r101/`56a8b8d`，2026-12-24，真机闭环 ✅）**：迁移 030 + `MediaSyncService` 增量闭环（只读 LS/既有 upload 通道、游标/清单/幂等去重/重启恢复、受控归档、confirmed 门禁清理不碰设备）；r101 收口后台异步 202、枚举预算 60s/单次 35s、`subdir`/`limit` 小范围与死根缓存；20 例单测、pytest 570 passed（1 既有 observability UTC flake，已随 2026-12-24 CI 去抖轮收口，见 docs/12 §37、docs/13 §26）、ruff/build/e2e 全过；真机小范围归档 1 张真实 jpg（86,163 B/SHA 一致）、下载回归、幂等无重复传输、cleanup 仅删平台副本且设备原文件仍在、审计落库；生产 healthz MATCH、automation 三项不变、maintenance 三开关仍 false、0 重启，详见 docs/12 §36、docs/13 §25 |

## Phase 8：设备任务通道延迟与体验收口（2026-12-24 规划）

目标：解决设备异步任务通道空闲指数退避导致的 18–24s 延迟（局域网联调已证明与带宽无关），并把相册全量枚举、诊断日志冷启动、前端进度反馈一并收口。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §H；按 H1 → H2 → H3 → H4 顺序派发独立子代理落地，仅 H1 需要一次设备重启（sysmodule v48），其余免重启；真机联调统一走本机局域网链路，生产仅发版与线上复核。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| H1 设备任务通道延迟优化 | P0 | sysmodule v48：任务轮询与心跳解耦，服务端长轮询 + 空闲退避收紧；目标 LS→GET 两跳 18–24s → 3–5s；单次重启部署、保留 v47 回滚、发版切 assets | **done**（2026-12-24，commit `ff0c6f4`，平台 r102；设备 v48 一次重启；APP LIST 端到端 5.10s→1.02s；详见 docs/12 §39、docs/13 §28） |
| H2 相册全量枚举可完成 | P1 | 分层枚举（年→月→日）+ 分片预算 + 游标断点续跑 + 进度；局域网真机较大范围增量同步验证 | 实现+单测完成（592 passed）；代码随 r103 上线，真机较大范围同步取证待设备稳定窗口（docs/13 §29） |
| H3 G1 冷启动超时消缺 | P1 | `await_log` 首轮冷启动重试/预热，冷启动即稳定返回日志 | **done**（2026-12-24，本地门禁通过、未发版；90s/LS 45s 预算 + 失败回落缓存并后台预热 + 复用首跳大小 + 逐轮耗时；真机冷启动 3/3 `available=true`，604 passed；docs/12 §46、docs/13 §30） |
| H4 前端等待态与进度补全 | P1 | 刷新日志/素材同步的等待态、进度（枚举目录数/当前子目录/已拉文件/字节/阶段）、失败重试；只读隐藏写操作 | **done**（2026-12-24，commit `deb3f84`，平台 r104；前端纯产物，后端字段沿用 H2/H3；596 passed、ruff clean、build/e2e 全过；详见 docs/12 §42、docs/13 §31） |

## Phase 9：可观测性与多设备接入（2026-12-24 规划）

目标：把「任务为什么慢/为什么失败」「平台与设备现在健不健康」「第二台 Switch 怎么接进来」三件事从口头经验变成产品内可见能力。全部平台侧只读优先、**0 重启设备**；不改 `on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`、不关机、不删正式游戏与设备原文件。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §I；按 I1 → I2 → I3 顺序派发独立子代理，每项完成单测/ruff/前端 build/e2e、按需发版并核对 `/healthz`、文档回填后派下一项。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| I1 安装/下载任务可视化时间线 | P0 | 阶段级耗时（下载→转换→派发→安装→清理）/速率/字节/失败原因/重试次数，前端时间线 + 失败一键重试（复用重试门禁） | 待实现 |
| I2 平台与设备健康面板 | P1 | 只读健康视图：版本/镜像 ref/commit、迁移状态、设备在线率、任务成功率、存储与日志体积趋势 | 待实现 |
| I3 多设备接入向导 | P1 | 第二台 Switch 接入流程页：remote.conf 模板（无真实 token）/部署包、写入步骤、连通性自检、常见错误码 | 待实现 |

## Phase 10：小步增强 §J（2026-12-24 规划）

目标：在 Phase 9 收口基础上做三项平台侧小步增强，全部只读/默认关闭优先、**0 重启设备**；不改 `on_install_done_action=none` / `retry_failed=false` / `timeout_cleanup_sec=3600`、maintenance 默认关闭且 `dry_run=true`、不删正式游戏与设备原文件；真机联调只走本机局域网 dev 链路（`tools/switch_local_lan.py`）。详细任务与验收清单见 [17-backlog.md](17-backlog.md) §J。

| 任务 | 优先级 | 概要 | 状态 |
| --- | --- | --- | --- |
| J1 相册定时增量自动同步 | P1 | 在既有维护/自动化设置与 5s 调度框架上增加 `media.auto_sync_enabled=false`、`interval_minutes`（默认 360）、`subdir`/`limit`；到期调用既有 media_sync 异步任务（在途跳过、离线/失败不阻塞并复用告警冷却去重）；设置页开关/间隔/最近运行状态，写操作 admin + 二次确认/审计；单测覆盖门控/到期/在途跳过/失败不刷屏；生产默认关闭 | 实现+门禁完成，待发版（本地 pytest/ruff/build/e2e 过，待发版线上复核） |
| J2 设备通道延迟可观测 | P1 | `/api/health-panel` 增加只读设备任务往返指标（`device_tasks` 派发→拾取、拾取→回包、总耗时 p50/p95/max、样本数，窗口默认 30 分钟/`?window_min` 上限 1440）；无数据 null+说明；前端健康面板小块展示；不回填历史、不造假 | 实现+门禁完成，待发版（本地 pytest/ruff/build/e2e 过，待发版线上复核） |
| J3 多设备接入向导实战演练 | P2 | 用测试设备走一遍 I3 向导（创建测试设备→模板/占位 conf→bundle 下载→模拟心跳/PONG 自检→400/401/timeout 分支），验证权限矩阵与审计；跑完删除/归档测试设备，不碰 `sw-qodznsrvkt` 与正式数据 | done（2026-12-25 隔离 dev 库 8010 演练闭环：三态/错误码/权限矩阵/审计/清理全取证，pytest 653、ruff、vite build、readonly e2e 过；0 重启未碰生产；证据在仓库外，详见 12 §55、13 §39） |

## 文档与决策跟踪

- 本轮审查与决策见 [10-review-and-decisions.md](10-review-and-decisions.md) §九。
- Phase 0 实测见 [11-phase0-validation.md](11-phase0-validation.md)（已回填）。
- 1a 详细进度见 [12-implementation-progress.md](12-implementation-progress.md)；验证债与清债清单见 [13-verification-debt.md](13-verification-debt.md)。
- 当前状态（2026-12-19）：Phase 0 已完成；1a 单元 A–R 已实现，P0 债 D1/D1b/D2/D3/D9 已清，D11 最小 CLI 已清（adep `86ac8548`，控制台面板后置 Phase 2），D4/D6 已清（2026-12-19）、D10/D12/D13/D14 已清（2026-12-19 15:30–16:25）；1b S1 + M1（真实小种子下载/做种/重启恢复已验证，剩余公网 IPv6 外部直连）+ M2（S2/S3 真机联调）+ S6（完整 SPA/设置/WS，r8）+ S5 增强（密码分享/单分享限速/静态资源 HEAD，r9）+ S4/D12（真实种子端到端/元数据 fastresume，r12）+ S4 做种并发上限（`bt.max_active_seeds` 强制/`auto_paused` 排队，r13）+ S4 导入已有数据做种（默认校验/`seed_mode`/目录名 infohash 匹配目录库，r14）+ D13 定时调度（自动同步不重写发布）已完成（Hub 平台网关修复 `336916a9` 已部署；单测 94 passed，当前生产 `adep/torrentseedbox:r19` rev48/desiredRevision49），D12/D10（公网 IPv6 直连与变化）、D13（真实客户端）、D14（真实 OAuth 登录回跳）已于 2026-12-19 15:30–16:25 补齐，**1c 十条全部通过，Phase 1 完成**（逐条对照见 12）；单元 S 中转降级实验项。
