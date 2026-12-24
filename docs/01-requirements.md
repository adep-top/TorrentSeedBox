# 01 需求与范围（v2，2026-12-18 评审定稿）

## 背景

TorrentShopNX 使用公开目录数据库分发游戏磁力链接，客户端直接从公网 swarm 下载。热门老种或冷门资源常因缺少做种者而速度缓慢。本项目做一个常驻的「做种盒子」：把目录里的游戏下载到本地并持续做种，同时把完成的文件通过 HTTP 分享出去，并可对外发布与 TorrentShopNX 客户端兼容的目录源。

部署现实（Phase 0 已于 2026-12-18 实测，详见 `11-phase0-validation.md`）：阿里云服务器 2C/1870 MiB RAM（Phase 1 前实测 available ~656 MiB）、根盘可用 ~9.2 GB、公网出方向仅约 3.6 Mbps、无公网 IPv6；家里 NAS 为 x86_64/amd64、32 核/124 GiB RAM、`/vol1` 可用约 395 GB、可跑 Docker/buildx，家宽无公网 IPv4 但有公网 IPv6 且经路由器放行后外部 TCP 入站可达（地址动态变化），家宽上行实测 ≥28.7 Mbps。因此采用 **阿里云 Hub 控制面 + 家里 NAS 上的 adep-agent 工作节点**：阿里云复用现有 adep 与 1Panel OpenResty，只做控制面/元数据与网关（BT 16881 中转降级为实验项）；大文件分享与做种走 NAS IPv6 直连 + 出站做种；通过对 adep 平台源码扩展，让 TorrentSeedBox 的功能与生命周期由平台管理，用户不再手工维护本机 Seeder。

## 目标

1. **加载游戏数据库（多上游）**：配置多个上游目录源地址（不同镜像、语言、提供方或本地文件），同步、去重合并成一份本地目录，本地检索、分页展示。
2. **对外发布目录源**：把聚合后的目录发布为一个 TorrentShopNX 客户端可直接配置的自定义目录源 URL（兼容客户端整包、`catalog_diff.json`、ETag/304 规则）。
3. **Web 选游戏下载**：在浏览器里搜索、筛选、一键开始下载。
4. **自动做种**：任务开始即参与上传；下载完成后自动保持做种，无需人工干预；重启后自动恢复。
5. **数据管理**：查看任务与磁盘占用，暂停 / 恢复 / 重新校验 / 导入已有数据 / 删除（可选是否删文件）。
6. **HTTP 分享**：为已完成的任务生成带随机令牌的下载链接，支持断点续传（Range），可撤销、可设过期时间。
7. **平台化管理（替代本机 Seeder）**：阿里云 Hub + NAS adep-agent 负责节点注册、镜像构建、服务部署、卷管理、公网路由与登录鉴权；NAS 上的 Service 容器继续运行 TorrentSeedBox，游戏数据只落在 NAS。

## 定位与边界

- **定位：先自用私有化，再平台化**。当前只服务自己的阿里云 + 家里 NAS（单管理员）；接口和模块边界按可演进设计，但 Phase 1 不做多租户计费、配额账务、模板市场、gVisor 强隔离、K8s/Helm、License 门控。
- **「去掉本机 Seeder」的准确含义**：不再需要用户在 Mac mini 或服务器上手工部署、看护一个 Seeder 进程；但**仍需在家里 NAS 上常驻 adep-agent（Docker 容器）与由它托管的 TorrentSeedBox 容器**。NAS 是数据面宿主，平台负责其生命周期。不追求「完全零本地常驻组件」（那需要云端大磁盘或大磁盘服务器，成本与架构完全不同）。
- **与 TorrentShopNX 的关系**：本仓库独立，不修改 TorrentShopNX 源码；只复用其目录数据格式与客户端兼容规则。

## 用户场景

| 场景 | 流程 |
| --- | --- |
| 加速冷门游戏 | 在目录中搜索游戏 → 点击下载 → 下载完成后持续做种 → 其他人从该节点获取数据 |
| 已有数据入库 | 指向已下载好的目录 → 匹配种子并校验 → 直接进入做种（Phase 1 后段/Phase 2，接口与模型先保留） |
| 分享给朋友 / 设备 | 对已完成任务生成 HTTP 链接 → 对方浏览器或 Switch 直接下载，支持断点续传 |
| 多上游合并 | 配置官方 GitHub 源、镜像源、自建源或本地目录文件；同步后按 infohash 去重合并，任一上游失败不影响其他源 |
| 给其他客户端提供目录源 | 在 TorrentShopNX 中把目录源 URL 改成本工具发布的地址，客户端按原有逻辑拉取整包与增量 diff，无需改客户端 |
| 通过平台部署与运维 | 在阿里云 Hub 控制台创建/发布 Service → NAS 上的 Agent 本地构建镜像并启动容器、挂载大磁盘 Volume → 浏览器经 Hub 登录访问管理页；节点离线时 NAS 继续做种，重连后对账 |
| 公网分享 / BT 连通 | 优先使用家里 IPv6 直连（Phase 0 已通过，默认启用但依赖动态 IPv6 防火墙与 Agent 地址上报）；**Phase 1 只承诺出站做种 + IPv6 直连**，IPv4-only 用户无 HTTP 分享兜底、无 BT 入站兜底；阿里云 16881 TCP 中转**降级为实验项**（默认关闭、移出 Phase 1 验收，Phase 2 先补 peer 发现机制再评估）；**HTTP 大文件默认不经过阿里云**（出方向实测 ~3.6 Mbps），分享页给出由 Hub 按最新 IPv6 生成的直连下载链接 |

## 功能清单

### P0（Phase 1 首版必备）

- **平台最小闭环（adep Hub + Agent）**
  - Agent 以 Docker 容器运行在 NAS，使用一次性令牌加入 Hub；出站 WSS 隧道，无需公网 IPv4/端口映射。
  - Agent 管理本机 Docker（只操作带 `adep.*` 标签的容器/卷/网络），挂载专属数据目录 `/vol1/adep`；建议经 docker-socket-proxy 收敛 API 范围。
  - 节点注册、心跳、资源与 IPv6 地址上报、在线状态。
  - 单节点单 Service：发布/构建/启动/停止/重启/删除、健康检查、reconcile、状态与日志尾部。
  - Agent 端镜像构建（docker CLI + buildx，经宿主机 Docker sock）：`build_jobs` 状态、日志回流、构建缓存、超时与取消。
  - Volume：节点本地目录卷，绑定节点；用量统计；删除保护。
  - Hub HTTP 网关：`box.adep.top`（已解析到 Hub）路由到 Service 8080，用于管理/元数据/目录 JSON 与小文件；透传 Range/HEAD/ETag/304/WebSocket，不落 Hub 磁盘；**复用现有 1Panel OpenResty，不新增 Caddy；大文件分享代理默认关闭**（阿里云出方向实测 ~3.6 Mbps）。
  - 统一 Hub 登录：管理路由经 Hub 鉴权；网关注入签名身份头，Service 校验签名；公开路由免登录。**Phase 1a 使用共享密钥**（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`），Agent 仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入；缺失 fail loud；per-Service 生成/轮换 Phase 2。
  - **直连地址注入**：网关对所有 box 请求（含公开 `/s/*`）注入 `X-Adep-Direct-Base`（节点最新 IPv6 + 公开端口）与短签名头；公开路由不注入用户身份头；Service 用它生成 `direct_url`，直连 18080 用相对链接。
  - BT 连通（Phase 1）：IPv6 直连端口发布（Phase 0 已通过，默认启用，宿主 `6881 tcp/udp` 与 HTTP `18080/tcp`；Docker `[::]` 为 IPv6-only，需 LAN IPv4 时双绑定）；**出站做种**为基础能力；阿里云固定 BT TCP 中转（`16881/tcp`）**降级为实验项**（默认关闭、不纳入 Phase 1 验收；安全组已放行并实测端口可达，Phase 2 先补 IPv4 peer 发现/通告机制再评估；非通用 L4 端口池）。
  - IPv6 动态管理（Phase 1 新增）：Agent 周期采集并上报默认路由接口全局 IPv6；路由器按 NAS MAC/DUID 维护动态 nft set，只放行固定端口（不写死地址）。
- **TorrentSeedBox Service**
  - 多上游目录源：增删改查多个上游（URL 或本地文件、语言标签、优先级、启停、主备镜像地址）；手动 / 定时同步；单源失败隔离并保留上次成功数据。
  - 聚合发布：按语言合并去重生成对外目录 JSON 与 `catalog_diff.json`，提供可复制的客户端配置 URL；支持 ETag / 304、按需更新、访问令牌开关。
  - 目录浏览：关键词搜索、按类型/语言/大小筛选、分页、封面与详情。
  - 下载任务：添加、暂停、恢复、删除；显示进度、速率、peer 数、上传量、分享率。
  - 自动做种：下载完成自动进入做种；全局上传/下载限速；BT 端口、DHT、PeX、LSD、UPnP/NAT-PMP 配置（容器内按需关闭 UPnP，端口由平台控制）。
  - 持久化与恢复：任务、fastresume 落盘；容器/Agent/NAS 重启后恢复任务。
  - 数据管理：存储占用统计、删除任务可选保留/删除数据。
  - HTTP 分享：令牌链接、文件列表、Range 断点续传、撤销、过期时间、下载次数与流量统计；**稳定分享页 URL** 为 `https://box.<域名>/s/{token}`，`direct_url` 由 Hub 按节点最新 IPv6 动态生成（`http://[IPv6]:18080/s/...`，经 `X-Adep-Direct-Base` 注入），Hub 仅提供分享页/元数据，不代理大文件；接受明文 HTTP 与旧直连链接随地址变化失效。
  - 管理端鉴权：不做独立管理员密码，统一走 Hub 登录；Service 只信任 Hub 网关签名头；Phase 1a 共享密钥（`BOX_GATEWAY_SECRET` = `ADEP_GATEWAY_SECRET`），Agent 按 `secretRefs` 注入。

### P1（Phase 1 后段 / Phase 2 增强）

- 导入 NAS 上已有数据（目录扫描 + infohash 匹配或手动指定任务）并快速做种。
- 分享限速、单链接最大下载次数、可选访问密码。
- 任务级限速、队列与并发上限。
- WebSocket 实时刷新；移动端适配。
- 多语言目录合并去重（同一 `topic_id` / infohash 只保留一条）。
- IPv6 地址变化完整 DDNS 自动化；代理/镜像源加速上游访问；同端口双栈发布细节完善。
- 多节点调度、节点 cordon/drain、离线对账增强。

### P2（平台化后续）

- 多节点分布式扩容、通用 L4 端口池与 UDP 中转、Volume 快照/配额驱动。
- **BT TCP 中转（16881）实验项评估**：先补 IPv4 peer 发现/通告机制（自定义 tracker/端口通告/代理协议等）与单端口多 Service 映射，再决定是否实现；独立大带宽 relay 部署包。
- Service Bridge（项目 DB、realtime、secrets、日志）。
- 计费配额、告警、模板市场、导出/自托管增强。
- 多用户与权限、TOTP 二次验证、RSS 自动订阅、上传量排行。

## 非目标

- ~~不做游戏安装、解压、NSZ 转换或推送到 Switch 的功能（那是 TorrentShopNX 客户端的事）。~~ **2026-12-22 修订（B7 / D6）**：本条被下文「Switch 远程控制与磁力链推送」追加需求覆盖——平台侧 NSZ→NSP 预转换 + 票据 `PUSH` 推送安装纳入 Phase 1 阶段 A；边下边流式解压安装仍不做（阶段 B/C，见 15 §14）。
- 不做站点爬虫，只消费现成目录 JSON 与磁力链接。
- 不内置任何游戏内容，不修改目录数据。
- 不做 BT 协议自研，直接使用成熟引擎。
- **Phase 1 不做 BT TCP 16881 中转（实验项默认关闭）；不做 IPv4-only 用户的 HTTP 分享兜底或 BT 入站兜底**（产品限制，已接受）。
- Phase 1 不做多租户计费、强隔离（gVisor/Kata）、模板市场、K8s/Helm、独立 relay 包、UDP 中转、通用多端口 L4 端口池、Service Bridge。

## 约束与前提

- 目录数据默认格式参考 `https://raw.githubusercontent.com/Langegen/switch-game-collection/refs/heads/main/ZH_Hans_catalog.json`（另有 RU/EN/ES/FR/DE/IT/PT_BR 等），上游不限于此，可配任意兼容格式的地址、镜像或本地文件；**Phase 0 实测 NAS 访问 GitHub raw 及常见免费镜像不可用/极慢；已自建 Gitea 镜像 `a/switch-game-collection`（raw `/a/switch-game-collection/raw/branch/main/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json`）作为 Phase 1 `zh_hans` 主源，并保留 `local_file`/多上游**。
- 客户端自定义目录源的兼容规则（已从 TorrentShopNX 源码确认）：
  - 整包为 JSON 数组，条目字段与 `Game` 结构一致（`title`、`size`、`magnet`、`topic_id`、`url`、`year`、`genre`、`developer`、`publisher`、`image_format`、`interface_lang`、`voice_lang`、`languages`、`cover`、`screenshots`、`description`、`multiplayer`、`update_version`、`version`、`titles`、`is_romset`、`content_type`、`title_id`）。
  - 客户端自动把目录 URL 同目录下的 `catalog_diff.json` 作为增量地址；两者都支持 `If-None-Match` 返回 304。
  - 客户端通过 URL 里的文件名识别语言与缓存槽位：`ZH_Hans_catalog`、`EN_catalog`、`RU_catalog`、`ES_catalog`、`FR_catalog`、`DE_catalog`、`IT_catalog`、`PT_BR_catalog`；其他文件名走 `CUSTOM` 槽位、语言键回退为 `ru`。
  - diff 文件结构：`{"deleted_topic_ids": [...], "added_or_updated": {"<langKey>": [game...]}}`；客户端按 `topic_id` 做新增/更新/删除。
- 单游戏体积通常在数 GB 到十几 GB，存储与上传带宽是主要资源约束。
- 阿里云（Phase 0 实测）：中国大陆、已有备案域名，80/443 可达；2 vCPU / 1870 MiB RAM（available ~656 MiB）、根盘可用 ~9.2 GB、公网出方向约 **3.6 Mbps**（~0.45 MB/s）、入方向 ≥10 Mbps，无公网 IPv6；安全组 `16881/tcp` 已放行并用临时监听实测可达（**现降级为实验项，默认关闭、不纳入 Phase 1 验收**）；现有 `adep-app`（RSS ~302 MiB）与 1Panel OpenResty 占 80/443，必须复用、不新增 Caddy/独立 DB；只跑控制面与网关（可选实验中转），不存游戏数据、不代理大文件。
- 家里宽带与 NAS（Phase 0 实测）：无公网 IPv4、无法对外提供 80/443；有公网 IPv6（LAN 前缀 `2001:db8:6ce9:8200::/60`），经路由器放行后外部 TCP 入站可达，但前缀/地址动态变化（旧静态规则已失效）；路由器已用 `tsb_nas6` 动态放行（按 NAS MAC，仅 18080/tcp、6881 tcp/udp；外部 TCPLab 实测 18080/6881 open、对照 18081 closed），Agent 周期上报已实现（1a 单元 P）。家宽下行 ≥100 Mbps（镜像站）/ 上行 ≥28.7 Mbps（Cloudflare 实测）。NAS `NAS-01` 为 x86_64/amd64、Debian 12、32 核/124 GiB RAM；`/vol1` 可用约 395 GB（80% used），`/vol02` 为 CIFS 5 TB 可作冷归档、不作默认数据卷；Docker 28.5.2 / buildx 0.29.1（0.85 s 冒烟构建成功）；`-p [::]` 为 IPv6-only，需 LAN IPv4 时双绑定。
- 证书与上游（Phase 0 实测 + 2026-12-18 修复）：`*.jajabjbj.top` 原已过期，已修复 1Panel `website_ssls` id=4 SAN 冗余并于 2026-12-18 18:02 自动续期成功（新证书有效至 2027-03-18，已部署到站点目录，`adepdoc.jajabjbj.top` 外部验证通过）；`adep.top`/`*.adep.top` 原 2026-12-25 到期，补授权后于同日 18:34 由 1Panel 重新签发成功（新证书有效至 2027-03-18，`adep.top`、`test.adep.top` 外部验证新序列号）。两张证书现均覆盖到 2027-03-18。备份 `/root/1panel-agent.db.bak-<时间戳>`、`-1808`。NAS 访问 GitHub raw 与免费镜像不可用/极慢；已自建 Gitea 镜像 `a/switch-game-collection`（NAS 整包 0.23 s、git blob 与上游一致）作为 `zh_hans` 主源，仍支持 `local_file`/多上游。
- Agent 容器需要访问宿主机 Docker，挂载 `docker.sock` 具备接近宿主 root 的权限——已接受该风险（自用场景），但必须按文档收敛（socket proxy、标签限制、专属目录、非特权选项）。
- 合规提示：BT 数据面若经阿里云中转，可能触发云厂商流量风控/投诉；需限速、限额、默认优先 IPv6 直连与出站做种，并遵守当地法律法规和版权要求；BT 中转端口不使用 80/443，便于与 Web 入口区分与单独关闭。**Phase 1 已移除 BT 中转必做项（16881 仅实验开关）**。

## 已确认决策（默认基线，2026-12-18；2026-12-19 v3 更新）

| 事项 | 决策 |
| --- | --- |
| 定位 | 先自用私有化（单管理员，阿里云 Hub + 家里 NAS），接口与模块按可演进设计；平台化能力后置 |
| 部署位置 | 阿里云 Hub（中国大陆、备案域名、80/443 TLS，仅控制面/网关/可选实验中转）+ 家里 NAS Agent（Docker 容器，大磁盘数据面）；原「Mac mini 本机 Docker 主节点」方案作废，Mac mini 仅作开发/Phase 0 测试机 |
| 数据面宿主 | 游戏数据与 TorrentSeedBox Service 容器只跑在 NAS；阿里云磁盘不存游戏数据 |
| Agent 形态与权限 | Docker 容器运行 Agent；挂载 `docker.sock`（建议经 docker-socket-proxy 限制 API 范围）；只管理带 `adep.*` 标签的容器/卷/网络；只挂载专属数据目录 `/vol1/adep`；不使用 privileged / host PID / host network |
| 鉴权 | 统一走 Hub 登录（OIDC/管理员白名单）；Service 不做独立管理员密码；网关注入签名身份头，Service 校验；公开路由 `/s/*`、`/catalog/*`、`/c/*`、`/healthz` 免登录（公开路由不注入身份头，但注入 `X-Adep-Direct-Base` + 短签名头）。**Phase 1a 共享密钥**：Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`；Agent 仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入；缺失 fail loud；per-Service 生成/轮换 Phase 2 |
| 公网入口 | 管理/元数据/目录：`https://adep.<域名>` 与 `https://box.<域名>` 由现有 1Panel OpenResty 反代到现有 `/opt/adep` 的 Hub（不新增 Caddy）；管理 API 必须经 Hub 网关；目录发布默认同域 `https://box.<域名>/catalog/...`（首次整包约 48 s，304 后流量小） |
| HTTP 分享与数据路径 | **稳定分享页 URL**：`https://box.<域名>/s/{token}`（Hub 域名）；**直连 URL 动态**：Hub 按节点最新 IPv6 生成 `http://[IPv6]:18080/s/...`（宿主 18080→容器 8080）并通过 `X-Adep-Direct-Base` 注入；直连 18080 用相对链接；接受明文 HTTP 与旧直连链接随地址变化失效；`share.hub_proxy_enabled=false` 默认关闭（阿里云出方向仅 ~3.6 Mbps）；目录源可经 Hub 或 IPv6 直连 |
| BT 连通策略 | IPv6 直连优先（Phase 0 已通过，默认 `ipv6_direct=true`，NAS 发布 6881 TCP/UDP；需动态 IPv6 防火墙 + Agent 上报地址）+ 出站做种；**阿里云 16881 TCP 中转降级为实验项**（默认关闭、移出 Phase 1 验收；安全组已放行但 Phase 1 不监听；Phase 2 先补 IPv4 peer 发现机制再评估）；BT UDP 中转 Phase 2；**IPv4-only 用户无 HTTP 分享兜底、无 BT 入站兜底** |
| 镜像构建与源码 | Service 源码放本仓 `service/`；构建上下文由 adep CLI/脚本打包 tar 调 Hub build API；Service 镜像由 adep-agent 本地 buildx 构建（经宿主机 Docker sock，NAS 实测 0.85 s、amd64），Hub 不构建 Service 镜像；NAS 构建依赖源已实测（D9，2026-12-19：`python:3.11-slim-bookworm` + 清华 pip `libtorrent==2.1.3` 轮子 + npmmirror + `oven/bun:1.3.14-alpine` 前端 builder，两阶段 buildx 16s；见 02/06/13），预构建基础镜像兜底保留备选 |
| 默认目录语言与上游 | 仅 `zh_hans`；**Phase 1 主源为已就绪的 Gitea 镜像 `a/switch-game-collection`**（`zh_hans`，NAS 整包 0.23 s）；仍支持 `local_file`/多上游；官方 GitHub raw 在 NAS 实测不可用，仅保留为可选 |
| 发布语言与路径 | v1 仅发布 `zh_hans`：`/catalog/zh_hans/ZH_Hans_catalog.json` 与同目录 `catalog_diff.json` |
| 运行目录 | NAS 宿主机 `/vol1/adep/`（Agent 数据根，可配；实测可用 ~395 GB）；TorrentSeedBox Volume 挂载到容器 `/var/lib/torrentseedbox`（内含 `config/`、`data/`、`cache/`、`exports/`）；阿里云不落业务数据 |
| 端口 | Service HTTP 容器 `8080`（仅容器网络，经隧道；IPv6 直连发布宿主 `18080`）；BT 宿主 `6881` TCP/UDP；Hub 443/80；Hub BT TCP 中转 `16881` 仅实验开关（默认关闭） |
| 磁盘保护 | 数据卷剩余空间低于 `50 GB` 时暂停新任务并在界面提示，不自动删数据；当前 `/vol1` 可用 395 GB，长期做种需扩容或另规划冷数据 |
| 数据清理 | 仅手动删除任务/数据（删除时可选是否删文件） |
| 导入已有数据做种 | Phase 1 后段已实现（2026-12-19 r14）：`POST /api/tasks/import` 指定 `data/` 下已有目录与 `magnet`/`game_id`，或按目录名 infohash 匹配目录库；默认全量校验后做种，`seed_mode=true` 跳过校验快速做种；批量目录扫描增强留 Phase 2 |
| 目录源访问控制 | 令牌前缀 `/c/{token}/...` 实现但默认关闭；公网暴露时一键开启并复制带令牌地址 |
| 落地节奏 | Phase 0 已完成（2026-12-18，结论「调整后 Go」）；Phase 1 双线并行（2026-12-19 起）：平台线清 P0 验证债（D1/D1b/D2/D3/D9），业务线 S1–S6 完整拆分、先交付 M1 最小 Web 单游戏端到端切片，再 M2 目录/发布、M3 完整 SPA/1c |

## Phase 0 已实测回答的问题（2026-12-18）

- 阿里云出方向 ~3.6 Mbps、入方向 ≥10 Mbps（控制台峰值/计费待确认）：HTTP 大文件不走云；BT TCP 中转参数 1024 kbps / 100 GB 月预算保留为实验配置（默认关闭）；安全组 16881 已放行并实测端口可达（临时监听验证后已清理，Phase 1 不监听）。
- 家里 IPv6 可入站：加路由器临时 nft 规则后外部 TCPLab 对 18080/18081 返回 open；但前缀/地址动态变化，旧静态规则已失效；Docker `[::]` 为 IPv6-only。
- 家宽上行实测 ≥28.7 Mbps（到 Cloudflare）；下行 ≥100 Mbps（阿里云镜像）。
- NAS 为 amd64、Docker 28.5.2 / buildx 0.29.1，0.85 s 构建成功；`/vol1` 可用 395 GB、80% used；`/vol02` CIFS 5 TB。
- NAS 访问 GitHub raw 超时（~21 KB/s）、jsDelivr 403、常见镜像失败/3 KB/s；上游改用已就绪的 Gitea 镜像（并保留本地/多上游）。
- 阿里云 available 内存 ~656 MiB、根盘可用 ~9.2 GB（Docker 旧 `adep` 构建镜像约 7.5 GB 可回收）、现有 `adep-app` RSS ~302 MiB、运行 17 个容器（含 8 个空闲 `adep-pool` 共约 100 MiB）；两张证书均已续期至 2027-03-18。

## 2026-12-19 审查新增决策（v3）

| 议题 | 决策 |
| --- | --- |
| 节奏 | 双线并行：平台线清 P0 验证债（D1 共享密钥+签名、D1b 公开分享页资源、D2 healthcheck+生命周期、D3 真实 NAS 冒烟、D9 NAS 构建依赖源实测）；业务线 1b 按 S1–S6 完整拆分，先交付 **M1 最小 Web 单游戏端到端切片**（独立分享页，不依赖完整 SPA），再 M2 目录/发布、M3 完整 SPA/1c |
| BT 中转 | 16881 固定 TCP 中转降级为实验项，默认关闭、移出 1a 必做与 1c 验收；Phase 1 只承诺出站做种 + IPv6 直连；原因：标准 tracker/DHT 只通告 Service 6881 且看到家宽出口 IP，IPv4 peer 不会自动连阿里云 16881；Phase 2 先补 peer 发现机制再评估 |
| IPv4-only 用户 | 正式接受限制：无 HTTP 分享兜底、无 BT 入站兜底 |
| 分享 | `page_url` 稳定为 `https://box.<域名>/s/{token}`；`direct_url` 由 Hub 按节点最新 IPv6 动态生成；网关对所有 box 请求（含公开 `/s/*`）注入 `X-Adep-Direct-Base` + 短签名头；直连 18080 用相对链接；接受明文 HTTP，旧直连链接随 IPv6 变化失效 |
| 网关密钥 | Phase 1a 共享密钥（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`）；Agent 仅对 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 的 Service 注入；缺失 fail loud；per-Service 生成/轮换 Phase 2 |
| 业务源码与构建 | Service 源码放本仓 `service/`；构建上下文由 adep CLI/脚本打包 tar 调 Hub build API；NAS 依赖源先实测，失败切预构建基础镜像 |
| 门禁债 | nitro build / 全量 test / 覆盖率记为 1c 前清债；PG 契约按 ADR-0038 冻结豁免并记录；详见 `13-verification-debt.md` |

## 后续可再确认（不阻塞 Phase 1 骨架）

- 阿里云带宽与计费（2026-12-18 控制台确认）：`ecs.e-c1m1.large`（2 vCPU/2 GiB）、包年包月至 **<到期日>**、自动续费 1 年；系统盘 40 GiB ESSD Entry；**公网带宽 3 Mbps，计费方式「按固定带宽」**（不限流量、无按 GB 计费），因此大文件代理不会产生流量超额费用，但仍受 3 Mbps 硬上限约束；16881 已放行并实测可达。
- 是否需要额外发布 EN/RU 等语言目录（模型与导出逻辑已支持，加配置即可）。
- 是否已有大量下载完成的游戏需要提前导入做种。
- CIFS 5 TB 是否用于冷归档/导出（不默认作为活跃数据卷）。
## 2026-12-22 需求追加：Switch 远程控制与磁力链推送（B7）

- 下发安装任务不再局限于设备页的简表：任务页（`/tasks`）每个游戏任务条目可直接「推送至 Switch」；游戏目录（`/games`）及详情/变体可直接发起磁力链下载任务，由平台下载完成后自动推送到所选 Switch 安装。
- 设备接入后支持远程管理：查看/卸载已安装软件、远程重启与关机（二次确认 + 审计）、查看相册目录、管理 SD 卡文件（列表/目录树/新建/移动/删除，删除二次确认）、状态/电量查询、截屏探测。
- **素材同步相册根可配置**：平台增量回收相册素材时，相册根按候选顺序只读探测（默认 `/Nintendo/Album` 实测有效根优先，`/emuMMC/SD00/Nintendo/Album` 为候选），候选清单可经配置覆盖；非法配置（空串、相对路径、`..`/`.` 穿越段、非白名单前缀）整体回退默认，不影响既有同步流程。
- 设备端需主动出站拉取任务并回写结果，安装/下载阻塞不影响心跳；平台提供磁力推送进度展示与多行任务结果查看。

## 2026-12-24 需求追加：设备接入页操作优先与日志限长（H5）

- **操作优先**：`/devices` 首屏直接呈现设备卡片与全部操作按钮（配置/部署包/Token/权限/诊断/删除、远程控制台入口）；运维统计、运行指标、离线/崩溃时间线与失败项重试下沉为默认折叠面板，活跃告警压缩为顶部单行提示条并提供快捷跳转。
- **日志限长**：离线/崩溃时间线默认 8 条、失败项重试默认 6 条、设备磁力推送任务默认折叠（展开后 5 条，支持状态筛选）、设备最近活动默认折叠（展开后 8 条）；所有长列表在固定高度容器内滚动，提供「显示全部 / 收起」与类型、时间范围筛选，不得把几十条重复事件平铺撑长页面。
- **辅助体验**：多设备时提供快速定位芯片；自动刷新（8 秒）显示上次更新时间并可暂停，后台标签页停止轮询；删除等危险操作与常规操作分组并右对齐；远程控制台瓦片文案不截断，离线时给出排队提示。
- **权限不变**：只读账号仍隐藏所有写入口与失败项重试按钮，ACL 分级按设备生效。

## 2026-12-24 需求追加：其余页面操作优先与信息密度优化（H6）

- **设置页（`/settings`）**：保存入口固定在顶部粘性操作条，显示未保存项数与放弃修改；配置区块提供锚点导航；告警事件与维护预演报告默认折叠并限长滚动，不得把配置表单与日志混排撑成多屏。
- **操作日志（`/audit`）**：表格定高滚动 + 粘性表头，查询上限 200 条，提供「仅看失败」快捷筛选与异常行高亮，对象列单行省略不折行。
- **任务页（`/tasks`）**：添加磁力表单默认折叠；按状态筛选与关键词搜索；操作按钮分组、删除右对齐、btih 省略可展开；实时刷新显示更新时间并可停止，后台标签页停止更新。
- **游戏目录（`/games`）**：分类侧栏可筛选且名称悬停显示全称；分页控件在列表顶部与底部均可达。
- **其余页面**：分享空态提供跳转任务页入口、撤销按钮右对齐；上游源删除与常规操作分隔；目录发布 ETag 默认省略可展开；发布游戏表单提示可直接跳转自建游戏。
- **权限不变**：只读账号仍隐藏所有写入口，新增筛选/导航/展开控件均为只读可用且不产生写请求。

## 2026-12-24 需求追加：可观测性与多设备接入（§I）

- **I1 安装/下载任务可视化时间线**：单个下载任务（`device_download_jobs`）需能按阶段查看「下载 → 转换 → 派发 → 安装 → 清理」的进入/结束时间、耗时、速率、字节、失败原因与重试次数；失败任务提供一键重试入口，重试沿用现有重试策略门禁（不新增危险写命令、不绕过 `retry_failed` 门禁），前端以时间线形式呈现且只读身份不出现重试按钮。缺事件的历史任务按既有时间锚点派生展示并标注「派生」，无法确定的阶段留空并附说明，不伪造时间。
- **I2 平台与设备健康面板**：提供只读健康视图，集中呈现服务版本与镜像 ref/commit、数据库迁移状态（已应用数量与最新版本）、设备在线率（窗口内）、最近任务与 Job 成功率、转换耗时与峰值内存、设备存储占用与设备日志体积趋势；接口仅管理员可见，全部只读，不新增设备写命令，不改任何 automation/maintenance 设置；缺失数据如实留空并附说明，不伪造指标。
- **I3 多设备接入向导**：新增第二台及后续 Switch 的接入流程页，覆盖「下载 `remote.conf` 占位模板 / 部署包入口 → 写入 SD 卡步骤 → 连通性自检（等待设备上线并显示 PONG/固件版本，三态：等待心跳 / 已连通 / 超时失败）→ 常见错误码解释」；模板不得包含真实 token（占位符 + 平台内一次性生成入口），模板/响应/审计/日志均不回显 token 或 token 哈希；下载/生成类动作走管理员门禁并落审计，只读身份可看向导说明但不可见写/下载入口；除用户自行重启设备外不要求用户做其它操作。

