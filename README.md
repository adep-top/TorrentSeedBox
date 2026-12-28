# TorrentSeedBox · 云驿柯站

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/adep-top/TorrentSeedBox?sort=semver)](https://github.com/adep-top/TorrentSeedBox/releases)
[![Stars](https://img.shields.io/github/stars/adep-top/TorrentSeedBox)](https://github.com/adep-top/TorrentSeedBox/stargazers)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](service/pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](docker-compose.yml)

**云驿柯站**（TorrentSeedBox）是面向 [TorrentShopNX](https://github.com/Langegen/TorrentShopNX) 游戏目录的**自托管下载加速 / 做种盒子**。

加载 TorrentShopNX 兼容的游戏目录（magnet 链接），在 Web 界面选择游戏创建下载任务；下载中与下载完成后自动做种，为其他磁力/种子下载加速；管理已下载数据，并为完成的游戏生成可分享的 HTTP 下载链接；还可以把聚合后的目录重新发布为 TorrentShopNX 客户端可直接使用的目录源。

项目是**独立服务**，不修改 TorrentShopNX 源码，既不依赖 adep 平台也可以独立部署；同时也原生支持部署到 adep 平台（网关签名鉴权 + Agent 托管）。

![云驿柯站 Web 管理端预览](preview.webp)

## 🚀 一键部署到 adep（推荐）

**[👉 点这里，把这套游戏盒子部署成你自己的实例](https://adep.top/dashboard?importRepo=https%3A%2F%2Fgit.a.jajabjbj.top%3A6602%2Fa%2FTorrentSeedBox)**

**在线示例**：https://box.adep.top/games （访客只读：可浏览目录、搜索、复制磁力；登录后可下载与做种）

> **VIP 专属**：通过 adep 平台的 **Docker 部署能力**（Service 声明 / 部署）部署本项目需要 adep VIP（专业版 / 团队版）；
> 也可以按下方「快速开始」在你自己的服务器上免费 Docker 自部署，不受此限制。

## 功能特性

- **游戏目录**：配置多个上游目录源（URL / 本地文件 / 镜像，支持多语言）并聚合成一份本地目录，支持全文搜索、类型/语言/大小筛选、合集与相关推荐。
- **下载与做种**：基于 libtorrent 2.x，支持磁力解析、DHT/PEX/LSD、公共 tracker 追加、下载/做种并发上限排队、做种分享率/时长生命周期、全局限速、低空间保护、断点续传与重启恢复、导入已有数据做种。
- **HTTP 分享**：为任务生成可撤销、可过期、可限次、可设访问密码与限速的分享链接；支持 Range 断点续传与分享页。
- **目录发布**：按语言导出与 TorrentShopNX 客户端兼容的目录整包与 `catalog_diff.json`（ETag/304、增量、版本历史与回滚、可选访问令牌）。
- **自建游戏库（发布游戏）**：Web 端上传游戏文件/文件夹或指定 `data/` 下已有本地文件夹，后台制种生成 `.torrent` 与磁力链接并直接做种分享；同时写入游戏目录（自建游戏），支持编辑详情、封面与截图，随目录发布一并导出。
- **Web 管理端**：Vue 3 SPA（目录 / 发布游戏 / 任务 / 分享 / 上游源 / 目录发布 / 设置），WebSocket 实时快照与可热生效设置。
- **双鉴权模式与权限**：独立部署内置管理员密码 + 会话 Cookie 登录；部署到 adep 平台时自动切换为 Hub 网关注入的 HMAC 身份签名，支持管理员/只读账号隔离、账号菜单（用户信息 / 退出登录 / 切换账号）；只读账号配置页控件统一禁用并由请求层兜底。
- **操作审计**：记录管理写操作与只读账号被拒请求（不保存请求体），`/audit` 页面按操作类型/结果/操作人筛选查看最近 100 条；CLI 历史事件清理等非常驻动作也在审计标签表登记中文名称。
- **定时维护与存储巡检（F3 / G2）**：白名单平台暂存产物（转换终态过期产物 / cache 临时残留）dry-run 预演优先、执行模式二次确认门禁 + 审计；后台周期 tick 按三开关门控，定时清理固定 dry-run 不自动删除（真实删除仅手动确认门禁），存储/离线巡检开关双关时跳过；设备存储水位/离线巡检告警复用既有通知/去重/冷却，全部开关默认关闭或保守阈值；只读状态接口回显最近清理摘要与活跃问题，不扫种子源/用户正式数据，符号链接与越界/非白名单路径拒绝并记录。

## 🛡 抗封锁：Cloudflare 壳 + 服务号引流

盒子对外地址可能被墙/被投诉下架，因此对外入口做了一层可随时更换的壳：

- **Cloudflare Worker 反代**（`deploy/cloudflare/`）：`https://tsb-box.842269153.workers.dev` 全路径透传到 `box.adep.top`（Host 重写，WebSocket 原生 101 透传，并覆盖注入 `x-tsb-shell: 1` 壳标记与 `x-tsb-shell-origin: <浏览器所在 origin>`）。源站被封时改 `src/worker.js` 的 `ORIGIN` 重新 `wrangler deploy`，对外 workers.dev 地址不变；部署：`cd deploy/cloudflare && wrangler deploy`（凭据在 `~/.cf-home` 式 HOME 下，见 wrangler OAuth）。
- **直连源站只展示引流页**（2026-12-28）：直接访问 `https://box.adep.top/` 下任何页面（`/`、`/games`、`/tasks`、`/s/*` 等 HTML 导航）都由 adep 网关回「关注服务号『云柯驿』→ 发送 `tsb` → 获取最新地址」的单文件引流页（不依赖盒子 Service 存活）；只有经 Cloudflare 壳访问（带 `x-tsb-shell: 1`）才照常进入盒子，`https://tsb-box.842269153.workers.dev/games` 内容与服务不变。`/api/*`、`/assets/*`、`/healthz`、WebSocket 不受门页影响；页脚展示项目开源仓库地址 [`github.com/adep-top/TorrentSeedBox`](https://github.com/adep-top/TorrentSeedBox)。
- **服务号关键字引流**：全站顶栏「最新地址」按钮弹窗展示服务号二维码（经 `GET /api/wechat-funnel` 代理 adep Hub 的 follow-gate status，Hub 不可达时回落内置占位图）+ 关键字 **`tsb`**；粉丝给服务号发「tsb」，adep 公众号回调自动回复 `WECHAT_MP_TSB_REAL_URL` 配置的当前生效地址（源站换壳后运营改该环境变量重启即可，粉丝重发关键字拿新址）。
- **壳域登录与会话（2026-12-28）**：经 Cloudflare 壳访问时登录后会回到**壳域**而不是源站引流页，并在壳域正常拿到身份。链路：Worker 注入的 `x-tsb-shell-origin` + adep 白名单 `BOX_GATEWAY_SHELL_ORIGINS`（生产 `https://tsb-box.842269153.workers.dev`）→ 网关未登录跳转改走 Hub 引导端点 `/api/v1/auth/box-session/bootstrap?returnTo=<壳域当前地址>` → 登录后签发 60s 一次性票据 → 壳域 `/__adep/box-session` 换发 **host-only** 的 Hub 会话 Cookie（不带 `Domain=.adep.top`，Shell 域后续请求携带它，`/api/me` 等按原会话解析）。TSb 前端网关模式登录直接访问受保护路径（由网关按来源生成回跳），登出在异域壳场景改跳当前源站受保护路径重新引导；直连 `box.adep.top` 行为不变。adep 侧说明见 `docs/ops/box-shell-session.md`，生产需保证 `BOX_GATEWAY_SHELL_ORIGINS` 与 Worker 实际 origin 一致（换自定义域时同步改）。

## 🎮 Switch 远程控制台（新）

同一个仓库里还有一套**把 Switch 变成可远程管理的机器**的设备端工具链（`device-agent/`），
装在破解过的 Switch 上之后，用浏览器就能管这台机器——装游戏、传文件、改卡上的东西、
回收相册素材、一键出竖版成片；不用再把手柄拿起来。

| 能力 | 状态 | 怎么实现 |
| --- | --- | --- |
| HTTP 推送下载后安装 NSP/XCI（断点续传） | ✅ | 复用 TorrentShopNX 的安装核心，跑在常驻 sysmodule 里 |
| 平台选片 → BT 下载 → NSZ→NSP 转换 → 下发安装 | ✅ | 平台下载 job + 票据/HTTP 分享 + sysmodule 出站 `PUSH`；Boomerang Fu 主包与更新补丁已真机验证（2026-12-22，含用户启动确认）；任务可展开五阶段时间线（下载/转换/派发/安装/清理，含起止/耗时/字节/失败原因/重试），失败任务按权限重试、只读身份隐藏重试入口 |
| 合集一键安装 base+patch+DLC（E2） | ✅（夹具口径 + 单件真实 homebrew 真机闭环；r91 已部署；D34/D37 收口 done；D33 单件 base 真机合集闭环 2026-12-24） | 解析 NSP/NSZ ContentMeta，按本体 → 最高版本补丁 → DLC 排序逐项走既有转换→票据→`PUSH`→安装→重试→自动清理；逐项安装后 `tsb_push_job_<id>.nsp` 自动清理、不自动关机/重启；单项失败隔离可重试，已装同版本跳过；只读身份可浏览合集计划/进度/复核原因，写操作按权限隐藏；待复核项支持受控放行/标记已装（二次确认 + 审计）；源任务超时回收并写明原因。未改 `on_install_done_action=none`、不自动关机。2026-12-24 经平台合集入口把真实 2048 开源 nx.js NSP（单件 base）跑通预览→创建→票据→PUSH→真机安装→自动清理（合集 #1/项 #1 done，源·产物哈希 `5de4daa9…3dbdb`，`APP NAME` rc=0，重启 0 次）。持续验证债：D35 真实加密 NCA 回退样本（合成回退 filename/guess 与 needs_review 夹具已验；NCA 直读偏移口径已按 nsz 5.0.0 参考源码对齐；真实加密 2048 NSZ 复核回退口径不误判 base/patch/DLC；真实多件合集 base+patch+DLC 排序/已装跳过/版本字段真机与离线读取仍待授权窗口复核），见 `docs/13` §15。2026-12-24 01:17 再排查轮：5 节点无合法 homebrew 多件打包/签名环境，生产卷多件集合均为商业游戏禁碰，唯一合法 homebrew 为 2048 单件 base；D33 多件真机口径、D35 真实多件加密样本核验仍 open（证据 `docs/evidence/d33-sample-search/` §7.8） |
| 设备升级备份/失败回滚 + 崩溃感知上报（E3） | 🟡 partial：D38 v44/RMDIR/升级/D31 真机闭环；**D39 失败/回滚演练真机完成**；**D40 崩溃路径受控联调 + 生产事件只读复核闭环**；**D41 build#4 标记持久化/清单去重 + 平台 r88 窗口内重复不落 deduped 行，真机闭环** | sysmodule 安全 `RMDIR`（仅 `/switch/agent/` 下空目录，已清理 `tsb_v43_probe`）；`tools/switch_ctl.py` 升级前备份基线 + 显式回滚 v43/v41（不自动关机、不二次重启）；D39 演练 2 次重启后恢复 v44；平台解析崩溃错误码/Program ID、脱敏限长去重、落 `device_crash` 事件走既有通知渠道；D40 夹具经 `/me/crash` 落 critical 事件进 metrics 时间线、无信号隔离、心跳不阻塞；D41 v45 复用心跳通道扫描本 PID 转储、头部 ≤16KiB、SD 标记清单去重；build#4（530,805 B / `3d722d5e…195916`）18:25:39 一次重启上设备，`PONG v45`/`hbcode=200`/`sd_mounted=1`/`firmware=v45`，mark 131 B 含 4 份转储名；平台 r88 窗口内重复崩溃不再落 deduped 行，稳态无新增事件行，0 条 parse_failed；历史 deduped 行 2026-12-23 已经 `tools/prune_device_events.py` 归档清理（删 264、留 5 deduped + 11 sent，备份/审计见 `docs/13` §16） |
| 可观测性与告警面板（E4） | ✅（r81 已部署；D42–D46 本轮收口） | 只读指标聚合（任务/Job 成功率与失败原因、传输平均/峰值速率、转换耗时、存储快照趋势、离线/崩溃时间线）+ 可配置告警规则（离线/崩溃/失败率/耗时/存储水位/连续失败，冷却去重、静默/恢复、复用既有通知渠道）；前端「运行指标与告警」面板，写操作按权限隐藏。转换峰值 RSS 开始/进度/结束采样落库（进程级上界，历史空窗 null 不回填）；传输进度 ≥2s 轻量快照点给瞬时速率（未采样不插值）；存储超 30 天按日聚合归档；管理员重试链路 e2e 覆盖重派/确定性拒绝/危险动作禁止。阈值生产样本校准待有会话复核，详见 `docs/17` §E4、`docs/13` §17 |
| 权限与安全加固（E5） | ✅（r89 已部署；D48 closed、D49 closed，设备侧缓存留债已由 v46 热重载收口） | 设备 Token 二次确认轮换、旧 token 立即失效、新 token 一次性返回且审计不落明文；上一版 token 单级保留 `prev_token_*`，`token/rotate/revert` 闭环前可回滚（无 prev 409）；单设备 ACL（查看/传输/安装/危险分级，防跨设备 IDOR，管理员全权；被授分级权限的非 admin 可调用对应设备级写接口，未授权设备 404、缺权 403）；高风险接口限流 429（共享 SQLite 计数，迁移 028，同 Volume app.db 多进程/多实例共享窗口；WAL + busy_timeout=5000；未 configure 内存兜底）；危险动作与平台记录删除服务端强制确认门禁。D48 共享 DB 计数 + 单测闭环（2026-12-23 补强：两独立子进程共享 DB 互读/双进程互斥 429、640/320 次并发放行恰为阈值、路由 429 落审计；生产仍单实例，多副本实机采样留债）；D49 真机轮换/回滚闭环（旧 401/新 200、revert 恢复旧 200/新版 401、设备心跳 200），最终恢复原始 provisioned token；v46 起 sysmodule 轮询内重读 `remote.conf`，轮换/回滚免重启热生效，真机闭环，详见 `docs/17` §E5、`docs/13` §18、`docs/12` §22 |
| 阶段 C 设备端流式解压/边下边装 R&D（E6） | 🟡 评估 done（未实施；PoC/实施 open） | 仅完成可行性与风险/收益评估：四条路线（设备端流式解压直装 / 平台预转换+分段推送 / 混合重排局部解压 / 现状优化）对比，维持平台预转换 + 现状优化，设备端流式解压列为远期 R&D 不立项；最小 PoC 拆为工具链基线 → 解压正确性 → 受控真机内存/性能 → 流式安装 PoC。评估全文 `docs/20`，结论摘要 `docs/12` §19，待验证假设 `docs/13` §19（E6-H1～H7）；本轮未改 sysmodule、未部署、未操作 Switch |
| 卸载应用、列出已装软件 | ✅ | `ncm` 内容数据库 + `ns` 应用记录 |
| 上传 / 下载 / 改名 / 删文件、新建目录、递归列目录 | ✅ | 自研 TCP 8099 协议（`PUT/GET/DEL/MV/LS/TREE`，TREE 深度上限 4） |

> **设备端版本状态**：生产 **r123/`177768a`**（version 0.33.1，`/healthz` commit MATCH；r123 = §T **T1 生产开启备份首轮 + T2 种子缺口收口 + T3 备份可观测**：T1 生产 `PUT /api/settings`（`confirmed:true`）开 `backup.enabled=true`/`interval_minutes=1440`/`keep_days=7`/`dir=""`，审计 `settings.update` id 218，仅这 4 键变、automation 三项 / maintenance 三开关+`dry_run` / `media.auto_sync_enabled` / J1 未动；5s tick **调度自动**首轮成功：`app-20261225-140515Z.db` **76,800,000 B**、`integrity=ok`、迁移 **36/36**、耗时 **154 ms**、`next_run_at=1798293915`（2026-12-26 22:05:15 +0800）、`retained_count=1`，宿主只读校验 39 表全等（settings 快照差 1 = `backup.state` 后写），`alert_events` 无 `db_backup:fail`；轮转在隔离 dev 库验证（`keep_days=2` → 删 3 过期 + 5 超限、留存 14、`notes.txt` 保留）；T2 `db.py` 种子补 `automation.retry_devices=[]`/`retry_actions=[]`/`retry_window_sec=0`/`retry_max_concurrent=2`（不改行为），`tools/check_docs_consistency.py` 复跑 `doc_drift=0 code_gap=0` 退出 0 并进 CI；T3 `/api/health-panel` 新增只读 `backup` 小节（`enabled/last_success_at/last_age_sec/last_size_bytes/last_integrity/status ok|stale|failed|disabled/retention_kept/note`，>2×间隔判 `stale`），Settings 备份卡出状态标签 + 人话；pytest **724 passed**、ruff clean、bun build、e2e 三条全过；build `96f6ba83-f81c-410f-a4f8-8c5a7984d118` → image `sha256:0121dbe1…b27643`，release rev 273→274 `running`；部署后 `backup.enabled=true` 持久、`next_run_at` 未重置、`/api/health-panel` `backup.status=ok`/`note=备份正常`、匿名 `/api/backups/status` 401、`settings` 88→92 行（四键种子落库）；**0 设备重启，累计仍 11**；未构建 v50、未改 automation 三项/maintenance/J1；此前 r122/`a7bbdcf`（version 0.31.0，`/healthz` commit MATCH；r122 = §S **S1 SQLite 在线备份 + S2 恢复演练**：新增 `service/app/backups.py`（`sqlite3.Connection.backup()` 在线逐页备份，WAL 安全不阻塞写；UTC 文件名 `app-YYYYMMDD-HHMMSSZ.db` + 临时名原子 `os.replace`；写后 `PRAGMA integrity_check=ok` + 迁移数/`user_version` 记入状态，失败只删临时文件不破坏旧备份；按 `keep_days` + 数量上限 `max(keep_days*2,14)` 双轮转，只删自身命名文件；复用既有 5s tick 不新起线程；失败告警走既有 notifications、去重键 `db_backup:fail`）；5 个 settings 键 `backup.enabled`（默认 **false**，生产未打开）/`backup.interval_minutes`=1440/`backup.keep_days`=7/`backup.dir`=""（默认数据卷 `backups/`）/`backup.alert_cooldown_minutes`=30；管理员接口 `GET /api/backups/status`、`POST /api/backups/run`（`confirmed:true`，审计 `backup.run`）、`POST /api/backups/{name}/verify`（只校验），**不提供在线恢复接口**（恢复为 ops runbook 手工步骤，见 `docs/06`）；Settings 维护区「数据备份」状态卡（立即备份按钮仅管理员可见）；单测 +14（pytest **711 passed**）、e2e 三套（readonly/health-panel/permission）全过、`docs/21` 补 3 条备份路由行；S2 本机演练（dev 库拷贝）：备份 724,992 B、integrity `ok`、迁移 36/36、恢复实例 `/healthz` 200、33 表逐表零差异（证据 `~/.tsb-local-lan/evidence/s1-backup-drill-1798197727.json`）；生产 `/tmp` 只读源演练（不动线上库）：源 `app.db` 76,800,000 B（+WAL 77,917,472 B）→ 宿主 `/tmp` 备份 **76,800,000 B / 99.1 ms / integrity ok / 迁移 36/36 / 39 表全等（diff 空）**，关键行 `devices=1, device_tasks=95, audit_logs=217, alert_events=39, settings=82, schema_migrations=36`，演练后 `/tmp` 文件已删、生产 `/healthz` 无变化（证据 `~/.tsb-local-lan/evidence/s2-prod-backup-drill-20261225.json`）；r122 镜像构建 build `f972f1ea-2f9d-491a-ae84-1252bea5470d`（前三次因 build 节点 pip 读 files.pythonhosted.org 超时失败，第四次成功；image `sha256:adad4f329e3e559397ac5bea1a19a72bcbb76dc9527fb9b5dd05098f2505e892`，release rev 271→272）；生产复核 `backup.enabled=false`、`interval=1440`、`keep_days=7`、`dir=""`、`alert_cooldown=30`、迁移 36/36、匿名 `/api/backups/status` 401；**0 设备重启，累计仍 11**；未构建 v50、未动 automation 三项/maintenance/J1、未派生产设备任务；S3 文档一致性校验已收口（`tools/check_docs_consistency.py`，code_gap=0，见 docs/17 §S/§T）；此前 r121/`f3c902f`（version 0.29.0，`/healthz` commit MATCH；r121 = §R **权限矩阵盘点 + 三身份 e2e + 单测补齐**：`docs/21-permission-matrix.md` 盘点 134 条用户面路由 + 15 条公开静态/SPA 路由，按公开/读/管理员读/写/危险写/自助写/设备自服务分类，逐条给匿名·只读·管理员三身份期望与实测（本轮未发现实现错或断言错，4 条边界行为引代码行说明）；新增 `e2e/permission-matrix.mjs`（`bun run e2e:permission`，隔离临时库三身份 210 例，断言真实 HTTP 状态 + 审计落库行，缺依赖硬失败），CI 真跑并上传 `e2e-permission-matrix` 制品；补 `test_permission_matrix.py` 6 例（device-assets / onboarding conf / 设备任务写 / 维护执行 / token 轮换 / 诊断包），pytest **697 passed**；生产只读复核：匿名 15 条非公开路径全 401、只读读接口 200 而管理员读 403、管理员对照 200，全程无写请求；0 设备重启，累计仍 11；此前 r120/`2d87826`（version 0.27.0；r120 = §Q **Q1 e2e 工程债 + Q2 通道健康趋势 channel_trend + Q3 证据索引**：`service/web` 显式声明 `playwright 1.65.1`（`bun` 为实际包管理器）并抽出 `e2e/lib/playwright.mjs` 共用寻源，缺依赖时硬失败并打印可复制安装命令（`npx playwright install chromium`、`TSB_E2E_CHROME` 复用系统 Chrome；`TSB_E2E_ALLOW_SKIP=1` 仅作本地应急并写 `SKIP:` 原因），GitHub Actions `ci.yml` 真跑 `e2e:health-panel`（降级单视口 × 仅管理员、Chromium 缓存、截图与 `report.json` 传 artifact）；`/api/health-panel` 新增 `channel_trend`（`?days=` 1–30 钳制、默认 7 天、`Asia/Shanghai` 自然日切桶、四态样本占比 + `poll_gap` 日 p50/p95 + `time_sync` 日中位数，无证据日期不出桶不补 0，局限写进 note），Settings 健康面板出 7 日趋势条（四色堆叠 + 时钟偏差 sparkline，390 卡片内横滚）；生产实测 `channel_trend?days=7` 出 1 桶：`sw-qodznsrvkt` 4 样本 `ok 2 / sleeping 2`、`poll_gap p50 932s / p95 1848s`、`time_sync −17.0s`；`docs/13` 增附录 A 证据索引；0 设备重启，累计仍 11；此前 r119/`a7c2dfc`（version 0.25.0；r119 = §P **P1 健康面板视觉 E2E 落库 + P2 通道健康窗口语义对齐 + P3 设备页折叠面板打磨**：新增仓库内可复跑 `npm run e2e:health-panel`（`e2e/serve_health_fixture.py` 隔离临时库种 4 类通道状态 + 时钟三档 + 旧固件 unknown 行，`e2e/health-panel-visual.mjs` 用 Playwright headless 在 1440×1000 / 390×844 × admin/guest 断言异常置顶 suspect→backlog→sleeping→ok、当前固件置顶 unknown 最后、无截断、console 无 error、只读看不到健康面板与内部数据且无写请求，失败留截图+摘要、成功自清）；`channel_health` 回带 `window_note`，请求窗口≠30 分钟时回 `baseline`（同时刻 30 分钟 summary + `changed` 差异设备 + 说明），生产 1440 窗口 `suspect:1` 与 30 分钟 `ok:1` 的差异现由 `baseline` 显式解释；任务行改两段式、终态任务不再画满宽进度条；0 设备重启，累计仍 11；此前 r118/`68fc459`（version 0.24.0；r118 = §O **O1 生产 time_sync 真样本 + O2 双视口真浏览器 QA 收口 + O3 文案合卡**：生产只读 `power_info #97`/`app_list #98` 出真实 `time_sync` = `offset_sec −17.0`（Switch RTC 快约 17s）/ `abs_max 17.0` / 2 样本 / `status notice`（30min 与 1440min 同值）、`channel_health(30min) ok:1`、无 `device_clock_skew` 告警；QA 用 Playwright headless 1440×1000 + 390×844 × 管理员/只读走查 Settings 健康面板/Devices 页/接入向导/设备详情（隔离 dev 库回放，20 张截图），修掉 4 条真实缺陷——休眠证据改为取不限窗口最近 `poll_gap`（`poll_gap.recent_max_sec`，1848s gap 落出 30min 窗口后不再被降级成 suspect）、可疑文案拆 `suspect_stale`（心跳过期不再自称「心跳新鲜」、删「阈值为空」兜底）、通道卡片异常置顶 + 当前固件置顶；O3 统计卡下新增「设备健康口径」把 `device_offline`/通道健康/`time_sync` 统一解释；毫秒级延迟**拍板延后**（不做独立 v50，随下次有实质 sysmodule 需求一起加 ms 字段）；0 设备重启，累计仍 11；此前 r117 = §N **N1 设备时钟偏差诊断**：迁移 036 `device_tasks.clock_offset_sec`（= server now − device_now，回包时算，带符号秒；旧行 NULL 不回填），`/api/health-panel` 的 `device_latency` 新增 `time_sync`（中位偏差 / abs_max / 样本数 / last_at / `status ok|notice|warn` / 阈值 notice 5s·warn 120s / note，无样本 null+note），告警仅 warn（≥warn_sec 且样本 ≥2）触发、`device_clock_skew:{device_id}`、冷却 12h、恢复发 resolved，Settings 延迟卡加「设备时钟偏差」行（真机 dev 实测 Switch 快 16s → `offset_sec −16.0`、`status notice`、未告警），0 设备重启；此前 r116 = §M **M1 通道异常识别与告警**：`/api/health-panel` 新增 `channel_health`，按 `poll_gap` + 心跳/任务时间把设备分为 `ok/sleeping/suspect/backlog`（阈值 8 个 `channel.*` settings 可调：预算 28s、可疑 84s、休眠 300s、心跳新鲜 90s、回包积压 60s、最小样本 3、开关、冷却 360min），告警走既有 notifications、去重键 `channel_health:{device}:{state}`、冷却 6h、恢复发 resolved，Settings 健康面板与设备页出人话提示；生产只读复核 `sleeping` 分类命中（`sw-qodznsrvkt` 心跳 204s 前、`poll_gap` 1848s、v49），0 设备重启；此前 r115 = L1 `3a61f41` 迁移 035 `device_tasks.picked_at`/`poll_gap_sec` + sysmodule **v49** 真实拾取锚点（任务取走时上报 `picked_at`/`poll_gap`/`device_now`，平台按 `device_now` 校准时基，`device_latency` 区分真实/代理锚点样本并新增 `poll_gap` 汇总；此前 r114 `41ca352` 含 K1 迁移 034 `device_firmware` 与按固件分组、r113 `292e019` 含 §J J1/J2/J3），设备运行 **v49**（sysmodule 532,313 B / `6bfdd0d66c7fc89c4542e85015cf5838ca5a586bc50fea5fe8bc9f62b84d38e3`、bridge v2 221,184 B / `5582bfb9…216`、zip `tseed-sdcard-v49.zip` 510,479 B / `63caea5c…4c19`；v48 `f84f3e93…340dfe` 为回滚保留版本）。**v49 L1 真实拾取锚点**：任务真正取走时上报 `picked_at`（epoch 秒）+ `poll_gap` + `device_now`，回包体无锚点时与 v48 逐字节一致（旧平台兼容）；平台按 `device_now` 校准时基后落 `picked_at`（迁移 035），`device_latency` 区分真实/代理锚点样本并新增 `poll_gap` 汇总；局域网 dev 链路真实纯拾取延迟 real p50 **0.0s** / max 1.0s（此前 `updated_at` 代理口径 16.0s 为端到端），真机 `PONG v49 sd=1 tls=on hbcode=200`。**v48 H1 任务通道长轮询 + 任务/心跳解耦**：任务拉取 `GET /api/devices/me/tasks?wait=18`（平台长轮询派发即唤醒），任务线程空闲退避 base 2s / cap 10s、忙时立即连拉，心跳仍走 `poll_interval_s` 默认 15s；一次有效重启上机，`PONG v48 sd=1 tls=on hbcode=200 boot=6c5d`；局域网 dev 链路 APP LIST 端到端 5.10s→1.02s（26,840 B/703 行/698 条，无 PONG 污染）。v47（531,673 B / `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461`）为回滚保留版本。**v47 修复 `APP LIST` 回包截断（D51，closed）**：设备捕获/任务缓冲各扩到 64 KiB、平台落库上限 12000→65536；一次有效重启上机，`PONG v47 sd=1 tls=on hbcode=200 boot=4cdd`，raw `APP LIST` 26,841 B/703 行、`count=698`、`01179e9b38a60000` 命中、无截断/污染；平台任务 #57 端到端 done/rc=0、`result_msg` 26,840 字符/703 行、`/apps` 快照 698 条含 2048、无 PONG 污染（2026-12-24 复验）。v46（531,801 B / `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087`）为回滚保留版本。**v46 真机闭环（2026-12-23 r89，历史）**：基线 v45 build#4（530,805 B / `3d722d5e…195916`）只读在线，单次 `deploy tseed-sys-v46.nsp --want v46` 上传/校验/备份/切换全 OK，伴随一次 sysmodule REBOOT；回包 `PONG v46 sd=1 tls=on hbcode=200`，boot `5760→489e`、`firmware=v46`、`sd_mounted=1`。**D49 设备侧热重载收口**：受控 rotate（旧 token 401/新 token 200），PUT 新 `remote.conf` 后约 5s 内日志 `remote: conf reloaded`，心跳回 `hbcode=200`，**boot `489e` 未变、`up_s` 单调前进（免重启）**；revert 恢复旧 token 200/被换下 401，备份配置逐字写回（294 B / sha1 `b39ba9ef…c317`）后再次 `conf reloaded`、`hbcode=200`，boot 仍 `489e` 未变；最终身份回到原始 provisioned token。历史：D41 build#4 v45 主动崩溃上报已闭环（mark 131 B 含 4 份转储名，平台 r88 窗口内重复不落 deduped 行），口径保持有效。**重启记账**：v48 部署 1 次有效重启（本轮，累计有效重启 **9 次**）；v47 部署 1 次、v46 部署 1 次、热重载 rotate/revert 两方向 0 次；v45 累计 4 次（08:15:16 build#1、13:38:24 build#2、17:08 build#3、18:25:39 build#4）。未关机、未二次 reboot、未删正式游戏、未碰 Boomerang、未改 automation 三项。回滚命令：`python3 tools/switch_ctl.py rollback v47 --want v47`。回滚产物保留：v47 `a35dd84ad3cb…c74c9a5`、build#4 v45 `3d722d5e…195916`（`backups/…3d722d5e6b88.nsp`）、build#3 `60c706a2…b5c1c`、v44 `e8620665…bcfd6f`、v43 `00fda357…4208`、v41 `98d2c259…3e5c`。
>
> **转换/流式状态（2026-12-23 r75/rev 169）**：D28 真实 NCZBLOCK 样本与 D29 真实 BT 顺序下载边下边转在线重叠均已实测闭环（B7 done）。Phase 5 **E1 done**：大样本流式转换内存优化（1.30 GB 样本阶段 B 峰值 RSS 1007 MiB→150 MiB，1.90 GB 样本≈31 MiB；A/B 产物逐字节一致）+ 转换 ETA（迁移 022/`convert_eta_sec`/前端展示）已部署 r72。**E2 done**：合集一键安装 base+patch+DLC（ContentMeta 解析/排序/已装跳过/逐项复用转换→票据→PUSH→安装→重试/清理、迁移 023、7 条 API、前端合集面板与时间线）已部署 r73。**E3 partial**：v44 已部署 r75（assets v44：sysmodule 528,843 B / `e8620665…bcfd6f`、`tseed-sdcard-v44.zip` 507,687 B），RMDIR 清理 `/switch/agent/tsb_v43_probe`、升级备份回滚脚本与平台崩溃解析/去重/事件已上线；D39 失败/回滚真机演练闭环（2 次重启恢复 v44），D40 崩溃路径受控联调 + 生产事件只读复核闭环（196 行：5 sent + 191 deduped，同 dedup_key，字段/摘要核对一致，0 parse_failed），D41 v45 主动崩溃上报 **done**：build#4 已上机、心跳 200 建链、崩溃识别 critical/`2168-0002`/`0x4a8`/bda2，mark 131 B 含 4 份转储名，平台 r88 窗口内重复不落 deduped 行、稳态无新增事件行（详见上「设备端版本状态」）。**E6 评估 done（未实施）**：阶段 C 设备端流式解压/边下边装 R&D 评估闭环，维持平台预转换 + 现状优化，设备端流式解压列为远期 R&D（详见 `docs/20`、`docs/12` §19、`docs/13` §19）。**当前生产 r110/`8591d87`，设备运行 v48**：`remote.conf` 热重载免重启闭环（见上「设备端版本状态」）；settings 保持 `on_install_done_action=none`/`retry_failed=false`/`timeout_cleanup_sec=3600`；详见 `docs/17` §E3、`docs/13` §16/D51、`docs/06` E3 节。
| 电量、剩余空间、重启、关机 | ✅ | `psm` / `spsm` |
| 远程启动任意已装游戏 | ✅ | applet 伴生 `tseed-bridge` + `appletRequestLaunchApplication` |
| 相册素材网络直读（不需要 USB） | ✅ | 按候选根只读探测：`/Nintendo/Album`（实测有效）优先，`/emuMMC/SD00/Nintendo/Album` 为候选；候选清单可经 `media.album_roots` 配置（白名单前缀校验，非法回退默认） |
| 平台增量回收相册素材（r101） | ✅ | 后台异步触发（202 受理、HTTP 不阻塞）→ 先按候选根探测选中有效相册根（失效候选不计 `dead_dirs`，根清单可配置）→ 只读枚举相册目录（60s 共享预算/单次 LS 35s）→ 增量归档到平台受控目录，游标/清单/SHA-256 幂等去重，重启后凭清单恢复不重复拉取；支持 `subdir`/`limit` 小范围同步（留空子目录=全量分片同步）；平台副本清理须二次确认 + 审计、绝不删设备原文件；写权限触发、只读身份可查看状态/清单/下载；真机已闭环（1 张真实 jpg 归档/下载/幂等/清理，设备原文件保留，`dead_dirs=0`）。r104 前端补等待态与进度面板（阶段文案/已枚举目录/待展开队列/已发现/已拉文件/已拉字节/当前子目录/已用时/空目录与失败目录计数/游标）、失败同参数重试；日志刷新补等待态计时与失败重试入口 |
| 相册定时增量自动同步（J1，默认关闭） | ✅ | 既有 5s 调度循环内到期判定（间隔默认 360 分钟，可配子目录/单轮上限），到点复用既有素材同步异步入口；在途跳过、离线跳过不双发告警，失败不阻塞其余设备并走既有告警冷却去重；开关/间隔/状态在设置页查看，开启须管理员二次确认 + 审计；状态持久化在 `media.auto_sync.state`；默认关闭，不自动开启、不删设备原文件 |
| 一键成片：拉素材 → 拼 1080×1920 → 下载 | ✅ | ffmpeg 混剪（图片轮播 + 视频拼接 + 模糊背景铺满） |
| 重启后不睡死（保持联网可管） | ✅ | 开机自愈：读 `awake.flag` 后关闭自动休眠 |
| 游戏内自动截图/录屏 | ❌ | 系统只把这套接口给 qlaunch；素材要走手柄录制键 + 相册回收 |
| 开机后的「选择用户」锁屏 | ❌ | 那一步在 sysmodule 之前 |

> **新用户入门（3 步）**：① 到 [Releases](https://github.com/adep-top/TorrentSeedBox/releases) 下载
> `tseed-sdcard-vXX.zip`；② 解压后把里面的 `atmosphere` 与 `switch` 两个文件夹整个拖到 Switch SD 卡根目录
> （已有同名目录选「合并」）；③ 插卡开机。
> 包里已经按卡上最终目录摆好文件（含 0 字节的 `boot2.flag` / `awake.flag`），
> **不用改名、不用自己建空文件、不用装 Python**。
>
> 细节与其它安装方式见 [`device-agent/GUIDE.md`](device-agent/GUIDE.md)：
> 前置条件 → SD 卡摆文件（方式 A 拖拽包 / 方式 B 脚本 / 方式 C 手工 / 方式 D FTP）→ 启动电脑控制台 → 添加设备 → 日常远程管理。
> 平台「设备接入」页的「下载部署包」是同一套拖拽结构（额外带上本机 `remote.conf`）。

详情见 [`device-agent/GUIDE.md`](device-agent/GUIDE.md)（小白上手指南）、
[`device-agent/README.md`](device-agent/README.md)、
[`device-agent/sysmodule/README.md`](device-agent/sysmodule/README.md)、
[`docs/15-switch-remote-control-design.md`](docs/15-switch-remote-control-design.md)。

> 真机产物（`*.nsp` / `*.nro`）不进仓库，走控制台的推送安装或 Release 下载。

## 架构概览

```text
浏览器 / TorrentShopNX 客户端
        │  HTTP / WebSocket（可选反向代理 / TLS）
        ▼
TorrentSeedBox Service（单个容器）
  ├─ FastAPI + uvicorn（REST API、分享页、目录发布、WebSocket）
  ├─ libtorrent 2.x（下载 / 做种 / 限速 / fastresume）
  ├─ SQLite（WAL，配置/任务/分享/目录索引/发布记录）
  └─ Vue 3 + Vite 构建的静态 SPA
        │
        ▼
  数据根目录（默认 /var/lib/torrentseedbox）
   ├─ config/   app.db、config.toml、session_secret
   ├─ data/     下载与做种数据
   ├─ state/    fastresume 等运行状态
   ├─ cache/    上游目录缓存、图片代理缓存
   └─ exports/  目录发布快照
```

## 快速开始（Docker Compose，独立部署）

需要 Docker 与 Docker Compose v2。

```bash
cp .env.example .env
# 编辑 .env，至少修改 TSB_ADMIN_PASSWORD 与 TSB_PUBLIC_BASE_URL
docker compose up -d --build
```

启动后访问 `http://localhost:8080`：

1. 点击右上角「登录」，输入 `.env` 中设置的 `TSB_ADMIN_PASSWORD`。
2. 进入「上游源」添加目录源（例如 TorrentShopNX 目录 JSON 的镜像地址，或把目录 JSON 放到数据根 `data/` 下使用 `local_file`），保存后同步。
3. 进入「游戏目录」选择游戏加入下载；「任务」查看进度、限速、做种与导入已有数据。
4. 「分享」为已完成任务生成 HTTP 分享链接；「目录发布」导出目录源，把地址填入 TorrentShopNX 的自定义目录源即可。
5. 「设置」调整全局限速、磁盘阈值、并发上限、做种策略与公共 tracker 等。

> **端口**：`8080` 为 Web/API；`6881/tcp` 与 `6881/udp` 为 BitTorrent 监听端口，如需公网做种/入站连接请在防火墙与路由器放行。
>
> **反向代理**：部署在 Nginx/Caddy/OpenResty 后时，请将 `TSB_PUBLIC_BASE_URL` 设为外部可访问地址（如 `https://seedbox.example.com`），并透传 `Upgrade`（WebSocket）、`Range`、`ETag`、`If-None-Match` 头；不要缓存 `/api/*`，不要对目录 JSON 强制 gzip。
>
> **国内网络构建**：可在 `service/Dockerfile` 构建参数中指定 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple` 与 `NPM_REGISTRY=https://registry.npmmirror.com`（见 `docker-compose.yml` 注释）。

## 本地开发

后端要求 Python ≥ 3.11，前端要求 Bun（或 Node.js + npm）。

```bash
# 1) 后端依赖
cd service
python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
# 说明：libtorrent 在部分平台可能没有预编译轮子（如 macOS arm64），未安装时应用仍可启动，
#       /healthz 正常但创建任务会返回 503 TSB_ENGINE_ERROR；容器内使用 Debian 镜像可正常安装。

# 2) 启动后端（独立模式，自动加载 <数据根>/config/session_secret）
TSB_DATA_ROOT=/tmp/tsb-dev \
TSB_ADMIN_PASSWORD=dev-password \
TSB_PUBLIC_BASE_URL=http://localhost:5173 \
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080 --workers 1

# 3) 启动前端开发服务器（Vite 已配置 /api、/s、/catalog、/healthz 代理到 8080）
cd web
bun install        # 或 npm install
bun run dev        # http://localhost:5173
```

生产构建前端后由后端直接托管：`cd web && bun run build`，再用 `TSB_STATIC_DIR=web/dist` 启动后端（容器内会自动把 `dist` 复制到 `/app/static`）。

运行测试：

```bash
# 1) 后端全量单测（无需安装 libtorrent，使用 FakeTorrentEngine）
cd service
.venv/bin/python -m pytest -q
.venv/bin/ruff check app tests

# 文档一致性静态校验（设置键 / API 路由 / 迁移文件 / 审计动作标签 vs 代码注册项，有差异退出码 1）
.venv/bin/python ../tools/check_docs_consistency.py

# 2) 前端依赖安装（Playwright 1.65.1 已声明为 devDependencies；锁文件 bun.lock）
cd web
bun install

# 3) 生产构建
bun run build

# 4a) 只读权限控件级 E2E 回归（Playwright，优先复用本机系统 Chrome）
bun run e2e:readonly

# 4b) 设备健康面板视觉 E2E（隔离临时库种子 + 1440×1000 / 390×844 双视口 + 管理员/只读双身份；
# 断言通道健康异常置顶、固件分组当前置顶、无截断、console 无 error、只读不可见内部数据）
bun run e2e:health-panel

# 4c) 权限矩阵三身份 E2E（隔离临时库 + 本地 gateway；匿名/只读/管理员对读/写/危险写/公开路由
# 打真实 HTTP 状态码并断言审计落库；只读身份额外拦截页面写请求；失败截屏 + report.json）
bun run e2e:permission

# 失败时截图与摘要落 TSB_E2E_ARTIFACTS 指定目录（缺省落临时目录并保留），成功时自动清理不留垃圾
TSB_E2E_ARTIFACTS=~/.tsb-local-lan/qa/e2e bun run e2e:health-panel
TSB_E2E_ARTIFACTS=~/.tsb-local-lan/qa/e2e bun run e2e:permission
```

新机器从零跑齐：先 `cd service && .venv/bin/python -m venv .venv && .venv/bin/pip install -r requirements.txt`（后端依赖），再按上面 2)→4) 执行。E2E 缺 Playwright 模块或浏览器二进制时**默认硬失败（退出码 1）**并打印可直接复制的修复命令（`bun install` + `npx playwright install chromium`，浏览器约百兆；也可用 `TSB_E2E_CHROME` 复用本机 Chrome 免下载）；应急或 CI 可选步骤可设 `TSB_E2E_ALLOW_SKIP=1`，此时打印 `SKIP: <原因>` 并退出 0，原因同时写进 `report.json`。

E2E 环境变量：

| 变量 | 说明 |
| --- | --- |
| `TSB_E2E_ARTIFACTS` | 截图 + `report.json` 输出目录（缺省落临时目录；失败保留并打印路径） |
| `TSB_E2E_KEEP=1` | 成功也保留临时库与截图（排查用） |
| `TSB_E2E_PYTHON` | 覆盖夹具 Python 解释器路径（缺省 `service/.venv/bin/python`） |
| `TSB_E2E_CHROME` | 复用本机已装 Chrome 的可执行文件路径，免下载 Playwright 自带 Chromium |
| `PLAYWRIGHT_MODULE` | 覆盖 playwright 模块入口（`index.mjs` 绝对路径，调试用） |
| `TSB_E2E_ALLOW_SKIP=1` | 缺依赖/缺浏览器时打印 `SKIP: <原因>` 退出 0；默认硬失败退出 1 |
| `TSB_E2E_SINGLE_VIEWPORT=1` | 降级：健康面板 E2E 只跑 1440×1000 单视口（CI 受限时用；断言不删减） |
| `TSB_E2E_ADMIN_ONLY=1` | 降级：健康面板 E2E 只跑管理员身份（只读组合不在本次运行内） |

> CI（`.github/workflows/ci.yml`）的 e2e job 按降级口径（单视口 + 仅管理员）真跑 `e2e:health-panel`，Playwright Chromium 走缓存，失败/成功均上传截图与 `report.json` 为 artifact；本地默认双视口 × 双身份全量跑。

生成管理员密码哈希（不保存明文密码时使用）：

```bash
cd service
.venv/bin/python -m app.cli hash-password
# 输出 pbkdf2_sha256$...，写入 TSB_ADMIN_PASSWORD_HASH 或 config.toml [auth].admin_password_hash
```

## CI 与发版

- **CI**（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）：推送到 `main` 或提 PR 时跑后端 pytest、ruff、文档一致性静态校验（`tools/check_docs_consistency.py`，有差异即失败）与前端生产构建。
- **Release**（[`.github/workflows/release.yml`](.github/workflows/release.yml)）：推送到 `main` 后**自动发版**——按 Conventional Commits 定版（`feat` 升 minor、`fix`/`perf` 升 patch，仅文档/测试不发版），过测试门禁后自动提交版本号、打 `v*` tag 并创建 Release；也支持推 `v*` tag 或 Actions 手动触发。设备端二进制（`.nsp` / `.nro`）不进仓库，自动发版沿用上一个 Release 的产物重新打包分发——其中 `tseed-sdcard-vXX.zip` 是给用户的「SD 卡一键安装包」（解压后整目录拖到卡根目录即可）；设备端有新二进制时用 `tools/publish_release.sh` 本地发版。
- 发版流程、定版规则、资产清单与校验和核对见 [`docs/16-release-and-ci.md`](docs/16-release-and-ci.md)。

## 配置

配置来源优先级：环境变量 > `<TSB_DATA_ROOT>/config/config.toml` > 默认值。所有密钥仅从环境变量/配置文件读取，不写入日志与数据库。

### 鉴权模式

| 变量 | 说明 |
| --- | --- |
| `TSB_AUTH_MODE` | `auto`（默认）/ `standalone` / `gateway`。`auto` 时：配置了网关密钥走 `gateway`（adep 平台），否则走 `standalone`（独立部署） |

**独立部署（standalone）**

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `TSB_ADMIN_PASSWORD` | 二选一 | 管理员登录密码（推荐用 Docker secret/环境变量注入） |
| `TSB_ADMIN_PASSWORD_HASH` | 二选一 | 管理员密码 PBKDF2 哈希（`python -m app.cli hash-password` 生成），优先级高于明文密码 |
| `TSB_SESSION_SECRET` | 否 | 会话 Cookie HMAC 密钥（≥16 字符）；不填时自动生成 32 字节随机值并保存到 `<TSB_DATA_ROOT>/config/session_secret`（0600） |
| `TSB_SESSION_TTL_HOURS` | 否 | 登录会话有效期（小时），默认 `168`（7 天） |

**adep 平台（gateway）**

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `ADEP_GATEWAY_SECRET`（或 `TSB_GATEWAY_SECRET`） | 是 | 与 adep Hub 的 `BOX_GATEWAY_SECRET` 同值的共享密钥；Service 校验网关注入的 `X-Adep-*` HMAC 身份签名 |
| `TSB_GATEWAY_MAX_SKEW_SEC` | 否 | 网关签名时间窗（秒），默认 `60` |
| `TSB_ADMIN_EMAILS` | 否 | 网关模式下具备管理（写）权限的账号邮箱，逗号分隔；默认仅 `adep@foxmail.com`，其余已登录账号只读（可浏览/下载，不可新增/编辑/删除/发布/改设置） |

### 通用配置

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TSB_DATA_ROOT` | `/var/lib/torrentseedbox` | 数据根目录（须为绝对路径）；容器内建议挂载持久卷 |
| `TSB_PUBLIC_BASE_URL` | standalone: `http://localhost:8080`；gateway: `https://box.adep.top` | 对外地址前缀，用于分享 `page_url` 与目录发布地址 |
| `TSB_STATIC_DIR` | `service/static`（容器内 `/app/static`） | 前端构建产物目录 |
| `TSB_DEVICE_ASSETS_DIR` | 仓库 `device-agent/dist` | Switch 设备端部署文件目录（`tseed-sdcard-vXX.zip` / `tseed-sysmodule.nsp` / `tseed-bridge.nro` / `install_sdcard.py` / `SHA256SUMS.txt` / `manifest.json`），供 `/devices` 页下载与打包部署包（部署包内按 SD 卡最终目录结构组织，可解压拖拽安装）；Docker 部署只读挂载 `./device-agent/dist:/app/device-assets:ro` |
| `TSB_FEISHU_WEBHOOK` | 空 | 可选，运行告警与设备事件通知（安装完成/失败、设备上下线、传输完成、截图失败等）的飞书机器人 Webhook；只走环境变量或 `config.toml [alert].feishu_webhook`，不入库、不回显完整地址、不入日志 |
| `TSB_MEDIA_ALBUM_ROOTS` | `/Nintendo/Album,/emuMMC/SD00/Nintendo/Album` | 相册素材同步的候选根（逗号分隔，按序只读探测取第一个存在的根）；也可写 `config.toml [media] album_roots`（字符串列表）。白名单前缀 `/Nintendo/`、`/emuMMC/SD00/`、`/emuMMC/SD01/`，非法配置整体回退默认 |
| `TSB_BUILD_REF` / `TSB_BUILD_COMMIT` / `TSB_BUILD_TIME` | `dev` / `unknown` / `unknown` | 写入 `/healthz` 的构建信息 |

`config.toml` 示例（完整示例见 `service/app/config.py`）：

```toml
[auth]
# mode = "standalone"
# admin_password = "..."          # 或 admin_password_hash = "pbkdf2_sha256$..."
# session_ttl_hours = 168

[publish]
public_base_url = "https://seedbox.example.com"

[alert]
feishu_webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/..."
```

更多可热生效的运行设置（全局限速、磁盘阈值、并发上限、做种策略、公共 tracker、同步间隔等）在 Web 管理端「设置」页修改，保存在 SQLite `settings` 表。

## 部署到 adep 平台

项目对 adep 平台的依赖被完整收敛在 `gateway` 鉴权模式中，业务代码不依赖 adep 运行时：

1. 在 adep Hub 创建项目与 Service，源码构建上下文指向 `service/`（使用仓库内 `Dockerfile`，镜像同时包含后端与前端构建产物）。
2. Service 声明中注入 `ADEP_GATEWAY_SECRET`（`secretRefs` 引用 Agent 的网关共享密钥，与 Hub `BOX_GATEWAY_SECRET` 同值），并建议设置 `TSB_PUBLIC_BASE_URL=https://<你的盒子域名>`、`TSB_AUTH_MODE=gateway`。
3. 数据卷挂载到 `/var/lib/torrentseedbox`；按需声明端口（HTTP 8080、IPv6 直连 18080→8080、BT 6881 TCP/UDP）与健康检查 `GET /healthz`。
4. Hub 网关注入 `X-Adep-*` 身份签名并处理 OAuth 登录；Service 在 `gateway` 模式下不再提供密码登录接口。退出登录/切换账号由前端账号菜单触发 `POST /api/auth/logout`，Service 服务端调用 Hub `/api/auth/sign-out` 后整页回到 Hub 登录页（Hub 基址默认由 `box.<域>` 推导，可用 `TSB_AUTH_HUB_URL` 覆盖）。

详细声明字段、网关分流与端口约定见 [docs/deploy-adep.md](docs/deploy-adep.md)。一个兼容 adep 的部署声明示例见 `deploy/adep/service.example.json`。

## 主要 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 存活检查（无需鉴权） |
| `GET` | `/api/me` | 当前登录状态、鉴权模式与用户信息（gateway 含 `hub_url`） |
| `POST` | `/api/auth/login` / `/api/auth/logout` | 独立部署密码登录 / 退出登录与切换账号（两种模式，gateway 走 Hub 登出） |
| `GET/POST/PATCH/DELETE` | `/api/tasks...` | 任务列表、创建、导入已有数据做种、暂停/恢复/重校验、删除 |
| `GET/POST/DELETE` | `/api/shares...`、`/api/tasks/{id}/share` | 分享链接管理 |
| `GET/POST/PUT/DELETE` | `/api/catalog/sources...`、`/api/catalog/sync`、`/api/catalog/games...` | 上游源、同步聚合与目录查询 |
| `GET/PUT/POST` | `/api/publish...` | 目录发布配置、重建、预览、历史版本与回滚 |
| `GET/PUT` | `/api/settings` | 可热生效设置 |
| `GET/HEAD` | `/s/{token}`、`/s/{token}/{path}` | 公开分享页与文件下载（Range/206） |
| `GET/HEAD` | `/catalog/{lang}/{file}`、`/c/{token}/{lang}/{file}` | 公开目录整包与 `catalog_diff.json` |
| `WS` | `/api/ws` | 每秒推送任务/系统/目录快照 |
| `GET/POST` | `/api/devices/{device_id}/bundles…` | 合集一键安装（base→patch→DLC）：预览/创建/明细时间线/取消/整体与单项重试/待复核项人工放行；详见 `docs/05-api-design.md` |
| `POST` | `/api/devices/{device_id}/token/rotate` | 设备 Token 重置（admin，`confirmed=true` 二次确认；旧 token 立即失效，新 token 仅一次性返回） |
| `GET/PUT/DELETE` | `/api/devices/{device_id}/acl…` | 单设备 ACL 授权管理（admin）：查看/授予/撤销 `view/transfer/install/danger` 分级权限；详见 `docs/05-api-design.md` |
| `GET` | `/api/devices/{device_id}/diagnostic-pack` | 管理员/写权限导出设备诊断包（默认脱敏 ZIP，`?format=json` 返回 JSON）；汇总状态/APP LIST 快照/任务/事件/告警/审计；`?await_log=true` 时实时抓取 `sys25.log` 尾部（16 KiB/200 行、90s 预算 / LS 45s），失败回落上次成功缓存并后台预热；默认快速导出不阻塞设备异步链路、优先携带后台刷新脱敏缓存；失败降级 warning 并回退本地缓存，脱敏 token/票据/密钥/密码；只读、不下发写命令；详见 `docs/12` §46、`docs/13` §30 |
| `POST` | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | 管理员/写权限后台异步刷新设备 `sys25.log` 脱敏缓存（202；后台线程只读 LS→GET，90s 预算 / LS 45s）；成功结果脱敏后入进程内缓存，普通导出携带最近缓存；在途 409；只读身份 403；审计 `device.diagnostic_log_refresh` |
| `GET` | `/api/devices/{device_id}/diagnostic-pack/log-refresh` | 查询后台刷新状态（idle/pending/success/failed + 脱敏结果与元数据）；管理员/写权限可见，只读 403 |
| `GET` | `/api/devices/{device_id}/apps/library` | 已安装应用库：搜索/排序/类型筛选（本体/补丁/DLC/未知）/分页；目录 TitleID 精确匹配回填名称/封面，未命中 `matched=false` 保留 TitleID；附来源/版本/补丁标记与数据限制提示；只读；详见 `docs/12` §29 |
| `GET` | `/api/devices/{device_id}/apps/export` | 导出应用清单（`format=json|csv`，CSV 带 UTF-8 BOM）；可按当前搜索/类型筛选；只读身份可导出；审计 `device.app_library_export`；详见 `docs/12` §29 |
| `GET` | `/api/maintenance/status` | 维护面板只读状态：清理摘要、巡检状态/活跃问题/阈值；不触发扫描/评估；详见 `docs/12` §30 |
| `POST` | `/api/maintenance/cleanup/preview` | 管理员 dry-run 预演（只读，不删文件），返回候选/跳过条目与摘要；审计 `maintenance.cleanup_preview` |
| `POST` | `/api/maintenance/cleanup/run` | 管理员执行清理，`{dry_run?, confirmed}`；执行模式须 `confirmed=true`（缺则 400 `TSB_CONFIRM_REQUIRED`）；仅白名单终态过期临时产物；审计 `maintenance.cleanup_run` |
| `POST` | `/api/maintenance/inspect/check` | 管理员立即评估一轮存储水位/离线巡检；审计 `maintenance.inspect_check` |

鉴权规则：`/api/*` 中除公开只读目录接口（`/api/catalog/games*`、`/api/catalog/collections`、`/api/media/image`）与登录接口外均需登录；公开路由 `/s/*`、`/catalog/*`、`/c/*`、`/assets/*`、`/healthz` 免登录。完整接口说明见 [service/README.md](service/README.md)。

## 目录结构

```text
.
├── docker-compose.yml        # 独立部署 Compose 示例
├── .env.example              # 独立部署环境变量示例
├── deploy/adep/              # adep 平台部署声明示例
├── service/                  # 后端 + 前端源码（Docker 构建上下文）
│   ├── app/                  # FastAPI 应用（config/auth/main/tasks/shares/catalog/publish/engine...）
│   ├── web/                  # Vue 3 + Vite + Naive UI 前端
│   ├── tests/                # pytest 单测
│   ├── Dockerfile
│   └── requirements.txt / pyproject.toml
├── tools/                   # 本机/容器运维脚本（设备远程控制台、崩溃事件历史行清理、打包等）
│   ├── switch_local_lan.py       # 本机局域网联调一键脚本（start/switch/status/restore/stop，dev 库在仓库外、token 不打印）
│   └── switch_local_evidence.py  # H2/H3 真机取证脚本（分层枚举同步 + 冷启动日志抓取，只读设备）
├── docs/                     # 架构/数据模型/接口/部署等设计文档
└── scripts/                  # 可选运维脚本（IPv6 动态放行巡检等，与核心服务无依赖）
```

> 文档里出现的 IP / IPv6 前缀 / MAC / 主机名都是 RFC 5737、RFC 3849 保留段的**示例占位值**，
> 自己部署时换成你的实际地址；占位值与角色的对照见 [docs/14-doc-placeholder-values.md](docs/14-doc-placeholder-values.md)。

## 与 TorrentShopNX 的关系

- 独立仓库、独立进程，不修改 TorrentShopNX 源码。
- 只复用它使用的公开目录数据库格式（`*_catalog.json`）与 magnet 链接。
- 对外发布 `/catalog/{lang}/...`（含 `catalog_diff.json`），格式与客户端自定义目录源完全兼容。

## 贡献与安全

- 欢迎提交 Issue 与 Pull Request，流程与开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 发现安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提交 Issue。

## 免责声明与许可证

- 本项目仅用于合法合规的内容分发与学习研究；请勿用于侵犯版权或违反当地法律法规的用途，使用产生的风险由使用者自行承担。
- 许可证：[MIT](LICENSE)。
