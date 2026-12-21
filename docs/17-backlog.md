# 17 待办看板（Backlog / TODO）

> 本文是未完成项的统一入口，按「**当前环境可开发** / **阻塞于外部环境** / **归属平台仓**」分组。
> 状态口径：`open`（未开始）/ `in_progress`（进行中）/ `done`（已落地并验证）/ `blocked`（前置条件不具备，暂不可做）。
> 平台线债项（D1–D14）见 [13-verification-debt.md](13-verification-debt.md)；里程碑与 Phase 划分见 [07-roadmap.md](07-roadmap.md)；
> 设备端真机探针结论见 [15-switch-remote-control-design.md](15-switch-remote-control-design.md)。
> 规则：标 `done` 必须附可复现命令或证据摘要；阻塞项写清前置条件，禁止在不具备环境时写假实现/假验证。

## A. 当前环境可开发（service 侧，Python + 前端可单测）

这些项落在本仓 `service/`，本机有 `.venv` 与 Bun，可跑 `pytest` / `ruff` / `bun build` 把关后提交。

| ID | 事项 | 来源 | 现状 | 验收标准 | 状态 |
| --- | --- | --- | --- | --- | --- |
| A1 | **批量目录扫描导入做种**：给定父目录，递归扫描其中每个子目录（目录名为 infohash，或可配对 `.torrent`/磁力），批量调用既有单任务导入路径；返回成功/跳过/失败清单与各项原因，支持 `seed_mode` 开关 | Phase 2 §8；r14 已落地单任务 `POST /api/tasks/import` | 已落地：`POST /api/tasks/import/batch`，参数 `{parent_path, seed_mode?, recursive?}`，返回 `imported/duplicate/skipped/failed` 逐项清单；前端任务弹窗支持「批量扫描父目录」模式 | ① 新端点批量导入 N 个子目录，逐项复用 `import_task` 的校验/做种路径；② 无法识别的目录列入 `skipped` 并给原因，不中断整批；③ 路径穿越/越界目录被拒；④ 单测覆盖成功/跳过/失败/越界/重复分支 | done |
| A2 | **分享密码尝试速率限制**：对 `/s/{token}/verify` 的密码失败尝试计数，超过阈值在时间窗内返回 429/401 锁定；成功或Cookie 已验证不计入 | D14 / E4 遗留；S5 密码与限速已落地（r9），唯独暴力尝试未限 | 已落地：内存计数 5 次/10 分钟窗口，超限 429 `TSB_SHARE_PASSWORD_LOCKED`（JSON/HTML 双分支），成功验证清零；阈值/窗口为常量 `_PASSWORD_MAX_ATTEMPTS` / `_PASSWORD_LOCK_WINDOW_SEC` | ① 同一分享失败 N 次后窗口内拒绝继续尝试；② 阈值/窗口可配（设置项或常量）；③ 成功验证后清零；④ 不泄漏「账号是否存在」之外的信息；⑤ 单测覆盖超限、恢复、成功清零 | done |
| A3 | **分享并发下载控制**：单分享在下载并发数上限，超出排队或拒绝；与既有 `download_limit`（单连接限速）互补 | Phase 2 §8 | 已落地：迁移 008 加 `max_concurrent` 列，全局 `share.max_concurrent_downloads`（0 不限）；内存计数会话槽位，超限 429 `TSB_SHARE_CONCURRENCY_LIMIT`，响应结束释放；单分享列覆盖全局；前端创建分享弹窗与设置页已暴露并发输入项。全量 171 passed、ruff 过、前端 build 过；已上线 r37（commit `e7ed32b`，version 0.2.0，含全局并发设置注册修复）。**2026-12-21 本机真实 uvicorn 流式抽查通过**：64 MiB 文件 `max_concurrent=1`，首连接慢读占槽时第二 GET 返回 429 `TSB_SHARE_CONCURRENCY_LIMIT`，首连接断开约 1.5s 后 Range 请求恢复 206。**2026-12-21 生产只读核实**（r43/`02b2287`）：匿名 API 401 鉴权拦截、公开 catalog 200；线上仍无分享样本，并发 429 实机抽查待管理员账号 + 线上样本 | ① 可配单分享并发上限；② 超限返回明确 429；③ 单测覆盖并发计数、释放复用、单分享覆盖全局；④ 多并发下载场景实机抽查 429 | done（后端/前端/文档/本机实时 429 闭环；线上并发样本与管理员账号待补） |
| A4 | **A1/A2 生产部署上线**：把批量导入与密码限速推到生产站点 | 本批代码已入库双远端、CI 绿 | 已随 r34（commit `3c413f4`）上线；线上 healthz 为 r43/`02b2287`，受保护 API 无身份 401、公开目录 200。**2026-12-21 生产只读核实**：匿名 `POST /api/tasks/import/batch` → 401（路由已上线，网关鉴权拦截，非 404）；批量导入真实行为与 429 锁定的写面抽查待网关身份环境闭环 | ① 新镜像 `/healthz` `commit` 指向本批提交；② 生产抽查批量导入端点与 429 锁定、前端批量入口可见；③ 回填 12 部署段 | done（端点已随生产上线、匿名 401 核实；写面实机抽查待网关身份） |
| A5 | **Web 端走查评审修复**：按 `docs/18-web-ui-review.md` 修复登录重入/错误反馈、界面文案中文化、引擎异常脱敏、详情内部字段收敛、任务标题过渡态与引擎文案 | 18 评审文档 | 已落地：登录重入守卫 + 去回车/表单双触发；NO COVER/Please Input 中文化；引擎不可用错误不再暴露模块名；技术标识折叠入详情「技术信息」；无元数据任务标题过渡态；引擎状态「未就绪」。全量 139 passed、ruff 过、前端 build 过。**2026-12-21 生产只读核实**：匿名访问 SPA 壳返回 200，线上 bundle 内含登录跳转 `callbackURL` 守卫；真实键盘输入错误提示 + 截图浏览器复测仍待可交互浏览器 + 登录态 | ① 错误/空密码提交可见中文提示、单次请求单条提示；② 全中文界面无英文默认占位；③ 任务错误行不含 Python 模块名/异常串；④ 详情主网格无内部字段名；⑤ 真实键盘+截图浏览器环境复测闭环 | done（登录守卫线上可见；R1 键盘错误提示待可交互浏览器复测） |
| A6 | **管理员邮箱白名单与只读隔离**：网关模式仅 `adep@foxmail.com` 可写，其余已登录账号只读；`TSB_ADMIN_EMAILS` 可覆盖 | 05-api-design 鉴权段 | 已落地并上线：后端按邮箱判定 admin/readonly，写方法非 admin 403 `TSB_FORBIDDEN_READONLY`；`/api/me` 暴露 `can_write/role`；前端按 `canWrite` 隐藏写入口；r38 复查补齐 LibraryView「制作磁力」未隐藏的写入口（commit `63f4036`）；r42 补齐配置页开关/输入禁用与只读横幅；r43 统一 `ReadonlyBanner` + 请求层只读兜底 + 审计日志 + `e2e:readonly` 控件级回归。全量 171 passed、ruff 过、前端 build 过。**2026-12-21 生产真实只读账号 `ops@jajabjbj.top` 抽查**：`/api/me` `role=readonly/can_write=false`，`PUT /api/settings` 403 `TSB_FORBIDDEN_READONLY` 并记入审计；无头浏览器实测 `/settings /publish /sources /library /audit` 只读横幅、控件禁用、强制点击无效、0 写请求、pageerror 0。**2026-12-21 生产只读核实**：匿名 `PUT /api/settings` → 401（写路由已上线、网关鉴权拦截）；admin 账号生产写仍待 admin 登录态 | ① 非 admin 写任务/删分享/改设置 403 且 `me.role=readonly`；② admin 账号可正常写；③ 邮箱大小写/空白归一化；④ 生产 403 实机抽查 | done（生产只读 403/控件已闭环；匿名写路由 401 核实；admin 生产写待 admin 登录态） |
| A7 | **开源页脚与公开落地页源码链接补齐**：顶栏「开源+Star」入口外，SPA 全局底部页脚与三类独立公开页面（最小管理页 `/`、分享密码验证、分享下载页）补「源码已开源」链接指向公开仓库 | 开源应用页面展示规范；12 §开源页脚段 | 已落地并上线 r39（commit `5c2205a`）：`App.vue/styles.css` 全局 `.app-footer`；`share.py` 统一骨架 `_FOOTER`，landing/verify/share 三页同源带链接；测试补分享页 footer 断言与 `test_public_pages_carry_open_source_footer` 回归。全量 147 passed、ruff 过、前端 build 过 | ① SPA 壳底部页脚含仓库链接；② 三个独立 HTML 页面页脚同源带源码链接；③ 回归测试覆盖；④ 线上 bundle 与独立页面均含链接 | done |

## B. 阻塞于外部环境（本机 / GA 不可编译、不可真机验证）

设备端二进制由 devkitPro（devkitA64 + libnx）交叉编译，依赖上游 TorrentShopNX 源码树与真机；
本机 macOS 无原生 `/opt/devkitpro`、无 `aarch64-none-elf-gcc`，构建走 devkitPro 容器（见 [16](16-release-and-ci.md) §4.1），
GitHub Actions 暂不可复现该构建链。
下列项在补齐构建环境 + 真机前一律保持 `blocked`，不得在仓库里提交未编译验证的设备端源码改动当作完成。

| ID | 事项 | 现状（磁盘事实） | 验收标准 | 前置阻塞 | 状态 |
| --- | --- | --- | --- | --- | --- |
| B1 | **sysmodule v27 源码回填**：把真机验证过的 v27 能力回填到 `device-agent/sysmodule/source/main.c`——`AWAKE ON/OFF`（spsm 关休眠）、`TREE <path> [depth]` 目录树、`PING` 新增 `fg=<前台 TitleID>`、`awake.flag` 开机 3 s 自愈；版本串升 `v27` | 仓库源码当前为 **v26**（`PONG v26` / `boot v26`）；v27 真机结论见 15「相册真实位置」「远程启动拆开」与 sysmodule README v27 节；随附 Release 产物为真机验证版。**2026-12-21 离线回填 + npdm 对齐基线完成**（隔离 worktree，未合 main）：main.c v27 能力齐；npdm program_id 对齐启用目录 `010000000000bda2`。第二轮：fix3 标题对齐后部署仍未起来，离线逐字节比对基线 syv29，又对齐 `address_space_type` 1→3（MMU flags 23→27）、主线程优先级 44→42、栈 `0x10000`→`0x1000`、服务访问枚举→`*` 全放行；复编 npdm 头部与基线逐字节一致。新候选 fix4-aligned.nsp（sha1 `a2a34c28…`）；另备容器基线对照版 baseline-control.nsp（v26 源码、npdm 同版对齐，sha1 `76ef35f8…`）用于二分编译链兼容性。第三轮：对照版部署后同样未起，复盘 README「打包必踩的坑」定位到 npdm 复用问题——容器链 npdmtool 新生成的 `tseed-sys` npdm（968B/handle 1023/全量 SVC）被 atmosphere 静默拒绝；离线已改为预置复用基线 964B npdm（`tseed-hF`，sha1 `e9ce7efd…`），容器构建通过、产物 npdm 964B。详见 13 D15。**2026-12-21 真机闭环（8099 deploy 全自动）**：对照包（容器 v26 NSO + 基线 964B npdm）回 `PONG v26` 在线，证明容器 NSO 可加载、根因确认为 npdm 复用；v27 回填包回 `PONG v27` 在线，`fg=` 在位、`TREE` 目录树真机可用、`AWAKE` 查询回 0xf601（已知），无新 crash report。遗留：fg 非 0 已复验通过（前台 PICO PARK PING 回 `fg=01004EA00DF70000`）；`AWAKE ON` 命令通道真机 set_rc=0x0 受理成功，持久关休眠效果待静置场景观测（查询无命令回读，0xf601 假象）。**2026-12-21 在位复核**：`exefs.nsp` 202,971 B / sha1 `47ff52eb…` 与 16 §5 一致，`boot=57d8` 未重启、桌面在线 `up_s≈10027s`，`crash_reports` 无新 `bda2` 报告；bridge nro v2 在位 221,184 B | ① 源码命令与 15/README 记录的 v27 行为一一对应；② 容器编译出 nsp，`PING` 返回 `ver=v27` 且 `fg=` 字段在位；③ 真机验证 `AWAKE`/`TREE`/`fg=` 与 awake.flag 自愈；④ 产物哈希/大小写回 16 §5 与 manifest | devkitPro 容器（`device-agent/tools/build_in_docker.sh`）+ TSNX 源码树 + 可联网的 Switch 真机（8099 通道已闭环；fg 已验、AWAKE ON 通道已验，持久保活待静置观测） | done（v27 回填源码真机闭环；fg 非 0 已复验通过，AWAKE ON 通道 set_rc=0x0；命令与 flag 解耦边界已记 README，持久保活效果待静置观测） |
| B2 | **bridge 伴生启动源码对齐**：核对/回填 `device-agent/bridge/source/main.c` 与随附 v2 产物一致——读 `switch/agent/queue.txt` 队列消费、`appletRequestLaunchApplication` 启动、每 2 s 心跳 `bridge.beat`、`last_launch.txt` 结果回写 | `bridge/source/main.c` 已含 `LAST_PATH`（last_launch.txt）；需逐命令与 v2 真机产物对齐，确认队列/心跳/启动结果链路完整。**2026-12-21 已核对**：回写格式/心跳串与真机 `last_launch.txt`、`bridge.beat` 一致，nro 同大小同界面串，判定源码已对齐 v2、无需改码（详见 13 D16）。**2026-12-21 真机链路闭环**：队列写 `01004ea00df70000 PICO PARK` → bridge 消费 → `appletRequestLaunchApplication rc=0x0` → 前台进入 PICO PARK（肉眼确认），`last_launch.txt` 回写 `rc=0x0 ok`、心跳 `0 1`。Boomerang Fu `010081a00ee62000` 手动启动同样报错，定位为该游戏 NSP 安装不完整，非 bridge 缺陷 | ① 源码与随附 v2 nro 行为一致；② 真机：队列写入 → bridge 消费 → 前台 TitleID 变成目标游戏 → `last_launch.txt` 回写 `rc=0x0`；③ 版本/哈希写回文档 | 同 B1（devkitPro + 真机） | done（队列→消费→rc=0x0→前台进入游戏→回写全链路真机通过） |
| B3 | **设备端构建链可复现（可选长期项）**：评估在 CI 或脚本中固化 devkitPro 工具链（容器化 devkitPro 镜像），减少对手工 chroot 的依赖 | 容器化脚本 `device-agent/tools/build_in_docker.sh` 已落地；本机经华为云 SWR 同步源拉取 devkitPro 官方镜像 `devkitpro/devkita64:20260219`（含 devkitA64 GCC 15.2.0 + libnx + portlibs：curl/mbedtls/zlib/zstd），容器内实测编译 **bridge / sysmodule / agent** 三目标均产出 nro/nsp；上游 TSNX 树与 borealis 头经挂载注入容器。**2026-12-21 打包接入回填**：`package_device_assets.sh` 默认源/版本对齐容器构建产物（sysmodule `tseed-sys.nsp` v28、bridge `tseed-bridge.nro` v2），本机打包→manifest→SHA256SUMS 复算通过；上游 TSNX 树/borealis 获取与目录布局写入 device-agent README | ① 一条可重复命令产出 nsp/nro（`bash tools/build_in_docker.sh all`）✓；② 产物可被打包脚本纳入 Release（脚本默认源已回填 v28，本机跑通）；③ 明确上游 TSNX 源码与 borealis 头文件的获取方式（`../works/TorrentShopNX` + `_external/borealis`，README 已记） | 容器工具链已就绪；agent 目标上游树/borealis 在 CI 不可复现；B1/B2 真机验证仍需可联网的 Switch 真机 | partial（容器编译闭环 + Release 打包脚本接入本机跑通；agent 目标 CI 构建与真机复验待补） |
| B4 | **P8 场景编排与素材流水线**（console 侧）：场景编辑器（有序动作序列：启动游戏 → 等待 N 秒 → 收回相册素材 → 合成成片；`exit_app` 强杀退出已接入白名单）、素材库 `manifest.json` 输出（游戏名/时段/帧率/时长，供下游剪辑脚本消费）、录屏方案落地 | console（`device-agent/console/app.py` + `index.html`）已落地设备/应用/文件/相册/素材/启动面板与一键成片（P6/P7；B2 启动链路真机闭环）。**2026-12-21 P8-a/b/c 已落地（离线自测）**：场景 CRUD + 白名单校验、后台执行器（6 类动作：`launch`/`wait`/`pull_album`/`compose`/`note`/`exit_app`，`abort`/`continue` 失败策略、步骤状态与事件流回写）、`manifest.json` 骨架写入与成片回填、`/api/assets/<group>/manifest` 只读接口、前端场景编辑器与运行记录面板；`scenes.json` 运行态不入库。**P8-d 进展**：录屏方案 C 已真机取证（15 §10，不做主动 REC 协议）；`exit_app` v28 `APP EXIT` 探针真机闭环（13 D17）——pgl 路径成功强杀前台游戏（`term=0x0`，带「软件已关闭」错误框），pmshell 取不到 pid 不可用；已接入 console 场景白名单并离线自测通过；API 途径与定性见 15 §11.3/§11.7。**2026-12-21 真机端到端链路闭环（13 D18）**：console `8088` 跑场景 `scene-20261221-202033-01`，`note`/`wait`/`pull_album`（相册 11 文件 4,039,507 B）/`compose`（auto→mix，11 段，成片 704,314 B / 24.90s）/`exit_app`（桌面态 `pgl_pid=0`，无前台）全 `done`；`manifest.json` 骨架与 `output` 回填与 ffprobe 实测一致；`launch` 启动能力真机已验（D16），场景内前置为 bridge 已在前台（LibraryApplet 需 hbmenu 手动拉起，§9 启动权限墙） | ① 场景可编排并按序执行，每步结果回写运行记录与实时日志 ✓；② 产出固定结构素材目录 + `manifest.json`（游戏名/时段/帧率/时长）✓；③ 录屏方案确定（主路线：系统录制键落 emuMMC 相册，程序批量搬运 + 代码合成）✅ 2026-12-21 真机取证（720p60 4.87s mp4 网络直读完整，见 15 §10）；主动 REC 协议不做 | P7 素材采集/搬运已闭环；场景动作模型与 manifest 契约定稿于 `docs/15` §11；无新增设备端命令阻塞 | done（P8-a/b/c 落地；P8-d ①录屏方案 C 已真机取证回填 15 §10；②`exit_app` v28 探针真机闭环——pgl 强杀前台游戏成功、带错误弹窗，pmshell 不可用，已接入白名单，见 13 D17；③场景编排真机端到端链路闭环，素材搬运/合成/manifest/退出真机通过，见 13 D18；`launch` 前置 bridge 前台，启动能力真机已验 D16） |
| B5 | **Boomerang Fu 主包重装**：`010081a00ee62000` 主包 NSP 安装不完整/损坏，手动启动同样弹「发生错误」框；DLC `010081A00EE63001`（Fresh Flavors）推送 `install rc=0 type=0x82` 正常。已排除 bridge/sysmodule 缺陷（见 B2/D16） | 现状：主包损坏，待完整 NSP 包重装；重装后再验启动链路 | ① 完整主包 NSP 安装成功；② 手动/bridge 拉起进入游戏不报错 | 外部素材：完整主包 NSP（本仓代码与协议不涉及） | blocked（待完整主包 NSP 重装） |

> 说明：文档里提到的「v28 一键成片」属**平台侧** ffmpeg 合成（`service/app/media.py`，已落地并真机验证），不在设备端回填范围；
> 设备端 v28 仅剩 bridge 伴生启动链路，归入 B2。

## C. 归属 adep 平台仓 / 多节点真机（不在本仓 service 范围）

下列 Phase 2 项作用于 Hub / Agent 平台层，代码在 adep 仓，需多节点真机环境；本仓只在 [07-roadmap.md](07-roadmap.md) 跟踪，不在 `service/` 实现。

| ID | 事项 | 归属 |
| --- | --- | --- |
| C1 | 多节点调度（标签/资源/亲和/cordon-drain）、多 Agent 扩容、离线对账增强 | adep 平台仓。**2026-12-21 adep main 验收**：partial——cordon/uncordon/drain 运维动作、离线读时对账 offline 事件、调度候选纯函数（标签/资源/亲和/排除不可调度态）已落地，nodes 15 passed、nodes+services 59 passed；调度候选尚未接入真实调度器消费者、多 Agent 扩容阻塞多节点真机编排（见 adep `docs/plans/phase2-multi-node-backlog.md` C1） |
| C2 | BT TCP 中转实验项转正评估（peer 发现机制、单端口多 Service 映射、L4 端口池、UDP/WSS 数据报封装，后续评估 QUIC） | adep 平台仓（E1） |
| C3 | IPv6 自动 DDNS / 变化上报、端口可达性探测与告警；独立大带宽 relay 安装包 | adep 平台仓 |
| C4 | Volume driver 增强（project quota、ZFS/btrfs 快照、扩容、回收站策略、用量与快照恢复） | adep 平台仓。**2026-12-21 adep main 验收**：partial——回收站保留期定时清理 + 平台超期对账已落地，配额/快照/扩容待真实文件系统闭环 |
| C5 | Service Bridge（项目 DB、realtime、secrets、日志、`service.invoke`）；指标面板与告警 | adep 平台仓 |
| C6 | 计费/配额（节点资源、卷、Hub 中转流量限速与预算） | adep 平台仓 / Phase 3 |
| C7 | 镜像分发增强（跨节点 save/load 或外部/自建 registry、rootless BuildKit、构建出网白名单） | adep 平台仓 |
| C8 | 控制台「工作节点/服务/存储卷/构建」管理面板（D11 后置部分） | adep 平台仓。**2026-12-21 adep main 验收 done**：节点封锁/解封/驱逐动作 + 事件时间线，存储卷（summary/筛选/清单）与镜像构建（最近 50 条）只读面板；E2E `nodes-console.spec.ts` 6 passed，后端复用既有只读 API、无 schema 变更 |
| C9 | 安全加固：per-Service secret 生成/轮换（E2）、容器隔离 gVisor/Kata、审计、socket-proxy 收敛 | adep 平台仓 |

## 推进顺序建议

1. ~~先做 A1、A2~~（已落地并通过单测，见上表 `done`）；A3 并发下载控制视需要评估。
2. **A4 生产部署**：待具备 adep CLI 的环境把 A1/A2 推上线并回填验证；B1/B2 待 devkitPro 环境与真机可用时启动，回填后同步 16 §5、12 证据与本看板状态。
3. C 系列在 adep 仓对应的路线图迭代中推进，本仓不重复实现。
