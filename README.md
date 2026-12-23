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
- **操作审计**：记录管理写操作与只读账号被拒请求（不保存请求体），`/audit` 页面按操作类型/结果/操作人筛选查看最近 100 条。

## 🎮 Switch 远程控制台（新）

同一个仓库里还有一套**把 Switch 变成可远程管理的机器**的设备端工具链（`device-agent/`），
装在破解过的 Switch 上之后，用浏览器就能管这台机器——装游戏、传文件、改卡上的东西、
回收相册素材、一键出竖版成片；不用再把手柄拿起来。

| 能力 | 状态 | 怎么实现 |
| --- | --- | --- |
| HTTP 推送下载后安装 NSP/XCI（断点续传） | ✅ | 复用 TorrentShopNX 的安装核心，跑在常驻 sysmodule 里 |
| 平台选片 → BT 下载 → NSZ→NSP 转换 → 下发安装 | ✅ | 平台下载 job + 票据/HTTP 分享 + sysmodule 出站 `PUSH`；Boomerang Fu 主包与更新补丁已真机验证（2026-12-22，含用户启动确认） |
| 合集一键安装 base+patch+DLC（E2） | ✅（夹具口径；r73 已部署；D34/D37 收口 done；D33 平台夹具闭环、真机安装待合法样本） | 解析 NSP/NSZ ContentMeta，按本体 → 最高版本补丁 → DLC 排序逐项走既有转换→票据→`PUSH`→安装→重试→自动清理；逐项安装后 `tsb_push_job_<id>.nsp` 自动清理、不自动关机/重启；单项失败隔离可重试，已装同版本跳过；只读身份可浏览合集计划/进度/复核原因，写操作按权限隐藏；待复核项支持受控放行/标记已装（二次确认 + 审计）；源任务超时回收并写明原因。未改 `on_install_done_action=none`、不自动关机。持续验证债：D33 真机合集端到端（待合法可安装最小样本 + 授权窗口）、D35 真实加密 NCA 回退样本（合成回退 filename/guess 与 needs_review 夹具已验；真实加密 CNMT 样本待补；真实 NCA 直读偏移口径待复核），见 `docs/13` §15 |
| 设备升级备份/失败回滚 + 崩溃感知上报（E3） | 🟡 partial：D38 v44/RMDIR/升级/D31 真机闭环；**D39 失败/回滚演练真机完成**；**D40 崩溃路径受控联调 + 生产事件只读复核闭环**；**D41 v45 build#3 已上机：心跳 200 建链、online、崩溃识别正确；去重未闭环（mark 未落盘、事件行随心跳累积）** | sysmodule 安全 `RMDIR`（仅 `/switch/agent/` 下空目录，已清理 `tsb_v43_probe`）；`tools/switch_ctl.py` 升级前备份基线 + 显式回滚 v43/v41（不自动关机、不二次重启）；D39 演练 2 次重启后恢复 v44；平台解析崩溃错误码/Program ID、脱敏限长去重、落 `device_crash` 事件走既有通知渠道；D40 夹具经 `/me/crash` 落 critical 事件进 metrics 时间线、无信号隔离、心跳不阻塞；生产只读复核（2026-12-23 18:02 CST）：`device_crash` 196 行（5 sent + 191 deduped，同 dedup_key），critical/`2168-0002`/`0x4a8`/`010000000000bda2`，摘要含 Result/Program ID，0 条 parse_failed，2 条 critical 崩溃告警 sent；D41 v45 复用心跳通道扫描本 PID 转储、头部 ≤16KiB、SD 标记去重——build#2 曾因心跳 crash 字段拼到根 `}` 之后产生非法 JSON、平台 400；build#3（530,519 B / `60c706a2…b5c1c`）17:08 一次重启上设备，`PONG v45`/`hbcode=200`/`sd_mounted=1`/`firmware=v45`，`device_crash` critical/`2168-0002`/`0x4a8`/bda2/摘要正确；遗留：设备 `crash_reported.mark` 未落盘（0x202）、未累积已上报清单，事件行随心跳持续累积（最新快照 34 行：1 sent + 33 deduped，同 dedup_key），待 build#4 修复复验，详见 `docs/13` §16 |
| 可观测性与告警面板（E4） | ✅（r81 已部署；D42–D46 本轮收口） | 只读指标聚合（任务/Job 成功率与失败原因、传输平均/峰值速率、转换耗时、存储快照趋势、离线/崩溃时间线）+ 可配置告警规则（离线/崩溃/失败率/耗时/存储水位/连续失败，冷却去重、静默/恢复、复用既有通知渠道）；前端「运行指标与告警」面板，写操作按权限隐藏。转换峰值 RSS 开始/进度/结束采样落库（进程级上界，历史空窗 null 不回填）；传输进度 ≥2s 轻量快照点给瞬时速率（未采样不插值）；存储超 30 天按日聚合归档；管理员重试链路 e2e 覆盖重派/确定性拒绝/危险动作禁止。阈值生产样本校准待有会话复核，详见 `docs/17` §E4、`docs/13` §17 |
| 权限与安全加固（E5） | ✅（r85 已部署；D48 closed、D49 closed 附设备侧缓存留债） | 设备 Token 二次确认轮换、旧 token 立即失效、新 token 一次性返回且审计不落明文；上一版 token 单级保留 `prev_token_*`，`token/rotate/revert` 闭环前可回滚（无 prev 409）；单设备 ACL（查看/传输/安装/危险分级，防跨设备 IDOR，管理员全权；被授分级权限的非 admin 可调用对应设备级写接口，未授权设备 404、缺权 403）；高风险接口限流 429（共享 SQLite 计数，迁移 028，同 Volume app.db 多进程/多实例共享窗口；未 configure 内存兜底）；危险动作与平台记录删除服务端强制确认门禁。D48 共享 DB 计数 + 单测闭环（生产仍单实例，多实例实机采样留债）；D49 真机轮换/回滚闭环已验证（旧 401/新 200、revert 恢复旧 200/新版 401、设备心跳 200），最终恢复原始 provisioned token；留债：v45 启动期缓存 token，配置热生效/软重载待 sysmodule 跟进，详见 `docs/17` §E5、`docs/13` §18 |
| 阶段 C 设备端流式解压/边下边装 R&D（E6） | 🟡 评估 done（未实施；PoC/实施 open） | 仅完成可行性与风险/收益评估：四条路线（设备端流式解压直装 / 平台预转换+分段推送 / 混合重排局部解压 / 现状优化）对比，维持平台预转换 + 现状优化，设备端流式解压列为远期 R&D 不立项；最小 PoC 拆为工具链基线 → 解压正确性 → 受控真机内存/性能 → 流式安装 PoC。评估全文 `docs/20`，结论摘要 `docs/12` §19，待验证假设 `docs/13` §19（E6-H1～H7）；本轮未改 sysmodule、未部署、未操作 Switch |
| 卸载应用、列出已装软件 | ✅ | `ncm` 内容数据库 + `ns` 应用记录 |
| 上传 / 下载 / 改名 / 删文件、新建目录、递归列目录 | ✅ | 自研 TCP 8099 协议（`PUT/GET/DEL/MV/LS/TREE`，TREE 深度上限 4） |

> **设备端版本状态**：平台线上资产 **v45 build#3**（生产 r87/`d377d09`；`/api/device-assets` sysmodule 530,519 B / `60c706a2e151c24e7a240cad8b659cc65181e3a74cf33af46605cd4f509b5c1c`）。D41 心跳修复 commit `ff9fead` 已并入 r85–r87。**D41 真机复测（2026-12-23 17:08 CST）**：`deploy tseed-sys-v45.nsp --want v45` 上传/校验/备份/切换全 OK 后自带重启，回包 `PONG v45 sd=1 tls=on hbcode=200`，boot `3f63→3567`、`up_s` 归零，心跳 `firmware=v45`、`sd_mounted=1`，平台设备状态恢复 online、`uptime_s` 前进；build#2 心跳非法 JSON 缺陷已消除。崩溃识别正确：平台 `device_crash` 级别 critical、错误码 `2168-0002`、hex `0x4a8`、Program ID `010000000000bda2`、摘要含 Result/PC/LR。**去重尚未闭环（open）**：设备侧 `crash_reported.mark` 未落盘（`LS` 返回 `0x202` 不存在），每个心跳周期重发同一历史转储；平台外发已 `deduped`（首条 `sent`），但 `device_events` 行随心跳持续累积（最新快照 34 行（1 sent + 33 deduped），同 dedup_key）。根因初判：设备 `crashSaveMark` 未持久化标记文件，且 mark 只存单条转储名、未累积已上报清单；平台侧按既有设计保留 deduped 行（既有测试锁定该行为，本轮未改）。**重启记账**：v45 累计 3 次——08:15:16 build#1、13:38:24 build#2、17:08 build#3；13:23 deploy 的 `REBOOT` 未真正重启（WLAN/网桥 flap，不计）。本轮未关机、未二次 reboot。回滚产物保留：v44 `e8620665…bcfd6f` 528,843 B、v43 `00fda357…4208` 527,990 B、v41 `98d2c259…3e5c` 527,412 B；设备 `exefs.old.nsp` 为 build#2。
>
> **转换/流式状态（2026-12-23 r75/rev 169）**：D28 真实 NCZBLOCK 样本与 D29 真实 BT 顺序下载边下边转在线重叠均已实测闭环（B7 done）。Phase 5 **E1 done**：大样本流式转换内存优化（1.30 GB 样本阶段 B 峰值 RSS 1007 MiB→150 MiB，1.90 GB 样本≈31 MiB；A/B 产物逐字节一致）+ 转换 ETA（迁移 022/`convert_eta_sec`/前端展示）已部署 r72。**E2 done**：合集一键安装 base+patch+DLC（ContentMeta 解析/排序/已装跳过/逐项复用转换→票据→PUSH→安装→重试/清理、迁移 023、7 条 API、前端合集面板与时间线）已部署 r73。**E3 partial**：v44 已部署 r75（assets v44：sysmodule 528,843 B / `e8620665…bcfd6f`、`tseed-sdcard-v44.zip` 507,687 B），RMDIR 清理 `/switch/agent/tsb_v43_probe`、升级备份回滚脚本与平台崩溃解析/去重/事件已上线；D39 失败/回滚真机演练闭环（2 次重启恢复 v44），D40 崩溃路径受控联调 + 生产事件只读复核闭环（196 行：5 sent + 191 deduped，同 dedup_key，字段/摘要核对一致，0 parse_failed），D41 v45 主动崩溃上报：build#3 已上机、心跳 200 建链、崩溃识别 critical/`2168-0002`/`0x4a8`/bda2；去重未闭环——设备 mark 未落盘、事件行随心跳累积，待设备侧标记持久化/累积清单修复后复验（详见上「设备端版本状态」）。**E6 评估 done（未实施）**：阶段 C 设备端流式解压/边下边装 R&D 评估闭环，维持平台预转换 + 现状优化，设备端流式解压列为远期 R&D（详见 `docs/20`、`docs/12` §19、`docs/13` §19）。settings 保持 `on_install_done_action=none`；详见 `docs/17` §E3、`docs/13` §16、`docs/06` E3 节。
| 电量、剩余空间、重启、关机 | ✅ | `psm` / `spsm` |
| 远程启动任意已装游戏 | ✅ | applet 伴生 `tseed-bridge` + `appletRequestLaunchApplication` |
| 相册素材网络直读（不需要 USB） | ✅ | 自动探测 `emuMMC/.../Album` 与 `sdmc:/Nintendo/Album` |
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
cd service
.venv/bin/python -m pytest          # 后端全量单测（无需安装 libtorrent，使用 FakeTorrentEngine）

# 前端构建 + 只读权限控件级 E2E 回归（Playwright，可用系统 Chrome；详见 service/web/e2e/readonly-audit.mjs）
cd web && bun run build && bun run e2e:readonly
```

生成管理员密码哈希（不保存明文密码时使用）：

```bash
cd service
.venv/bin/python -m app.cli hash-password
# 输出 pbkdf2_sha256$...，写入 TSB_ADMIN_PASSWORD_HASH 或 config.toml [auth].admin_password_hash
```

## CI 与发版

- **CI**（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）：推送到 `main` 或提 PR 时跑后端 pytest 与前端生产构建。
- **Release**（[`.github/workflows/release.yml`](.github/workflows/release.yml)）：打 `v*` tag 后跑测试把关并创建 Release；设备端二进制（`.nsp` / `.nro`）不进仓库，由 `tools/package_device_assets.sh` 打包后随 Release 分发——其中 `tseed-sdcard-vXX.zip` 是给用户的「SD 卡一键安装包」（解压后整目录拖到卡根目录即可）。
- 发版流程、资产清单与校验和核对见 [`docs/16-release-and-ci.md`](docs/16-release-and-ci.md)。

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