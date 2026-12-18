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
| `docs/02-tech-stack.md` | 重写为分层技术栈：adep Hub、Agent（Docker 容器 + buildx + socket-proxy）、Service（Python + libtorrent + Vue 3）、Caddy；移除旧单机部署结论 |
| `docs/03-architecture.md` | 重写总体架构图与模块；新增构建流程、统一鉴权、流式网关、IPv6 直连、BT TCP 中转、节点自治；保留并更新多上游聚合、目录发布、任务状态机、分享流程；更新存储布局与风险表 |
| `docs/04-data-model.md` | 拆分为 Hub 数据表（nodes/services/releases/instances/ports/events/volumes/build_jobs）与 Service SQLite 表；移除 Service 管理员账号设置；新增发布地址与网关签名配置；更新节点本地状态布局 |
| `docs/05-api-design.md` | 重写为三层接口：Hub 管理 API、Agent 隧道协议（流类型/控制帧）、Service API；新增网关签名头规范、Hub 路由与公开路径；移除 `/api/auth/login`；新增中转流量控制说明 |
| `docs/06-deployment.md` | 重写部署基线：阿里云 Hub Compose + Caddy + 16881 端口、NAS Agent Compose + socket-proxy、IPv6 配置、中转限速/预算、上游镜像源、统一登录与 Service 签名、安全设计、备份；旧 Mac mini 单机方案标为作废 |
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

## 六、结论

文档体系已统一为可执行的 v2 方案；**下一步唯一动作是按 `11-phase0-validation.md` 完成实测并回填结果**，通过后再进入 Phase 1 编码。当前仍不落地任何业务代码。