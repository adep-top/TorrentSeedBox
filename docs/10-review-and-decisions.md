# 10 方案审查、质疑与决策记录（2026-12-18）

本文记录对前几版规划文档的主动质疑式审查、三轮澄清问答、最终决策，以及对应要改的文档与计划项。它是理解 01–09 为什么变成现在这样的入口。

## 一、审查发现的关键问题

| # | 问题类型 | 发现 | 影响 | 处理 |
| --- | --- | --- | --- | --- |
| 1 | 逻辑矛盾 | `01` 已定案「Mac mini 本地 Docker、局域网优先」；`08` 是「adep 控制面 + 本机 Seeder」；`09` 又改为「阿里云 Hub + NAS Agent」；`02`–`07` 仍是 Python/FastAPI 单机方案 | 文档之间互相打架，无法据以开发，也无法验收 | 01–07 全部重写为 v2；08 标记为历史证据；09 重写为最终架构；新增本文与 11 |
| 2 | 目标含糊 | 「去掉本机 Seeder」实际仍需在 NAS 上常驻 adep-agent 与 Service 容器 | 如果误解为「零本地组件」，会被迫把数据放云端，成本与架构完全不同 | 明确目标定义：只去掉「用户手工维护 Seeder」，接受 NAS 常驻标准 Agent + 容器；写入 01/09 |
| 3 | 可行性命门 | 阿里云带宽规格未知；家宽无公网 IPv4，HTTP 分享与 BT 入站都要经阿里云中转；阿里云出方向才是瓶颈与计费点 | 若带宽只有 1–5 Mbps，分享十几 GB 游戏不可用，BT 中转会拖垮链路；按假设设计会返工 | 新增 Phase 0 实测门（文档 11）；中转限速/月预算默认保守、可关闭；优先 IPv6 直连与出站做种；必要时升配或独立 relay |
| 4 | 过度设计 | 原 09 Phase 1 同时包含多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge、离线对账增强、构建等，工作量相当于再造一个平台 | 首版周期失控、验证链路太长 | 定位改为「先自用私有化」；Phase 1 砍到单节点最简闭环；计费/多租户/市场/K8s/Helm/Bridge/UDP/通用端口池后置 |
| 5 | 未验证假设 | 家宽是否有公网 IPv6、能否端口放行、地址是否稳定全靠猜测 | 决定走直连还是全靠中转，影响架构与成本 | Phase 0 硬验收；不通过自动关闭 `ipv6_direct`，不阻塞 Phase 1 |
| 6 | 合规/风控遗漏 | 阿里云在中国大陆，虽有备案域名可合法上 80/443，但 BT 中转流量可能触发云厂商风控/投诉；版权责任需自担 | 可能被封端口/警告，甚至影响业务 | 文档显式提示；BT 中转使用非 80/443 固定端口、限速限额、可一键关闭；优先 IPv6/出站；不承诺规避合规风险 |
| 7 | 安全边界 | 用户选择「Agent 用 Docker 容器运行」；挂载 `docker.sock` 接近宿主机 root，原设计轻描淡写 | 一旦 Agent 或构建被利用可影响 NAS 全部数据 | 自用场景明确接受该残余风险；强制/推荐 docker-socket-proxy、标签白名单、专属数据目录、非 privilege、无 host network/PID；平台化前需 rootless/Kata/gVisor |
| 8 | 首版构建复杂度 | Agent 端镜像构建（buildx + 上下文传输 + 缓存 + 多架构）本身是较大工程，但用户已明确首版就要 | 增加 Phase 1 工作量与失败点 | 保留为 Phase 1 必做，但缩小范围：只构建本机架构、经宿主机 Docker 通道、不依赖 registry；Phase 0 先实测 NAS buildx；失败保留应急预构建镜像并作为阻塞项上报 |
| 9 | 数据一致性 | 08 曾设计「adep 云库 + Seeder 本地库」双库副本，容易产生同步与一致性问题 | 任务状态、分享记录出现双写冲突 | 改为职责分离：Hub DB 只存平台资源；TorrentSeedBox SQLite 是业务唯一真源；浏览器经网关直接调 Service API，不做业务双写 |
| 10 | 鉴权割裂 | 原 01–07 有独立管理员密码，08/09 又用 Hub 登录，两者并存会产生两套会话与凭据 | 安全面扩大、体验割裂 | 统一走 Hub 登录 + 管理员白名单；Service 不做独立管理员密码；网关剥离伪造头并注入 HMAC 签名头，Service 校验签名与时间窗；公开路由白名单最小化 |
| 11 | 分布式表述夸大 | 「分布式扩容」「去掉本机 Seeder」易被理解为可多副本/自动迁移；实际 Phase 1 只有单 NAS 单副本，Volume 绑定节点，有状态 BT 服务不能自动迁移 | 预期不符 | 文档明确：Phase 1 单节点最简闭环；多节点调度、快照迁移、UDP/QUIC 放 Phase 2；不承诺有状态自动迁移 |
| 12 | 缺少前置验证 | 没有对带宽、IPv6、NAS 环境、Hub 资源、上游出网做前置测试就直接画平台扩展 | 结论建立在假设上 | 增加 Phase 0（文档 11）并设为编码前置门槛；明确「不通过不进入 Phase 1 编码」 |
| 13 | 遗漏场景 | 未充分写清：NAS 休眠/重启/断网、IPv6 前缀变化、单盘故障备份、上游 GitHub raw 国内不通、构建依赖拉取失败、端口扫描滥用、Agent 断连后对账 | 运行期容易踩坑 | 在 01/03/06/09 补风险与应对：自动重启、本地自治、fastresume、环形日志、备份、镜像源、限速/开关/审计、Phase 2 DDNS |
| 14 | 优先级错误 | 原计划把导入已有数据、多语言、TOTP、RSS 等与核心链路混在一起；平台扩展与 Service 业务没有排期关系 | 核心闭环迟迟无法验证 | 先 Phase 0 实测 → Phase 1 平台最小闭环 + Service MVP 联调 → Phase 2 增强 → Phase 3 平台化；导入已有数据放 Phase 1 后段/Phase 2 |

## 二、澄清问答记录

### 第一轮（定位与网络事实）

| 问题 | 用户回答 | 方案影响 |
| --- | --- | --- |
| 自用私有化还是 adep 正式平台能力？ | **先自用再平台化** | Phase 1 砍掉计费、多租户隔离、市场、K8s/Helm、License；保留模块与协议可演进边界 |
| 阿里云公网带宽规格？ | **不确定，需要实测** | 增加 Phase 0 带宽实测；中转限速/预算参数后定，不凭假设写死 |
| 家里是否有公网 IPv6、NAS 能否跑 Docker？ | **有 IPv6，NAS 可跑 Docker** | 把 IPv6 直连作为一等路径，但需实测放行与稳定性；NAS Docker 确认可行 |
| 「去掉本机 Seeder」接受边界？ | **可接受 NAS 常驻，但 Agent 尽量轻量/少权限** | 明确仍需 NAS 常驻 Agent+Service；Agent 权限要收敛（后因选择容器形态补充 socket-proxy 等措施） |

### 第二轮（细节、合规与节奏）

| 问题 | 用户回答 | 方案影响 |
| --- | --- | --- |
| IPv6 地址稳定性和路由器防火墙放行？ | **不确定，先测** | Phase 0 硬验收项：全局 IPv6、TCP/UDP 入站、Docker `[::]` 发布、前缀稳定性 |
| Agent 在 NAS 上用什么形态？ | **Docker 容器运行 Agent** | 接受 docker.sock 风险；增加 docker-socket-proxy、标签/目录白名单、非特权约束与风险记录 |
| 阿里云地域与域名/备案？ | **中国大陆，已有备案域名** | 可正常用域名 + 80/443 + TLS；同时提示大陆 BT 中转风控/合规风险与限额关闭机制 |
| 下一步落地节奏？ | **先做 Phase 0 实测验证** | 新增文档 11；Phase 0 通过前不写平台代码 |

### 第三轮（首版范围、构建、鉴权与中转）

| 问题 | 用户回答 | 方案影响 |
| --- | --- | --- |
| Phase 1 最小闭环范围？ | **单节点最简闭环** | 砍掉多节点调度、UDP 中转、通用 L4 端口池、计费、Service Bridge；只保留固定 BT TCP 中转兜底与 HTTP 流式网关 |
| 首版镜像构建方式？ | **Agent 端 buildx 构建** | 保留 §4.7 为 Phase 1 必做；Phase 0 先实测 NAS buildx；仅本机架构、不依赖 registry、宿主机 Docker 通道 |
| 管理入口鉴权？ | **统一走 Hub 登录** | Service 移除独立管理员密码；网关注入签名头；公开路由白名单；IPv6 直连不能访问管理 API |
| 阿里云中转与合规边界？ | **允许 BT TCP 中转兜底** | 固定 `16881/tcp` 默认开启，限速 + 月流量预算 + 一键关闭；UDP 中转 Phase 2；非 80/443；明确合规提示 |

## 三、最终决策汇总

| 维度 | 最终决策 |
| --- | --- |
| 项目定位 | 先自用私有化（单管理员，阿里云 Hub + 家里 NAS），可演进到平台化 |
| 架构 | 阿里云 Hub（控制面/网关/固定 BT TCP 中转）+ NAS adep-agent（Docker 容器）+ TorrentSeedBox Service（Python + libtorrent + Vue 3） |
| 数据位置 | 游戏数据、业务 SQLite、缓存、发布快照全部在 NAS Volume；阿里云不存游戏数据 |
| Agent | Docker 容器；挂 docker-socket-proxy（建议）而非直挂 sock；只操作 adep 标签资源与专属目录；非特权；出站 WSS 隧道 |
| 鉴权 | Hub 登录统一管理；网关剥离伪造头 + HMAC 签名注入；Service 校验；公开路由 `/s/*`、`/catalog/*`、`/c/{token}/*`、`/healthz` 免登录 |
| 入口 | `https://adep.<域名>` 控制台；`https://box.<域名>` TorrentSeedBox；80/443 用备案域名 + TLS |
| BT | IPv6 直连优先（Phase 0 通过后）；阿里云固定 TCP 中转 `16881/tcp` 兜底（默认开、限速、月预算、可关）；出站做种兜底；UDP 中转 Phase 2 |
| 构建 | Agent 本地 buildx，构建 `adep/<project>-<service>:<releaseId>`，不依赖 registry；Phase 2 再增强多架构/跨节点/registry |
| 首版范围 | Phase 1 单节点最简闭环 + TorrentSeedBox Service MVP；不含多节点/UDP/通用端口池/计费/Bridge/K8s/市场 |
| 节奏 | Phase 0 实测验证 → 回填参数 → Phase 1 编码；当前不做代码落地 |

## 四、需要修改的文档与计划项（已全部完成）

| 文档 | 修改内容 |
| --- | --- |
| `README.md` | 重写状态、文档索引（新增 10/11）、架构摘要与当前阶段 |
| `docs/01-requirements.md` | 重写背景/目标/定位边界/场景/P0-P2；新增已确认决策基线表（自用优先、Hub+Agent、Agent 容器、Hub 登录、IPv6 优先 + BT TCP 中转、Agent buildx、Phase 0 前置）；原 Mac mini 基线作废 |
| `docs/02-tech-stack.md` | 重写为分层技术栈：adep Hub、Agent（Docker 容器 + buildx + socket-proxy）、Service（Python + libtorrent + Vue 3）；复用现有 1Panel OpenResty（2026-12-18 实测后移除新起 Caddy 方案） |
| `docs/03-architecture.md` | 重写总体架构图与模块；新增构建流程、统一鉴权、流式网关、IPv6 直连、BT TCP 中转、节点自治；保留并更新多上游聚合、目录发布、任务状态机、分享流程；更新存储布局与风险表 |
| `docs/04-data-model.md` | 拆分为 Hub 数据表（nodes/services/releases/instances/ports/events/volumes/build_jobs）与 Service SQLite 表；移除 Service 管理员账号设置；新增发布地址与网关签名配置；更新节点本地状态布局 |
| `docs/05-api-design.md` | 重写为三层接口：Hub 管理 API、Agent 隧道协议（流类型/控制帧）、Service API；新增网关签名头规范、Hub 路由与公开路径；移除 `/api/auth/login`；新增中转流量控制说明 |
| `docs/06-deployment.md` | 重写部署基线：阿里云 Hub Compose + Caddy + 16881 端口、NAS Agent Compose + socket-proxy、IPv6 配置、中转限速/预算、上游镜像源、统一登录与 Service 签名、安全设计、备份；旧 Mac mini 单机方案标为作废（**后续更正：Caddy 已移除，复用 1Panel OpenResty；16881 于 2026-12-19 降级为默认关闭的实验项，见 §九**） |
| `docs/07-roadmap.md` | 重写为 Phase 0 → Phase 1（1a 平台 / 1b Service / 1c 十条端到端验收）→ Phase 2 → Phase 3；明确砍掉项与验收标准 |
| `docs/08-adep-feasibility.md` | 标记为历史记录：保留 adep 平台硬约束与源码证据，说明混合 Seeder 方案已被 09 取代；处置旧待确认问题 |
| `docs/09-adep-platform-extension-design.md` | 全面重写：自用优先与范围、Agent 容器权限边界、Hub 轻量组件、Service/Volume/调度、隧道协议、入口与鉴权、Agent 端 buildx、TorrentSeedBox 映射、代码落点、分期、风险；补充 Phase 0 前置、IPv6 直连、固定 BT TCP 中转、合规与 docker.sock 残余风险 |
| `docs/10-review-and-decisions.md`（新增） | 本文：审查发现、三轮问答、最终决策、文档修改清单 |
| `docs/11-phase0-validation.md`（新增） | Phase 0 实测清单：阿里云规格/出方向带宽、家宽上行、IPv6 入站与稳定性、NAS Docker/buildx/磁盘、Hub 基线、临时隧道路径、判定门槛与记录模板 |

## 五、仍未定、由 Phase 0 回答的事项

1. 阿里云公网带宽（重点出方向）与月流量预算 → 写回 `06`/`09` 的中转 `max_kbps` 与 `monthly_budget_gb` 默认值。
2. 家宽 IPv6 是否可入站、TCP+UDP 6881 与 8080 是否通、前缀是否稳定 → 决定 `ipv6_direct` 是否默认开启。
3. 家宽上行带宽 → 决定做种/分享限速与预期。
4. NAS 架构、Docker/buildx 版本与构建耗时 → 若 buildx 不可用，Phase 1 需先修复环境或临时启用预构建镜像兜底（需再次确认）。
5. 阿里云 Hub 实际内存/磁盘占用 → 决定是否给 relay 设内存上限、是否拆独立 relay。
6. 是否需要额外发布语言、是否立即导入已有数据、域名/证书细节。

## 六、结论（Phase 0 前）

文档体系已统一为可执行的 v2 方案；**下一步唯一动作是按 `11-phase0-validation.md` 完成实测并回填结果**，通过后再进入 Phase 1 编码。当前仍不落地任何业务代码。

## 七、Phase 0 实测后的决策（2026-12-18）

Phase 0 已完成，结论 **调整后 Go**；实测证据详见 `11-phase0-validation.md`。据此对 01–09 与计划做了以下调整并已同步到文档：

| # | 实测发现 | 对方案的调整 | 涉及文档 |
| --- | --- | --- | --- |
| 1 | 阿里云公网出方向仅 ~3.6 Mbps（~0.45 MB/s），入方向 ≥10 Mbps；Mac/NAS 两路 HTTPS 与 SSH 结果一致 | **大文件不走 Hub 代理**：HTTP 分享默认返回 NAS IPv6 直连 URL（`http://[IPv6]:18080/s/...`），`share.hub_proxy_enabled=false`；BT TCP 中转只作兜底，默认 `max_kbps=1024`、`monthly_budget_gb=100`；目录源经 Hub 但 21.8 MB 首次约 48 s、304 后流量小，另支持 IPv6 直连地址 | 01/02/03/05/06/09/11 |
| 2 | IPv6 外部 TCP 入站通过（路由器加临时 nft 规则后 TCPLab 18080/18081 返回 open）；LAN 前缀租期约 2.8 天、NAS DHCPv6 地址会续租变化；旧静态规则已失效；Docker `-p [::]` 为 IPv6-only | `ipv6_direct=true` 默认启用但**有条件**：Phase 1 必须实现路由器按 NAS MAC/DUID 动态 nft set（只放行 6881 tcp/udp + 18080 tcp）+ Agent 周期上报地址与变化刷新；需 LAN IPv4 时双绑定 `0.0.0.0` + `[::]`；未就绪时关闭 `ipv6_direct` 降级；不写死 IPv6 地址 | 01/02/03/05/06/07/09/11 |
| 3 | NAS 实为 x86_64/amd64，Docker 28.5.2 / buildx 0.29.1，0.85 s 构建成功；`/vol1` 可用 395 GB（80% used）、`/vol02` CIFS 5 TB；文档原写 `/volume1/adep` 与部分 arm64 示例 | 数据根统一改为 `/vol1/adep`（可配）；构建示例与目标平台改 `linux/amd64`；保留 btrfs/50 GB 阈值；CIFS 不做默认数据根；长期需扩容或规划冷归档 | 01/02/03/04/06/07/09/11 |
| 4 | 阿里云 available 内存 ~596 MiB、现有 `adep-app` RSS ~347 MiB、根盘可用 9.2 GB（Docker 镜像 7.5 GB 可回收）；80/443 已被 1Panel OpenResty 占用 | 复用现有 `/opt/adep` 的 adep-app 与 OpenResty，**不新增 Caddy/独立 DB**；Hub 扩展控制 RSS 增量（~100 MiB 内）；上线前可清镜像/停空闲 pool 容器或升配；`16881/tcp` 安全组未放行，需控制台添加后才能验收中转 | 01/02/06/07/09/11 |
| 5 | NAS 访问 GitHub raw ~21 KB/s 并超时；jsDelivr 403；常见镜像失败/3 KB/s | Phase 1 上游必须优先支持 `local_file` 或自建/代理镜像，作为 `zh_hans` 主源；官方 raw 保留为可选；验收至少一个可用源 | 01/03/06/07/09/11 |
| 6 | `*.jajabjbj.top` 证书已于 2026-12-17 过期；`adep.top` 2026-12-25 到期；`adepdoc` 仍 301 跳转 | 新增 `box` 子域前修复 1Panel/OpenResty 自动续期并纳入到期监控；Phase 1 上线检查包含证书有效 | 01/06/07/09/11 |
| 7 | Phase 0 测试用的路由器 nft 规则、NAS 监听/容器、阿里云临时文件均已清理，未改路由器 UCI/安全组/证书/生产服务 | 记录「调整后 Go」与 Phase 1 前置动作清单；未完成前置项（16881、证书、动态 IPv6 脚本、可用上游、内存/磁盘检查）作为启动编码前的检查项，不阻塞文档；仍不落地业务代码 | 07/11 |

**更新后的结论**：文档已按 Phase 0 实测统一（v2.1）；**下一步按 `11-phase0-validation.md` §八动作表完成前置项，再进入 Phase 1 编码；当前仍不落地业务代码。**

## 八、Phase 1 前置项落地（2026-12-18 晚）

在用户授权接管阿里云、家里宽带路由器与 NAS 后，完成 Phase 1 编码前的前置项（仅运维/基础设施配置与上游目录镜像，**不改业务代码**；详细证据见 `11-phase0-validation.md` §十）：

| # | 前置项 | 处理结果 | 对计划/文档的影响 |
| --- | --- | --- | --- |
| 1 | 阿里云安全组 `16881/tcp` | 控制台放行后，在阿里云起临时监听 + Mac `nc` 实测连通（来源 `198.51.100.20`），测后清理；当前无生产监听 | 06/07/11 中“16881 未放行/超时”全部改为“已放行并实测端口可达；relay 服务 Phase 1 验收”；保留一键关闭与带宽/风控待确认项 |
| 2 | 上游目录源 | 自建 Gitea 仓库 `a/switch-game-collection`（public，main）：`zh_hans/ZH_Hans_catalog.json`（21,832,563 B，7,387 条，git blob 与上游一致）与 `catalog_diff.json`（163,856 B）；raw 地址可直接作为上游；NAS 整包下载 0.23 s | 06/07/11 中“需准备 local_file/自建镜像”改为“Gitea 镜像已就绪并作为 `zh_hans` 主源”；保留 `local_file` 与多上游；注明当前仅镜像 `zh_hans` |
| 3 | 路由器动态 IPv6 放行 | 安装 `tsb_nas6` named set + 三条仅 WAN→LAN 规则（18080/tcp、6881/tcp、6881/udp）；`/usr/sbin/tsb-nas6-sync` + S99 init + cron 每分钟维护；备份 `/root/firewall.bak-20261218-1720`；外部 TCPLab 实测 18080/6881 open、对照 18081 closed；测后 NAS 临时监听已清理 | 06/07/11 中“动态放行脚本待 Phase 1 提供/实现”改为“已安装并实测 TCP”；Agent 周期上报仍为 Phase 1 1a；标注整机重启/前缀切换/UDP 探测未长期验证，保留 `ipv6_direct=false` 降级开关 |
| 4 | 1Panel 证书续期 | 定位 `website_ssls` id=4 SAN 冗余（`adep.jajabjbj.top` 与 `*.jajabjbj.top` 冲突导致 LE 400）；备份 DB 后修正 id=4 `primary_domain=jajabjbj.top`、`domains=*.jajabjbj.top,*.adep.jajabjbj.top`、公共 DNS（223.5.5.5/119.29.29.29），重启 1panel-core。**18:02 自动续期成功**：`*.jajabjbj.top` 新证书 `notAfter=2027-03-18 09:03:55 UTC`，`adepdoc.jajabjbj.top` 外部验证新证书。另查明 `adep.top` 证书绑定的 AliYun DNS 账号与域名实际 NS（Cloudflare，另一账号）不一致，原 `cf` token 亦不可见该 zone；用户补充 Cloudflare token（`website_dns_accounts` id=3）后**完成重新签发**：`adep.top`/`*.adep.top` `notBefore=2026-12-18 10:34:16 UTC`、`notAfter=2027-03-18 10:34:15 UTC`，`adep.top`、`test.adep.top` 外部验证新序列号 `05CF975B…` | 06/07/11/01/02/03/09 回填续期结果；06 提醒：`adep.jajabjbj.top.conf` 活动配置当前缺失（外部 SNI 落到 `adep.top` 默认站点），服务域名改为 `box.adep.top`（已解析到 Hub、由 `*.adep.top` 覆盖、用 ssl id=3）；`box.jajabjbj.top` 解析到家庭 IPv4 不可用，建议删除；`adep.jajabjbj.top` 已下线（活动 conf 缺失属预期，如需保留须加 301）；备份 `/root/1panel-agent.db.bak-<时间戳>` |
| 5 | Hub 资源检查（已完成 2026-12-18 19:30） | available 656 MiB、根盘可用 9.2 GB、`adep-app` RSS 302 MiB、17 容器（8 个空闲 `adep-pool` 合计约 100 MiB）、旧 `adep` 构建镜像约 7.5 GB 可回收（多为回滚 tag，暂保留）；结论：按「RSS 增量 ≤100 MiB、不新增容器」约束可在现机扩展 | 06/07/11 更新为实测值；阿里云带宽/计费已于 2026-12-18 控制台确认（3 Mbps 按固定带宽、无按流量计费，见 11 §十.6）；仍待：路由器旧 `kf_all` 规则清理 |

**结论**：前置项 5 项全部落地——`16881` 已放行实测、Gitea 上游已就绪、路由器动态 IPv6 放行已安装并外部验证、两张证书均续期至 2027-03-18、Hub 资源检查完成（available 656 MiB / 根盘 9.2 GB / 旧镜像 7.5 GB 可回收）；`box.adep.top` 已解析。文档同步回填；**仍不落地业务代码**，下一步经用户确认后按 `07-roadmap.md` Phase 1 开始编码。

> 说明：本节"仍不落地业务代码"描述的是 2026-12-18 晚的状态。2026-12-19 复查时 1a 平台已实现 A–R 共 18 个单元（见 `12-implementation-progress.md`），业务线 1b 仍为 0 代码；"16881 已放行实测、relay 服务 Phase 1 验收"已被 §九 的决定取代。

## 九、2026-12-19 审查与决策（v3：双线并行 + 清债 + 降级 BT 中转）

在 1a 平台 A–R 单元实现后对全部文档与计划做了四轮追问式审查，发现并处理以下问题：

### 1. 审查发现

| # | 问题 | 证据 | 处理 |
| --- | --- | --- | --- |
| 1 | 优先级失衡：1a 平台 18 单元已实现，1b Service 0 代码；README/HANDOFF 仍写"未落地业务代码" | `12-implementation-progress.md` 状态表；TSB 仓无 `service/` 代码 | 状态改为双线并行：平台线清债 + 业务线 1b 同步推进；文档区分"实现"与"真实环境验证" |
| 2 | 1a 的 `[x]` 带着未验证债：nitro build 沙箱失败、Agent 镜像自 H 后未重建、真实 NAS/Docker 未测、PG 未测、e2e 用假执行器/daemon | 单元证据与 `13-verification-debt.md` | 新增 `13-verification-debt.md` 逐项登记；P0 债在 1b 联调前清零，P1 在 1c 前清零 |
| 3 | 网关密钥注入缺口：Service 层 `SENSITIVE_ENV_RE` 拒绝 secret 类 env；Agent reconciler 头注释写明 `secretRefs` 仅结构校验、未注入，`healthcheck` 仅透传 | `server/domains/services/service.ts`、`packages/agent/src/reconcile/reconciler.ts` | 升为清债 D1/D2；Phase 1a 改用共享密钥，Agent 仅在 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时注入；healthcheck + 容器生命周期（stop/restart/delete）补实现 |
| 4 | 公开分享页静态资源被拦：`isBoxPublicPath` 仅放行 `/healthz`、`/s/*`、`/catalog/*`、`/c/{token}/*`，SPA `/assets/*` 对匿名分享页访问者会被登录拦截 | `server/domains/gateway/box.ts` | 清债 D1b：`/assets/*` 匿名只读放行；网关对公开路由也注入 `X-Adep-Direct-Base` + 短签名 |
| 5 | BT 16881 中转无对等发现机制：标准 tracker/DHT 只通告 Service 的 6881 且看到的是家庭出口 IP，公网 peer 不会连阿里云 16881；固定单端口也隐含只能一个 Service | 协议事实 + 16881 仅临时监听验证 | **降级为实验项、默认关闭**，从默认 compose/1a/1c 移除；IPv4-only 用户接受仅出站做种（无 HTTP 分享兜底、无 BT 入站兜底） |
| 6 | IPv6 直连 URL 不一致：`direct_url` 由谁生成（Service 按 01/03/05 vs Hub 按 09/01）矛盾；Service 无法获知最新 IPv6（04 写 Agent 周期更新 Service 设置，但无该通道） | 04/05/09 互相矛盾；Agent 无写 Service 设置的流 | 定案：Hub 按节点最新 IPv6 动态生成 `direct_url`，并对所有 box 请求注入 `X-Adep-Direct-Base` + 短签名；`page_url` 稳定为 `https://box.adep.top/s/{token}`；直连 18080 用相对链接；接受明文 HTTP 与旧链接失效 |
| 7 | 文档与实现漂移：04 的 `service_instances.status`、`service_ports` 主键、`build_jobs` 字段/状态与 `build_logs` 表、Agent 状态文件、05 列出的未实现接口与流类型、07/10/11 的过期状态描述 | adep 实际 schema 与 routes | 04/05/06/09/10/11 按实际实现改写并显式标注"已实现/计划/实验项"；07 拆为 12（进度）+13（验证债）+07（路线图） |

### 2. 四轮澄清问答

| 轮次 | 主题 | 用户决定 |
| --- | --- | --- |
| 第 1 轮 | 节奏、切片、BT 中转 | **双线并行**（平台线清债 + 业务线 1b）；切片选 **"完整拆分 + 最小 Web M1"**（修正了"端到端单游戏切片"与"完整 1b 顺序"的冲突：业务按 S1–S6 完整拆分，但 Web 只先做最小 M1–M3）；BT 中转 **降级为实验项、默认关闭**，IPv4-only 用户接受限制 |
| 第 2 轮 | 分享直连、网关密钥、清债范围 | 分享：`page_url` 稳定、`direct_url` 由 Hub 动态生成、注入 `X-Adep-Direct-Base` + 短签名、直连 18080 用相对链接、接受明文 HTTP 与旧链接失效；密钥：Phase 1a 共享 secret（Hub `BOX_GATEWAY_SECRET` = Agent `ADEP_GATEWAY_SECRET`，env 或 secret 文件，缺失 fail loud），Agent 仅在 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时注入，Phase 2 再做按 Service 生成/轮换；清债：P0（D1/D1b/D2/D3/D9）在 1b 联调前清零，P1（构建与全量门禁 D4、D6/D10/D11）在 1c 前清零，PG 契约按 ADR-0038 豁免 |
| 第 3 轮 | NAS 构建依赖、源码落点 | NAS 构建依赖先实测 apt/pip/npm 镜像与 libtorrent 再定 Dockerfile，失败回退预构建基础镜像（D9）；TorrentSeedBox 源码落独立 TSB 仓 `service/`，构建上下文由 adep CLI/脚本打包 tar 提交 Hub 构建 API；adep 仓只放平台扩展 |
| 第 4 轮 | 文档落点与拆分 | 直接改 TSB 仓文档；拆分超长 `07-roadmap.md`，新增 `12-implementation-progress.md`（1a 逐单元证据 + 状态表）与 `13-verification-debt.md`（验证债台账）；不改业务代码前先完成文档一致化 |

### 3. 最终决策（2026-12-19）

| 维度 | 决策 |
| --- | --- |
| 节奏 | 双线并行：平台线清债 + 业务线 1b（S1–S6）同时推进 |
| 1b 切片 | 完整拆分（S1–S6）+ 最小 Web（M1–M3） |
| BT 中转 | 降级为实验项、默认关闭；从默认 compose/1a/1c 移除；仅保留默认关闭的实验开关；IPv4-only 用户接受仅出站做种 |
| HTTP 分享 | 分享页稳定走 `https://box.adep.top/s/{token}`；`direct_url` 由 Hub 按节点最新 IPv6 动态生成；所有 box 请求注入 `X-Adep-Direct-Base` + 短签名（公开路由不注入身份头）；直连 18080 用相对链接；接受明文 HTTP 与旧直连链接失效 |
| 网关密钥 | Phase 1a 共享密钥 `BOX_GATEWAY_SECRET` = `ADEP_GATEWAY_SECRET`（env 或 secret 文件，缺失 fail loud）；Agent 仅在 `secretRefs` 含 `ADEP_GATEWAY_SECRET` 时注入；Phase 2 再按 Service 生成/轮换 |
| 清债范围 | P0：D1（密钥注入+签名链路）、D1b（公开分享页资源/`/assets/*`）、D2（healthcheck + stop/restart/delete）、D3（真实 NAS 冒烟 + Agent 镜像重建）、D9（NAS 构建依赖实测）——1b 联调前清零；P1：D4（nitro build/全量 test/覆盖率）、D6、D10、D11——1c 前清零；D5（PG 契约）按 ADR-0038 豁免 |
| 源码落点 | 独立 TSB 仓 `service/`；构建上下文由 adep CLI/脚本打包 tar 到 Hub build API；adep 仓只放平台扩展 |
| 文档落点 | 直接改 TSB 仓；新增 `12-implementation-progress.md` 与 `13-verification-debt.md` |

### 4. 本轮文档修改清单

| 文档 | 修改内容 |
| --- | --- |
| `README.md` | 状态升 v3；文档索引加入 12/13；基线表更新鉴权/分享/BT/构建/源码目录/节奏 |
| `HANDOFF.md` | 更新状态行；新增 §二点五 审查决策（v3）；重写 §五 下一步（平台线 D1/D1b/D2/D3/D9 → P1；业务线 S1–S6/M1–M3）；§六 补充风险与约束 |
| `docs/01-requirements.md` | 更新背景/场景/P0 鉴权/直连注入/BT 连通/HTTP 分享/P2/非目标/约束；新增"2026-12-19 审查新增决策（v3）" |
| `docs/02-tech-stack.md` | 更新公网入口/鉴权/运行与交付（Hub/Agent/Service 源码与镜像）/设计约束 |
| `docs/03-architecture.md` | 更新总体形态与图、网关注入流程（共享密钥、`X-Adep-Direct-Base`、`/assets/*`）、分享流程、BT 流程（中转降级实验项）、风险表 |
| `docs/04-data-model.md` | 按实际 schema 对齐 `services`/`service_releases`/`service_instances`/`service_ports`/`build_jobs`/`build_logs`；密钥改为 Phase 1a 共享方案；移除 `publish.public_ipv6_base_url`；对齐 Agent 状态文件 |
| `docs/05-api-design.md` | Hub API 分列已实现/计划/实验项（构建接口改为项目级实际路径）；网关公开路由加入 `/assets/*` 与直连基地址注入；新增直连基地址短签名规范；隧道流类型标注状态；分享与发布接口按动态 `direct_url` 改写；中转配置标实验项 |
| `docs/06-deployment.md` | 基线表与 compose 更新（移除 16881 默认监听、加入 `BOX_GATEWAY_SECRET`/`ADEP_GATEWAY_SECRET` secret、公开路由 `/assets/*`、IPv4-only 限制、镜像重建、D9 构建依赖）；IPv6/BT 章节与网络表、安全设计同步 |
| `docs/07-roadmap.md` | 重写为 v3：Phase 0、Phase 1 双线（1a A–S 表含实现/验证/债列 + P0/P1 清债；1b S1–S6 + M1–M3；1c 十条重写，移除 16881，加入 D1/D1b/D10 与 IPv4-only 限制）、Phase 2/3 更新（含中转对等发现评估） |
| `docs/09-adep-platform-extension-design.md` | 同步 BT 中转实验项、共享密钥、公开路由与直连注入、构建流程实际字段/状态/`build_logs`、数据模型、代码落点、Phase 1/2 范围与风险表 |
| `docs/10-review-and-decisions.md` | 新增本节 §九；修正 §四 中 Caddy 的历史表述 |
| `docs/11-phase0-validation.md` | 修正 Agent IPv6 上报状态、16881 实验项与"仍不落地业务代码"的时点说明 |
| `docs/12-implementation-progress.md`（新增） | 1a A–R 逐单元证据迁移与状态表（实现/真实环境验证两列） |
| `docs/13-verification-debt.md`（新增） | 验证债台账：P0/P1 债务、豁免项、维护规则 |
## 十、2026-12-19 后续执行决策（用户授权按推荐方案）

用户于 2026-12-19 要求「待决策事项按推荐方案直接决策」。落地如下：

| 事项 | 决策 | 依据与影响 |
| --- | --- | --- |
| D3 Agent 容器内构建引擎 | **Phase 1 保留 classic builder**（`DOCKER_BUILDKIT=0 docker build` → Docker API `/build`）；**不将宿主机 `docker.sock` 挂入 Agent**，保持 `docker-socket-proxy` 安全边界；Agent 容器内 buildx 与支持 HTTP/2 gRPC 的代理留 Phase 2 评估 | classic builder 已实测可完整构建 TSB 镜像（r2–r4，含 libtorrent）；buildx 已在 NAS 主机 D9 验证；`07-roadmap` 1c 第 2 条措辞同步为「Agent 本地构建成功（Phase 1 classic builder）」；D3 债项归 done |
| `p1-d3-smoke` 测试项目与残留 | **删除** `p1-d3-smoke` 项目及其离线节点（`adep projects delete p1-d3-smoke --yes`，`projects info` 返回 `PROJECT_NOT_FOUND`）；清理 NAS 旧 Agent 状态备份 `/opt/adep/agent/state.smoke-bak-20261219-050602.json` | 仅 D3 冒烟测试数据，生产 Service 已归属 `torrentseedbox` 项目 |
| M1 最小页面单游戏输入 | S2 目录聚合落地前，最小页面 `/` 采用**磁力链接直接输入**（`POST /api/tasks` 已预留 `game_id` 路径，S2 落地后页面切到目录选择）；M1 不含分享密码/限速/多上游/完整 SPA | 保证 M1 单游戏端到端闭环不依赖目录源；分享密码接口当前明确返回 400 `TSB_SHARE_PASSWORD_UNSUPPORTED` |
| 外部 IPv6 直连复测 | 本机 Mac 无公网 IPv6 源地址（仅 Tailscale ULA/link-local）、Hub 无 IPv6 出网，路由器 SSH 需密码；不在本次尝试改路由器防火墙，登记 **D10/D12** 待在具备公网 IPv6 源的环境补测 | NAS 本机访问自身全局 IPv6 与 `[::1]:18080` 均 200；服务端仅证明到监听/直连基地址生成，未从公网 IPv6 客户端完成 `curl -r` |

## 十一、2026-12-19 S6 落地与平台网关 WS 修复

| 事项 | 决策 / 实现 | 证据 |
| --- | --- | --- |
| S6 前端技术栈与交付形态 | Vue 3 + Vite + Naive UI（乐色暗色主题、响应式），源码 `service/web/`，六页面（目录/任务/分享/上游源/目录发布/设置）+ WebSocket 实时；构建产物由 Service `/assets/*` 托管（长缓存 immutable），SPA 路由由 Service 返回 index；保留 `/s/{token}` 独立分享页 | 单测 66 passed；Playwright 全页面交互/移动端 390px/console error 0；见 12 S6 |
| 设置与实时后端 | 新增 `/api/settings`（可热生效设置校验读写，全局限速经 libtorrent `apply_settings(dict)` 热应用；磁盘阈值 507、活跃下载上限 409、分享默认有效期/全局下载限速）；新增 `/api/ws`（网关签名鉴权，1s snapshot：system/tasks/catalog） | 真机 WS 3 帧间隔 0.03/1.0/1.0s；设置热更新 `/api/system/stats` 回显；单测 `test_settings_ws_spa.py` |
| 平台缺陷：box 网关 WS 404 | 定位：box 网关对 WS 升级放行返回 `undefined` 后，项目子域 `createGatewayRequestHandler` 把 `box` 当作项目 slug 返回 `APP_NOT_FOUND`；修复 adep `server/domains/gateway/handle.ts`：`isBoxHost` 命中时 `return null`（跳过项目子域分流），补 routing 单测；commit `336916a9` 推送 Gitea main，由 CI 构建部署生产 Hub | routing 7 passed + lint 0；Hub `/api/v1/health` commit=`336916a9…`；真机 `wss://box.adep.top/api/ws` accepted |
| 容器 WebSocket 库缺失 | Hub 放行后 Agent 上游 1011；Service 日志 `No supported WebSocket library detected` → `requirements.txt`/`pyproject.toml` 加 `websockets==17.4`，重建 `r8` 部署 | 容器日志 WebSocket accepted；真机 3 帧快照；`r8` running |
| 发布令牌 UI 掩码 | 发布页避免明文展示访问令牌，显示前 4 后 4 掩码 + 复制按钮；访问日志脱敏继续生效 | Playwright 检查 `••••••••`；容器日志 `NO_TOKEN_LEAK` |

## 十二、2026-12-19 S5 分享增强（访问密码/单分享限速/静态资源 HEAD）与 D14 进展

| 事项 | 决策 / 实现 | 证据 |
| --- | --- | --- |
| 分享访问密码方案 | PBKDF2-HMAC-SHA256（120k 迭代、16B 随机盐）存 `share_links.password_hash`，明文不入库/日志；未验证 `GET /s/{token}` 仅返回独立验证页（`render_share_password_form`，不泄露标题/文件/链接，不依赖 `/assets/*`）；`POST /s/{token}/verify` 接受 form 或 JSON，错误 401（HTML 错误提示 / `TSB_SHARE_PASSWORD_INVALID`），成功 303 回分享页并种每分享独立 Cookie `tsb_s_<sha256(token)[:16]>`，值 `HMAC(ADEP_GATEWAY_SECRET, "share-auth:v1:"+token+":"+password_hash)`（与令牌及密码 hash 绑定），`HttpOnly; Path=/s/{token}; SameSite=lax; Max-Age=7d`，https/`X-Forwarded-Proto: https` 加 `Secure`；未验证下载/HEAD 401 `TSB_SHARE_PASSWORD_REQUIRED` | 单测 68 passed；真机 r9 经 `box.adep.top` 与直连 `[::1]:18080` 验证 gate→错误 401→正确 303+Cookie→页面/206→完整下载；Playwright 匿名流程通过；日志无口令/令牌；见 12「S5 增强」 |
| 单分享下载限速 | 迁移 `003_share_limits.sql` 增加 `share_links.download_limit`（字节/秒，0 跟随全局）；有效限速规则：全局与单分享均 0 不限、仅一个非零用该值、均非零取较小值；下载流按 `DownloadPlan.download_limit` 线性节流 | 真机 1 MiB 文件 `download_limit=262144` 直连下载 4.044s；再设全局 1048576 后仍 4.023s（取小生效）；列表 `download_count/traffic_bytes` 统计正确；单测覆盖合成规则与校验 |
| `/assets/*` HEAD | 复用静态资源解析与 MIME/长缓存头，HEAD 仅返回 `Content-Length` 无响应体；路径穿越/缺失仍 404 | 真机匿名 `HEAD /assets/index-Bz0z_fvd.js` 200 `Content-Length: 740111`；单测断言 HEAD 200 空体与缺失 404 |
| 真实浏览器 OAuth 登录回跳（D14 剩余） | 匿名访问 `https://box.adep.top/` 已确认 302 到 `https://adep.top/login?callbackURL=https://box.adep.top/`，登录页（微信/账户密码/邮箱/Passkey）渲染正常、无 page error；本地无交互登录凭据（CLI 凭据仅 encodedToken Bearer），真实登录回跳留给人工完成；D14 标 `in_progress` | Playwright 匿名跳转验证；见 12「S5 增强」未验证项与 13 D14 |

## 十三、2026-12-19 S4 真实种子端到端与 libtorrent 2.1 适配修复（r10–r12）

| 事项 | 决策 / 实现 | 证据 |
| --- | --- | --- |
| libtorrent 2.1 元数据文件列表 API 适配 | 真实多文件种子暴露 `torrent_file().files()` 在 2.1 为索引式 API；`LibtorrentEngine._files_locked` 优先 `num_files/file_path/file_size/file_flags` 并按 `file_storage.flag_pad_file` 跳过 pad 文件，保留旧 API 回退；新增 `tests/test_engine.py` | 真机 `D12 Real Sample` 返回 2 个文件（payload 2,097,152 B、readme 140 B）且无 `.pad`；单测 72 passed |
| fastresume 落盘与元数据持久化 | `write_resume_data(handle)` 在 2.1 不合法 → 改异步 `save_resume_data(save_info_dict)` + `pop_alerts` 匹配 `save_resume_data_alert`（按 v1 info hash 校验）→ `write_resume_data_buf(params)` 原子写 `state/<btih>.fastresume`；用 `save_info_dict` 确保 resume 含 `info` 字典；首次/再次进入 `seeding` 保存 + `close()` 保存 | 真机 fastresume 7,057 B/48 键含 `info`；重启 Hub Service 后无 peer 1.33s 由 `fetching_metadata` 恢复为 `seeding`、文件列表与 2,097,292 B 数据完整；单测覆盖成功/失败告警 |
| D12 真实小种子测试方法 | 无公网 peer 环境下，**仅测试期间**在 TSB 容器内临时运行最小 HTTP tracker(16969) 与独立 libtorrent seeder(16882)，构造 `D12 Real Sample`（2 文件 2,097,292 B，32 KiB piece）经磁力 tracker 发现完成真实下载→做种；验证后删除容器内脚本/数据/状态并清理任务，不留生产残留 | 0.18s 完成并 `seeding`；tracker 日志 started/completed；seeder 上传 ≈2.1 MB；分享匿名页/直连 Range 206/完整 2 MiB SHA-256 `c1b153e6…` 一致；`download_count=3 traffic_bytes=2,097,356`；见 12「S4 真实种子端到端」 |
| D13 调度周期验证方法 | 不等待 12h 墙钟：源设 `sync_interval_hours=1` 后于容器 SQLite 回拨 `last_synced_at` 模拟到期，验证真实 60s 调度 tick 自动同步与自动发布无内容变化时不重写（ETag/published_at 稳定）；随后恢复源间隔 null | 观察 12.9s 自动同步：`last_synced_at` 前进、`last_status=ok`、`count=7387`、源 ETag 与发布 ETag 均未变；见 12「D13 定时同步调度」 |
| 剩余边界 | 公网 IPv6 外部客户端直连（Mac 无公网 IPv6 源、Hub 无 IPv6 出网；仅 NAS `[::1]:18080` 与 Hub 路径验证）与真实 TorrentShopNX 客户端拉取仍待外部环境/人工完成；`max_active_seeds` 强制已在 §十四 r13 完成，导入已有数据做种已在 §十五 r14 完成 | 13 D12/D13/D10 维持 `in_progress`；不阻塞其余交付 |

## 十四、2026-12-19 S4 做种并发上限与 D11 最小 CLI（r13）

| 事项 | 决策 / 实现 | 证据 |
| --- | --- | --- |
| S4 `bt.max_active_seeds` 强制 | `tasks` 迁移 `004_seed_queue` 增加 `auto_paused`；`TaskService` 按加入顺序保留较早做种任务，超出上限自动暂停较新任务并标记 `auto_paused=1`，暂停/删除/恢复/上限调整与启动恢复时按槽位自动恢复排队任务；手工恢复已完成任务且槽位满返回 409 `TSB_MAX_ACTIVE_SEEDS`；`SettingsService` 修改该项立即热重排；任务视图返回 `auto_paused`，前端显示「等待做种槽位」 | 单测 **73 passed**；生产 `r13`（`sha256:e1fe78b7…`，rev33 / desiredRevision34）真机双种子实测：上限 1 时较新任务自动暂停、手工恢复 409、调高到 2 自动恢复、调低到 1 再次暂停、删除活跃任务自动接替；`max_active_seeds` 恢复 0、任务/分享与 NAS data/state 清空；见 12「S4 做种并发上限」 |
| D11 最小 CLI | adep 提交 `86ac8548`（已推 Gitea main）：`adep services list/status/deploy/logs`；`deploy --image` 克隆最新 Release 其余配置声明新镜像并部署，`--wait` 轮询 `running`（失败/超时非零退出），`logs` 支持 `--tail`/`--after-seq`；控制台面板后置 Phase 2（07 Phase 2 第 9 项） | 单测 23 passed + typecheck/oxlint/validate:docs/validate:arch 通过；真机生产只读与 `deploy --wait` 11.4s、`--image --wait` 1.04s 达 `running`；见 12「D11 最小 CLI」 |

## 十五、2026-12-19 S4 导入已有数据做种（r14）

| 事项 | 决策 / 实现 | 证据 |
| --- | --- | --- |
| 导入已有数据做种 | `POST /api/tasks/import` `{path, magnet? \| game_id?, title?, seed_mode?}`：`path` 为相对数据根且须位于 `data/` 下的非空目录；未给 `magnet`/`game_id` 时按目录名（40 hex / 32 base32 infohash）推断 btih 并匹配目录库 `games.btih` 取 magnet/标题/topic（无匹配用最小 btih magnet）；`seed_mode=false`（默认）先全量校验本地数据，`seed_mode=true` 通过 libtorrent `torrent_flags.seed_mode` 跳过校验直接做种；导入目录即任务 `save_path`（不移动/复制数据），`notes=import:<path>[ (seed_mode)]`；重复 btih 返回已有任务 `duplicate:true`；继承磁盘阈值 507 与活跃下载上限 409；`libtorrent` 引擎 `add(seed_mode=...)`；`TasksView.vue` 增「导入已有数据」弹窗与「导入」标签 | 单测 **77 passed**（新增导入 3 个端到端测试 + engine seed_mode flag 测试）；生产 `r14`（`sha256:421e4c8f…`，rev35 / desiredRevision36）真机三场景（显式磁力校验 / `seed_mode` / 目录名 infohash 匹配目录库）均 `seeding`，分享完整 200、Range 206、SHA-256 与原数据一致；测试后任务/分享清空、`data/`/`state/`/`tmp` 无残留、`games` 7,387 行恢复；见 12「S4 导入已有数据做种」 |

## 十六、2026-12-19 D4 构建与全量门禁收口、1c 第 10 条安全抽查

| 事项 | 决策 / 结果 | 证据 |
| --- | --- | --- |
| D4 构建跑通与沙箱差异 | 按「在可复现环境跑通 build 并说明沙箱差异」执行：`NODE_OPTIONS="--require=/tmp/adep-cp-parent-fix.cjs" pnpm run build` 退出 0；根因仅是本机沙箱 fs 代理下 nitro 静态拷贝的嵌套 `fs.promises.cp` 不自动创建父目录，仓库外 preload 预建父目录即可（未入库、不改仓库脚本/代码；普通文件系统无需该 preload）。产出 Client 24.22 MB / Nitro 14.65 MB，`.output/app/main.js` 11.75 MB（11,749,659 B），`.output/.build-stamp` 已写（source-hash `6e0b5b41…`，built 2026-12-19T04:48:12Z） | `/tmp/adep-build-final.log`；12「D4 构建与全量门禁」 |
| D4 静态门与全量测试/覆盖率 | typecheck 0 错误；改动/新增 18 个 TS 文件 `oxlint --deny-warnings` 0 警告 0 错误；`prettier --check` 改动文件全过；`validate:docs` 0 错误；`validate:arch` 23 门 0 违规；`audit:gate` PASS；`test:contracts` 通过。前台全量 `vitest run --coverage`（full8，maxWorkers=4）：1141 passed / 1 failed / 2 skipped 文件，测试 16056 passed / 4 failed / 15 skipped，覆盖率汇总 94.55 / 86.98 / 96.65 / 95.98（逐文件阈值 80/75/80/80）；本次补齐文件 `container-imports.ts` 96.96/94.35/100/99、`dispatcher.ts` 95.97/82.3/96.29/97.41、`box-gateway.ts` 88.47/78.1/87.23/91.16、`dev-port.ts` 100/100/100/100、`runtime-check.ts` 87.23/79.13/82.6/89.95 均达标 | 12「D4 构建与全量门禁」；13 D4 行；日志 `/tmp/adep-test-full8.log` 等 |
| 既有/环境失败定性（非本改动） | (a) full8 唯一失败为 `server/domains/appexport/__tests__/integration.test.ts` 4 例 1s 轮询超时（宿主机高负载；干净 HEAD `a703431d` 的临时 worktree 同样 4 failed/2 passed 复现；full6 中该文件 6 passed/7377ms），并因此仅 `publish.ts`/`service.ts` 两条覆盖率报错（full6 通过时无此错误）；(b) 后台长跑 full4–6 沙箱 broker 偶发 ECONNREFUSED 误伤 `dialect-boundary`/`app-bridge-registration-contract`/`repo.test.ts`/`runtime-check.test.ts`，各自单独运行均通过，前台 full7/full8 无 broker 错误；(c) `packages/cli/.../sync.test.ts --watch` 80ms 断言在 full5/full7 偶发时序抖动，复跑通过。均与本改动无关，已按规则登记于 13 D4 | 12「D4」；13 D4 |
| D4 复发修复与全量复跑（full10） | `integration.test.ts` 的 `waitTerminal` 改为墙钟 10s 截止；full10（带仓库外 preload）1142 passed / 2 skipped 文件、16060 passed / 15 skipped 测试，覆盖率 94.56/87/96.65/95.99，退出 0；full9（无 preload）26 例 `fs.cp` 沙箱 broker 失败为环境性；已推 Gitea main（`a703431d..7c7f320f`）并由 CI 部署生产 Hub（`/api/v1/health` commit `7c7f320f`） | `/tmp/adep-test-full10.log`；12「D4」 |
| 1c 第 10 条安全抽查 | 只读抽查生产 r15（NAS `wyq@100.64.0.10`、Hub `root@203.0.113.10`、路由器 `-p 2233 root@192.168.1.1`）：Service 容器 `user=10001:10001`、`privileged=false`、`network=adep-net`、`ipc=private`、`readOnlyRootfs=true`、`capDrop=["ALL"]`、`capAdd=null`、`securityOpt=["no-new-privileges:true"]`、`devices=null`，端口仅 `[::]:6881` tcp/udp 与 `[::]:18080`(8080)，唯一挂载 `/vol1/adep/volumes/torrentseedbox-data → /var/lib/torrentseedbox` RW；Agent `agent-adep-agent-1` user=adep、非 privileged、`readOnlyRootfs=true`、capDrop ALL、no-new-privileges，挂载 `/proc/1/net` 只读 + `agent_token`/`gateway_secret` 只读 + `/vol1/adep → /adep` RW，**未挂 `docker.sock`**；`agent-docker-proxy-1`（镜像默认 root）非 privileged、capDrop ALL、no-new-privileges，仅 `/var/run/docker.sock` 只读；宿主机监听 `*:6881` tcp/udp、`*:18080` tcp；路由器 input/forward policy drop，仅 `@tsb_nas6` 放行 18080/tcp、6881/tcp、6881/udp；密钥/令牌零泄露（只计数不打印值）：Hub `adep-app` 日志 0、Hub `adep_app-data` 0、TSB 日志 0、Agent 日志 0、Agent/Service token 日志 0、TSB SQLite `config/app.db` 0；仓库 secret 形状仅 `service/README.md:87` 的 `dev-secret-0123456789` 与 `service/tests/test_config.py` 的 `secret-value-123456` 占位假值。观察记录：阿里云 Hub `adep-app`（非 NAS Agent）`privileged=false`、`readOnlyRootfs=false`、`capDrop=null` 且挂载宿主机 `/var/run/docker.sock` RW，属既有 Hub 部署事实，不属 Agent 未挂 `docker.sock` 范畴 | 12「1c 第 10 条安全抽查」 |
| 生产 Service 状态与 README 对齐 | `bun packages/cli/src/index.ts services status torrentseedbox -p torrentseedbox --json`：`running`，desiredRevision=41，currentRelease/latestRelease rev40 `adep/torrentseedbox:r15`，ports `http`(8080 hub_http)、`direct`(8080 ipv6_direct/18080)、`bt-tcp`(6881/tcp ipv6_direct)、`bt-udp`(6881/udp ipv6_direct)，volume `torrentseedbox-data → /var/lib/torrentseedbox`，`secretRefs=["ADEP_GATEWAY_SECRET"]`，healthcheck `/healthz` 5s，placement `arch=amd64`。此前快照 rev38/r14 系 r15 发布前的旧状态；`service/README.md` 第 3 行的 r15/rev40 与当前一致，已同步其余旧的 rev33/desired34、r12/r14 与单测计数表述 | CLI 输出；`service/README.md`、`README.md`、`HANDOFF.md` 同步 |
| 1c 第 10 条安全抽查 r19 复测与资源基线 | r19 容器与 r15 抽查一致（user 10001:10001、非 privileged、readOnlyRootfs、capDrop ALL、no-new-privileges、adep-net/ipc=private、单卷 RW、端口仅 `[::]` 6881 tcp/udp 与 8080→18080、宿主监听 tcp/udp 6881 与 tcp 18080）；密钥/令牌只计数：TSB/Agent 日志 0、TSB SQLite 0、Hub 日志 0、Hub app-data 0；仓库 secret 形状仍仅 `service/README.md:87` 与 `tests/test_config.py` 占位；路由器规则不变。资源基线：Hub `adep-app` mem 162.2 MiB（Phase 0 基线 RSS ~302 MiB、预算增量 ≤100 MiB）、根盘剩余 9.4G（基线 ~9.2 GB）、`adep_app-data` 1.4G；NAS TSB mem 59.43 MiB、数据卷 3.3G、`/vol1` 剩余 388G | 12「1c 第 10 条安全抽查 r19 复测」「1c 十条验收逐条对照表」 |
| 1c 十条验收逐条对照（2026-12-19） | 10 条中第 1/2/3/5/10 通过（第 1 条证书有效期已复核至 2027-03-18），第 4（真实 OAuth 登录回跳 D14）、6（公网 IPv6 外部直连与 IPv6 变化 D12/D10）、7（真实 TorrentShopNX 客户端 D13）、8（UDP 6881 外部实测）部分通过，第 9 条部分通过（断 Hub/停 Agent 已演练，IPv6 变化待验 D10） | 12「1c 十条验收逐条对照表」 |
| 1c 第 9 条演练（停 Agent / 停 Hub，2026-12-19） | 停 Agent 12s：TSB 容器 StartedAt 不变（06:07:09Z）、任务 30 下载 +3.3 MB，`box` 网关 503 而公网 IPv6 直连 18080 仍 200；启动 Agent 后隧道重连、对账 `revision 49, actions 1, failed 0`、`box` 200。停 Hub（06:40:47Z–06:41:21Z）：TSB 容器仍运行、任务 30 下载 +4.88 MB、直连 18080 200；Hub 重启后 `/api/v1/health` commit `7c7f320f`、Agent 自动重连对账 `failed 0`、`box` 200。剩余：NAS IPv6 前缀变化后上报/事件/直连刷新待验（D10） | 12「1c 第 9 条演练」；07 §1c 第 9 条 |
