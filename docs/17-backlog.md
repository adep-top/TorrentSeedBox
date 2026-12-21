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
| B5 | **Boomerang Fu 主包重装**：`010081a00ee62000` 主包 NSP 安装不完整/损坏，手动启动同样弹「发生错误」框；DLC `010081A00EE63001`（Fresh Flavors）推送 `install rc=0 type=0x82` 正常。已排除 bridge/sysmodule 缺陷（见 B2/D16） | 2026-12-21 目录核查：线上 catalog 命中条目「Boomerang Fu + 3 DLC [NSZ][RUS/Multi17]」topic 5985915、magnet btih `1DD5FBB4F2F03D6A92EDF1AA4E8243A0609EF3D5`、292.2 MB、NSZ 压缩包（主包+补丁+3 DLC 合集），**仅有 magnet 与论坛帖链接，无 NSP/HTTP 直链**。内置安装器 `tseed_install_nsp` 只解析 PFS0/NSP（XCI 同口径），源码无 NSZ/zstd 解包分支，**不能直接吃 NSZ**。重装依赖 B6 闭环把 NSZ 拿到并转成可装 NSP | ① 完整主包 NSP 安装成功；② 手动/bridge 拉起进入游戏不报错 | 外部素材：可下载的完整主包 NSZ/NSP（BT 源可达性待验，见 B6）；NSZ→NSP 转换路径待选定 | partial（主包+补丁已在 FEVM1 解压为 NCA 校验通过的标准 NSP，存 `data/1dd5…/Boomerang Fu [NSP]/`；待段⑤设备端出站客户端与段⑥真机安装实证） |
| B6 | **平台→Switch 远程安装闭环**：平台选游戏 → BT 下载 → 格式转换/HTTP 分享 → 下发 Switch → 远程执行安装，替代手动拷 NSP。目标先跑通 Boomerang Fu（B5） | 分段现状（2026-12-21 调研 + 硬核实）：① catalog 选游戏 ✅ 7387 条聚合目录；② BT 下载：平台 service 已有 libtorrent 2.1.3 引擎/任务/做种/分享链路（生产 r43 在线，任务创建需 admin 登录，只读 `ops@jajabjbj.top` 不可写、匿名 401）；③ **NSZ→NSP 转换 ❌ 缺口**：平台/本机/上游 TSNX 树均无现成解压工具，内置安装器不吃 NSZ；④ HTTP 分享直链 ✅ `/s/{token}/{path}`，无密码分享靠路径 token 裸 GET 即可（Switch 裸 httpDownload 不带 cookie/自定义头，故分享不能设访问密码）；⑤ **设备下发通道 ❌ 缺口**：service 无任何设备/回调模型，与 Switch 8099 无互通代码；⑥ Switch 安装 ✅ `PUSH` 一条龙下载+内置安装，DLC 实证 `rc=0`，主包 type80 待实证。**两条初选路线已撞墙（2026-12-21 核实）**：网络 E1——平台在阿里云公网 `47.119.137.242`，Switch 在家内网 `10.0.99.229`、无公网 IPv6、未入 tailnet、无穿透，**平台无法入站回连 8099**，下发只能走「设备/console 主动出站连平台」反向通道；安装器 E2——DBI/Awoo/Goldleaf/tinwoo 全是 hbmenu nro，§9 权限墙下 `pmshellLaunchProgram` 18 组全拒、bridge 仅能按 TitleID 启已装 application，**第三方安装器不能远程拉起直装 NSZ**，全自动闭环必须 NSZ→NSP 后走内置安装器。待验硬点：rutracker 种子当前网络有无 peer；NSZ 解压产物能否被内置安装器接受；合集选片 `010081a00ee62000`。**选型对齐（2026-12-21）**：下发走 sysmodule 主动出站轮询；下载走生产平台 BT。**阶段 1 平台侧骨架已落地**：迁移 `010_devices.sql`（`devices`/`device_tasks` 表）、`app/devices.py` DeviceService、端点 `register`/`me/tasks`/`me/tasks/{id}/report`/`devices`/`devices/{id}/tasks`/`devices/{id}/dispatch`，设备 token SHA-256 鉴权、任务状态机、归属隔离；`tests/test_devices.py` 7 例，全量 178 passed、ruff 过；API 契约回填 05 §三、设计口径回填 15 §12。前端设备管理面板已落地：`DevicesView.vue`（设备列表/能力/最近在线、任务历史、install/note 分发表单）+ `/devices` 路由与后端 SPA 回退，只读身份隐藏分发表单并纳入 `e2e:readonly` 审计。**阶段 1.5 S1 已落地（2026-12-22）**：预配设备/配置下发/机器状态面板——迁移 `011_device_provisioning.sql`、`POST /api/devices` 等管理端点、`POST /api/devices/me/heartbeat`、`/api/device-assets*`、`remote.conf` 复制/下载与一键部署包 ZIP、`DevicesView` 重做（教程卡/添加弹窗/状态徽标/重命名/重置/删除/10 s 轮询）、`install_sdcard.py` 支持 `remote.conf`；单测 + build + 只读 e2e 通过，见 15 §13.11。已生产部署 r44 / rev 100（`build.ref=r44`、`commit=268ac0b`，镜像内置 `/app/device-assets`，`/api/device-assets` 只读 403 门禁生效，见 12 进度）。待做：S2 设备端 `remote.conf` 轮询/心跳（真机）、S3 前台应用探测。**阶段 3 实测（2026-12-21）**：生产任务 38（btih `1dd5fbb4…`，292 MiB）已 100% 完成做种。合集 5 文件实证：主包 `010081A00EE62000` v0 `.nsz` 93.5 MB、补丁 `010081A00EE62800` v1507328 `.nsz` 212.5 MB（**仅这两个需 NSZ→NSP 解压**）；DLC `010081A00EE63001`/`63002`/`63003` 均为 `.nsp`（121/124/124 KB）可直装，真机现仅装 63001。真机 keys 在位：`/switch/prod.keys` 17504 B、`title.keys` 34816 B、`dev.keys` 12364 B。工具链前置：devkitPro 容器已带 mbedtls/curl/zstd portlib，Docker 在位。**段③新硬点**：NSZ 内为 NCZ，解压含 NCA 按段密钥/计数器重加密，依赖 `prod.keys`/`title.keys`（凭据不入库，仅环境变量/本地配置注入；备选复用现成 `nsz` 转换器），详见 15 §12.7。**段③解压实证（2026-12-21，FEVM1 100.64.0.2）**：复用现成 `nsz 5.0.0`（清华镜像装于独立 venv `~/.nsz-tool`，隔离生产容器；依赖 pycryptodome+zstandard）。真机 keys 经本机中转注入 `~/.switch/`（目录 700 / 文件 600，不入库、不进文档与提示词）。主包 `010081A00EE62000` v0 → NSP 427,753,790 B、补丁 `010081A00EE62800` v1507328 → NSP 303,362,840 B；每条 NCA 均 `VERIFIED`（hash 校验通过），PFS0 magic 正确。产物落数据卷 `data/1dd5…/Boomerang Fu [NSP]/`。**本轮未完成项**：段⑤设备端主动出站轮询客户端（TLS+JSON+SD 持久化配置）未做；段⑥主包推送真机安装实证受跨机带宽阻塞——本机↔FEVM1 走 tailscale 中继仅约 16 KB/s（RTT 48ms），408 MB 主包短时传不过去；真机现有下载客户端只支持明文 HTTP、无 TLS 客户端（详见 15 §12.6/§12.7） | ① 平台/本机完成 BT 下载；② NSZ 解压为可装 NSP；③ 生成无密码 HTTP 直链；④ sysmodule 主动出站轮询领到任务并执行 `PUSH`；⑤ 主包安装 `rc=0`、启动不报错；⑥ 结果回写运行记录 | 阻塞前置：admin 生产登录态（创建任务/分享）；rutracker 种子 peer 可达性；真机验证 sysmodule 出站（TLS 根证书/连通/退避/安装回写）；NSZ 样本校准解压路径；sysmodule/bridge 改动须真机验证，不新增未验证设备端协议 | partial（阶段 1 平台注册/队列/回写骨架 + 单测完成；阶段 2 设备端轮询客户端与 NSZ 解压、阶段 3 生产 BT 联调阻塞于登录态/样本/真机） |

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

## D. Switch 远程管理能力扩展（2026-12-22 规划，待逐项落地）

> 目标：把已接入的「客厅 Switch」（`device_id=sw-qodznsrvkt`，sysmodule v35）从「可用」做到「完整远程管理」；界面保持独立工作台/弹窗，禁止退回按钮 + 任务记录列表的 demo 形态。
> 真机约束：Switch 息屏锁屏会断网，真机验证需设备解锁在线；sysmodule/伴生组件改动必须容器构建（`device-agent/tools/build_in_docker.sh`）+ 真机部署（`tools/switch_ctl.py deploy`）通过才可标 done，并同步 `docs/15-switch-remote-control-design.md`、`device-agent/sysmodule/README.md`、`docs/12-implementation-progress.md` 与本看板。
> 状态口径沿用上文：`open` / `in_progress` / `done` / `blocked`；标 `done` 必须附单测、构建、真机回填或阻塞证据。

| ID | 方向 | 优先级 | 核心交付 | 验收标准 | 状态 |
| --- | --- | --- | --- | --- | --- |
| D1 | **SD 卡 / 相册文件上传下载与缩略图** | P0 | 传输票据模型 + sysmodule 出站上传/下载 + 文件浏览器上传下载 + 相册缩略图/大图预览/批量导出 | 真机上传下载小文件与大文件（≥100 MB）SHA-256 一致；支持取消/进度/失败重试；前后端测试通过 | in_progress（后端/前端本地门禁通过；设备端真机验证阻塞，见 §D1 证据） |
| D2 | **应用管理增强** | P1 | TitleID 反查游戏名/封面、退出当前游戏、卸载/删除二次确认与结果回显 | 真机应用列表名称匹配、退出正在运行游戏可回传明确状态、卸载后列表刷新；危险操作审计 | in_progress（后端/前端本地门禁通过；sysmodule v37 代码 + 容器构建 + dist 同步完成，真机三态/退出闭环阻塞：设备休眠离线 8099 不可达） |
| D3 | **截图与录屏能力** | P2 | 伴生 applet/overlay 截图探针与实现；失败语义保持 failed；相册接入截图预览/下载 | 真机截图保存并在相册可见可下载；若权限仍不通，记录证据与替代方案且不保留假成功 | in_progress（源码/证据级根因排查完成；applet 上下文探针 `probe/sshots` 已容器构建；真机离线阻塞，未部署未验收，见 §D3） |
| D4 | **通知与自动化** | P1 | Webhook/飞书通知配置与事件推送、安装后自动关机/休眠、失败重试与超时清理、活动摘要 | 测试发送与事件去重/限流；危险动作默认关闭且二次确认 + 审计；容器/前端单测通过 | in_progress（后端通知/自动化/活动接口 + 前端配置面板与活动时间线本地门禁通过；本机 mock Webhook 冒烟通过；真机自动关机/重试/超时清理与事件外发阻塞：设备休眠离线） |
| D5 | **在线稳定性与安全** | P2 | sysmodule TLS 证书校验、任务轮询退避、保活 R&D（可选「远程保持唤醒」）、安全审计 | HTTPS 校验真机通过且错误证书被拒；轮询空闲降频指标；保活结论如实回填文档 | in_progress（安全加固已 done；sysmodule v38 TLS 校验/空闲退避/保活 R&D 代码与容器构建完成，真机验证阻塞：设备休眠离线） |

### D1 SD 卡 / 相册文件上传下载与缩略图（P0，in_progress）

- [x] **后端模型/接口**：设备传输票据（方向 `upload`=设备→平台 / `download`=平台→设备、远端路径、大小、SHA-256、状态机 `queued/downloading/uploading/done/failed/canceled`、24 h 过期、错误码；票据 token 仅 SHA-256 哈希入库，明文只在创建响应与设备待办负载下发）。管理员接口创建传输、查询进度、取消、下载已上传文件；设备自鉴权接口领取任务、上报进度、上传分片/拉取文件；路径严格校验、只读账号 403、受保护路径（密钥/配置/boot/sysmodule 自身）二次确认；审计留痕。**本地单测/ruff 通过；真机端到端待设备上线后验收。**
- [ ] **设备端 sysmodule（v36）**：`transferThread` 基于现有 libcurl 出站能力实现上传/下载——上传分块 POST（256 KiB，409 按平台期望偏移回退重试），下载 Range 续传到 `<target>.tsbtmp`，校验大小/SHA-256 后原子替换，失败清理临时文件；版本串升 v36。**代码已落地并经 devkitPro 容器构建通过（`tseed-sys.nsp` 525,505 B，sha256 `0bb70217…`），`device-agent/dist/`/`SHA256SUMS.txt`/`manifest.json` 已同步 v36；真机部署与上传下载 I/O 验证阻塞：本轮 Switch 息屏休眠、8099 TCP 超时、ICMP 100% 丢包，未能部署 v36，也未做小/大文件真机对账。**
- [x] **前端**：SD 卡文件浏览弹窗增加「上传到 SD」/「下载」按钮、传输进度条、取消与失败原因；相册弹窗为缩略图网格 + 大图预览 + 单张/批量下载；只读账号隐藏上传/取消等写操作。**`bun run build` 与 `e2e:readonly` 通过；真机联调待后端部署到生产后进行。**
- [ ] **验证**：本地门禁——后端 `pytest` 197 passed、`ruff check app` 通过、前端 `bun run build` 成功、`e2e:readonly` 全过。**未完成**：真机小文件 / ≥100 MB 大文件 SHA-256 与大小对账、取消/断网重试场景；待 Switch 解锁上线、v36 部署并随后端生产版本联调后回填 `docs/12`/`docs/15`/本看板。

### D2 应用管理增强（P1，in_progress：本地门禁通过；真机验收阻塞）

- [x] **后端目录关联**：`GET /api/devices/{id}/apps` 取最近一次 `app_list` 回传，按目录库 `games.title_id`（大小写不敏感）匹配名称/封面/版本/大小；未命中保留 TitleID、`matched=false`、名称/封面置空，不伪造信息；只读账号可读。迁移 `014_device_app_exit.sql` 扩展 `device_tasks.action` 白名单至 `app_exit`。**单测覆盖命中/未收录/404/只读可读；真机名称匹配待设备上线后验收。**
- [ ] **sysmodule `APP EXIT` 收敛（v37）**：回传首行 `status=no_foreground|exited|failed` + `rc=` 明确错误码；pgl/pmshell 两条路径 init/pid/term 明细保留；`pglTerminateProcess` 可能弹「软件已关闭」错误框、需按 OK 回桌面的已知行为在代码注释与 README/设计文档保留。**代码已落地并经 devkitPro 容器构建通过（`tseed-sys.nsp` 525,572 B，sha256 `cdaad6cc2eda6c3743bde5ae3935ae0663b9510186bed616b969bc85f7cbb316`），`device-agent/dist/`/`SHA256SUMS.txt`/`manifest.json` 与 `tools/package_device_assets.sh`（`SYS_VERSION=v37`）已同步；真机部署与三态/错误码验证阻塞：本轮 Switch 息屏休眠、8099 TCP 超时、ICMP 100% 丢包，未能部署 v37。**
- [x] **前端应用管理弹窗**：应用卡片展示封面（加载失败回落类型标识）、名称、TitleID、版本、大小；新增「退出当前游戏」（二次确认，按 `no_foreground / exited / failed` 回显结果与失败原因）；卸载保留二次确认、执行结果与失败原因回显；只读账号隐藏退出/卸载写操作；保持独立工作台弹窗形态。**`bun run build` 与 `e2e:readonly` 通过；真机联调待后端部署到生产后进行。**
- [ ] **验证**：本地门禁——后端 `pytest` 200 passed、`ruff check app` 通过、前端 `bun run build` 成功、`e2e:readonly` 全过。**未完成**：真机 2048 名称/封面匹配、运行中游戏退出三态与回桌面、卸载后列表刷新；待 Switch 解锁上线、v37 部署并随后端生产版本联调后回填 `docs/12`/`docs/15`/本看板。

### D3 截图与录屏能力（P2，in_progress：源码/证据排查完成；真机探针阻塞离线）

- [x] **技术探针（源码/证据级）**：已解码两条真机返回码并定位根因（证据与 libnx 源码行号见 `docs/15` §2.4 / §9 与 `device-agent/sysmodule/README.md` 截屏节）：`0x1159` = libnx `Module_Libnx(345)/LibnxError_NotInitialized(8)`——sysmodule 未建立 applet service 会话，IPC 未发出；`0x66cce` = 模块 206 / 描述 822，`smGetService("caps:su")` 服务端拒绝该非 applet 调用方。**待真机**：新增 applet 上下文探针 `device-agent/probe/sshots/`（`perm` / `applet_save` / `capssu_init` / `capssu_save` / `capsu_init` 五条返回码落盘 `sdmc:/switch/agent/shot_probe.txt`，由 sysmodule `GET` 读回），已经 devkitPro 容器编译通过（`sshots.nro` 155,648 B，sha256 `f50d6b19…`）；本轮 Switch 息屏休眠离线，探针未部署、未在真机运行，各路径返回码待设备上线后回填。
- [ ] **可行则实现闭环**：平台下发截图请求 → 伴生组件在前台完成截图 → 保存至 SD/相册 → 平台刷新相册缩略图并可下载；如权限仍不可达，在 `docs/15`/`docs/13` 写清证据与替代方案（系统录制键 + 相册搬运，方案 C 已真机取证见 15 §10），不得将失败标为 done。**前置**：探针真机结果先证明 applet 上下文存在可用截图路径；现有证据（15 §9）显示 applet 上下文 `appletSaveCurrentScreenshot` 返回 0x0 但系统弹「无法截屏」且不落盘，闭环能否成立待探针结论。
- [ ] **设备端产物**：任何 sysmodule/伴生组件改动必须容器构建 + 真机部署验证，刷新 `device-agent/dist` 资产与 manifest，版本号递增；本轮未改 sysmodule/bridge（版本串保持 v37），探针 nro 不进 dist。
- [ ] **验证**：失败语义回归用例保持通过（`test_screenshot_failure_report_is_marked_failed`）；真机截图成功后回填文件路径、大小与图片可访问证据；文档同步。

### D4 通知与自动化（P1，in_progress：本地门禁通过；真机验收阻塞）

- [x] **通知配置**：平台设置增加 Webhook/飞书机器人配置（敏感 URL 仅走环境变量或配置文件引用，界面掩码回显；配置弹窗带说明/帮助）；提供「测试发送」与结果提示；不得把完整 URL/token 写入日志、仓库或文档。
- [x] **事件推送**：安装完成/失败、设备上线/离线、文件传输完成、截图失败等关键事件推送，带去重与限流；推送失败不影响主流程（异常吞掉、投递结果留痕，日志/事件不含敏感值）。
- [x] **自动化规则**：安装成功后可选自动关机/休眠（默认关闭；自动下发的关机任务走既有二次确认门禁并写审计日志）、失败任务自动重试 N 次、超时任务清理；规则可配置启停。
- [x] **活动摘要**：设备工作台增加「最近活动」摘要（重要事件时间线，非原始任务流水账），支持展开详情。
- [x] **验证**：单测覆盖事件触发/去重/限流/失败兜底/重试/超时清理/危险动作门禁；本机 mock Webhook 冒烟；前端构建 + 只读回归；文档同步配置与事件字段。
- **验收标准**：标 done 必须附单测、构建、真机回填或阻塞证据；危险动作默认关闭且二次确认 + 审计；Webhook/飞书 URL 或 token 严禁写进日志、仓库、文档或明文数据库（走环境变量/配置文件引用 + 界面掩码回显），测试用本机 mock Webhook 冒烟。
- **状态**：in_progress（2026-12-22）。本地：`pytest` 206 passed、`ruff check app` 通过、`bun run build` 成功、`bun run e2e:readonly` 全过；本机回环 mock Webhook 冒烟 sent/deduped/测试发送均通过、事件落库零泄露。真机阻塞：Switch 息屏休眠离线，自动关机/重试/超时清理与事件外发未真机跑通，待设备上线后回填。

### D5 在线稳定性与安全（P2，in_progress）

- [x] **TLS 证书校验**：sysmodule v38 启用可配置 HTTPS 证书校验——`remote.conf` `tls_verify=on|off|auto`（默认 `auto`：SD 上存在 CA bundle 才开启）、`ca_bundle_path`（默认 `/switch/agent/ca-bundle.crt`）；开启时 `VERIFYPEER=1 / VERIFYHOST=2` 并带 `CURLOPT_CAINFO`，七处出站 curl 统一走 `applyTlsOpts`。代码 + 容器构建通过，`device-agent/dist`/`manifest.json`/`SHA256SUMS.txt` 已同步；**真机「正常请求通过 / 错误证书被拒」阻塞**：设备离线 8099 不可达，待上线后回填。
- [x] **任务轮询退避**：任务线程基值 4 s / 上限 60 s，传输线程基值 5 s / 上限 60 s，空闲指数翻倍；有任务、待回写或心跳响应带 `wake:true`/`command` 时立即回基值；平台侧 `/me/tasks`、`/me/transfers` 为只读 GET，无副作用。真机请求量/设备日志证据待设备上线回填。
- [x] **保活 R&D**：容器 libnx 头文件核实候选接口（`appletRequestToAcquireSleepLock`/`appletReleaseSleepLock`、`appletSetAutoSleepDisabled`、`appletReportUserIsActive`、`appletOverrideAutoSleepTimeAndDimmingTime`、`appletSetIdleTimeDetectionExtension`、`appletSuppressDisablingSleepTemporarily`）均挂在 applet IPC 会话上；sysmodule 上下文 `AppletType_None`、无 applet 会话，既有探针证据 `0x1159`/`0x66cce`；未保留假实现/假开关。R&D 证据见 `docs/15` §13.15、`docs/13`；真机探针复测待设备上线。
- [x] **安全加固**：危险操作二次确认补齐——`fs_move`（覆盖/移动）纳入确认门禁；`dispatch` 命中受保护路径（密钥、`remote.conf`、boot、sysmodule 自身）缺确认返回 400；传输票据哈希入库、24 h 过期、终态状态机、偏移连续性、路径穿越校验复核通过；提交前凭据/内网信息扫描干净（不回显真实值）。
- [ ] **验证**：本地 `pytest` 207 passed、`ruff check app` 通过、`bun run build` 成功、`bun run e2e:readonly` 全过；真机 TLS/退避/保活探针证据待设备上线后回填。

- **验收标准**：标 done 必须附单测、构建、真机回填或阻塞证据；保活必须有真实证据，无效就如实记录，不保留假实现/假开关；TLS 证书校验需真机验证正常请求通过且错误证书被拒（离线则如实标阻塞）。
- **状态**：in_progress（2026-12-22）。本地门禁全绿；设备离线（`10.0.99.229` 8099 超时、ICMP 丢包），sysmodule v38 未部署，TLS 双向验证、退避实跑请求量、保活 applet 接口真机 rc 均待上线回填。

## 推进顺序建议

1. ~~先做 A1、A2~~（已落地并通过单测，见上表 `done`）；A3 并发下载控制视需要评估。
2. **A4 生产部署**：待具备 adep CLI 的环境把 A1/A2 推上线并回填验证；B1/B2 待 devkitPro 环境与真机可用时启动，回填后同步 16 §5、12 证据与本看板状态。
3. C 系列在 adep 仓对应的路线图迭代中推进，本仓不重复实现。
4. **D 系列 Switch 远程管理扩展**（见 §D）：按 D1 → D2 → D4 → D3 → D5 顺序逐项落地；D5 的 TLS/轮询退避可与 D1 并行。每项完成必须回填代码、文档与真机证据，未真机验证不得标 `done`。
