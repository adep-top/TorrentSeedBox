# 15 Switch 远程控制与素材流水线设计（P6 起草，2026-12-21）

> 本文承接《Switch 多机安装系统设计方案》v1.5 的 P1–P5（安装链路已真机闭环），
> 描述把「Web 控制台」从「只会装游戏」扩成「一台 Switch 的远程遥控器 + 自媒体素材工厂」。
> 现状：控制台已实现设备表、游戏库推送、任务队列（P4）；设备端 sysmodule 为 v21。

## 1. 目标与边界

**目标**：在浏览器里管理一台（未来多台）Switch 的全部日常操作，并把「装游戏 → 启动 → 截屏/录屏 → 下载素材」串成全自动流水线，供后续 AI 剪辑制作自媒体内容。

**边界**：

- 只在**已破解 + 大气层常驻 sysmodule**的机器上工作，不涉及官方云服务、不碰 Nintendo 账号。
- 不追求实时游戏内串流（那是 SysDVR 级别的独立工程），先解决「可自动取到截图/短视频素材」。
- 控制台是**内网自用**工具，默认不做公网暴露；一旦要暴露必须上鉴权（见 §7）。

## 2. 能力清单与可行性

图例：✅ 现有 v21 已支持 / 🟡 需要新命令但服务权限大概率够 / 🔴 需要探针验证或架构级方案。

### 2.1 文件与存储

| 功能 | 设备端手段 | 状态 |
| --- | --- | --- |
| 浏览 SD 卡目录、看大小 | `fs`（已封装的 `LS`） | ✅ |
| 下载任意文件到本机 | `fs` 分块读 + `GET` | ✅（大文件慢，见 §5） |
| 上传/覆盖文件 | `fs` 写（`PUT`） | ✅ |
| 删除文件/空目录 | `fs`（`DEL`） | ✅ |
| 新建目录、移动/重命名 | `fs`（`MKDIR` / `MV`） | ✅ v22 实测 `rc=0` |
| 看剩余空间 | `fsFsGetTotalSpace/FreeSpace`（`INFO`） | ✅ |
| 相册浏览（`/Nintendo/Album` 按日期子目录） | 同 `LS` | ✅ |
| 相册下载 / 删除 / 批量导出 | 同 `GET` / `DEL` | ✅ |
| 截图文件整理（挑选、重命名、打包） | 控制台侧完成 | ✅ |

### 2.2 应用与系统管理

| 功能 | 设备端手段 | 状态 |
| --- | --- | --- |
| 安装 nsp（本体/DLC/更新） | `ncm` + `ns`（P3 已跑通） | ✅ |
| 已安装应用列表（TitleID、版本、类型、位置） | **`ncm` 元数据**（`ns` 读接口 `0xe401` 不可用） | ✅ v24 实测 697+2 条 <0.2 s；名字靠控制台按 TitleID 反查 |
| 卸载应用（本体+更新；DLC 单独） | `ncm` 删内容 + `ncm` 删元数据 | ✅ v25 实测 `metas=1 contents=2`，本体不受影响；`ns` 删记录 `0xe401` 可忽略 |
| 重启 / 关机 / 睡眠 | `spsm` | 重启 ✅ / 关机 ✅（`PWR OFF`）/ 睡眠 ❌（无服务级接口，只能靠系统自动休眠） |
| 电量、充电状态、温度 | `psm` / `ts` | 电量、充电 ✅（v22 `PWR`）；温度 `ts=` 初始化成功但读数仍为哨兵值，待查 |
| 当前前台应用是谁 | `ns` / `pm` 查询 | 🟡 |
| 安装历史、失败原因 | 控制台侧任务表 | ✅ |

### 2.3 运行控制（关键、也最容易踩坑）

| 功能 | 候选实现 | 状态 |
| --- | --- | --- |
| 启动指定游戏 | ① `ns` 服务的 LaunchApplication<br>② `appletRequestLaunchApplication`（需 applet 上下文，sysmodule 里未必成立） | 🔴 需探针 |
| 关闭当前游戏 | ① `ns` TerminateApplication<br>② `pm:shell` 查进程 + TerminateProcess | 🔴 需探针 |
| 回到 HOME | 无可靠的服务级注入手段（`hid` 不提供注入） | 🔴 大概率做不到，靠「关闭应用」代替 |
| 等待游戏加载完成 | 轮询「前台应用 + 画面变化」判定，或固定 sleep | 🟡 |

> 结论先说：**启动/关闭游戏是这一批里唯一有真实不确定性的一组**。设计上把它们做成独立探针任务
> （sysmodule 加 `APP LAUNCH` / `APP EXIT` 两条命令，先用固定 TitleID 在真机验证），
> 验证通过才把它接进自动化场景；不通过就退化成「用 HOME 键手动 + 控制台负责其余全流程」。

### 2.4 截屏与录屏

| 功能 | 方案 | 状态 |
| --- | --- | --- |
| 截屏（PNG/JPEG 落 SD） | `appletSaveCurrentScreenshot` / `caps:su` | ❌ **v22 实测不可行**：`0x1159` + `0x66cce`，后台 sysmodule 没有 applet 图层、`caps:su` 也不授权。**2026-12-22 根因解码**：`0x1159` = libnx `Module_Libnx(345)/LibnxError_NotInitialized(8)`（libnx `applet.c` IPC 宏先查 `serviceIsActive`，sysmodule 未调 `appletInitialize`、会话为空，本地直接返回 NotInitialized，IPC 未发出）；`0x66cce` = 模块 206 / 描述 822，`smGetService("caps:su")` 服务端拒绝该非 applet 调用方。applet 上下文复测：`appletSaveCurrentScreenshot` 返回 0x0 但系统弹「无法截屏」且相册不落盘（假成功，见 §9） |
| 连拍（定时 N 张） | 依赖上面的截屏 | ❌ 随截屏一起否掉 |
| 短录屏 | ~~方案 A：循环截屏 + ffmpeg 合成~~（截屏不可行，前提没了）<br>方案 B：SysDVR 式实时抓帧（要 hook 显示链路，工程量大，单独立项）<br>**方案 C（当前主路线）**：系统自己截屏/录 30 s 落 `/Nintendo/Album`，控制台负责批量搬运 + 代码合成 | B 缓做，C 立刻可用 |
| 素材回传 | 小文件走 `GET`；大文件走新增的 `PULL <path> <url>`（设备主动 POST 到控制台），绕开 `GET` 慢的问题 | 🟡 |

### 2.5 自动化与素材流水线

| 功能 | 说明 |
| --- | --- |
| 场景（Scene） | 一串有序动作：推送安装 → 启动 → 等 N 秒 → 截屏 x 张 → 退出 → 打包下载 |
| 任务编排 | 复用现有单线程 job 队列，场景就是「子任务列表 + 顺序执行」 |
| 素材库 | 控制台侧按「时间 / 设备 / 场景 / 游戏」归档，网页可预览、可打包下载 |
| 交给 AI 剪辑 | 素材目录结构固定 + 输出 `manifest.json`（游戏名、时段、帧率、时长），供下游剪辑脚本直接消费 |

## 3. 协议扩展（设备端 v22 → v24）

现有 v21 命令：`PING / INFO / REBOOT / PUT / GET / LOG / CPY / LS / DEL / DL / NSPI / INSTALL / PUSH`。
新增（全部进 job 队列，除 `PING`/`REBOOT` 保持即时）：

| 命令 | 语义 | 阶段 |
| --- | --- | --- |
| `MKDIR <path>` | 建目录 | P6 |
| `RMDIR <path>` | 删 `/switch/agent/` 下**空目录**（v44；非空/文件/越界拒绝，不递归删除） | E3 |
| `MOVE <src> <dst>` | 移动/重命名 | P6 |
| `APP LIST` | 已安装应用（TitleID、类型、版本、大小、名字） | P6 |
| `APP UNINSTALL <title_id>` | 卸载（默认连 DLC/更新一起清） | P6 |
| `PWR` | 电量、是否充电、温度 | P6 |
| `SHUTDOWN` / `SLEEP` | 关机 / 睡眠 | P6 |
| `SHOT [path]` | 截一张到 SD，返回路径与大小 | P7 |
| `SHOTN <n> <interval_ms>` | 连拍 N 张 | P7 |
| `PULL <path> <url>` | 设备把文件 POST/ PUT 到控制台（大文件回传） | P7 |
| `APP LAUNCH <title_id>` | 启动应用（探针，验证通过才进场景） | P7 |
| `APP EXIT` | 关闭当前应用（探针） | P7 |
| `REC START / REC STOP` | 录屏（方案确定后定协议） | P8 |

协议约定沿用 v21：一行命令 + 明细走后续行，job 内串行；`PING` 永远可打断查询状态。

- **v35 协议补充（2026-12-22）**：`POST /api/devices/me/heartbeat` 的 payload 新增 `battery`（0-100 或 null）与 `charging`（bool 或 null），由 `psm` 读取；`firmware=v35`；`PING` 返回 `PONG v35 ...`。心跳请求 `CURLOPT_TIMEOUT=8s`、`CONNECTTIMEOUT=5s`，失败后 3 s 快速重试（成功仍按 `remote.conf` 的 `poll_interval_s`）。`spsm` 命令 2 经核对 SwIPC 为 `Unknown2`，不是开关自动休眠的接口，`AWAKE ON/OFF` 与 `awake.flag` 不产生实际保活效果，锁屏休眠仍会断网。

- **v36 文件传输协议补充（D1，2026-12-22，待真机验收）**：设备不再经 8099 `PULL` 命令回传大文件，改为平台建 `device_transfers` 记录、设备周期轮询 `/api/devices/me/transfers` 领取任务：
  - 待办负载 `{id, direction:"upload"|"download", device_path, file_name, size?, ticket?}`；`upload` 设备读本地文件按 256 KiB 分片 `POST /me/transfers/{id}/upload?offset=`（原始字节），完成后上报 `sha256/size`；`download` 平台暂存就绪后设备 `GET /me/transfers/{id}/file`（支持 Range）续传到 `<target>.tsbtmp`，校验大小与 SHA-256 后删旧目标并 `fsFsRenameFile` 原子替换，失败清理临时文件、不在用户目录留残留。
  - 上报 `POST /me/transfers/{id}/report`：`{state, progress?, size?, sha256?, result_msg?}`；状态 `queued/downloading/uploading/done/failed/canceled`；平台在 `done` 时复核大小/哈希，不一致置 `failed`；票据 TTL 2 h 过期、终态清空哈希，重放偏移不连续 409。`firmware=v36`，`PING` 返回 `PONG v36 ...`。

- **v37 `APP EXIT` 协议补充（D2，2026-12-22，待真机验收）**：`APP EXIT` 回传首行 `APP EXIT status=<状态> rc=0x<错误码> pgl_init=… pgl_pid=… pgl_term=…`，第二行 pmshell 明细，末行 `APP EXIT END`。状态枚举：`no_foreground`（两条路径都取不到前台 pid，桌面/无前台应用，未执行终止）、`exited`（至少一条路径 terminate 返回 0，进程已被强杀）、`failed`（取到 pid 但 terminate 非 0，`rc=` 带明确错误码，优先 pgl 错误码）。已知行为：`pglTerminateProcess` 为直接终止进程，系统可能弹「软件已关闭」错误框，需按 OK 后回桌面；`pmshell` 在 sysmodule 上下文通常取不到 application pid，不可用。平台侧 `GET /api/devices/{id}/apps` 把最近一次 `APP LIST` 回传按目录库 TitleID 关联名称/封面/版本/大小，未命中保留 TitleID 并标记未收录。`firmware=v37`，`PING` 返回 `PONG v37 ...`。

- **v38 稳定性与安全协议补充（D5，2026-12-22，待真机验收）**：
  - **TLS 校验**：七处出站 curl（心跳/任务回写/任务拉取/上传分片/上传回写/下载拉取/下载 NSP）统一经 `applyTlsOpts`；`tls_verify=on/auto` 开启时 `VERIFYPEER=1 / VERIFYHOST=2` 并带 `CURLOPT_CAINFO`。`auto` 模式下 SD 无 bundle 时回落不校验（兼容未配 bundle 的旧卡）；bundle 缺失时握手不会因缺根 CA 直接失败。设备 RTC 时间明显偏差会触发证书有效期校验失败。
  - **空闲轮询退避**：任务线程基值 4 s / 上限 60 s，传输线程基值 5 s / 上限 60 s，空闲指数翻倍；有任务、待回写或心跳响应带 `"wake":true` / `"command"` 时立即回基值。`PING` 末尾新增 `ti=<任务线程当前间隔 s> tri=<传输线程当前间隔 s> tls=on|off`。`firmware=v38`，`PING` 返回 `PONG v38 ...`。
  - **v48 任务通道长轮询（2026-12-24，H1）**：任务轮询与心跳解耦——心跳间隔仍由 `remote.conf` 的 `poll_interval_s`（默认 15s）控制，任务线程独立节奏。任务拉取改为 `GET /api/devices/me/tasks?wait=18`（平台长轮询，派发即唤醒在途请求）；任务线程空闲退避收紧到基值 **2s** / 上限 **10s**，忙时（上一轮执行过任务）回包后立即连拉（间隔 0），有待重试回写回到基值；任务请求 curl 总超时 25s（大于 wait 留余量）。`firmware=v48`，`PING` 返回 `PONG v48 ...`；旧设备不带 `wait` 保持立即返回兼容。
  - **保活 R&D**：见 §13.16；sysmodule 上下文无可用系统级保活接口，本轮不提供「远程保持唤醒」开关。

- **v44 升级/崩溃防护协议补充（E3，2026-12-23，本地候选；待真机验收）**：
  - **`RMDIR <path>`**：仅允许删除 `/switch/agent/` 下空目录（可清理探针残留 `/switch/agent/tsb_v43_probe`）。先 `fsFsGetEntryType` 判类型（文件回 `RMDIR ERR notdir`），再枚举条目确认非空（非空回 `RMDIR ERR nonempty`），最后 `fsFsDeleteDirectory`；不递归删除。拒绝 `/`、`/switch`、agent 根、系统路径、`..`/`.` 穿越、反斜杠、空段、超长路径，分别回 `RMDIR ERR path_scope / path_escape / path_empty / path_long`。成功 `RMDIR rc=0x00000000`。
  - **心跳崩溃现场**：`POST /api/devices/me/heartbeat` payload 可选 `crash`（字符串或 `{source, text}`），平台解析错误码（如 `2168-0002`）/hex 结果码（如 `0x4a8`）/Program ID，脱敏限长后落 `device_events`；解析失败隔离为 `device_crash_parse_failed`（info），不阻塞心跳。
  - **设备自上报端点**：`POST /api/devices/me/crash`，body `{text, source?, firmware?}`（设备 token 鉴权）；预留供后续 sysmodule 主动上报崩溃现场。v45 起 sysmodule 已经心跳可选 `crash` 对象上报本 PID 转储（见 v45 段），`/me/crash` 端点仍为预留。
  - **升级/回滚纪律**：deploy 前先备份当前 `exefs.nsp`（版本/大小/sha256 入清单与审计 JSONL）；升级后核对 `PONG v44`/心跳 `firmware=v44`/`sd=1`/`tls=on`；失败回滚到保留的 v43（v41 兜底）；**严禁自动关机**，8099 未恢复先等待重试、不二次重启。

## 4. 控制台（Web）信息架构

```
设备       设备卡：在线点/版本/电量/温度/SD 可用/运行时长，操作：重启·关机·睡眠·重连
应用       已安装列表（图标位、名字、TitleID、版本、大小）+ 卸载；顶部「安装」入口复用游戏库
文件       SD 卡双栏浏览器：目录树 + 文件表（大小/时间），支持上传、下载、删除、新建目录、重命名
相册       /Nintendo/Album 缩略图墙：多选导出、删除、一键打包
自动化     场景编辑器 + 运行记录 + 实时日志
素材       素材库（截图/录屏/打包产物），可预览、批量下载、生成 manifest
库         现有游戏库（推送安装）
任务       现有任务队列，扩展显示场景子步骤
```

每个危险操作（卸载、删除目录、关机）都要二次确认 + 写操作日志，日志落 `console/audit.log`。

## 5. 关键技术风险

1. **大文件回传慢**：实测 sysmodule `GET` 约 550 KB/s，一段 30 s 的 720p 视频就够呛。
   对策：新增 `PULL`（设备主动上传），并在设备端用更大缓冲 + 连续读；实在不行退到「拔卡拷」。
2. **截屏服务权限**：`caps:su` 是给有截屏权限的进程用的，sysmodule 未必能直接调。
   对策：v22 先做探针版（只加 `SHOT`），真机验证失败再换 `vi` 抓 framebuffer（后者更底层、兼容性更差）。
3. **启动/关闭应用**：见 §2.3，探针优先，不做承诺。
4. **息屏掉 Wi-Fi**：今晚反复出现，设备息屏后几十秒~几分钟不可达。
   对策：控制台任务已支持「等待设备上线」（默认 30 分钟）；长期要看能否在 sysmodule 侧阻止/唤醒网络，
   或让用户把「自动休眠」设得更长。
5. **危险操作集中**：一个能删 SD 卡、能卸载游戏的网页必须要么只绑 127.0.0.1，要么带 token（§7）。

## 6. 实施阶段

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| P6 文件与应用管理 | `MKDIR`/`MOVE`/`APP LIST`/`APP UNINSTALL`/`PWR`/`SHUTDOWN`/`SLEEP` + 控制台「文件」「应用」「设备操作」三个面板 | 网页上能浏览/上传/下载/删除 SD 文件、能卸载一个测试游戏并看到主页图标消失、能重启设备 |
| P7 素材 | `SHOT`/`SHOTN`/`PULL` + 控制台「相册」「素材」+ `APP LAUNCH`/`APP EXIT` 探针 | 网页一键截图并下载到本机；场景「启动游戏→截 5 张→退出」能跑通 |
| P8 视频与流水线 | 录屏方案落地（先 A 方案：连拍 + ffmpeg 合成）、场景编辑器、manifest 输出 | 一条场景产出可直接喂给剪辑脚本的素材目录 |

**P7/P8 进度（2026-12-21）**：console 侧相册素材搬运、一键成片（`/api/asset/pull` + `/api/asset/compose`）与启动游戏链路已落地并真机验证；**尚未实现**：场景编辑器、素材 `manifest.json` 输出、录屏（见 17-backlog B4）。

**P6 进度（2026-12-21）**：设备文件部分已落地并真机验证——控制台新增「设备文件」面板，
基于 v21 现成命令实现目录浏览、单文件下载、上传、删除，实测 `/switch/agent` 与 `/` 均正常，
上传 19 B 文本 → 设备侧 `OK rc=0x00000000`，删除需 `confirm` 与路径完全一致才执行。
设备行同时加了「重启」（走已有 `REBOOT`）。**尚未落地**：`MKDIR`/`MOVE`/`APP LIST`/`APP UNINSTALL`/`PWR`/`SHUTDOWN`/`SLEEP`，
这些要等 sysmodule v22。

**先做 P6**，因为它的设备端命令都是「已有服务权限的延伸」，成功率高；P7 的截屏探针与 P6 并行准备。

## 7. 安全与鉴权

- 默认监听 `127.0.0.1`；要跨机访问时用 `--host 0.0.0.0 --token <随机串>`，所有 `/api/*` 校验 `X-Token`。
- 危险接口（卸载、删除目录、关机）额外要求请求体带 `"confirm": "<title_id 或路径>"`，避免误点。
- 审计日志：时间、来源 IP、操作、目标、结果，写 `console/audit.log`，网页可查最近 200 条。
- 不做「格式化 SD」「删系统分区」这类操作，代码层面直接拒绝对 `/Nintendo/Contents` 之外的系统路径写入。

## 8. 与现有文档的关系

- 本文件是 **P6 之后的需求与设计来源**，改动要先改这里再改代码（见 `AGENTS.md` 的文档同步规则）。
- 设备端实现细节、踩坑记录继续放 `device-agent/README.md` 与 `device-agent/console/README.md`。
- **面向新用户的安装与使用教程**在 [`../device-agent/GUIDE.md`](../device-agent/GUIDE.md)：
  前置条件、SD 卡部署、启动控制台、添加设备、各面板日常操作、边界与 FAQ；设计结论与真机证据仍以本文件为准。
- 平台侧（做种盒子）需求仍以 `docs/01-requirements.md` 为准，两者互不覆盖。


## 9. v22–v25 探针与实装结果（2026-12-21 真机）

| 版本 | 内容 | 真机证据 |
| --- | --- | --- |
| v22 | `PWR` / `APP LIST`（ns 版）/ `APP NAME` / `APP DEL` / `SHOT` / `MKDIR` / `MV` | `PWR battery=100 charger=2`；`APP LIST` 回 `rc=0xe401`（ns 不可用）；`SHOT applet=0x1159 capssu_init=0x66cce` |
| v23 | `APP LIST` 改走 `ncm`，加 `APP NAME` 单独探针 | `0xe401` 反复确认，`ncm` 版能列但只看到 96 条（缓冲不够） |
| v24 | 列表缓冲 96 → 1024，加 `# <storage> wr/tot` 汇总行 | SD 697 条 + NAND 2 条，0.19 s，五款自装游戏全部在列 |
| v25 | 卸载 id 语义收敛：本体 `[tid, tid+0x7FF]`、DLC 精确单 id | 删 DLC `010081A00EE63001` → `metas=1 contents=2`，本体与更新保留（v22 版本会误删同基座 3 个 DLC） |

**能力定性的变化（相对 §2）**：文件与存储、应用管理、电源基本全部✅；**截屏/录屏整组否掉**，
素材流水线从「程序自动采集」调整为「系统采集 + 程序搬运与合成」，见 §2.4 与 §6 的 P7。

产物：`device-agent/sysmodule/sym-v25.nsp`（198,511 B，sha1 `c5fafffc87c1cba5f465de25e2a82dbfaff449ef`）。


## 10. P7 进度：素材搬运（2026-12-21）

「自动截屏」被否掉之后，素材流水线改成**系统采集 + 程序搬运**，这一半已经通了：

| 能力 | 实现 | 状态 |
| --- | --- | --- |
| 相册目录浏览（年/月/日，带条目数与体积） | `GET /api/album` | ✅ 真机 86 KB 截图验证 |
| 单张/单个视频下载 | `GET /api/fs/download` | ✅ |
| 整个相册目录打包下载 | `GET /api/album/export` → `/api/album/zip` | ✅ zip 86163 B，`unzip -l` 对得上 |
| 目录新建 / 改名移动 | `/api/fs/mkdir`、`/api/fs/rename`（v22 `MKDIR`/`MV`） | ✅ |
| 删除文件夹 | 设备 `DEL` 对目录回 `0x202` | ❌ 不做，只删文件 |

下一步（P7 后半）：素材入控制台的「素材库」+ 自动命名（游戏/时间/序号）+ 一键交给
代码合成流水线（ffmpeg 拼接、加字幕、导出竖版），对应 §2.5 的「素材工厂」。


### P7 后半：素材库与代码合成（2026-12-21 已通）

| 能力 | 实现 | 状态 |
| --- | --- | --- |
| 相册素材入库（按游戏/时间自动命名） | `POST /api/asset/pull` | ✅ 86 KB jpg → `回旋镖/回旋镖-20261221-034257-01.jpg` |
| 素材库浏览 | `GET /api/assets` | ✅ |
| 图片 → 轮播视频 | `POST /api/asset/compose`（ffmpeg concat） | ✅ 4.0 s / 1080×1920 / h264 / 25,796 B |
| 视频 → 拼接 | 同上（`concat` 模式，统一转竖版） | ✅ 同一套滤镜，未单独造长视频样本 |
| 素材/成片下载 | `GET /api/asset/file`（限素材库内） | ✅ |

口径仍是「代码合成、不用文生视频模型」：ffmpeg 出片，参数固定 1080×1920 / h264 / yuv420p / faststart。


### P7 真素材长链路（2026-12-21，v26 + 混剪）

用户在 Switch 里录了 1 段 5 s 视频 + 8 张截图，用来把「相册 → 素材库 → 成片」整条链路压到真数据上跑。
结论：**链路通，但素材搬运的网络侧走不通，必须走 USB MTP**。

| 环节 | 结果 |
| --- | --- |
| SD 卡 `sdmc:/Nintendo/Album` | 只列出 `2020/10/17` 一张 86 KB 旧图，新素材不在 |
| v26 新增 `LSN`/`GETN` 读 NAND（BIS user 分区，`FsBisPartitionId_User`） | NAND 根有 `Album` 但**空**；`/Nintendo/Album` 回 `0x202` 不存在 |
| USB「管理相册」MTP（Switch 连 GPD） | `此电脑\Nintendo Switch\Album\TorrentShopNX` 下 9 个文件全在 ✅ |
| 搬运到 Mac | 9 个文件经 CDN 短链下载，按字节数还原原始文件名 ✅ |
| 代码混剪（`mix` 模式） | 9 段 → 20.9 s / 1080×1920 / 30 fps / 602,097 B，耗时 5.2 s ✅ |

**为什么网络侧看不到**：新素材落在 `Album/TorrentShopNX` 子目录（应用自建的相册子目录），
而 v26 的 `LS`/`LSN` 只扫到 `Album` 这一层；SD 与 NAND 两个分区都没有 2026 年的条目。
这条结论说明：**远程取素材目前依赖「设备上点开 USB 管理相册 + 主机侧复制」这一步人工动作**，
不是纯网络闭环。要做成无人化，得先定位这套相册的真实挂载点（后续单独查）。

**混剪规格**：每个素材先归一化成 1080×1920 / 30 fps / yuv420p / 48 kHz 立体声片段
（图片 `-loop 1 -t 2`，视频保留原音轨、无音轨补静音），竖屏处理用「放大模糊背景 + 居中前景」，
最后 concat 重编码 + `+faststart`。按文件名的 Switch 时间戳顺序串联，段间硬切。

产物：`device-agent/sysmodule/sym-v26.nsp`（构建产物 199,318 B，sha1 `1fcec9cb0bbe45d21036a6b0a6bbca2bce6b333c`；
卡上部署的是它的 nsp 封装版 199,215 B），源码 `source/main.c` sha1 `7e3faaa048fad15d2972b2976956751c640ce61b`。


### 相册真实位置找到了（2026-12-21，v27 `TREE`）

上一节说「网络侧看不到素材」，根因不是我们的 `LS` 写错，而是**相册根本不在 `sdmc:/Nintendo/Album`**：

| 路径 | 内容 | 说明 |
| --- | --- | --- |
| `sdmc:/Nintendo/Album` | 只有 `2020/10/17` 一张旧图 | 系统 SD 的相册，几乎空 |
| `sdmc:/emuMMC/SD00/Nintendo/Album` | 2021→2026 全套，`2026/12/21` 有 11 个文件（4.0 MB） | **真相册在这里** |
| NAND `Album` | 空 | 与相册无关 |

这台机器是**文件版 emuMMC**（`/emuMMC/SD00`），相册跟着 emuMMC 的 NAND 走。所以取素材不需要 USB MTP，
`LS/GET/TREE` 走网络就能读全：

- `POST /api/asset/pull` 拉 `2026/12/21` 的 11 个文件：**2.2 s**，不用人碰机器
- 控制台 `/api/album` 改为按 `["/emuMMC/SD00/Nintendo/Album", "/Nintendo/Album"]` 顺序探测，命中哪个用哪个

顺带修正一条：之前经 MTP 复制出来的 5 s 视频只有 1,573,636 B，**网络取到的是 2,359,624 B**（完整版），
说明 MTP 那次复制被截断了。素材一律以设备直读为准。

### 录屏素材实测（2026-12-21，方案 C 取证）

相册 `/emuMMC/SD00/Nintendo/Album/2026/12/21` 现有 1 段系统录屏 + 10 张截图：

| 项 | 实测值 |
| --- | --- |
| 录屏文件 | `2026122103442600-….mp4`，2,359,624 B |
| 源规格 | h264 / 1280×720 / 60 fps / 时长 4.87 s |
| 网络搬运 | `GET` 直读 **1.3 s** 拉回完整字节，`file` 识别 ISO Media MP4 v2；sha1 `2763c6b35adb…` |
| 截图 | 10 张 jpg（82 KB–240 KB） |

**方案 C 口径固化**：不做主动 `REC START/STOP` 设备端协议；素材由手柄录制键落 emuMMC 相册，
控制台经网络批量搬运入库，再由既有 ffmpeg 流水线归一化到 1080×1920 / 30 fps / yuv420p / AAC 竖版成片。
源素材是 720p60，合成时按既有 `VERTICAL_VF` 统一降帧到 30 fps，不保留 60 fps。

### 「远程启动游戏」这条路拆开了（2026-12-21，v27 探针 + tlaunch 实测）

先说结论：**纯 sysmodule 永远开不了游戏，但 applet 侧一行代码就能开**。

| 调用方 | API | 真机返回 | 结论 |
| --- | --- | --- | --- |
| sysmodule | `pmshellLaunchProgram(0, {tid, None/Sd/Nand})` | `0xac000a08` / `0xac47d802` / `0x408` | ❌ 全拒 |
| sysmodule | `pmshellLaunchProgram` 扫 6 存储 × 3 标志共 18 组 | `0xa2400a08` / `0xa307d802` / `0x408` | ❌ 全拒 |
| applet（相册 hbmenu 里跑的 nro） | `pmshellLaunchProgram` 同上 | 同 sysmodule | ❌ 一样被拒 |
| **applet** | **`appletRequestLaunchApplication(tid, NULL)`** | **`0x0`，游戏真的起来了** | ✅ **可用** |
| applet | `appletSaveCurrentScreenshot()` | `0x0` 但系统弹「无法截屏」且相册没落盘 | ❌ 假成功（applet 会话在位，IPC 已发出，但截图权限/图层被系统拒绝） |

`pmshellLaunchProgram` 只服务 qlaunch 这条链路，跟「谁在调用」关系不大；真正被系统接受的是
`appletRequestLaunchApplication`——这也是 libnx 文档里写明「AppletType_LibraryApplet 在 5.0.0+ 可用」的那条。

**所以架构是「sysmodule + applet 伴生」双层：**

- sysmodule（`010000000000bda2`，常驻）：装机、文件、状态、保活、素材搬运、`RUN/PWR/APP DEL` 这些
- applet 伴生 `tseed-bridge`（`/switch/tseed-bridge.nro`，相册 hbmenu 里跑）：唯一能「启动某个游戏」的角色
- 两者不直接通信，用一个文件队列：`sdmc:/switch/agent/queue.txt`，每行 `16进制TitleID 名字`
- bridge 每 0.5 s 读队列，读到就把该行消费掉、请求系统启动该游戏；同时每 2 s 写心跳
  `sdmc:/switch/agent/bridge.beat`（`tick 已启动次数`），Web 端看心跳数字变不变就知道它还在不在前台

Web 侧对应 `/api/launch`：

- `GET  /api/launch?ip=` → `{queue:[...], bridge:{alive,tick,launched,reason}}`
- `POST /api/launch {ip,tid,name,action:"now"|"append"|"clear"}` → 写队列
- 控制台「已安装应用」每行加了「▶ 启动 / +队列」，顶部有「检查驾驶舱」

**无人值守的真实边界（写清楚，别自欺）：**

| 环节 | 能不能全自动 | 原因 |
| --- | --- | --- |
| 装机/卸载/传文件/删改 SD/NAND | ✅ | sysmodule，已验 |
| 重启设备、看电量与剩余空间 | ✅ | sysmodule，已验 |
| 重启后不睡眠掉网 | ❌ | 系统锁屏休眠后 Wi-Fi 断开；`spsm` 命令 2 并非关自动休眠接口，`awake.flag` 实际无效（2026-12-22 真机复核） |
| 锁屏 → 桌面那一下 | ❌ 要人按 3 下 A | 那是系统选择用户界面，在 sysmodule 之前 |
| 启动某个游戏 | ✅（条件：bridge 在前台） | `appletRequestLaunchApplication` |
| 游戏运行中由 Web 切下一个游戏/截图/录屏 | ❌ | applet 与 application 互斥，游戏一起来 bridge 就被系统关掉；系统截图接口只给 qlaunch；sysmodule 两路径返回码根因见 §2.4，applet 上下文探针待真机复测（§13.15） |
| 把相册里的截图/录像收回来 + 合成成片 | ✅ | `/api/asset/pull` + `asset_compose_mix` |

也就是说：**「素材采集」这一步只能靠手柄上的截图/录制键（这本来也是创作动作）**，其余全链路都能坐在电脑前点完。


## 11. B4 场景编排与素材 manifest 模型定稿（2026-12-21）

> 本节是 P8 实现前的设计定稿：先把「场景动作模型」「素材目录结构」「`manifest.json` 契约」定死，再由实现侧按 §11.7 拆步落地。
> 一切动作类型都必须落在 §10「无人值守边界」表已验证的能力范围内；被否掉的能力（游戏内自动截图/连拍/主动录屏）不进动作白名单。

### 11.1 场景定位

一条「场景（Scene）」= **面向一次创作任务的有序动作序列**，典型形态：

```
装机/推送（可选）→ 启动游戏（bridge 已在前台）→ 等待 N 秒（玩家上手/手动采集）
→ 把相册素材收回素材库 → 合成竖版成片 → 记录运行结果
```

场景**不**负责游戏内自动采集：素材由手柄截图/录制键落 `/Nintendo/Album`（emuMMC 路径见 §10），场景只做「编排、等待、搬运、合成、归档」。

### 11.2 场景 JSON 模型

场景定义（持久化在 console 配置目录 `scenes.json`，与 `devices.json` 同级，gitignore 不入库）：

```json
{
  "id": "scene-20261221-01",
  "name": "PICO PARK 首局素材",
  "device": { "ip": "10.0.99.229", "alias": "PC 房 Switch" },
  "title_id": "01004EA00DF70000",
  "game": "PICO PARK",
  "on_error": "abort",
  "steps": [ /* 见 11.3，有序 */ ],
  "created_at": "2026-12-21T03:42:57+08:00"
}
```

| 字段 | 说明 |
| --- | --- |
| `id` | 场景唯一标识，`scene-<时间>-<序号>`，新建时生成 |
| `name` | 场景展示名，编辑器里可改 |
| `device` | 目标设备 `ip` + `alias`；缺省取 `devices.json` 当前默认设备 |
| `title_id` / `game` | 目标游戏（可空，纯素材搬运场景不需要） |
| `on_error` | `abort`（任一步失败即中止整场景）/ `continue`（失败记为 skip，继续后续步骤），默认 `abort` |
| `steps[]` | 有序动作列表，见 11.3 |

每个运行步骤（运行期状态，不落 `scenes.json`，进 job 与事件流）：

```json
{
  "id": "s1",
  "type": "launch",
  "params": { "title_id": "01004EA00DF70000", "name": "PICO PARK" },
  "state": "done",
  "started_at": "…", "finished_at": "…",
  "msg": "last_launch rc=0x0",
  "output": { "group": null, "video": null }
}
```

`state` 取值：`pending` → `running` → `done` / `skip` / `fail`。

### 11.3 动作类型白名单

只允许下列类型；后端做白名单校验，未知类型直接拒绝保存。**参数沿用现有接口语义**，不新增设备端命令。

| `type` | 作用 | 参数 | 复用现有能力 | 真机边界 |
| --- | --- | --- | --- | --- |
| `launch` | 经 bridge 队列拉起游戏，轮询 `last_launch.txt` 判成功 | `title_id`, `name` | `POST /api/launch` 写队列 + `last_launch()` 回读 | 条件：bridge（LibraryApplet）已在前台；游戏起来后 bridge 被系统关闭，后续步骤不能再依赖 bridge 通道 |
| `wait` | 等待固定秒数，或等到设备上线 | `seconds`（二选一）/ `until: "online"` | 现有 `ping()` 上线探测 | 纯等待，不触发采集 |
| `pull_album` | 把相册某目录（或最新一天）收进素材库，产出一个 group | `path?`、`day?`、`tag`、`filter?`（扩展名/图片视频过滤） | `asset_pull()` | 目录取真实相册路径（emuMMC 优先，见 §10）；网络读不到时回传明确错误，不静默 |
| `compose` | 对指定素材组合成竖版 mp4 | `group`、`mode?`（`auto`/`slideshow`/`concat`/`mix`） | `asset_compose()` | 输出规格固定 1080×1920 / 30 fps / yuv420p / AAC 48k，见 §10 混剪规格 |
| `exit_app` | 发 `APP EXIT` 经 pgl 强杀当前前台应用 | 无参数 | `dev_app_exit()` 发命令并解析 pgl/pid/term rc | 强杀非干净退出：系统可能弹「软件已关闭」错误框需按 OK；桌面无前台应用提示未终止；pmshell 取不到 pid 不可用（真机闭环见 13 D17） |
| `note` | 仅写一条标注到运行记录（不操作设备） | `text` | 事件日志 | 便于在素材归档时留创作备注 |

**退出应用路径的真机结论（2026-12-21，v28 `APP EXIT`，PICO PARK 前台，fg=`01004EA00DF70000`）**：`pmdmnt` 无终止接口；终止只能走 `pglTerminateProcess(pid)` / `pmshellTerminateProcess(pid)` / `pmshellTerminateProgram(tid)`。实测 pgl 路径 `init=0x0`、`pid=0x86`、`term=0x00000000`，游戏进程被终止、`fg=0` 回桌面；pmshell `init=0x0` 但取不到 pid，不可用。**权限墙不对称**：§9 `pmshellLaunchProgram`（启动）18 组全拒，但 `pglTerminateProcess`（终止）经 pgl 服务可用。退出为强杀，不承诺干净退出，保留「提示用户按 HOME」的人工兜底。台账见 13 D17。

**明确不做（不进白名单）：**

- 主动截屏 / 连拍：sysmodule 无 applet 图层、`caps:su` 不授权（`0x1159` / `0x66cce`），已被否掉。
- 主动录屏（`REC START/STOP`）：无对应设备端协议；素材走系统录制键落相册 + 程序搬运合成（§2.4 方案 C）。
- 游戏运行中由 Web 切下一个游戏：applet 与 application 互斥。

### 11.4 执行语义与持久化

- **队列复用**：沿用现有单线程 job 队列（`new_job`/`run_job`）。一次场景运行 = 一个 job，`steps` 在 job 内顺序执行；不引入并发步骤。
- **状态回写**：每步进入 `running` 时记 `started_at`，结束记 `finished_at` 与 `msg`/`output`；整场景进度（`done/total`）与现有 job 字段对齐。
- **事件流**：步骤开始/结束/失败都写进 `/api/events` 同源事件流，前端实时日志按步骤展示。
- **失败策略**：按 `on_error`——`abort` 时后续步骤标 `pending` 不执行；`continue` 时失败步标 `skip` 并继续。
- **设备等待**：`wait until: online` 与现有 `run_job` 等上线逻辑一致（默认等设备 `wait_device_s`，超时判 fail）。
- **持久化**：场景定义存 `scenes.json`；运行记录只落事件/日志，不入库；成片与素材在素材库目录（§11.5）。

### 11.5 素材目录结构与 `manifest.json`

目录沿用现有素材库布局，不改名规则：

```
<assets_root>/                         # 默认 ~/Movies/tseed-assets，可配置
├── <group>/                           # 一组素材，= pull_album 的 tag / 时间戳
│   ├── <group>-<YYYYMMDD-HHMMSS>-01.jpg
│   ├── <group>-<YYYYMMDD-HHMMSS>-02.mp4
│   └── manifest.json                  # 本节契约，入库时写骨架，合成后回填 output
└── _out/                              # 成片输出（既有约定）
    └── <group>-mix-<时间>.mp4
```

`manifest.json` schema（`schema_version: "1"`）：

```json
{
  "schema_version": "1",
  "scene": { "id": "scene-…", "name": "…", "title_id": "…", "game": "…" },
  "device": { "ip": "10.0.99.229", "alias": "PC 房 Switch" },
  "captured_at": "2026-12-21T03:42:57+08:00",
  "source": {
    "album_dir": "emuMMC/SD00/Nintendo/Album/2026/12/21",
    "transported": "network"
  },
  "spec": {
    "resolution": "1080x1920", "fps": 30, "pix_fmt": "yuv420p",
    "audio": "aac 48kHz stereo", "container": "mp4"
  },
  "inputs": [
    { "file": "…-01.jpg", "kind": "image",  "size": 86120,  "duration_sec": null, "source": "…" },
    { "file": "…-02.mp4", "kind": "video",  "size": 2359624, "duration_sec": 5.0,   "source": "…" }
  ],
  "output": {
    "file": "_out/…-mix-20261221-034510.mp4",
    "mode": "mix", "seconds": 20.9, "bytes": 602097, "inputs": 9
  },
  "notes": ""
}
```

| 字段 | 生成时机 |
| --- | --- |
| `scene`/`device`/`captured_at`/`source`/`spec` | `pull_album` 入库时写骨架 |
| `inputs[]` | 入库时按文件清单写；图片 `duration_sec=null`，视频尽力读时长（读不到留 null） |
| `output` | `compose` 成功后回填；未合成时 `output=null` |
| `notes` | `note` 步骤或编辑器手工填写 |

### 11.6 下游剪辑脚本契约

下游（代码剪辑，不用文生视频模型）只依赖 `manifest.json` + 同目录文件：

- `inputs` 按文件名排序即时间序（文件名内嵌 `YYYYMMDD-HHMMSS` + 序号，沿用现有命名）。
- 图片 `duration_sec=null` 由剪辑器按默认张数时长（现有轮播 2 s/张）处理；视频按时长串联。
- `spec` 是合成归一化口径，下游以此为准，不再各自探测转码参数。
- `output` 为 `null` 表示该组尚未成片，下游只消费 `inputs`。

### 11.7 实现阶段拆分（留给实现侧，不阻塞真机）

| 步 | 内容 | 验收 |
| --- | --- | --- |
| P8-a | 场景定义持久化 `scenes.json` + 后端白名单校验；前端编辑器（步骤列表、动作参数表单、`on_error` 选择） | ✅ 已落地（2026-12-21，console 离线自测）：能新建/保存/编辑一条场景，非法动作类型、非法 TitleID、缺必填参数被 400 拒绝；`scenes.json` 与 `devices.json` 同口径 gitignore |
| P8-b | 场景执行器：复用 job 队列顺序跑 `launch`/`wait`/`pull_album`/`compose`/`note`，步骤状态与事件流回写 | ✅ 已落地：后台线程按序执行，步骤 `pending→running→done/skip/fail`，开始/结束/失败写事件流；`abort` 中止后续、`continue` 失败步标 `skip`；无真机时步骤返回明确错误、线程不崩 |
| P8-c | `manifest.json` 骨架写入 + 合成后回填 `output`；素材组详情接口暴露 manifest；前端只读展示 | ✅ 已落地：`pull_album` 写骨架、`compose` 回填 `output`；`GET /api/assets/<group>/manifest` 只读暴露；素材库行可查看 manifest；视频时长读不到留 `null` |
| P8-d（部分后置） | ① 录屏方案（系统采集主路线，不做主动 REC 协议）；② `exit_app` 真机探针复测 | ① ✅ 2026-12-21 真机取证：emuMMC Album 系统录屏经网络 GET 直读字节完整（见 §10「录屏素材实测」）；② ✅ 2026-12-21 真机闭环：v28 `APP EXIT`，pgl 路径 `pid=0x86` `term=0x0` 成功终止前台游戏（强杀，带「软件已关闭」错误框，OK 后回桌面）；pmshell 取不到 pid 不可用；见 13 D17 |

**真机端到端场景链路（2026-12-21，13 D18）**：真机 v28（`10.0.99.229`，桌面）起 console `8088`，跑场景 `scene-20261221-202033-01`「真机端到端链路」，run 1 `done`：

| 步骤 | 真机结果 |
| --- | --- |
| `note` | 本地记录，`done` |
| `wait 0.5s` | 本地等待，`done` |
| `pull_album` | 相册 `/emuMMC/SD00/Nintendo/Album/2026/12/21`，收回 **11 文件 / 4,039,507 B**，`done` |
| `compose` | auto→mix，11 段（10 图 + 1 视频 4.87s），成片 **704,314 B / 24.90s**，`done` |
| `exit_app` | 桌面态 `pgl_pid=0`（无前台，符合预期），`done` |

`manifest.json`：`inputs` 11、视频 `duration_sec=4.87`、图片 `null`，`output` 回填 `file/mode/seconds/bytes/inputs`，与 ffprobe 实测成片时长一致。`launch` 启动能力真机已验（D16：bridge 前台时队列→启动→前台游戏）；场景内 `launch` 前置是 bridge 已在前台——bridge 是 LibraryApplet，必须 hbmenu 手动拉起，sysmodule 自身起不了 applet（§9 启动权限墙），不属本仓缺陷。

### 11.8 与现有文档的关系

- 本节模型只覆盖 console 侧编排与归档；设备端协议见 §3，真机能力定性见 §9/§10。
- 场景动作不新增 sysmodule/bridge 命令；若后续要主动录屏，需另立设备端探针并先在真机验证。
- 本定稿落地后，`17-backlog` B4 的前置「场景动作模型先在 §6 定稿」即转为已满足。

## 12. 平台→Switch 远程安装流水线（B6 设计稿，2026-12-21）

> 目标：从平台目录选游戏 → 平台 BT 下载 → 转换/分享 → 下发 Switch → 远程执行安装，替代手动拷 NSP；先跑通 Boomerang Fu（`010081a00ee62000`，见 17 B5）。本节是设计与边界定稿，实现按 §12.8 分期；未验证项不写假实现。

### 12.1 目标与触发场景

平台 Web 上对某台已接入 Switch 下发「安装某游戏」；设备拉到任务后自行下载并安装，结果回写平台可查。不要求人拿起手柄，也不要求在 hbmenu 手动选安装器。

### 12.2 现状链路与分段

| 段 | 现状 | 说明 |
| --- | --- | --- |
| ① 目录选游戏 | ✅ | 线上 catalog 聚合 7387 条；Boomerang Fu 为 NSZ 合集（主包+补丁+3 DLC），仅 magnet，无 HTTP 直链 |
| ② BT 下载 | 🟡 | 平台 service 已有 libtorrent 2.1.3 引擎/任务/做种/分享；生产建任务需 admin 登录（只读 `ops@jajabjbj.top` 403、匿名 401） |
| ③ 格式转换 | ❌ | 内置安装器只认 PFS0/NSP，不吃 NSZ；平台/本机/上游 TSNX 树均无现成解压工具 |
| ④ HTTP 分享 | ✅ | `/s/{token}/{path}`；无密码分享靠路径 token 裸 GET，Switch 裸 httpDownload 不带 cookie/自定义头，故分享不能设访问密码 |
| ⑤ 下发通道 | ❌ | service 现无设备/回调模型，与 Switch 8099 无互通代码 |
| ⑥ 远程安装 | ✅ | `PUSH <url> <path>` 一条龙下载+内置安装，DLC 实证 `rc=0`；主包 type80 待实证 |

### 12.3 已核实的硬约束（2026-12-21，不可绕过）

- **网络（E1）：平台无法入站回连 Switch。** 平台在阿里云公网 `47.119.137.242`；Switch 在家内网 `10.0.99.229`（网关 `192.168.2.2`，bridge100），`INFO` 仅回内网 IPv4、无 IPv6 字段；本机在 headscale tailnet `100.64.0.1`，但 Switch 未入网、无公网 IPv6、无穿透。**下发只能走「设备主动出站连平台」的反向通道**（Switch 出站公网 443 可达，`PUSH/DL` 本就主动 GET 外部 URL）。平台侧不做入站回连设计。
- **安装器（E2）：第三方 nro 安装器不能远程拉起。** DBI/Awoo-Installer/Goldleaf/tinwoo 在卡上全部是 hbmenu nro（非已装 application）。§9 权限墙：`pmshellLaunchProgram` 18 组全拒；bridge 仅 `appletRequestLaunchApplication` 按 TitleID 启动已装 application。**远程无法加载 nro 安装器直装 NSZ**，全自动闭环必须 NSZ→NSP 后走内置安装器；第三方安装器仅保留人工 hbmenu 手动兜底。

### 12.4 目标架构（反向出站 + 内置安装器）

```
[平台 box.adep.top]
  catalog 选游戏 → libtorrent 下载 NSZ → 解压 NSP → 无密码分享直链
  设备注册表（device_id / token 哈希 / 心跳 / 能力 / 版本）
  下发任务队列（task_id / device_id / 动作 install / NSP 直链 / 状态机 / 结果）
        ▲ HTTPS 设备主动出站轮询（非平台入站）
[Switch sysmodule]
  周期拉取本设备待办 → 复用既有 PUSH/内置安装 → 回写进度与结果
```

- 设备身份与用户会话/网关签名隔离：独立设备 token，注册时下发，后续请求携带；平台存 token 哈希。
- 平台不主动连设备；所有指令经设备出站建立的连接下发。

### 12.5 平台侧：设备注册表 + 下发任务队列（API 草案，实现时定稿）

鉴权：设备端端点用设备 token；平台管理端点沿用现有 admin/只读会话与网关签名。

| 方法 | 路径 | 角色 | 语义 |
| --- | --- | --- | --- |
| `POST` | `/api/devices/register` | 设备 | 注册（device_id/hostname/能力/固件版本），平台签发设备 token |
| `GET` | `/api/devices/me/tasks?wait=<秒>` | 设备 | token 鉴权，拉取本设备待下发任务（含 NSP 直链、任务参数）。v48 起支持长轮询：`wait>0` 无任务时服务端挂起到「派发唤醒」或超时再返回；平台上限 25s，非法值 400；不带 `wait`（旧设备）立即返回兼容 |
| `POST` | `/api/devices/me/tasks/{id}/report` | 设备 | 回写进度/结果（状态、rc、msg、output、时间戳） |
| `POST` | `/api/tasks/{id}/dispatch` | admin | 把已完成下载/转换的 NSP 分发给指定设备 |
| `GET` | `/api/devices`、`/api/devices/{id}/tasks` | admin/只读 | 设备列表与任务历史 |

下发任务状态机：`queued → dispatched → downloading → installing → done / failed`；设备逐步回写，失败带错误原因。危险动作（卸载等）不在本流水线内；安装动作沿用既有二次确认/审计口径。

### 12.6 设备端：sysmodule 主动出站轮询协议（待真机验证）

- 复用 sysmodule 现有 HTTP/网络栈，新增周期出站轮询（建议 15 s，可退避）；不新增入站监听端口。
- 拉到 `install` 任务后：解析 NSP 直链 → 走既有 `tseed_install_nsp`（`PUSH` 等价路径）→ 回写结果。
- 边界：出站 HTTPS 超时/重试/退避；设备 token 存 SD 配置文件，不硬编码；不突破 §9 启动权限墙；不加载 nro。
- **必须容器编译 + 真机验证后才算落地**（TLS 根证书、出站连通、轮询退避、安装回写逐项实测）；在此之前设备端只定协议草案，不写未验证命令。
- **源码现状核实（2026-12-21）**：`sysmodule/source/main.c` 现有网络栈为明文 HTTP/1.1（`httpConnect` 先 `inet_addr`，失败兜底 `gethostbyname` 可解析域名；`httpDownload` 支持 Range 续传），**无 TLS 客户端、无 JSON 解析**；线程模型为 `writerThread`/`workerThread`（命令队列 `g_job_*`）/`tcpThread`（8099 入站）+ 5 s 主循环 tick。阶段 2 接入点：新增一个 `pollThread` 周期出站 HTTPS 拉取待办，`install` 任务投递进现有 worker 队列复用 `PUSH`/`tseed_install_nsp` 路径，再经出站回写；TLS 走 devkitPro 容器已带的 mbedtls/curl portlib（见 `build_in_docker.sh` 头注）；C 侧 JSON 解析需引入轻量库或手写最小解析；设备身份与平台 base URL 从 SD 配置文件读取（不硬编码）。

### 12.7 NSZ→NSP 转换边界

- 内置安装器 `tseed_install_nsp` 解析 PFS0 头、流式写 NCA；源码无 NSZ/zstd 解包分支。NSZ 须在平台侧（Python）解压为标准 NSP 后再分享。
- 解压产物须过 `NSPI`/内置安装器校验；合集内选片主包 `010081a00ee62000`，补丁/DLC 按需要随附。
- **格式调研结论（2026-12-21，只读未写实现）**：NSZ 外层仍是 PFS0，内部条目为 NCZ（压缩 NCA）。NCZ 前 `0x4000` 字节与原 NCA 头一致（仍加密）；`0x4000` 起为 NCZ Header，含若干 `NCZSECTN` 段（offset/size/cryptoType/cryptoKey/cryptoCounter）与可选 `NCZBLOCK` 块压缩头；其后是 zstd 流，解压回 `0x4000` 偏移。解压不是单纯 zstd：NCA 当初是先解密再压缩，解压后须按段密钥/计数器**重新加密**回标准 NCA，再重建 PFS0 头（更新各文件大小）打包成 NSP。
- **密钥依赖（2026-12-22 调研修正，详见 §14.2）**：NCZ 段密钥与计数器已嵌入 `NCZSECTN` 段表，**解压重建 NSP 本身不需要** `prod.keys`/`title.keys`；keys 仅在压缩 NSP→NSZ、解包 NCA 头（header key 解 key area）或校验标题权利（rightsId/titlekey）时需要。现真机 SD `/switch/prod.keys`、`/switch/title.keys` 属敏感凭据，禁止入库/进提示词/进日志；平台侧转换若需密钥，只经环境变量或 NAS 本地配置文件只读注入，不外泄。备选优先复用现成转换器 `nsz`（nicoboss/nsz，MIT，PyPI `nsz 5.0.0`，依赖 zstandard/pycryptodome）：CLI `nsz -D <file>.nsz` 解压，密钥走 `--keys` 参数或 `$HOME/.switch/prod.keys`、`~/.config/nsz/`；不自研 AES 段处理，最终以真实样本校准产物能否被内置安装器接受。
- 无真实 NSZ 样本前不写解压实现；块/结构解析以样本校准，不臆造格式。
- **实证（2026-12-21，FEVM1 100.64.0.2）**：现成 `nsz 5.0.0` 装于独立 venv `~/.nsz-tool`（隔离生产容器；依赖 pycryptodome+zstandard，清华镜像安装）。真机 keys 经本机中转注入 `~/.switch/`（目录 700 / 文件 600，不入库、不进文档与提示词）。主包 `010081A00EE62000` v0 → NSP 427,753,790 B、补丁 `010081A00EE62800` v1507328 → NSP 303,362,840 B；每条 NCA 均 `VERIFIED`，PFS0 magic 正确，产物落数据卷 `data/1dd5…/Boomerang Fu [NSP]/`。仍待段⑥真机内置安装器实测接受该 NSP；跨机搬运受 tailscale 中继约 16 KB/s（RTT 48ms）阻塞，408 MB 主包短时传不过去。

### 12.8 分期与阻塞前置

- **阶段 1（service 本机可单测）**：设备表 + 下发队列 + 回写 API + 设备 token 鉴权；用假引擎/无真机，单测覆盖注册、轮询、状态机、鉴权拒绝、越权隔离。
- **阶段 2（真机环节）**：sysmodule 出站轮询客户端，容器编译 + 真机验证；NSZ 解压模块（样本校准后）。
- **阶段 3（生产前置）**：admin 登录态建任务、种子 peer 可达性确认、端到端联调主包安装 `rc=0` 且启动不报错。

阻塞前置：① admin 生产登录态（建任务/分享）；② rutracker 种子当前网络有 peer 可下；③ 真机验证 sysmodule 出站（TLS/连通/退避）；④ NSZ 样本校准解压路径。sysmodule/bridge 改动须真机验证，不新增未验证设备端协议。

## 13. 预配设备、配置包下发与设备状态面板（B6 阶段 1.5/2 设计定稿，2026-12-22）

> 本节解决 §12 阶段 1 骨架的可用性缺口：现在必须先有设备调 `POST /api/devices/register`，平台才会出现设备行；
> 页面空态只有一句「暂无已接入设备」，既没有添加入口，也没有配置文件/固件下载，用户无从下手。
> 目标是把流程反过来：**平台先建 token 和配置 → 用户把配置与 sysmodule 放到 SD 卡 → Switch 重启后主动出站心跳 → 页面自动变成「已连接」**。
> 平台仍然不主动回连 Switch（§12.3 E1 不变），所有设备侧动作都是出站。

### 13.1 目标与体验闭环

1. **无设备也能用**：设备列表为空时页面仍展示「三步接入教程 + 下载区 + 添加按钮」，不是空白空态。
2. **添加设备 = 预配一行 token**：admin 填 Switch 名称 → 平台生成 `device_id` 与专属 token → 行状态 `pending / 待接入`。
3. **令牌旁两个操作**：`复制配置`（剪贴板拿 `remote.conf` 全文）、`下载配置`（`remote.conf` 文件）；
   另给 `下载一键部署包`（配置 + sysmodule + bridge + 校验和，单个 ZIP；包内直接是 SD 卡最终目录结构，解压拖拽即装）。
4. **可改名称**：设备卡片上可直接重命名（`PATCH`），设备自报的 hostname 不覆盖用户命名。
5. **连接状态**：`待接入`（从未心跳）/ `已连接`（心跳在 TTL 内）/ `离线`（超过 TTL 没心跳）。
6. **机器状态**：`空闲` / `游戏中`（带前台 TitleID，平台反查游戏名）/ `安装中` / `休眠` / `未知`，离线时灰显并标注最后上报时间。
7. **接入完成判定**：Switch 重启后设备带配置里的 token 首次心跳成功，平台把该行从 `pending` 置为 `online`，页面 15 s 内自动可见（轮询或 WS 推送）。

### 13.2 状态模型

两个**互相独立**的状态字段，避免「离线」把「上次在玩游戏」擦掉：

| 字段 | 取值 | 来源 / 判定 |
| --- | --- | --- |
| `link_state`（派生，不入库） | `pending` / `online` / `offline` | 设备 `last_seen_at` 为空 → `pending`；`now - last_seen_at ≤ TTL` → `online`；否则 `offline`。TTL 默认 `max(45s, 3 × poll_interval_s)`（设备 15 s 心跳 → 45 s 判定离线） |
| `machine_state`（设备上报，入库） | `idle` / `in_game` / `installing` / `sleeping` / `unknown` | 心跳 payload 的 `machine_state`；拿不到前台应用时只报 `unknown`，不猜。`installing` 可由平台按设备有待执行/执行中安装任务叠加覆盖 |
| 辅助字段 | `foreground_title_id`、`foreground_title`、`battery`、`charging`、`storage_free`、`uptime_s`、`state_updated_at` | 心跳带上；`machine_state=in_game` 时平台按 TitleID 反查游戏名尽量填 `foreground_title` |

- 现有 `devices.status`（`online/offline`）保留供旧接口/旧前端兼容，新逻辑以 `link_state` 为准，写入时同步维护 `status`。
- 离线设备的机器状态不显示为实时值：卡片显示「离线 · 最后状态：空闲（3 分钟前）」。

### 13.3 数据模型：`011_device_provisioning.sql`

在现有 `devices` 表上扩展（保留自注册链路可用）：

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `name` | TEXT NOT NULL DEFAULT '' | 用户命名（页面可改）；展示名 `name || hostname || device_id` |
| `source` | TEXT NOT NULL DEFAULT 'self' | `'self'`（设备自注册）/ `'provisioned'`（平台预配） |
| `token_enc` | TEXT NOT NULL DEFAULT '' | token 明文的密文（hex：16B nonce + 密文 + 32B tag）；采用 stdlib HKDF-SHA256 派生 enc/mac 双密钥 + HMAC-CTR 流加密 + HMAC-SHA256 encrypt-then-MAC（零第三方加密依赖；S1 实现时由原设计的 AES-256-GCM 调整，密钥仍由 `settings.app_secret` 与协议版本串派生，不另立配置文件） |
| `token_hint` | TEXT NOT NULL DEFAULT '' | 掩码展示用，如 `tsbd_ab12…k9x2` |
| `token_rotated_at` | INTEGER | 上次重置时间 |
| `machine_state` | TEXT NOT NULL DEFAULT 'unknown' | 见 13.2 枚举 |
| `foreground_title_id` | TEXT NOT NULL DEFAULT '' | 当前前台应用 TitleID（仅 `in_game` 时有效） |
| `foreground_title` | TEXT NOT NULL DEFAULT '' | 平台反查得到的游戏名（可空） |
| `battery` / `charging` / `storage_free` / `uptime_s` | INTEGER | 电量 % / 是否充电 / SD 剩余字节 / 运行秒数，缺失留 NULL |
| `state_updated_at` | INTEGER | 最近一次心跳上报时间 |
| `created_by` | TEXT NOT NULL DEFAULT '' | 创建者（admin 标识，仅内部用，不回显） |

- `device_id` 由平台生成：`sw-` + 10 位小写 base32 随机串（如 `sw-7k2m9q4x1c`），符合现有 `^[A-Za-z0-9_-]{1,64}$`。
- token 由平台生成：`tsbd_` + `secrets.token_urlsafe(32)`。`token_hash` 仍用于鉴权比对；`token_enc` 只用于 admin 再次复制/下载配置。
- 重置 token：更新 `token_hash` / `token_enc` / `token_hint` / `token_rotated_at`，清空 `last_seen_at`，`link_state` 立即回 `pending`，旧 token 所有请求 401。
- 删除设备：删 `devices` 行 + 级联删该设备 `device_tasks`（等效吊销 token）。
- 自注册（`/api/devices/register`）产生的行：`source='self'`，`token_enc` 为空（沿用「明文仅首次返回一次」口径），页面不提供复制/下载配置按钮，只提供「重置 Token 并生成配置」（走 rotate 后即可用预配能力）。

### 13.4 设备端配置文件与 SD 布局

设备端现有 `config.ini` 是 INI 风格，且 sysmodule 是纯 C、无 JSON 解析器（§12.6），新配置沿用 `key=value` 纯文本，避免引入 JSON 依赖：

`sdmc:/switch/agent/remote.conf`（下载文件名固定 `remote.conf`，UTF-8）：

```ini
# TorrentSeedBox Switch 远程接入配置（由平台生成，请勿外传）
platform_url=https://box.adep.top
device_id=sw-7k2m9q4x1c
token=tsbd_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
device_name=客厅 Switch
poll_interval_s=15
```

| 键 | 必填 | 说明 |
| --- | --- | --- |
| `platform_url` | 是 | 平台站点根地址，设备出站访问 `<platform_url>/api/devices/me/...`；必须 `https://`（仅内网调试允许 `http://`，页面给黄色风险提示） |
| `device_id` | 是 | 平台预配的设备 ID |
| `token` | 是 | 设备专属 token，放请求头 `X-Device-Token` |
| `device_name` | 否 | 首次注册时上报的展示名（平台不拿它覆盖 `name`） |
| `poll_interval_s` | 否 | 心跳周期，默认 15，范围 5–300；任务/传输线程空闲退避参数见下「空闲轮询退避」 |
| `tls_verify` | 否 | `on|off|auto`（默认 `auto`）：`auto` 仅当 SD 存在 CA bundle 时开启 HTTPS 证书校验；`on` 强制开启，`off` 关闭（内网调试兜底） |
| `ca_bundle_path` | 否 | CA bundle（PEM）路径，默认 `/switch/agent/ca-bundle.crt`；bundle 可单独换卡，无需重发 NSO |

**一键部署包 ZIP（`tsb-switch-<device_id>.zip`）目录结构**：包内**直接是 SD 卡上的最终目录结构**，
解压后把 `atmosphere` 与 `switch` 两个文件夹整体拖到卡根目录即可完成安装（不需要改名、不需要新建空 flag、
不需要装 Python 或跑脚本）：

```
tsb-switch-<device_id>/
├── 安装说明.txt                              # 三步拖拽说明（含合并/替换提示）
├── atmosphere/contents/010000000000bda2/
│   ├── exefs.nsp                            # 后台 sysmodule（由 dist 的 tseed-sysmodule.nsp 改名而来）
│   └── flags/boot2.flag                     # 0 字节空文件（开机自启开关）
├── switch/
│   ├── tseed-bridge.nro                     # 伴生程序（远程启动游戏用）
│   └── agent/
│       ├── awake.flag                       # 0 字节空文件（开机后关自动休眠）
│       └── remote.conf                      # 本设备专属配置（含 token）
└── SHA256SUMS.txt                           # 包内二进制与配置的 sha256（按卡上路径列出）
```

`tools/install_sdcard.py` 仍是「只下载单文件」场景的脚本化兜底路径（页面「设备端文件」区单独提供），
不再塞进部署包，避免包内出现两种互相矛盾的安装方式。

安装结果（沿用 GUIDE.md §1 路径）：

```
SD:/atmosphere/contents/010000000000bda2/exefs.nsp
SD:/atmosphere/contents/010000000000bda2/flags/boot2.flag   （空文件）
SD:/switch/agent/remote.conf
SD:/switch/agent/ca-bundle.crt                                （可选，PEM 根 CA bundle；存在且 tls_verify=auto/on 时开启 HTTPS 证书校验）
SD:/switch/agent/awake.flag                                   （历史兼容文件；当前 v35 仍无法阻止自动休眠，不保证保活）
SD:/switch/tseed-bridge.nro                                   （可选）
```

- 设备端文件来源：服务配置项 `device_assets_dir`（默认指向 `device-agent/dist/`，Docker 部署时只读挂载），页面读取其中 `tseed-sdcard-vXX.zip`、`tseed-sysmodule.nsp`、`tseed-bridge.nro`、`install_sdcard.py`、`SHA256SUMS.txt`、`manifest.json` 展示版本/大小/哈希。
- 包内文件按当前 `dist` 实时打包（约 750 KB，不缓存、`Cache-Control: no-store`）；每个设备的 ZIP 含其专属 token，**只能 admin 下载且写审计日志**，不进静态资源。

### 13.5 API 设计（管理端 + 设备端）

**管理端（沿用 admin 会话；只读账号仅可 `GET /api/devices`，列表里 token 只给 `token_hint`）**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/devices` | 预配设备：请求 `{name}`（1~64 字符），返回 `{device, token, config}`；`device.link_state="pending"`，`token` 明文仅此响应 + 后续 admin 配置接口可再取 |
| `PATCH` | `/api/devices/{device_id}` | 改显示名 `{name}`；404 `TSB_DEVICE_NOT_FOUND` |
| `POST` | `/api/devices/{device_id}/token/rotate` | 重置 token：返回新 `{token, config}`，旧 token 立即失效、状态回 `pending` |
| `GET` | `/api/devices/{device_id}/config` | 下载 `remote.conf`（`text/plain; charset=utf-8`，`Content-Disposition: attachment; filename="remote.conf"`，`Cache-Control: no-store`，写审计） |
| `GET` | `/api/devices/{device_id}/bundle` | 下载一键部署包 ZIP（包内为 SD 卡最终目录结构：`atmosphere/…` + `switch/…` + `安装说明.txt`；`application/zip`，`Cache-Control: no-store`，写审计） |
| `DELETE` | `/api/devices/{device_id}` | 删除/吊销设备；需请求体 `{"confirm": "<device_id>"}`（沿用危险操作二次确认口径），写审计 |
| `GET` | `/api/devices` | 返回项新增：`name`、`display_name`、`link_state`、`machine_state`、`foreground_title_id`、`foreground_title`、`battery`、`charging`、`storage_free`、`uptime_s`、`state_updated_at`、`token_hint`、`source`、`has_config`（是否可复制配置）；保留旧字段 `hostname/firmware/capabilities/status/last_seen_at` |
| `GET` | `/api/device-assets` | 部署文件清单：`[{file, label, size, sha256, version, url}]`，从 `device_assets_dir` 读取 |
| `GET` | `/api/device-assets/{file}` | 白名单文件下载（`tseed-sysmodule.nsp` / `tseed-bridge.nro` / `install_sdcard.py` / `SHA256SUMS.txt`）；路径穿越拒绝、404 未知文件名 |

**设备端（`X-Device-Token` 鉴权，不适用用户会话/网关签名，不计用户审计）**

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/devices/me/heartbeat` | 心跳 + 状态上报：`{machine_state, foreground_title_id?, battery?, charging?, storage_free?, uptime_s?, firmware?, capabilities?}`；更新 `last_seen_at` / `status=online` / 状态字段，返回 `{ok:true, server_time}`；token 无效 401 `TSB_DEVICE_UNAUTHORIZED` |
| `GET` | `/api/devices/me/tasks` | 原有：拉取待办，同时刷新 `last_seen_at`（旧固件不发心跳也能保持在线） |
| `POST` | `/api/devices/me/tasks/{id}/report` | 原有：回写任务状态；回写时同步刷新 `last_seen_at` |

- `POST /api/devices/register` 保留（自注册），新流程不需要它；预配设备首次心跳成功即完成「已连接」，无需再调注册。
- 心跳与轮询顺序：设备每周期先 `POST /heartbeat`，再 `GET /tasks`；平台按 `last_seen_at` 统一判定在线，旧固件只轮询任务也能显示「已连接」，只是 `machine_state=unknown`。
- 兼容：`link_state` 由服务端派生后返回，前端无需自己算 TTL；WS `/api/ws` 快照可后续追加 `devices` 摘要（可选，首版页面 10 s 轮询 `/api/devices` 即可）。

### 13.6 页面设计（重做 `DevicesView`，路由 `/devices`）

```
┌──────────────────────────────────────────────────────────────────────────┐
│ 设备接入                                              [添加 Switch 设备]  │
│ 把 Switch 接到平台：平台生成配置 → 复制到 SD 卡 → 重启自动上线            │
├──────────────────────────────────────────────────────────────────────────┤
│ ▸ 接入教程（无设备时默认展开，有设备时可折叠）                            │
│  ① 点「添加 Switch 设备」，填名称，得到专属配置（device_id + token）      │
│  ② 下载一键部署包（包内已按卡上目录摆好），或分别下载单文件 + 脚本        │
│  ③ 把包里 atmosphere / switch 两个文件夹拖到卡根目录，插卡重启            │
│  ④ 回到本页，约 15 秒内设备变为「已连接」                                 │
│  [下载 sysmodule] [下载 tseed-bridge.nro] [下载安装脚本] [SHA256SUMS]     │
│  当前固件：tseed-sysmodule.nsp  v28 · 197 KB · sha256 3b1fe7fb…           │
├──────────────────────────────────────────────────────────────────────────┤
│ ┌ 设备卡：客厅 Switch                                        [空闲] [已连接] │
│ │ device_id sw-7k2m9q4x1c · 固件 v28 · 最近心跳 8 秒前                   │
│ │ 电量 100% 充电中 · SD 剩余 42.1 GB · 前台 01004EA00DF70000 PICO PARK    │
│ │ token tsbd_ab12…k9x2                                                   │
│ │ [复制配置] [下载配置] [下载部署包] [重置 Token] [重命名] [删除]         │
│ │ ▾ 下发任务（沿用现有表单：install / note）                              │
│ └────────────────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────┘
```

- **添加入口**：页头主按钮「添加 Switch 设备」（admin 可见；只读账号隐藏）。弹窗两步：
  1. 输入 Switch 名称（默认「我的 Switch」）→「创建」；
  2. 创建成功页展示 `device_id` + token（默认掩码 `tsbd_ab12…k9x2`，点眼睛显示全文）+ `[复制 Token] [复制配置] [下载 remote.conf] [下载一键部署包]`，并附三行「解压后把 atmosphere / switch 拖到卡根目录」说明。关闭后设备卡片操作区仍可随时再复制/下载。
- **token 旁两个操作**（按需求）：
  - `复制配置`：把 `remote.conf` 全文写入剪贴板，toast「配置已复制，粘贴到 SD 卡 switch/agent/remote.conf」；
  - `下载配置`：下载 `remote.conf` 文件。
  - 另保留 `下载部署包` 满足「下载 Switch sysmodule 相关文件」。
- **状态展示**：
  - 连接徽标：`待接入`（黄）/`已连接`（绿）/`离线`（灰）；
  - 机器状态徽标：`空闲`/`游戏中`（附游戏名或 TitleID）/`安装中`/`休眠`/`未知`；离线时统一灰显为「离线 · 最后状态：…（x 分钟前）」；
  - 待接入卡片给提示：「把配置放到 SD 卡并重启 Switch，设备会自动出现在这里」。
- **重命名**：卡片标题旁铅笔图标 → 行内输入/小弹窗，`PATCH` 保存。
- **重置 Token / 删除**：二次确认弹窗（删除需输入 device_id 或点确认框），成功后刷新列表。
- 无设备时的空态 = 展开的教程卡 + 添加按钮，不再是一句「暂无已接入设备」。

### 13.7 设备端实现设计（阶段 2，需容器编译 + 真机验证）

- `remote.conf` 读取：启动时读 `sdmc:/switch/agent/remote.conf`，缺失则完全保持现有内网 8099 模式（不影响老用户）。
- 新增 `pollThread`（§12.6 接入点）：周期 = `poll_interval_s`；失败退避 15→30→60 s，恢复即回正常周期；单次超时 10 s。
  1. `POST /api/devices/me/heartbeat` 报机器状态；
  2. `GET /api/devices/me/tasks` 拉待办，`install` 任务投现有 worker 队列走 `PUSH`/`tseed_install_nsp` 路径；
  3. 安装进度/结果回写 `POST /api/devices/me/tasks/{id}/report`。
- TLS：走 devkitPro 容器已有的 mbedtls/curl portlib（§12.6），根证书内置或首次校验证书；token 只从 SD 配置读，不硬编码。
- 机器状态采集优先级：
  1. `installing`：本进程安装作业队列非空 → 直接报，最可靠；
  2. `in_game` / `idle`：查前台应用 TitleID。现有 sysmodule 未验证可行路径（§2.3 启动/前台查询存在权限墙），阶段 2 先做探针，验证通过才点亮；探针失败时报 `unknown`，页面显示「未知」，不谎报空闲；
  3. 电量/充电沿用 `PWR`（psm），SD 剩余沿用 `fsFsGetFreeSpace`，固件版本编译期常量，运行时长取 `svcGetSystemTick`/boot 时间差。
- 真机验收清单：配置读取成功 → 首次心跳 → 平台变「已连接」；断网 45 s → 平台「离线」；重启 Switch → 自动回「已连接」；下发 install 任务 → 状态从 `安装中` 到完成；游戏中 TitleID 上报（若探针通过）。
- **v29 实装（2026-12-22）**：`pollThread` 启动后等 5 s 读 `remote.conf`，用 libcurl 静态库（`-lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lnx`）每 `poll_interval_s` 发心跳，body 含 `machine_state`（pmdmnt 有前台应用为 `in_game` + `foreground_title_id`，否则 `idle`）、`storage_free`、`uptime_s`、`firmware=v29`、`capabilities=["install"]`；token 仅从 SD 读。设备端任务拉取/`report` 待后续补齐，PoC 暂关闭 curl 证书校验。

### 13.8 安全与隐私

- 设备 token 是 bearer 凭据：DB 存 `token_hash`（鉴权）+ `token_enc`（HMAC-CTR + encrypt-then-MAC 可逆密文，供 admin 再取）；页面默认掩码，点开才显示全文；审计/日志只记 `token_hint`，不落明文。
- 配置下载、部署包下载、重置、删除全部要求 admin 会话并写操作审计（`audit_logs`：动作、目标 device_id、结果）；只读账号看不到 token、复制/下载按钮与下发/删除按钮。
- 配置与部署包响应一律 `Cache-Control: no-store`，不落 CDN/浏览器缓存；ZIP 动态生成，不写静态目录。
- 传输强制 HTTPS（内网 http 仅调试并页面提示）；平台不主动连 Switch，入站攻击面不增加。
- 旧 token 重置即失效；删除设备即吊销并清理任务历史。

### 13.9 实施分期与验收

| 步 | 内容 | 验收 |
| --- | --- | --- |
| S1（平台侧，可独立交付）✅ 2026-12-22 | `011_device_provisioning.sql`；`DeviceService` 新增 create/rename/rotate/delete/config/bundle/heartbeat 与 `link_state`/机器状态视图；`device_assets_dir` 配置与 `/api/device-assets*`；重做 `DevicesView`（教程卡、添加入口、创建结果弹窗、token 复制/下载配置/下载部署包、状态徽标、重命名/重置/删除）；`tools/install_sdcard.py` 识别并部署 `remote.conf` | 无任何设备时页面可见教程与添加入口；添加设备得到 token + 可复制/下载 `remote.conf`；用 `curl` 带该 token 调 `/api/devices/me/heartbeat` 后页面变「已连接」并显示电量/空闲；停发心跳 45 s 变「离线」；部署包 ZIP 可解压且 `install_sdcard.py` 能识别；单测覆盖预配/鉴权/重置/删除/越权只读；前端 build + 只读 e2e 通过（均已满足，见 13.11） |
| S2（设备端）✅ 心跳/状态 2026-12-22（任务拉取回写待做） | sysmodule v29：读 `/switch/agent/remote.conf`（缺省保持纯内网 8099），`pollThread` 经 libcurl+mbedtls 出站 HTTPS `POST /api/devices/me/heartbeat`（15 s），上报 `idle/in_game`（pmdmnt 前台 TitleID）、SD 剩余、运行时长、固件 v29；`PING` 增加 `hb=ok/err hbcode=`；PoC 暂关闭证书校验 | 真机 `10.0.99.229` 已验：上传后重启回 `PONG v29`，`hbcode=200`，平台页面 1 s 内显示「已连接」「空闲」、固件 v29、SD 剩余、运行时长；设备端任务拉取/进度回写尚未接入 |
| S3（状态精细化） | 前台应用探测探针；通过后接入 `in_game/idle` | 真机进游戏页面显示「游戏中 · 游戏名」，退出显示「空闲」；探针失败保持 `unknown` 并在文档回写结论 |

**依赖关系**：S1 不依赖任何设备端改动，也不依赖 S2 真机；S2 依赖 S1 的心跳接口（先按本文契约定稿再编码）；S3 依赖探针结论，未验证前不写入设备端正式逻辑。

### 13.10 与现有实现的关系

- 保留 `POST /api/devices/register` 自注册与旧字段，现有 `DevicesView` 的下发表单原样迁入新卡片。
- `docs/05-api-design.md` 的设备接入章节同步登记本节新增端点（标注「设计稿，S1 实现」）。
- 设备端协议命令与真机数据仍回写 `device-agent/README.md` 与 `device-agent/console/README.md`（按 `AGENTS.md` 规则）。


### 13.11 S1 实施记录（2026-12-22）

- **迁移**：`service/app/migrations/011_device_provisioning.sql`（devices 增列 `name/source/token_enc/token_hint/token_rotated_at/machine_state/foreground_title_id/foreground_title/battery/charging/storage_free/uptime_s/state_updated_at/created_by`）。
- **业务**：`app/devices.py` 新增 `create_device` / `rename_device` / `rotate_token` / `delete_device`（需 confirm=device_id）/ `build_config` / `build_bundle` / `heartbeat` / `list_assets` / `asset_file`；`link_state` 派生（TTL 45 s）与 `machine_state` 独立；进行中的 `downloading/installing` 任务会叠加显示为「安装中」；自注册设备 `has_config=false`，`GET config` 返回 409 `TSB_DEVICE_CONFIG_UNAVAILABLE`，重置 Token 后可导出配置。
- **鉴权与审计**：`/api/devices/me/heartbeat` 加入设备自鉴权路径（`X-Device-Token`）；管理端点全部要求 admin（只读 403）；`audit.py` 新增设备动作标签（create/rename/token.rotate/delete/dispatch/config.download/bundle.download），GET 下载通过 `record_event` 显式留痕；配置/部署包响应 `Cache-Control: no-store`。
- **部署文件**：`Settings.device_assets_dir`（`TSB_DEVICE_ASSETS_DIR` / `[device].assets_dir`，默认仓库 `device-agent/dist`）；`Dockerfile` 内置 `COPY device-assets ./device-assets` + `ENV TSB_DEVICE_ASSETS_DIR=/app/device-assets`，Hub 构建用 `tools/package_service_tar.py` 把 `device-agent/dist/*` 打进构建上下文 `device-assets/`（本地 compose 仍可只读挂载 `./device-agent/dist:/app/device-assets:ro` 覆盖）；目录缺失时 `/api/device-assets` 返回 `available=false` + 提示文案，页面不阻塞添加设备。
- **页面**：`DevicesView.vue` 重做——页头「添加 Switch 设备」、接入教程卡（无设备默认展开 + 设备端文件下载/版本/大小/sha256）、添加弹窗两步（名称 → 创建成功展示 token 显示/隐藏、复制 Token、复制配置、下载 remote.conf、下载一键部署包）、设备卡片（已连接/离线/待接入 + 空闲/游戏中/安装中/休眠/未知、电量/充电/SD 剩余/运行时长/前台 TitleID、最近心跳）、复制配置/下载配置/下载部署包/重置 Token/重命名/二次确认删除、10 s 轮询刷新状态；只读账号隐藏全部管理按钮并显示只读横幅。
- **安装方式**：部署包改为 SD 卡最终目录结构（`build_bundle` 直接写入 `atmosphere/contents/010000000000bda2/exefs.nsp`、`flags/boot2.flag`、`switch/tseed-bridge.nro`、`switch/agent/{awake.flag,remote.conf}`），解压后整目录拖拽即可；`tools/install_sdcard.py`（同步到 `device-agent/dist/`）保留为单文件场景的脚本兜底，仍支持把源目录 `remote.conf` 复制到 `switch/agent/remote.conf` 并参与哈希校验；本机假 SD 卡实测部署+校验通过。
- **验证**：`pytest` 全量通过（含 `tests/test_devices.py` 新增预配/心跳/配置下载/部署包/ZIP/重命名/重置/删除/只读越权/资产目录/路径穿越 10 例）；`ruff` 新改文件通过；`bun run build` 成功；`node e2e/readonly-audit.mjs` 通过（只读 /devices 管理控件全隐藏且 0 写请求；管理员 /devices 可添加设备并展示 token/配置/部署包操作）。
- **未做**：S2 设备端 `remote.conf` + `pollThread`（真机）、S3 前台应用探测仍待后续；生产发布未执行。

## 14. 设备远程控制扩展与磁力链推送（B7 实施记录，2026-12-22）

- **数据模型**：迁移 `012_device_remote_actions.sql` 重建 `device_tasks`，`action` 白名单扩展为 `install/note/reboot/shutdown/power_info/app_list/app_uninstall/fs_list/fs_tree/fs_delete/fs_mkdir/fs_move/album_list/screenshot`；新增 `params`（规范化参数 JSON）与 `command`（翻译后的 sysmodule 8099 文本命令）；新增 `device_download_jobs`（磁力任务流水线）与 `device_download_tickets`（TTL 1 h、随机 32 字符票据，绑定 `device_id`+`device_task_id`，终态撤销脱敏）。
- **平台动作翻译**：`app/devices.py::_build_device_command` 把动作翻译成 8099 命令（如 `PUSH <url> <path>`、`REBOOT`、`PWR OFF`、`APP LIST`、`APP DEL <tid>`、`LS/TREE/DEL/MKDIR/MV <path>`、`SHOT`）；危险动作 `reboot/shutdown/app_uninstall/fs_delete` 必须 `confirmed=true`（API 400 `TSB_CONFIRM_REQUIRED`）。路径参数拒绝空白、引号与 `..`，统一补前导 `/`。`note` 直接落 done，不下发设备。
- **磁力链流水线**：`POST /api/devices/{id}/magnet`（`game_id`/`variant_id` 或 `magnet` + `title`/`title_id`）调用 `TaskService.create_task` 建平台下载任务并写 `device_download_jobs(state=downloading)`；后台 `_device_jobs_loop` 每 5 s 调 `sync_download_jobs()`：torrent 到达 `seeding` / progress>=1 / completed 后递归定位 NSP（优先 `selected_file`，否则最大 `.nsp`），生成 1 h TTL 票据，下发 `install` 任务（`nsp_url` 指向 `GET /api/device-downloads/{ticket}`），设备回写终态后联动 job `done/failed`。`GET /api/device-downloads/{ticket}` 为匿名公开读（Range 206 支持，Hub 网关 `isBoxPublicPath` 仅放行 GET/HEAD + 16–128 位票据形状），`GET /api/device-download-jobs?device_id=` 供管理页展示进度。
- **设备端（sysmodule v30）**：`taskThread` 每 4 s 出站 `GET /api/devices/me/tasks`，解析 `id` 与 `command`，连接本机 `127.0.0.1:8099` 复用全部既有命令执行并收集回传（最长 16 KB），`POST /api/devices/me/tasks/{id}/report` 回写 `done/failed`；回写失败时保留待回写状态重试、不重复执行设备动作；`g_task_busy` 期间心跳上报 `installing`；`REBOOT`/`PWR OFF` 应答后等待 1.2 s 再重启/关机，留给任务线程完成回写。PUSH 支持 HTTPS：`curlDownload` 用 libcurl 走 Range 续传、服务端忽略 Range 时从 0 重试，`cb` 写 SD 文件并更新 `dl=done/total`；`PING` 追加 `tq=polls/ok rep= busy= last=`，版本 `v30`。
- **页面**：`DevicesView` 新增「远程控制」快捷按钮（状态/电量、应用列表、相册列表、SD 文件、截屏、二次确认重启/关机）与自定义远程操作表单（动态字段、危险动作确认弹窗）、「磁力推送任务」进度面板、任务记录「查看结果」弹窗（完整多行回传 + 复制）；`TasksView` 任务卡片新增「推送至 Switch」；`GamesView` 卡片/相似项/详情变体与详情操作新增「推送 Switch」，统一经 `PushSwitchModal` 选在线设备并调用 `/magnet`。
- **验证**：`pytest` 全量通过（`test_devices.py` 新增动作命令白名单/二次确认/非法路径与磁力流水线/公开票据 Range/任务回写联动用例，`test_db.py` 迁移断言补 012）；`ruff` 通过；`bun run build` 通过；`readonly-audit.mjs` 通过；adep 网关单测 26 passed。
- **2026-12-22 真机验证补记**：v30 解析修复（按 `"id"` 扫描，`6a01fa1`，`sha256=4087b636…`）经 r47 镜像部署并内置；Switch 因 FTP 5000 不可达改由 `switch_ctl.py deploy` 走 8099 写入 exefs 并重启，`PONG v30`、`hbcode=200`；真机 `power_info`（电量 76、充电中、SD 总量/剩余）、`app_list`（12000 字符）、`album_list`（重试后返回相册年份目录）、`fs_list /switch`（829 字符）均 done；`screenshot` 返回 `SHOT applet_rc=0x00001159 capssu_rc=0x00000001`，受系统 applet/capssu 权限限制未真正落盘。adep 网关生产探针已从 401 变为 TSB 404 `TSB_DOWNLOAD_TICKET_NOT_FOUND`。`/games` 推送 2048（2.4 MB）已建 `device_download_jobs#1`，下载中断待 Switch 重连后验收自动 install/PUSH；另 `/switch/agent/awake.flag` 当前缺失，需上线后补建。
- **后续**：相册缩略图/预览下载、SD 卡文件上传/下载与更友好的文件管理 UI、应用名称解析与一键卸载、电量/充电上报、TLS 证书校验开启；截图任务失败语义明确化与系统级截屏替代方案；Switch 端 `awake.flag` 补建与断网/休眠排查。
- **2026-12-22 v34 PUSH 闭环补充**：adep 网关代理响应为 chunked、无 `Content-Length`，原 `fsFileWrite @0` 返回 `0x00307202` 导致 `rc=23`；v34 `curlDownload` 写回调按需 `fsFileSetSize` 动态增长（1 MiB 起倍增、单次 +64 MiB 上限，失败/中断回缩），支持 ≤32 KiB 分块写，并在 Range 返回 416/200 时回到偏移 0 重试。v34 真机（任务 #10 与磁力自动任务 #12）均成功：`PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`（2048 nx.js），`APP NAME` 校验通过；`awake.flag` 已补建并在重启后保留。`switch_ctl.py deploy` 改为暂存+改名校验+保留旧版回滚，规避覆盖运行中 `exefs.nsp` 的 `0xd401`。生产平台 r48（`BUILD_COMMIT=773e52d`，Hub build `ff6cb6a7-…`，imageId `sha256:cd020d99…`）已构建并部署 release rev 108 成功，`/healthz` 返回 r48，平台 `device-assets` 为 v34；Switch 真机 `PING` 显示 `v34 hbcode=200 busy=0`。

- **2026-12-22 v35 心跳电量与掉线澄清**：真机解锁后部署 v35（517,501 B，sha1 `bb493e7e…`），`switch_ctl.py deploy` 经 8099 上传并重启成功；`PONG v35 ... hb=2/5 hbcode=200`，平台 `GET /api/devices` 立即显示 `firmware=v35`、`battery=100`、`charging=true`、`status=online`；远程 `power_info` 任务 #21 执行回传 done。排查确认前序离线原因是 Switch 息屏进入休眠后 Wi-Fi 断开（平台日志 03:17:52–03:21:33 等约 4 分钟无心跳、本地 8099/ping 不可达，而设备解锁后恢复）；`awake.flag` 虽存在但 `spsm` cmd 2 非关休眠接口，因此不能靠它阻止锁屏掉线，需保持设备解锁或后续另寻系统级保活方案。

- **2026-12-22 截图失败语义**：平台 `report_task` 对 `screenshot` 回传解析 `applet_rc/capssu_rc`，两者均非 0 时强制落 `failed` + `result_code=1`，不再把权限拒绝显示为完成；截图本身仍受 sysmodule 无 applet/caps:su 权限限制，需后续伴生 applet 方案。

### 13.12 D1 文件传输落地记录（2026-12-22，本地门禁通过；真机验收阻塞）

- **数据模型**：迁移 `013_device_transfers.sql` 建 `device_transfers`（id/device_id/direction/upload·download/ticket_hash/device_path/file_name/size/progress/sha256/state/error/created_by/staged_path/created_at/updated_at/expires_at），索引 `device_id+id` 与 `state`；下一迁移编号 013。票据 `tsbt_<32 位 urlsafe>`，库内只存 SHA-256 哈希，明文仅创建响应与设备待办负载下发一次；TTL 2 h；终态（done/failed/canceled）清空票据哈希；单文件上限 512 MiB、分片上限 16 MiB。
- **平台接口**：admin 侧创建/列表/取消/清空已结束（`POST /api/devices/{id}/transfers/clear-finished`，须 `confirmed=true`，仅删 `done/failed/canceled` 记录并清理其暂存目录，进行中保留）/暂存分片/暂存完成/下载已上传文件；设备自鉴权侧领取待办/上报/上传分片/拉取暂存文件（详见 `docs/05`「设备文件传输」）。受保护路径前缀（`/switch/prod.keys`、`/switch/title.keys`、`/switch/dev.keys`、`/switch/agent/remote.conf`、sysmodule 自身 `exefs.nsp`、`/bootloader/`、`/Nintendo/Contents/registered/`）触碰须 `confirmed=true` 并写审计；只读账号创建/取消/清空 403；审计动作 `device.transfer.create / device.transfer.cancel / device.transfer.download / device.transfer.clear_finished`，逐分片暂存写入不入审计。
- **设备端（sysmodule v36，代码 + 容器构建，未真机部署）**：`transferThread` 周期拉取 `/me/transfers`；`upload` 读本地文件 256 KiB 分片 POST，409 按平台回传期望偏移回退重试（上限 4 次），完成时从本地文件重算 SHA-256；`download` 复用 `httpDownload`（HTTPS + Range 续传）写 `<target>.tsbtmp`，校验大小/哈希后删旧目标、`fsFsRenameFile` 原子替换，失败回滚并删临时文件，不在用户目录留 `.tsbtmp`。版本串 v35→v36（心跳 firmware、四处 User-Agent、PONG、boot log）。devkitPro 容器构建通过：`tseed-sys.nsp` 525,505 B，sha256 `0bb70217d15c6168cc9fc34d356f807b69c31e4048ca854e6918bc1af7ea671f`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 已随 `tools/package_device_assets.sh`（`SYS_VERSION=v36`）同步。
- **前端**：`SwitchRemotePanel.vue` 文件任务面板（标题 + 进行中/已结束计数 + 清空已结束按钮；列表限高 `216px` 独立滚动，进行中固定置顶、已结束按时间倒序；状态胶囊/进度条/方向/取消/失败原因；清空走二次确认弹窗；15 s 轮询、120 s 超时）；相册缩略图网格 + 大图预览弹窗 + 单张/批量下载；文件列表行下载按钮；上传/取消/清空等写操作按 `canWrite` 对只读账号隐藏。
- **本地门禁**：`pytest` 197 passed（`test_devices.py` 新增 upload→admin 下载闭环、download 暂存分片→设备拉取 + Range 206、受保护路径缺确认 400、只读 403、偏移不连续 409、哈希不匹配 failed、设备 token 缺失/错误 401 共 7 例；`test_db.py` 迁移断言补 013）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **阻塞（未真机验证，不得标 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v36 未部署，上传/下载 I/O、小文件与 ≥100 MB 大文件 SHA-256 对账、取消/断网重试均未真机跑通。待设备解锁在线后：`tools/switch_ctl.py deploy` 推 v36，核对 `PONG v36`/心跳 firmware=v36，再跑小/大文件上传下载闭环并把大小、SHA-256、耗时回填本节与 `docs/12`/`docs/17`。

### 13.13 D2 应用管理增强落地记录（2026-12-22，本地门禁通过；真机验收阻塞）

- **平台侧目录关联**：迁移 `014_device_app_exit.sql` 重建 `device_tasks`，`action` 白名单加入 `app_exit`；`DeviceService.device_apps` 取最近一次 `app_list` 回传，解析 `A <tid> v=<ver> st=<sd|nand> type=<hex>`，按目录库 `games.title_id`（`LOWER()` 大小写不敏感）关联 `title_clean/title`、`cover`、`size_bytes`、`raw_json.version/update_version`；多条目优先有封面、其次有大小的行；未命中 `matched=false`、名称/封面置空、`size_bytes=null`，保留 TitleID 不伪造。`GET /api/devices/{id}/apps` 只读账号可读，设备不存在 404 `TSB_DEVICE_NOT_FOUND`（详见 `docs/05`）。
- **设备端（sysmodule v37，代码 + 容器构建，未真机部署）**：`cmdAppExit` 分类 `no_foreground / exited / failed` 三态，回传首行带 `status=` 与 `rc=` 明确错误码；pgl/pmshell 两条路径 init/pid/term 明细保留。版本串 v36→v37（心跳 firmware、四处 User-Agent、PONG、boot log）。devkitPro 容器构建通过：`tseed-sys.nsp` 525,572 B，sha256 `cdaad6cc2eda6c3743bde5ae3935ae0663b9510186bed616b969bc85f7cbb316`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 随 `tools/package_device_assets.sh`（`SYS_VERSION=v37`）同步。
- **前端**：`SwitchRemotePanel.vue` 应用卡片展示封面（加载失败回落类型标识）、名称、TitleID、版本、大小；「退出当前游戏」二次确认，按 `no_foreground / exited / failed` 回显结果与失败原因；卸载保留二次确认与结果/失败原因回显；退出/卸载写操作按 `canWrite` 对只读账号隐藏；保持独立工作台弹窗形态。
- **本地门禁**：`pytest` 200 passed（`test_devices.py` 新增 app_exit 二次确认与命令翻译、目录关联命中/未收录、404、只读可读共 4 例；`test_db.py` 迁移断言补 014）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。
- **阻塞（未真机验证，不得标 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v37 未部署，2048 名称/封面匹配、运行中游戏退出三态与回桌面、卸载后列表刷新均未真机跑通。待设备解锁在线后：`tools/switch_ctl.py deploy` 推 v37，核对 `PONG v37`/心跳 firmware=v37，再跑应用列表关联、退出与卸载闭环，把状态/错误码/耗时回填本节与 `docs/12`/`docs/17`。

### 13.14 D4 通知与自动化落地记录（2026-12-22，本地门禁通过；真机验收阻塞）

- **设备事件口径（平台侧，不改 sysmodule 协议）**：平台把设备生命周期与任务/传输结果归一为 `device_events` 事件——`device_online/device_offline`（注册/心跳上线；心跳超 90 s 巡检对账置离线）、`install_done/install_failed`（任务终态；截图失败归类 `screenshot_failed`）、`transfer_done/transfer_failed`（传输终态）、`auto_action`（自动化动作已下发）、`notify_test`（测试通知）、`device_crash`（崩溃现场：错误码/Program ID/摘要）、`device_crash_parse_failed`（崩溃报告解析失败，info 隔离）、`device_alert`（E4 平台规则告警：离线/崩溃/失败率/耗时/存储水位/连续失败；非设备主动上报，detail 带告警键与类型）。事件只记录设备 ID、类型、级别、文案与结构化 detail，不携带设备敏感标识；投递结果 `delivery` 随事件留痕。
- **E4 可观测性接口（平台侧，不改 sysmodule 协议）**：`GET /api/devices/metrics`（只读聚合：任务/Job 成功率与失败原因、传输平均/峰值速率、转换耗时、存储快照趋势、离线/崩溃时间线）、`GET /api/devices/alerts`（告警状态只读）、`POST /api/devices/alerts/check`（管理员触发一轮评估，规则同后台巡检）。阈值配置键与口径见 `docs/05` E4 节；告警评估接入既有设备任务巡检循环，未新增设备端命令。
- **通知与脱敏**：飞书机器人 Webhook 地址/token 只走环境变量 `TSB_FEISHU_WEBHOOK` 或 `config.toml [alert].feishu_webhook`，不入库、API 不回显完整地址、不写日志；外发前经分类开关、去重窗口、每分钟限流门禁；发送异常吞掉不影响设备回写主流程，事件标 `failed`，异常文案去除 URL。
- **自动化规则**：`retry_failed` 开启时失败任务在 `max_retries`（0–5，`device_tasks.retries` 计数）内重置为 `dispatched` 重试（`note` 纯备注不重试）；非终态任务超 `timeout_cleanup_sec`（0=关闭）置 `failed` 并记事件；`on_install_done_action=shutdown`（默认 `none`）时安装成功后自动下发关机任务，写审计 `device.auto_shutdown`，关机动作仍走既有二次确认门禁。
- **接口**：`GET /api/settings/notify`（配置只读回显，含 `webhook_configured` 布尔）、`POST /api/settings/notify/test`（管理员测试发送，审计 `notify.test`）、`GET /api/devices/{id}/activity?limit=20`（最近活动时间线）；契约详见 `docs/05`「设备活动事件与通知自动化」。
- **前端**：设置页「通知与自动化」面板（订阅开关/限流/去重窗口/重试/超时/自动动作下拉，Webhook 状态 + 帮助提示 + 测试发送）；设备工作台「最近活动」时间线（类型标签/投递状态/相对时间/展开 detail），只读账号可见。
- **本地门禁**：`pytest` 206 passed（`test_notifications.py` 6 例：发送/去重/限流/异常兜底、未配置/关闭、测试发送不回显、重试与超时清理、自动关机下发与审计、活动接口与枚举校验；`test_db.py` 补 015 断言）；`ruff check app` 通过；`bun run build` 成功；`bun run e2e:readonly` 全过。本机回环 mock Webhook 冒烟：sent/deduped/测试发送通过，外发 POST 2 条，事件落库泄露地址 0 条。
- **阻塞（未真机验证，不得标 done）**：本轮 Switch 息屏休眠离线，设备 8099 TCP 超时、ICMP 丢包；自动关机下发与回写、失败重试重入队、超时清理、真机飞书外发可达性均未跑通。待设备解锁上线后：核对活动时间线与投递状态，触发安装完成验证自动关机链路，把状态/耗时/外发结果回填本节与 `docs/12`/`docs/17`。**（历史记录）**：该阻塞已在后续窗口补齐；安装完成自动关机真机全链路已于第七轮窗口闭环，见 §13.26。

### 13.15 D3 截图与录屏能力：根因排查与 applet 探针（2026-12-22，源码/证据级；真机阻塞离线）

**真机既有证据**（sysmodule 上下文回传记录）：
`SHOT applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001`

**返回码解码（对照 libnx 源码，本机离线完成）**：

| 路径 | 返回码 | 解码 | 根因 |
| --- | --- | --- | --- |
| `appletSaveCurrentScreenshot` | `0x1159` | 模块 345 = `Module_Libnx`，描述 8 = `LibnxError_NotInitialized`（`MAKERESULT(345,8)`） | sysmodule `__nx_applet_type = AppletType_None`，未调 `appletInitialize`；libnx `IPC_MAKE_CMD_IMPL` 宏先查 `serviceIsActive(g_appletISelfController)`，会话为空直接返回 NotInitialized，**IPC 根本没发到 applet 服务**（libnx `nx/source/services/applet.c` 宏定义与 `appletSaveCurrentScreenshot` 命令 120） |
| `capssuInitialize` | `0x66cce` | 模块 206 / 描述 822，`smGetService(&g_capssuSrv, "caps:su")` 服务端拒绝 | 调用方是无 applet 资源身份（ARUID）的后台 sysmodule，`caps:su` 不向其开放；`capssu_rc=1` 只是初始化失败后保留的初值，capssu 保存路径实际未执行（`tseed_manage.cpp` `tseed_shot`） |

**applet 上下文既有真机证据**（§9）：hbmenu 里跑的 nro 调 `appletSaveCurrentScreenshot()` 返回 `0x0`，但系统弹「无法截屏」、相册不落盘——假成功，IPC 通了但系统按截图权限/图层策略拒绝落盘。

**本轮落地（离线，未真机部署）**：
- 新增探针 `device-agent/probe/sshots/`，以 LibraryApplet 身份从 hbmenu 运行，逐条记录五条返回码到 `sdmc:/switch/sshots.log` 与摘要 `sdmc:/switch/agent/shot_probe.txt`（`perm` / `applet_save` / `capssu_init` / `capssu_save` / `capsu_init`），由 sysmodule `GET` 命令读回平台；`capssu_save` 写 1280×720 RGBA 图案缓冲，便于在相册辨认探针产物。
- 容器编译：`bash device-agent/tools/build_in_docker.sh probe` 通过；`sshots.nro` 155,648 B，sha256 `f50d6b19e0561edde6ce9f4836d6b9d0422cf3fae0b6867e14793cdd7ebe161d`。探针 nro 不进 `device-agent/dist/`，未真机部署，**不计真机验收**。

**阻塞（未真机验证，不得标 done）**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 丢包，探针未推送、未运行。待设备解锁在线后：把 `sshots.nro` 推到 `sdmc:/switch/`，hbmenu 运行一次，读回 `shot_probe.txt` 各条 rc 回填本节——若 `capssu_save`/`applet_save` 任一返回 0 且相册可见新图，再评估把截图路径接进 bridge 伴生闭环；若仍全拒，结论固化为「程序主动截屏在本架构不可达」，素材采集维持方案 C（手柄截图/录制键落 emuMMC 相册，平台经网络搬运 + ffmpeg 合成，见 §10）。

### 13.16 D5 保活 R&D：系统级睡眠/唤醒接口核实（2026-12-22，容器头文件级；真机阻塞离线）

**结论**：sysmodule 上下文未确认存在可用的保活接口；本轮不保留假实现、不假造「远程保持唤醒」开关。

**已排除的旧路径（既有真机证据）**：
- `spsm` 服务命令 2：SwIPC 核对为 `Unknown2`，入参 u8/u32/u64 真机探针均回 `0x0`，不是关自动休眠接口；`AWAKE ON/OFF` 与 `awake.flag` 不产生实际保活效果（§13.4、§9）。

**容器 libnx 头文件候选接口**（`/opt/devkitpro/libnx/include/switch/services/applet.h`，devkitpro/devkita64:20260219）：

| 接口 | 所属会话 | 备注 |
| --- | --- | --- |
| `appletRequestToAcquireSleepLock` / `appletReleaseSleepLock` / `appletReleaseSleepLockTransiently` | ICommonStateGetter / 伴生 SleepLock 事件 | 成功后等待 SleepLock 事件；面向 applet 前台持有 |
| `appletSetAutoSleepDisabled(bool)` / `appletIsAutoSleepDisabled(bool*)` | IGlobalStateController | 开关自动休眠 |
| `appletReportUserIsActive(void)` | ICommonStateGetter | 上报用户活动，重置空闲计时 |
| `appletOverrideAutoSleepTimeAndDimmingTime(...)` | ISelfController | 覆盖休眠/亮度时间 |
| `appletSetIdleTimeDetectionExtension(ext)` | IGlobalStateController | 扩展空闲检测窗口 |
| `appletSuppressDisablingSleepTemporarily(u64)` | applet 服务 | 临时抑制休眠 |

**为什么 sysmodule 上下文不可用（与 §13.15 截图权限墙同源）**：
- 上述接口走 applet IPC 会话（`ICommonStateGetter` / `IGlobalStateController` / `ISelfController`）；sysmodule `__nx_applet_type = AppletType_None`，未调 `appletInitialize`，会话为空，libnx 本地即返回 `0x1159`（NotInitialized）；既有真机探针同类服务拒绝回 `0x66cce`。
- 伴生 bridge nro 是 LibraryApplet，须 hbmenu 手动拉起、不在前台常驻，不能作为 sysmodule 的常驻保活路径；applet 与 application 互斥，游戏一起来 bridge 即被系统关掉（§9）。

**复测项处置（2026-12-22 二次评估，详见 §13.23）**：原计划在 `probe/sshots` 同类探针里逐条调用上表接口记录 rc；评估后固化——远程保活正在运行的游戏结构性不可行，前台 hbmenu 防休眠残余价值低，**不新增探针、不做假开关**；下表各接口在两种上下文的逐条判断见 §13.23。

**遗留风险**：R&D 仅到头文件级，未做真机 IPC 复测；设备休眠断网期间远程无法下发任何保活指令，保活诉求本质受系统自动休眠策略约束。

**录屏口径（沿用方案 C，不变）**：不做主动 `REC START/STOP` 协议；SysDVR 式 hook 显示链路属单独立项，工程量与风险均不在本轮范围。

### 13.17 真机解锁窗口验收记录（2026-12-22：v38 部署、TLS 校验、空闲退避，及 D1/D2/D3/D4 窗口进度）

**窗口背景**：用户解锁 Switch 后（`10.0.99.229:8099`、心跳 `hbcode=200`）立即执行 `python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`；部署后 `PING` 回 `PONG v38`，生产 `/api/devices` 心跳 `firmware=v38`。窗口期间设备多次短暂断连并最终再次息屏离线（`8099 TimeoutError / Network unreachable`），以下为实际完成与未完成项。

**D5 TLS 证书校验（done）**
- 设备 SD 写入 CA bundle：`/etc/ssl/cert.pem`（macOS 系统根证书，322,786 B）→ 真机 `/switch/agent/ca-bundle.crt`；`/switch/agent/remote.conf` 追加 `tls_verify=on`、`ca_bundle_path=/switch/agent/ca-bundle.crt`，重启 sysmodule 后 sys 日志 `conf ok ... tls=on ca=/switch/agent/ca-bundle.crt`。
- 正常请求通过：`PING` → `tls=on ... hb=1/7 hbcode=200`；`DL https://box.adep.top/healthz /switch/agent/h_test.json` → 成功 151 B。
- 错误证书/域名被拒：`DL https://self-signed.badssl.com/` → `ERR dl http 0 rc=60`（CURLE_PEER_FAILED_VERIFICATION）；`DL https://wrong.host.badssl.com/` → 同样 `rc=60`。
- 对照实验：把 bundle 临时换成自签测试 CA（981 B，`ca_bundle_path=/switch/agent/ca-bundle-bad.crt`）后，`self-signed.badssl.com` 仍 `rc=60`，`box.adep.top` 仍 200——推测 Horizon ssl 服务内置 CA 库与 `sslContextImportServerPki` 导入的 CA 为叠加信任，因此不能用「换错 CA」证明失败，改用不可信站点验证拒绝语义（已通过）；随后已恢复正确 bundle 与配置。
- 运维提示：CA bundle 不随 NSO 打包；`tls_verify=off` 可回退；设备 RTC 偏差会触发证书有效期校验失败。

**D5 空闲退避（done）**
- 同一次运行中 `PING` 观测：启动 `ti=4 tri=5` → 空闲后 `ti=8 tri=5` → `ti=16` → `ti=32 tri=20`（任务线程 4→8→16→32 s，传输线程 5→…→20 s，均按指数翻倍、上限 60 s）；重启后回到 `ti=4 tri=5`。平台 `/api/devices/me/tasks`、`/api/devices/me/transfers` 复核为只读 GET，无副作用。
- 保活 R&D 结论不变（§13.16）：sysmodule 无 applet 会话，未保留假开关；真机 IPC 探针复测项已于 2026-12-22 二次评估后关闭（§13.23、`docs/13` D21）。

**D2 应用目录关联（部分真机验证）**
- 生产 r56 `GET /api/devices/sw-qodznsrvkt/apps`（真机最近一次 `app_list` 回传）：312 条安装项 / 81 个 TitleID，`matched=true` 246 条（名称/封面/目录版本命中，如 Super Mario Odyssey、Unruly Heroes、Celeste 等），未收录项保留 TitleID 且 `matched=false`、名称/封面为空；`app_exit` 三态要求前台运行游戏，窗口内未执行。

**D4 通知与活动（部分生产/真机验证）**
- `GET /api/settings/notify` → `webhook_configured=true`；admin `POST /api/settings/notify/test` → `{"ok":true,"delivery":"sent","message":"测试通知已发送"}`（真实飞书外发）；`GET /api/devices/sw-qodznsrvkt/activity` → 真机 `device_offline` 事件（`level=warning`、`delivery=sent`、带 detail）。自动关机/失败重试/超时清理的真机触发链路未及执行。**（历史记录）**：超时清理/失败重试见 §13.18 第二轮窗口；自动关机已于第七轮窗口闭环，见 §13.26。

**D1 文件传输（平台/网关就绪，真机闭环待补测）**
- r56 已上线；adep 网关放行设备自鉴权 `/api/devices/me/transfers...` 后，匿名请求返回到达 TSB 的 `401 TSB_DEVICE_UNAUTHORIZED`（管理端点仍 `401 BOX_UNAUTHORIZED`）；带设备 token 的 `GET /api/devices/me/transfers` 经生产网关 200（待办为空）。上传/下载小文件及 ≥100 MB 闭环、取消/断网重试未执行（设备复睡离线）。

**D3 截图探针（已推送，待手动运行）**
- `sshots.nro`（155,648 B，sha256 `f50d6b19e0561edde6ce9f4836d6b9d0422cf3fae0b6867e14793cdd7ebe161d`）已写入真机 `sdmc:/switch/sshots.nro`；需从相册 → hbmenu 手动运行后读 `sdmc:/switch/agent/shot_probe.txt`，窗口内未运行。

**设备复睡证据**：完成 TLS 配置与验证后约数分钟，`10.0.99.229:8099` 出现 `ConnectionRefusedError / OSError [Errno 51] Network is unreachable / TimeoutError`，后台等待 480 s 未恢复；生产群组心跳超时生成 `device_offline` 活动事件。后续补测清单见 `docs/17` §D1–§D4。

### 13.18 第二轮真机解锁窗口验收记录（2026-12-22：v39、D1 传输、D4 自动化）

**窗口背景**：用户再次解锁 Switch（`10.0.99.229:8099` 在线，`PONG v38`）。本窗口先在设备仍在线时完成 40 MB 上传（transfer #4），随即编译部署 v39 并完成 D1/D4 真机复测；窗口末尾设备息屏离线（PING 超时、`link_state=offline`）。

**sysmodule v39（D1 缺陷修复，已真机部署）**
- **缺陷**：v38 平台→设备下载 transfer #2 失败 `下载失败: http 401 rc=0`——`trDownloadFile` 调用的 `httpDownload`/`curlDownload` 未带 `X-Device-Token`。
- **修复**：两函数新增 `token` 参数；HTTPS 分支 `curlDownload` 用 `curl_slist` 加 `X-Device-Token` 并在 cleanup 前释放；明文分支拼请求头；`trDownloadFile` 传 `g_device_token`，`DL`/`PUSH` 等仍传 `NULL`。版本串升 v39。
- **构建/部署**：devkitPro 容器构建 `tseed-sys.nsp` 527,209 B，sha256 `5df27b74cb0cb7f336f1e2a97f95602f7c5caead83f8670b6bac891cbe2efaef`；`tools/switch_ctl.py deploy` 推送并安装校验 OK，重启后 `PONG v39`、`tls=on`；平台心跳 `firmware=v39`。

**D1 文件传输真机证据**
| 传输 | 方向/路径 | 大小 | 结果 | SHA-256 |
| --- | --- | --- | --- | --- |
| #1 | upload `/switch/agent/t_small.txt` | 7 B | done（admin 下载内容 `abcdefg`） | `7d1a54127b222502f5b79b5fb0803061152a44f92b37e23c6527baf665d4da9a` |
| #5 | download `/switch/agent/v39_down.bin` | 4,113 B | done `ok 4113 B` | `6c0d947ac2eb8a8ddbf65706511e772c8a72cfe2b0430f6b0396686e25eb51b0`（设备文件拉回一致） |
| #4 | upload `/switch/agent/test40m.bin` | 41,943,040 B | done | `dab7bbf35f99633c9d85dc98254faf3834f6e14bff1c87b8b44c672bc81c4896`（源文件拉回一致） |
| #6 | upload `/switch/agent/vivitter.nsp` | 248,274,506 B | done | `511945cafc41b122edbdd294b5a39a619680d3a6dcd2ceceb08bb07d2363bdee`（源文件拉回一致，≥100 MB 上传对账） |
| #3/#7 | 取消测试 | — | canceled | — |
| #8 | download `/switch/agent/bigdown.bin` | 100 MiB（104,857,600 B） | **queued（设备未领取即离线）** | staging sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb` |

- 管理端 staging 经生产网关与浏览器实测约 4 MiB/16 s；8 MiB 分片在浏览器脚本超时前完整落到服务端（两次 8 MiB 成功），两次超时无落盘则服务端记录 `starlette.requests.ClientDisconnect`。
- #8 在 `stage/complete` 返回 `queued` 后，设备未等到传输线程轮询即息屏离线；解锁后应自动领取（Range 续传），完成时核对设备 `/switch/agent/bigdown.bin` sha256 与上表一致。
- 平台 r57 构建已把 `device-agent/dist`（v39）打入镜像 `device-assets`。

**D2 应用管理（部分）**
- `app_exit` 任务 #25 与 raw `APP EXIT` 桌面态回传 `status=no_foreground rc=0x00000000 pgl_init=0x00000000 pgl_pid=0x0000000000000000 pgl_term=0x0000f601 | psh_init=0x00000000 psh_pid=0x0000000000000000 psh_term=0x0000f601`。前台无游戏（`fg=0`，900 s 轮询未捕获 `fg≠0`），`exited`/`failed` 态待真机运行游戏后补测。

**D3 截图探针（部分）**
- sysmodule 上下文 `SHOT` raw 与 screenshot 任务 #20/#27 均返回 `SHOT applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001`，平台任务以失败语义落 `failed`；`shot_probe.txt` 未生成，仍需在相册 → hbmenu 手动运行 `sdmc:/switch/sshots.nro` 后读回五条 rc。

**D4 通知与自动化**
- 超时清理：`automation.timeout_cleanup_sec` 临时 1 s → 任务 #26 `album_list` 被标记 `failed`，`result_msg=超时未完成，平台自动清理`；恢复 1800。
- 失败自动重试：`retry_failed=true`、`max_retries=1` 时历史 failed 任务与 #26 被重派 1 次（`retries=1`），#26/#3 `album_list` 重试后 `done`，#7/#8 `install` 重试仍 `failed`；测试后关闭 `retry_failed`。提醒：该开关全局重派所有 failed 且 retries<max 的任务。**（该危险全局重放行为已于 r60 收口：限定设备/动作/时间窗/可重试错误码、并发与次数上限、二次确认 + 审计，见 §13.21。）**
- 安装完成自动关机：窗口末尾设备离线未触发；解锁后按 `docs/17` §D4 补测清单执行（复用 torrent_task#39 2048 NSP 触发真实 install done）。**该项已于第七轮窗口真机闭环，见 §13.26。**
- 测试残留 `/switch/agent/ca-bundle-bad.crt` 已删除（`DEL rc=0x00000000`）。

**设备离线证据**：阶段测试后 PING 超时、平台 `/api/devices` `link_state=offline`；#8 保持 queued。补测清单见 `docs/17` §D1–§D4。

**窗口续（设备再次上线）**：设备复连后自动领取 100 MiB 下载 transfer #8，`PING` 观测进度 47,850,238 → 104,792,696 → `dl=104857600/104857600 dst=2`；`GET /transfers` 返回 `state=done`、`err=ok 104857600 B`（设备端大小与 SHA-256 校验通过后原子改名）。随后设备 SD 访问报 `ERR open 0x0000d401`，执行 8099 重启命令后 `PONG v39 sd=0 wok=0`（SD 未挂载）并再次离线，本地复拉 `/switch/agent/bigdown.bin` 未成功；`trDownloadFile` 代码审阅确认各路径均 `fsFsClose`，现象与待复核项记入 `docs/13` D23。

### 13.19 第三轮窗口：D23 复核与 v40（SD 状态透出 + 写盘前置失败 + FS 会话泄漏修复，2026-12-22，**真机已闭环**）

**本轮真机实测（设备在线窗口）**
- `PING`：`PONG v39 sd=1 wok=1 lines=52 sent=36 ql=0 reopen=8 conns=15 jobs=9 peer=192.168.2.1 up=1 ue=114 up_s=487 boot=6716 dl=0/0 dst=0 fg=0… hb=20/27 hbcode=200 tq=27/0 rep=0 busy=0 ti=8 tri=10 tls=on`；复连后 `reopen=9 conns=17 hb=23/31 tri=40`。SD 已挂载（`sd=1`）。
- `LS /switch/agent`：`bigdown.bin 104857600`（100 MiB 大小与 staged 一致，文件在位）。
- 本地复拉：首轮回传 `65,047,024/104,857,600 B` 后连接断开；按 8 MiB 分片续传拿到 `90,212,848 B` 后桥接掉线（`Errno 51 ENETUNREACH`，ICMP 100% 丢包）。**100 MiB 二次 sha256 对账本轮未完成**，本地部分文件哈希不作为结论；staged sha256 仍为 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb`。

**0xd401 解码与根因定位**
- 按 libnx 结果码拆解：`0xd401` → module=`R_MODULE`=1（`Module_Kernel`）、description=`R_DESCRIPTION`=106（`KernelError_InvalidMemoryState`），属内核态内存/会话状态错误，不是 FS 模块自有的“文件不存在”类描述码。
- 代码审阅定位到真实缺陷：`cmdCopy`、`PUT`、`DEL`、`MKDIR`、`MV` 五条 8099 命令在 `fsOpenSdCardFileSystem` 成功后**未配对 `fsFsClose`**，FS 会话逐条泄漏（`__nx_fs_num_sessions = 8`）；会话池耗尽后后续 FS 打开落到内核错误（与 0xd401 现象吻合）。此前“`trDownloadFile` 无句柄泄漏”的结论只覆盖该函数自身路径，兄弟命令的泄漏本轮补齐。

**v40 协议与代码变更**
- 新增 `sdRefreshStatus()`：探测 SD 挂载与总/剩余空间（`fsFsGetTotalSpace`/`fsFsGetFreeSpace`），全局缓存 `g_sd_mounted/g_sd_total/g_sd_free`。
- `PING` 在 `sd=` 后新增 `sdfree=`、`sdtotal=` 字段（向后兼容，旧字段保留）；心跳 JSON 新增 `sd`、`sd_free`、`sd_total`，`storage_free` 保留兼容。
- 写盘前置检测 `sdReadyForWrite(need, msg, msgl)`：未挂载回 `sd not mounted 0x…`，剩余空间不足回 `sd free <need> <need>`；`httpDownload`/`curlDownload`/`trDownloadFile`/`trUploadFile` 进入写盘路径前先过检，不再落成笼统的 `ERR open 0x…`；失败路径句柄照旧释放。
- 五条泄漏命令补齐 `fsFsClose(&sd)`；版本串（`firmware`/User-Agent/`PONG`/boot log）升 v40。
- 平台侧：心跳解析并落库 `sd_mounted/sd_free/sd_total`（迁移 `017_device_sd_status.sql`），设备列表/详情透出；`sd_mounted=0` 时创建上传/下载传输前置失败（409 `TSB_DEVICE_SD_UNAVAILABLE`）；前端设备卡片「SD 未挂载」告警标签与剩余空间展示。

**真机闭环（2026-12-22 第三轮窗口）**：
- 部署：`tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`（527,680 B / sha256 `3bc0eba49b76aa1392c91dc68fb02acc05ea7f81c96b7fec948c989a7b155aab`），暂存/安装/切换三次校验 OK，重启后 `PONG v40 sd=1 sdfree=35,814,309,888 sdtotal=996,512,038,912 wok=1 reopen=3 conns=30 hbcode=200 tls=on boot=431e`。
- 100 MiB 对账：分段（8 MiB/片，单片失败重传）拉回 `/switch/agent/bigdown.bin` 104,857,600 B，sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb`，与 staged 一致。
- 小文件回归：随机 64 KiB `v40_reg.bin` → `PUT OK rc=0x0` → `GET 65536 B`，sha256 `bcd7d52aece4b724421ca77e649c2f51b772ffab525eaceba7280966f8e936a6` MATCH → `DEL rc=0x0` 清理。
- 稳定性：5/5 次 `LS /switch/agent` 成功，无 `0xd401`；日志末段 v40 启动后 PUT/GET/DEL/LS 任务均落 `job:` 记录，无新 FS 错误；历史 `0xd401` 仅见于 v30 任务 #3 与 v39 泄漏窗口。

### 13.20 第四轮窗口：D2/D3/D4 复核与截图触发入口收口（2026-12-22，v40 间歇在线；以下为当时阻塞记录，状态已被后续窗口取代：D2 闭环见 §13.18、D3 方案 C 固化见 §13.19/§13.23、D4 闭环见 §13.26）

**窗口背景**：设备 `sw-qodznsrvkt`（10.0.99.229:8099）v40 间歇在线，`PONG v40 sd=1 sdfree≈35.8 GiB sdtotal≈996.5 GiB wok=1 tls=on`，`fg=0000000000000000`；连接抖动，PING 间隙 `ENETUNREACH`/`TimeoutError`。本轮未改 sysmodule/bridge/设备资产，仅平台前端与文档收口。

**D2 应用管理（第四轮窗口复核状态：in_progress；现已闭环，见 §13.18）**
- 桌面态复核：raw `APP EXIT` 回传 `APP EXIT status=no_foreground rc=0x00000000 pgl_init=0x00000000 pgl_pid=0x0000000000000000 pgl_term=0x0000f601` / `APP EXIT psh_init=0x00000000 psh_pid=0x0000000000000000 psh_term=0x0000f601` / `APP EXIT END`，与生产任务 #25 一致。
- 权限墙复核：无合法远程拉起前台应用路径——`pmshellLaunchProgram` 18 组服务全拒；bridge 是 LibraryApplet nro，须 hbmenu 手动驻留前台后才消费启动队列。当前桌面态无法远程构造前台游戏。
- 三态语义（sysmodule `APP EXIT` 分支，源码在 `device-agent/sysmodule/source/main.c`）：`no_foreground`（双路径 pid=0，未终止）/ `exited`（任一路径 terminate 返回 0）/ `failed`（取到 pid 但 terminate 均非 0，`rc=` 优先 pgl 错误码）。`exited` 在 v28 原始探针层已有证据（D17：PICO PARK 前台 `pgl_pid=0x86 pgl_term=0x0`，探针后 `fg=0`）；平台 `app_exit` 任务级前台 `exited` 复核与 `failed` 真机分支仍待真机前台游戏时补测。
- **人工步骤（解锁后）**：用户在主机启动任意已装游戏进入画面 → 平台下发 `app_exit` → 观察 `status=exited` 与「软件已关闭」弹窗，按 OK 回桌面。`failed` 为异常分支，实操难以自然构造，按代码/单测语义记录。

**D3 截图与录屏（第四轮窗口：探针阻塞；前端触发入口收口。现已 blocked-with-evidence + 方案 C 固化，见 §13.19/§13.23）**
- 探针复核：`GET /switch/agent/shot_probe.txt` → `ERR open 0x00000202`（文件不存在，探针未运行）；`/switch/sshots.nro` 在位 155,648 B（sha256 `f50d6b19e0561edde6ce9f4836d6b9d0422cf3fae0b6867e14793cdd7ebe161d`）。五条 rc（`perm`/`applet_save`/`capssu_init`/`capssu_save`/`capsu_init`）仍待 hbmenu 手动运行回填。
- **前端收口（本轮落地）**：设备工作台「系统控制」弹窗移除「截屏到相册 / 立即截屏」卡片与 `runScreenshot` 下发路径，替换为方案 C 引导卡——程序主动截屏在当前架构不可达（sysmodule 上下文无 applet 会话，既有探针 `applet_rc=0x1159`、`capssu_init=0x66cce`），素材由手柄截图/录制键落盘 emuMMC 相册，再经「相册管理」浏览、下载与批量搬运；相册浏览/下载/删除入口保留。
- **回归锁定**：`service/web/e2e/readonly-audit.mjs` 新增构建产物静态断言——bundle 不含「立即截屏」、不匹配 `runTask('screenshot'` 调用、包含方案 C 引导文案；后端 `screenshot` 动作白名单与失败语义回归用例 `test_screenshot_failure_report_is_marked_failed` 保留（失败仍落 `failed`，无假成功）。
- **待解锁判定**：用户在相册 → hbmenu 手动运行 `sdmc:/switch/sshots.nro` 一次后读回 `shot_probe.txt`；任一路径返回 0 且相册可见新图，再评估接入 bridge 伴生闭环；全拒则固化「程序主动截屏不可达」，素材采集维持 §10 方案 C。

**D4 通知与自动化（真机触发阻塞，in_progress）**
- **2026-12-22 第七轮窗口已闭环**：自动关机真机触发全链路通过（install #37 done → 自动 shutdown #38 → 审计 #74 `device.auto_shutdown` → 活动 #58 `auto_action` → 设备 `SHUTTING DOWN rc=0` 并离线），配置已恢复 `none` 并读回确认；证据见 §13.26、12 第七轮窗口、17 §D4。以下为第四轮窗口当时的阻塞记录，保留作历史。
- 本轮未执行真机自动关机触发。阻塞：① 环境无管理员写会话（Hub CLI 凭据为只读账号，TSB 写接口 403 `TSB_FORBIDDEN_READONLY`）；② 受控环境禁止下发关机/重启类系统控制指令；③ 设备在线窗口抖动。
- 后端链路就绪并由单测覆盖：`report_task` 在 install `done` 且 `automation.on_install_done_action=shutdown` 时 `_dispatch_auto_shutdown` 自动下发 `shutdown` 任务、写审计 `device.auto_shutdown`、活动 `auto_action`（`test_auto_shutdown_dispatch_when_enabled`：默认 `none` 不下发；开启后 1 条 shutdown 任务 + 1 条审计 + 1 条活动事件）。超时清理（`timeout_cleanup_sec`）与失败重试（`retry_failed`/`max_retries`）既有真机证据见 §13.18。
- **授权/解锁窗口补测清单**：① 读取并备份 `automation.on_install_done_action` 现值（代码默认 `none`；本轮生产只读基线：`on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`，本轮未改配置）；② 设为 `shutdown`；③ 经既有 2048 NSP（btih `9e5df33e859d4b76bce9a341693042d27133ef52`，title_id `010081a00ee62000`）触发真实 install done；④ 核对自动 shutdown 任务、审计 `device.auto_shutdown`、活动 `auto_action`、设备实际关机/离线；⑤ 恢复配置为 `none`/原值；⑥ 确认 `timeout_cleanup`/`retry_failed` 未在本次误触发（不开全局 `retry_failed` 重派历史 failed 任务）。另注：历史 2048 安装多次回 `install rc=-5 nomem`（任务 #7/#8/#9/#11 及 09:10/09:11 两次），install 侧内存约束排除前，D4 链路难以自然走到 `done`。

**本轮门禁与上线**：`cd service && .venv/bin/python -m pytest` → 212 passed；`.venv/bin/ruff check app` 通过；`cd service/web && bun run build` 成功；`bun run e2e:readonly` 全过（含新增 bundle 回归断言）。未改 sysmodule/bridge，无设备端容器构建与真机部署动作。前端改动随 **r59** 上线：build `8fd71100-ac4d-4516-b035-1df9a754530f`，Release rev 134，`/healthz` `ref=r59 commit=c7ae431`，`/api/device-assets` 200（v40 sysmodule / v2 bridge）；线上 bundle 实测无「立即截屏」、无 `runTask('screenshot'` 调用、含方案 C 引导文案。

### 13.21 失败任务自动重试收口（r60，平台侧，未改设备端）

**背景**：§13.18 实测发现旧 `automation.retry_failed=true` 会把所有历史 failed 任务（`retries<max_retries`、非 note）批量重置为 dispatched 全局重放；安装任务因旧票据失效必然再失败，风险高。r60 将其改为有边界、可审计、可确认的重试机制。

**策略分类（fail-closed，`service/app/retry_policy.py`）**
- 不可重试（确定性失败）：报文命中 `nomem/out of memory/内存不足/rc=-5`、`ticket/票据/expired/过期`、`permission/denied/forbidden/权限`、`invalid/参数错误/bad request`、`not found/不存在`、`already/已安装` 即不重试；未知失败默认不重试。
- 可重试（瞬时错误）：报文命中 `timeout/timed out/超时`、`offline/离线/unreachable/network/connection/reset/断连` 才放行。
- 动作白名单：默认仅 `power_info/app_list/fs_list/fs_tree/album_list/screenshot/fs_mkdir`；`install/reboot/shutdown/app_uninstall/app_exit/fs_delete/fs_move` 禁止自动重派，写入动作白名单即 400。

**范围限定（新增 settings 键）**
- `automation.retry_devices`：设备 ID 白名单，空 = 全部。
- `automation.retry_actions`：动作白名单，空 = 默认安全动作。
- `automation.retry_window_sec`：>0 只重派最近 N 秒内失败任务；0 = 仅重试策略快照之后新失败的任务（不回放历史）。
- `automation.retry_max_concurrent`：在途重试并发上限（默认 2，1–20）。
- 兼容旧配置：API 确认开启时落内部快照 `automation.retry_snapshot_at`；批量回放时快照缺失（旧版升级场景）不放行历史 failed，避免一开开关全量重放。

**确认门禁与审计**
- `PUT /api/settings` 顶层 `confirmed` 字段：retry_failed false→true、开启期间调整范围键、`on_install_done_action`→shutdown 均为危险操作，未带 confirmed 返 400 `TSB_CONFIRM_REQUIRED`。
- 审计动作：`settings.retry_failed_enabled`（带范围摘要）、`settings.retry_failed_disabled`、`settings.auto_shutdown_enabled`、`device.task_retry`（自动化/手动重试各一条，记动作、原因、第几次）。
- 手动重试：`POST /api/devices/{device_id}/tasks/{task_id}/retry`，须 `confirmed=true`，拒绝确定性失败与次数上限；不强制动作白名单（管理员显式决策）。

**回归锁定**：`tests/test_retry_policy.py` 覆盖分类器/白名单参数化；`tests/test_devices.py` 覆盖门禁与审计、旧配置不回放历史、动作/设备/时间窗/错误码/次数过滤、并发预算、手动重试门禁与拒绝分支、范围键校验、开启期间调范围需确认。前端自动化面板增加风险提示文案、范围配置控件与保存前二次确认弹窗。

**第五轮窗口补充（2026-12-22，D2 → done）**：用户配合在 Switch 启动游戏进入前台后，从平台「应用管理 → 退出当前游戏」二次确认下发。生产任务 #32 回传 `state=done`、`result_code=0`：`APP EXIT status=exited rc=0x00000000 pgl_init=0x00000000 pgl_pid=0x0000000000000086 pgl_term=0x00000000` / `APP EXIT psh_init=0x00000000 psh_pid=0x0000000000000000 psh_term=0x0000f601` / `APP EXIT END`；主机弹「由于发生错误，软件已关闭。」，用户按 OK 回桌面。随后 `PING` 显示 `fg=0000000000000000`、`last=APP EXIT`；审计 #64 记录管理员 `device.dispatch` 201。`failed` 为异常分支未自然触发，由 sysmodule 分支语义/单测覆盖。D2 验收闭环。

### 13.22 D3 终局：hbmenu 探针两次「无法拍摄」与方案 C 固化（2026-12-22）

- 用户在 Switch 相册 → hbmenu 手动运行 `sdmc:/switch/sshots.nro` **两次**，两次现象一致：先黑屏 → 左上角弹出「无法拍摄」→ 退回 hbmenu；无新图落盘。
- 与既有证据合并：sysmodule 上下文 `SHOT` → `applet_rc=0x00001159 / capssu_init=0x00066cce / capssu_rc=0x00000001`（无 applet 会话、caps:su 拒非 applet）；applet 上下文 `appletSaveCurrentScreenshot` 曾回 0x0 但系统「无法截屏」无落盘（假成功）；本次 hbmenu applet 系统级「无法拍摄」。结论：程序主动截屏在本架构不可达，**D3 固化为方案 C**（§10：手柄截图/录制键落盘 emuMMC 相册，平台相册浏览/下载 + ffmpeg 合成/搬运），前端不保留「立即截屏」必失败入口（r59 已移除，方案 C 引导卡 + e2e bundle 断言）。
- **探针 rc 补读归档（设备再次在线时 `GET /switch/agent/shot_probe.txt`，84 B）**：`perm=0x00000000`、`applet_save=0x00000000`、`capssu_init=0x00066cce`、`capsu_init=0x00066cce`（`capssu_save` 因 `capssu_init` 失败未执行）。即：applet 确有基础截屏权限声明且 `appletSaveCurrentScreenshot` 返回 0x0，但系统仍弹「无法拍摄」且无文件落盘（**0x0 假成功**）；直接走 `caps:su`（capssu/capsu）初始化在 applet 上下文被拒 `0x00066cce`；sysmodule 上下文则 `0x00001159`/`0x00066cce`。至此五条路径证据齐全，方案 C 固化结论完全闭合。

### 13.23 伴生 applet 防休眠/保活接口评估：远程保活游戏结构性不可行，前台保活不立项（2026-12-22，代码/头文件级；设备离线未真机复测）

**背景**：D3 截图路径已由真机两次实测证伪并固化方案 C（§13.22）。本节对 D5 保活候选接口做最终价值收敛，判断是否还值得做真机探针验证与产品化。

**两个产品场景拆开判断**：

#### S1：远程保活正在运行的游戏 —— 结构性不可行，固化结论，不做探针

1. 伴生 bridge/applet 是 LibraryApplet，与 application 互斥：游戏一起来，applet 即被系统关闭（§9、§13.15）；不存在后台常驻 applet 可持有保活锁。
2. sysmodule 是唯一常驻组件，但 `__nx_applet_type = AppletType_None`、未调 `appletInitialize`，上表接口在 libnx 本地即返回 `0x1159`（NotInitialized），IPC 未发出；既有真机证据 `SHOT applet_rc=0x00001159 capssu_init=0x00066cce`。
3. sysmodule 侧唯一试过的 `spsm` 命令 2 经核对 SwIPC 为 `Unknown2`，真机 set_rc=0x0 为空操作，无保活效果（§13.4、§13.16）。
4. SleepLock / 自动休眠关闭 / 覆盖休眠时间 / 扩展空闲窗口等状态均绑定前台 applet 生命周期；applet 退出或被系统关闭后不转移给随后启动的游戏，游戏空闲计时由系统按前台应用独立维护。
5. 设备一旦进入休眠即断网，远程无法下发任何保活指令（鸡生蛋问题）；自动休眠策略由 qlaunch/系统侧执行，第三方后台进程无法绕过。

#### S2：停留在 hbmenu/相册时不自动休眠（前台保活） —— 残余价值低，不立项、不落探针

逐接口在 hbmenu applet 上下文（LibraryApplet nro，手动拉起）的判断：

| 接口 | 所属会话 | applet 上下文可能表现 | 产品判断 |
| --- | --- | --- | --- |
| `appletRequestToAcquireSleepLock` / `appletReleaseSleepLock` / `appletReleaseSleepLockTransiently` | ICommonStateGetter | nro 启动后会话应可打开；成功后等待 SleepLock 事件；锁只属于当前前台 nro | 不能保活后台游戏；仅在 nro 前台时有效；产品形态是手动拉起的保活 nro，非远程能力 |
| `appletSetAutoSleepDisabled(bool)` / `appletIsAutoSleepDisabled(bool*)` | IGlobalStateController | 会话应可打开；语义为「当前前台请求系统不关自动休眠」，随前台上下文失效 | 同上 |
| `appletReportUserIsActive(void)` | ICommonStateGetter | 等价上报一次 HID 输入，只重置一次空闲计时；不是持续锁 | 即使周期调用，applet 不在前台时不可达；延缓休眠不等于保活 |
| `appletOverrideAutoSleepTimeAndDimmingTime(...)` | ISelfController | 覆盖当前 applet 休眠/亮度时间，绑定前台上下文 | 同上 |
| `appletSetIdleTimeDetectionExtension(ext)` | IGlobalStateController | 扩展空闲检测窗口，绑定前台上下文 | 同上 |
| `appletSuppressDisablingSleepTemporarily(u64)` | applet 服务（11.0.0+） | 按入参纳秒临时抑制休眠，到期失效 | 一次性窗口，不可持续保活 |

**为什么仍不做探针**：
1. 唯一未实证的 applet 上下文 rc 对产品决策零影响：无论回 0 还是拒绝，都不会做远程保活游戏，也不会做手动保活 nro。
2. D3 已证明 applet 上下文 rc=0 可能是假成功（截图 IPC 通但系统拒落盘）；真防休眠必须静置锁屏观测，正是 `AWAKE ON` 陷阱（set_rc=0 但无效果）——探针 rc 不可信，观测成本高。
3. 该诉求系统设置即可覆盖：主机设置里手动关闭自动休眠；自研 nro 不提供增量价值。
4. 设备当前离线休眠，探针即便写了也无法真机验证；留死代码无收益。

**遗留可选方向（不立项，仅记录）**：`set:sys` 服务（`ChangeAutoSleepEnabled` / `ChangeAutoSleepTime` / `ChangeScreenDimmingTime`）属系统设置面，理论上不依赖 applet 会话；但它是全局配置变更而非「远程保活」，服务权限未核实，本轮不探。`appletDisableSleepTillShutdown`（11.0.0+）同属前台绑定，不在候选。

**结论**：不新增保活探针代码、不保留假开关；sysmodule 维持现状（`AWAKE`/`awake.flag` 为历史兼容空操作，见 sysmodule README）。真机保活探针复测项关闭，不再排期。

### 13.24 D24 票据安全收紧 + 运维统计（r61，平台侧；设备离线未真机回归）

**背景**：D22（迁移 016）已把下载/传输票据改为只存 SHA-256 哈希；D24 在其上收紧 TTL、绑定设备与任务、补齐全终态撤销脱敏，并新增只读运维统计与解锁后真机验证脚本。

**票据模型（`app/devices.py`）**：
- TTL：下载票据 `_DOWNLOAD_TICKET_TTL_SEC=3600`（1 h）；传输票据 `_TRANSFER_TTL_SEC=2*3600`（2 h）；过期由巡检惰性清理，过期票据 410。
- 绑定：下载票据记录 `device_id` + `device_task_id`（迁移 018 `018_device_ticket_binding.sql`）；`ticket_file` 校验归属设备一致、任务未终态，跨设备/跨任务 403 `TSB_DOWNLOAD_TICKET_FORBIDDEN`。传输记录按 `device_id` 隔离，设备 token 不匹配拒绝。
- 终态撤销脱敏：任务进入 `done`/`failed`（含超时清理、取消）即删票据哈希、清空 job 哈希引用，并脱敏 `device_tasks.nsp_url`/`command` 为 `<redacted>`；传输终态（done/failed/canceled）清空 `ticket_hash`。失败/超时重试回到 dispatched 时用平台上仍在的 NSP 重新签发新票据并回填任务 URL，旧票据不可复用。
- 迁移兼容：018 回填历史票据 `device_task_id`，撤销已终态任务关联的在途票据；旧库升级后旧票据失效。

**运维统计**：
- `GET /api/devices/stats`（admin/只读）：`devices.total/online/offline/online_rate`、`offline_reasons`（`heartbeat_timeout`/`unknown` 等计数）、`transfers.by_state`（各状态次数与字节数）、`transfers.total`、`avg_duration_sec`、`recent`（最近 20 条）。
- 前端设备页「运维统计」面板展示在线率、离线原因、传输成功/失败/取消与字节数、平均耗时；加载态/空态齐全；e2e bundle 断言 + 只读回归覆盖。

**解锁后真机验证脚本**：`tools/verify_after_unlock.py`（环境变量 `TSEED_HOST/PORT/EXPECT_VERSION/...`）串起 PING 版本/SD 状态、读回 `shot_probe.txt`、复拉 `bigdown.bin` 校验 sha256、小文件上传/下载回归，并打印 D4 自动关机人工步骤清单；脚本不自动触发关机/重启/PWR OFF。设备离线时输出清晰指引、退出码 2、不抛栈。

**遗留/待真机**：上述真机回归项已于 2026-12-22 第六轮窗口补齐（见 §13.25）；自动关机为人工步骤，脚本不代触发。安全威胁模型、信任边界与残余风险见 `docs/19-security-assessment.md`。

### 13.25 第六轮窗口：r61 票据链路 + 传输/安装真机闭环（2026-12-22，真机已回归通过）

**背景**：§13.24 的平台侧收紧（TTL/绑定/全终态撤销脱敏/统计 API）此前缺真机回归；本轮设备 `sw-qodznsrvkt` v40 在线，在生产 r61（commit `b010798`，rev 138）完成一次新下载传输 + 一次 NSP 安装闭环，并直连生产容器 DB 做只读 SQL 核对。本轮未改代码，无构建/部署。

**verify 脚本基础状态（`tools/verify_after_unlock.py` 实跑）**：
- `PONG v40 sd=1 sdfree=35,811,295,232 sdtotal=996,512,038,912 wok=1 hbcode=200 tls=on fg=0`；`shot_probe.txt` 84 B 读回 `perm=0x00000000 / applet_save=0x00000000 / capssu_init=0x00066cce / capsu_init=0x00066cce`（`capssu_save` 未执行）；`bigdown.bin` 104,857,600 B sha256 `7264223e…d45cdb` MATCH；7 B 小文件往返 sha256 `7d1a5412…d4da9a` MATCH。

**新下载传输 #9（平台→设备）**：
- 目标 `/switch/agent/tsb_r61_dl.bin`，4,194,304 B（4 MiB 单次分片暂存）；`stage/complete` 记 sha256 `2b07811057df887086f06a67edc6ebf911de8b6741156e7a2eb1416a4b8b1b2e`。
- 设备轮询领取下载；平台记录 `state=done`、`size=4,194,304`、`error=ok 4194304 B`，终态后 `ticket_hash` 清空。
- 设备侧对账：GET 回该文件 4,194,304 B，sha256 与 staged 一致；无 `.tsbtmp` 残留。

**安装闭环（job #4 → 任务 #36）**：
- 2048 nxjs NSP（TitleID `01179e9b38a60000`）经下载 job 派发，设备任务 `state=done`、`result_code=0`，回传 `PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`；`APP LIST` 见 `A 01179e9b38a60000 v=0 st=sd type=80`；`push.nsp` 331,480 B 落盘。同种子历史 job #1/#2 为 `install rc=-5 nomem`，本轮安装成功。

**票据/脱敏 DB 核对（生产容器只读 SQL）**：
- `device_download_tickets` 表结构仅 `ticket_hash` 列（无明文票据列）；终态后表内 0 行。
- job #4 `state=done`、`ticket_hash` 清空；任务 #36 `nsp_url`/`command` 均脱敏为 `<redacted>`。
- 终态后重放旧安装票据 URL → `404 TSB_DOWNLOAD_TICKET_NOT_FOUND`（票据行已删，不可复用）；伪造票据同 404。过期 `410`、跨设备/跨任务 `403`、超时清理撤销由单测覆盖（见 §13.24 与 13 D24）。

**统计 API 前后对比**：
- 前：done=5 / 395,079,266 B，failed=1 / 4,600 B，canceled=2 / 0 B，total=8 / 395,083,866 B，avg 307.2s。
- 后：done=6 / 399,273,570 B，failed=1 / 4,600 B，canceled=2 / 0 B，total=9 / 399,278,170 B，avg 283.8s；字节增量 +4,194,304 与传输 #9 一致。

**遗留观察**：
- TTL 真机未等待 1 h；下载 1 h / 传输 2 h 过期与巡检惰性清理由单测 `test_ticket_ttl_constants_are_short`、`test_download_ticket_expired_and_maintenance_sweep_redacts` 覆盖。
- **（r62 已收口）** r61 之前终态的 install 任务 #7–#12 历史明文 `nsp_url`/`command` 由迁移 `019_redact_terminal_task_urls.sql` + 启动幂等回刷一次性脱敏为 `<redacted>`（单测：只动终态行、在途/非 HTTP 命令不误伤、幂等）。
- **（r62 已收口）** 下载传输终态 `sha256` 留空问题：设备未上报摘要时保留暂存阶段落库摘要，暂存记录缺失则从暂存文件重算，都不可得才留空（单测覆盖）。
- 配置复核：`retry_failed=false`、`on_install_done_action=none`；本轮未开启自动关机、未下发关机/重启指令。

### 13.26 第七轮窗口：D4 安装完成自动关机真机全链路闭环（2026-12-22，用户已确认关机并重新开机）

**背景**：§13.20 的自动关机真机触发此前因无管理员写会话、受控环境拦截与设备在线抖动未执行；本轮设备 `sw-qodznsrvkt`（示例内网 `10.0.99.229:8099`）v40 在线，在生产 r61（commit `b010798`，rev 138）经平台自动化规则完成一次真实 install done → 自动关机闭环。本轮未改代码，无构建/部署。

**设置备份基线（管理员会话 `GET /api/settings`）**：`automation.on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、`retry_devices=[]`、`retry_actions=[]`、`retry_window_sec=0`、`retry_max_concurrent=2`；其余通知/做种/分享设置未改动。

**开启自动关机（`PUT /api/settings`，顶层 `confirmed:true`）**：
- 请求体 `{"settings":{"automation.on_install_done_action":"shutdown"},"confirmed":true}` → 200，响应 `on_install_done_action=shutdown`。
- 审计 #71 `settings.auto_shutdown_enabled`（「开启安装完成后自动关机；自动下发的关机任务走既有二次确认门禁」，admin）；#72 `settings.update`。

**真实 install done 触发（`POST /api/devices/sw-qodznsrvkt/magnet`）**：
- 磁力 btih `9e5df33e859d4b76bce9a341693042d27133ef52`，title_id `010081a00ee62000` → 201：下载 job #5、torrent_task #39（seeding，`duplicate=true`，2,464,679 B）。
- 设备任务 #37（install）`state=done`、`result_code=0`（13:10:07），回传 `PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`；活动 #57 `install_done`（#37，delivery=sent）。

**平台自动关机链路（非人工下发关机命令）**：
- #37 终态后 `_dispatch_auto_shutdown` 自动插入 shutdown 任务 #38；审计 #74 `device.auto_shutdown`（actor_role=guest，target=38，detail「安装完成自动关机：源任务 #37，自动任务 #38」）。
- 活动 #58 `auto_action`：`source_task_id=37`、`auto_task_id=38`，delivery=sent。

**设备执行关机与离线证据**：
- 任务 #38（shutdown）`state=done`、`result_code=0`、`result_msg=SHUTTING DOWN`（13:10:12，reported_at=1797916212）；活动 #59 `install_done`（shutdown #38，`SHUTTING DOWN`，delivery=sent）。
- 心跳停止：平台 `GET /api/devices` `status=offline / link_state=offline`，`last_seen_at` 停在 1797916212；活动 #60 `device_offline`（13:12:45，心跳超时，delivery=sent）。
- 直连示例内网 `10.0.99.229:8099` PING `TimeoutError`（TCP 不可达），与平台离线一致。

**配置恢复（关机确认后立即，服务端设置不依赖设备在线）**：
- `PUT /api/settings` 恢复 `automation.on_install_done_action=none`（`confirmed:true`）→ 200；审计 #75 `settings.update`。
- `GET /api/settings` 读回确认：`on_install_done_action=none`、`retry_failed=false`、`max_retries=1`、`timeout_cleanup_sec=1800`、范围键与并发上限均为基线值；本轮未误触发全局重试/超时清理。

**结论 / 遗留**：
- 全链路真机通过：`install done → 平台自动 shutdown 任务 → 审计 device.auto_shutdown → 活动 auto_action → 设备执行关机并离线`；D4 安装完成自动关机验收闭环。
- **设备关机已由用户确认**：用户反馈 Switch 确实被关机，并重新短接 + payload 注入开机；离线判定依据为 shutdown 回执 `SHUTTING DOWN rc=0` + 心跳停止 + 8099 TCP 不可达 + 用户确认（与既有离线口径一致）。
- **（r62 已收口）** 关闭审计事件缺口：恢复 `none` 时落独立审计 `settings.auto_shutdown_disabled`（含单测），开启审计 `settings.auto_shutdown_enabled` 不变。
- **主机侧确认已补齐（2026-12-22 用户反馈）**：用户确认设备确实被关机并重新开机；离线判定依据为 shutdown 回执 `SHUTTING DOWN rc=0` + 心跳停止 + 8099 TCP 不可达 + 用户确认。

### 13.27 第八轮窗口：D27 根因闭环 + v41 长任务进程内调度 + 下载瞬时错误自动重试/Range 续传（2026-12-22，**真机已闭环**）

**背景**：D27 实证——设备网络掉线时 loopback 命令通道被协议栈复位，`localExec` 读到 0 字节即回 `ERR no response`，worker 仍在后台下载；`curlDownload` 遇 `rc=56`（206 中途断流）直接失败退出；平台任务行 `updated_at` 不随进度刷新，超时清理存在误杀风险（因果链见 `docs/13` D27）。

**设备端协议/代码变更（`device-agent/sysmodule/source/main.c`，容器构建 + 真机验证）**：
- 平台任务改进程内调度：`taskThread` 不再经 loopback 8099 发命令；新增命令回包内存缓冲（`dispSend` 收集），长任务下载/安装期间命令通道抖动不再误报 `ERR no response`，任务线程等真实命令结果再回写。心跳/PING 仍分线程，未回归。
- `curlDownload`/`httpDownload` 瞬时错误自动重试 + Range 续传：可重试 curl 码 7/18/28/35/52/56，HTTP 429/5xx；指数退避 2/4/8/15/30 s、最多 6 次；每轮以实际落盘字节数续传（预分配全尺寸文件不用文件大小当断点）；服务端忽略 Range 回 200 则清空从头重下；重试耗尽才回原有 `http code rc=xx`；失败/断流保留部分文件、不覆盖已有完整文件；安装只在下载完整（大小匹配）后执行。
- 版本串 v40→v41（PONG/firmware/User-Agent/boot log）；`tools/package_device_assets.sh` `SYS_VERSION=v41`。

**平台侧变更（`service/app/`）**：超时清理跳过「在线且心跳 `installing`（设备 `g_task_busy`）」的任务，离线/空闲滞留任务按阈值回收；重试分类补 `rc=7/18/28/35/52/56`、`http 429/502/503/504`；配套单测（在线 installing 不误杀 / 离线滞留回收；新瞬时错误码可重试）。

**真机证据（设备 sw-qodznsrvkt，本机 Range 服务 `192.168.2.1:8899`）**：
- 样本 Boomerang Fu 主包本地 NSP 427,721,486 B（sha256 `d9cb9e7a…62bc413`），目标 `/switch/agent/push_test.nsp`；断点 `push.nsp` 154,613,840 B 全程保留。
- 18:09:48 PUSH；18:10:03 传到 16%/70.7 MB 人为中断；18:10:13 恢复。日志：`dl: done 72111376/427721486 state=3 attempt=0` → 重试 attempt 1–3 连接被拒 → `dl: status=206 clen=355610110 total=427721486`（从 72,111,376 断点续传）→ `dl: done 355610110/355610110 state=2 attempt=4`；`install: nsp size=427721486 files=7` → `esImportTicket rc=0x00000000 ok` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`。
- 另：59.0 MB vivitter 补丁 NSP 一次推送 `install rc=0 id=0x01007EE01D93A800 v65536 type=0x81 contents=4`。
- 部署二进制 527,412 B，sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`，重启后 `PONG v41 sd=1 … boot=5acf`。

**结论 / 遗留**：设备端 v41 续传与长任务健壮性真机闭环；生产节点 fevm1 仍离线（503 `BOX_GATEWAY_NO_NODE`），任务 #39 生产链路续传待节点恢复。遗留显示口径：续传期间 PING `dl=done/total` 分母取 206 分段长度（可 >100%），纯展示、不影响完整性判断，后续窗口修正。

### 13.28 第九轮窗口：APP DEL 清理重装 + r66 + v42 任务回包捕获修复（2026-12-22，安装闭环；v42 未部署，视觉待用户确认）

**现象与现场核实**：r65 任务 #40 安装 `rc=0` 后桌面 Boomerang Fu 仍显示「空云/未下载」且启动报错。设备 v41 在线：`APP NAME 010081a00ee62000` → `rc=0 v=1.4.0 name=Boomerang Fu`；`APP LIST` 有 base/patch/DLC 三条；`sys25.log` 见 7 文件、4 NCA（cnmt 3,584 / 主 426,754,048 / 176,128 / 783,360 B）、`esImportTicket rc=0`、`meta committed`、`nsPushApplicationRecord rc=0`，4 个 NCA 位于 `/emuMMC/SD00/Nintendo/Contents/registered/`。内容已落盘，占位更像旧 NS application record/HOME 状态未覆盖。

**清理与干净重装**：
- 管理员确认下发任务 #41 `APP DEL 010081a00ee62000`；设备 `appdel: tid=010081a00ee62000 metas=1 contents=4 left=-1 ns=0x00000000`，`APP LIST` 三条消失，`sd_free` 回升；Vivitter 记录未动。平台因 v41 响应捕获缺陷把 #41 记为 `failed`/空 `result_msg`（历史保留）。
- 同磁力新建 **job #11 / 任务 #42**（产物 `data/convert/0000000011/…nsp`，427,721,476 B，`product_sha256=a703104f…d25f76f2`，`convert_mode=after_download`）。首次下载遇网关 502/`BOX_GATEWAY_NO_NODE` 在 59,770,544 B 截断，`install rc=-6 nsp read @58728196 got=1042348/1048576` 并回滚 1 NCA；断点保留。
- r66 部署（rev 151，`BUILD_COMMIT=e4abfe3`）后，`retry_policy` 新增 `nsp read`（仅管理员手动可重试，install 不自动重试）；管理员 retry 任务 #42，设备从 59,770,544 B Range 续传至 427,721,476 B：`cdl: done 427721476/427721476 code=206 attempt=0` → `install: nsp size=427721476 files=7` → 4 NCA `registered nca` → `esImportTicket rc=0` → `meta committed id=0x010081A00EE62000 ver=0` → `nsPushApplicationRecord rc=0x00000000 ok` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3` → `task: #42 ok=1 resp=…`、`report #42 ok state=done http=200`。任务 #42/job #11 done，`APP LIST` 仅主包 `010081a00ee62000 v=0 st=sd type=80`，Vivitter `01007ee01d93a000` type80/type81 仍在，`sdfree=35,612,983,296`；安装后 `DEL /switch/agent/push.nsp` 成功。

**设备端缺陷与 v42（源码/容器构建完成，未部署）**：v41 `g_disp_capture` 仅 `dispSend()` 收集，`tseed_manage.cpp::say()` 直接 `tseed_send()` 绕过捕获，导致 `APP DEL` 实际成功但平台记 failed；且 `g_disp_capture` 未按连接来源隔离，任务运行期间普通 8099 查询回包会混入任务响应（任务 #42 首次失败时 `result_msg` 以 `PONG v41 …` 开头）。v42（commit `e4abfe3`）：`tseed_send(c,...)` 仅在 `c < 0 && g_disp_capture` 进捕获缓冲、`g_disp_sink` 扩至 8192 B、`dispSend()` 统一委托 `tseed_send`、版本串/PONG/User-Agent/heartbeat firmware 升 v42；本地 devkitPro 容器构建 `tseed-sys.nsp` 527,540 B，sha256 `b75bcf51cad367879fe82f91b332879945045fc48b3eae9e7ce4f079980b4c40`。**部署 v42 需重启设备，未获用户授权前不执行；dist/manifest 与生产 `/api/device-assets` 仍为 v41。**

**未验证 / 待用户确认**：桌面「空云/未下载」占位是否消失、点击启动是否不再报「发生错误」需用户目视/点击；若仍占位，需用户同意后重启 HOME/设备再验。v42 捕获修复未真机复验（D31 open）。阶段 B 真实 BT 顺序下载重叠仍未观测（job #11 `after_download`，D29 维持 partial）。固定 `push.nsp` 跨产物前缀风险代码未修（D30 open，本轮靠安装后删文件规避）。

### 13.29 第十轮窗口：用户从 HOME 手动删除占位并重启后重装（2026-12-22 22:36，job #12 / 任务 #43，视觉待用户确认）

- 任务 #42 后用户复验仍「空云/未下载」且启动报错；用户从 Switch HOME 手动删除 Boomerang Fu 并重启 Switch（本轮不再重启/关机）。
- 删除后核实：`PING` v41（`boot=8db5`）；`APP LIST` 696 条且无 `010081a00ee62000`；`/emuMMC/SD00/Nintendo/Contents/registered` 4 个旧 NCA 文件清空；`sdfree=36,468,031,488`；Vivitter（type80/type81）与 2048（type80）记录保留。重启后安装前 `APP NAME` 返回 `0x0000e401`（ns 会话未初始化），不视为标题异常。
- `POST /api/devices/sw-qodznsrvkt/magnet` 同磁力创建 job #12（产物 427,721,476 B / `a703104f…d25f76f2`，`after_download`），自动派发任务 #43。结果：`cdl: done 427721476/427721476 code=200` → `install: nsp size=427721476 files=7` → 4 NCA 注册 → `esImportTicket rc=0` → `meta committed` → `nsPushApplicationRecord rc=0` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3` → `report #43 ok state=done`；任务 #43 `done/rc=0`、job #12 `done`。
- `APP LIST` 仅 `A 010081a00ee62000 v=0 st=sd type=80`（无旧 patch/DLC 记录）；`APP NAME` → `rc=0x0 v=1.0 name=Boomerang Fu`；Vivitter 保留；`sdfree=35,610,165,248`，`PING busy=0`；`push.nsp` 暂留。**未验证**：桌面占位是否消失、启动是否正常需用户确认；若仍异常，下一步对比正常标题的 NS/NCM 元数据，不擅自重启或部署 v42。本轮无代码变更，未构建/部署 r67。

### 13.30 第十一轮窗口：Boomerang Fu 更新补丁安装（2026-12-22 23:06，job #13 / 任务 #44；启动待用户确认）

- **用户确认**：任务 #43 后桌面图标已正常（无「需下载」标记）；启动提示「需要更新软件。将开始下载更新数据。退出｜下载」，退出回桌面——仅 base v0 不足。
- **补丁样本核对**：torrent #38 `Boomerang Fu [NSZ]/Boomerang Fu [010081A00EE62800][v1507328] (0.29 GB).nsz`，212,451,601 B，sha256 `0c8fe2ac0503f979efc5aca76ac44ad78bd055b0ec40fc69dc64a9394ed8cb21`（区别于本地旧目录 `v1376256` 175.5 MB 补丁）。采用既有平台 API 选片：`PATCH /api/tasks/38 {"selected_file":"…[010081A00EE62800][v1507328]…nsz"}`，转换完成后恢复为 base NSZ。
- **转换/下发/安装**：`POST /api/devices/sw-qodznsrvkt/magnet`（title_id `010081a00ee62800`）→ job #13（`source_format=nsz`、`convert_mode=after_download`、产物 303,362,830 B、`source_sha256=0c8fe2ac…d8cb21`、`product_sha256=ee0b9adf…c4f3e`）→ 任务 #44。首次约 33.5 MB 处 `ERR push dl http 0 rc=7`；管理员 retry（r66 重签票据）后 `cdl: done 303362830/303362830 code=206 attempt=0` → `install: nsp size=303362830 files=7` → 4 NCA（9,216 / 157,696 / 302,322,688 / 868,864 B）注册 → `esImportTicket rc=0` → `cnmt title=0x010081A00EE62800 ver=1507328 type=0x81 contents=8` → `meta committed` → `nsPushApplicationRecord rc=0` → `push: install rc=0 id=0x010081A00EE62800 v1507328 type=0x81 contents=8` → `report #44 ok state=done http=200`。任务 #44 done（`retries=1`、`result_code=0`、`result_msg` 干净），job #13 done。
- **设备/清理**：`APP LIST` 含 `A 010081a00ee62000 v=0 st=sd type=80` 与 `A 010081a00ee62000 v=1507328 st=sd type=81`；`APP NAME` → `rc=0 v=1.4.0 name=Boomerang Fu`；Vivitter type80/type81 保留；`/switch/agent/push.nsp` 已删，`PWR` `sdfree=35,733,307,392`。旧重复转换产物 `convert/0000000010`、`0000000011` 已清理，保留 `0000000012`（base）与 `0000000013`（patch）；`/api/settings` `on_install_done_action=none`、`timeout_cleanup_sec=3600` 未变。平台无代码改动（既有 `selected_file` PATCH + magnet 流水线已覆蓋），未构建/部署 r67。
- **未验证**：用户点击启动是否不再要求更新并能进入游戏；D26/B5 仍 partial。


### 13.31 第十二轮窗口：Boomerang Fu 收尾 + D30 唯一推送路径上线真机复验（2026-12-22 23:55，r67 / rev 153）

- **Boomerang Fu 闭环**：用户确认 Boomerang Fu 现在可以正常运行（base `010081a00ee62000` v0 + 补丁 `010081A00EE62800` v1507328，图标无占位、启动不再要求更新）。`docs/13` D26、`docs/17` B5/B6 按事实改 **done**；B7 主链路验收①闭环，D28 `NCZBLOCK` 样本与 D29 阶段 B 真实顺序下载在线重叠仍为单列残余，B7 保持 partial。
- **D30 修复（commit `ea4646f`）**：平台 `dispatch` 对未指定 path 的 install 生成唯一 `tsb_push_<16hex>.nsp`；下载 job 的 install 固定使用 `/switch/agent/tsb_push_job_<job_id>.nsp`（同一任务 retry 保持路径供 Range 续传）；安装终态 `done` 后自动下发 `fs_delete` 清理该平台路径并写 `device.auto_cleanup` 审计（旧固定 `/switch/agent/push.nsp` 与显式自定义路径不自动删除；失败任务保留断点不清理）。新增 3 个 D30 单测 + 适配自动清理任务，`pytest` **302 passed**、`ruff check app/devices.py` 通过。
- **r67 部署**：build `650068b0-fe7e-4b16-8628-6270ccb32333`（imageId `sha256:eeb8fe1d3ce4027a8a064a544df43a04b7ecd358a2250837be447ebb0890193a`）→ `services deploy` rev 153 running；`/healthz` → 200 `r67/ea4646f` MATCH；`/api/settings` `on_install_done_action=none`、`timeout_cleanup_sec=3600`；`/api/device-assets` 仍 v41、bridge v2（未部署 v42，未重启设备）。
- **真机验证（设备 v41 在线，游戏前台中）**：job #14（临时选补丁 NSZ → 转换产物 303,362,830 B / `ee0b9adf…c4f3e`，选片恢复 base）自动派发任务 #45，`params={"path":"/switch/agent/tsb_push_job_14.nsp"}`；设备日志 `task: exec #45 PUSH … /switch/agent/tsb_push_job_14.nsp`、`cdl: done 303362830/303362830 code=200`、`install: nsp size=303362830 files=7`。因载荷是已安装同版本补丁，`install: FAIL register content rc=0x00000805`、`push: install rc=-1`（重复内容）；既有 base+补丁保持正常（`APP LIST` base+patch、`APP NAME v=1.4.0`、Vivitter 保留、`PING fg=010081a00ee62000` 仍在游戏前台）。随后平台自动派发任务 #46 `fs_delete`：设备 `task: exec #46 DEL /switch/agent/tsb_push_job_14.nsp`、`task: #46 ok=1 resp=DEL rc=0x00000000`、`report http=200`；审计 `device.auto_cleanup` target 46；`LS /switch/agent` 无 `push.nsp`/`tsb_push_*` 残留；`device_download_tickets` 0 行；job #14 done 且 `data/convert/0000000014` 已删（`data/convert` 为空）。
- **口径/D31 复现**：D30 的「唯一路径 + 自动清理」已单测 + 部署 + 真机验证，D30 标 done；重装同版本补丁失败不作为安装成功证据。任务 #45 期间普通 PING 回包混入 `result_msg`（两段 `PONG v41…`），平台把实际 `install rc=-1` 误记 done，属 D31 v41 捕获缺陷复现；D31 仍 open，v42 未部署，部署需重启设备并经用户明确授权。
- **清理**：job #12/#13/#14 转换产物均删除；保留 torrent #38 seeding 源与 `precheck_main`；`data/_backup` 空；设备无 `push.nsp`/`tsb_push_*`；未做关机/重启。

### 13.32 I3 多设备接入向导（2026-12-24，本地门禁通过，待发版）

- **背景**：§13.1 的三步教程与既有单设备配置/部署包下载只覆盖首台；第二台及后续 Switch 需要一个分步向导，把「选设备 → 模板/部署包入口 → SD 写入 → 自检」串成产品内流程，且不把真实 token 透到向导页面。
- **接入流程口径**：向导后端三个只读/受限接口（见 docs/05 I3）：`/api/devices/onboarding/template`（字段说明、SD 步骤/文件清单、错误码排查，设备无关、只读可见）、`/api/devices/{id}/onboarding`（基于 `last_seen_at` 的三态自检 `waiting/connected/failed` 与设备摘要、bundle 入口）、`/api/devices/{id}/onboarding/conf`（admin 下载占位 conf 模板，审计 `device.onboarding_conf_download`）。
- **conf 占位口径**：模板内 `token=<DEVICE_TOKEN>`、`device_id=<DEVICE_ID>`、`platform_url=<PLATFORM_URL>`、`poll_interval_s=<POLL_INTERVAL_S>`；设备专属模板只回填非机密的 `platform_url/device_id` 与默认 `poll_interval_s=15`，token 恒为占位符。字段与 sysmodule `confParseText` 对齐：`platform_url / device_id / token / poll_interval_s / tls_verify / ca_bundle_path`（`device_name` 为平台侧展示名，不参与设备端解析）。
- **自检与排查**：等待态 5s 轮询、120s 超时给排查建议；失败排查清单为 advisory：`400` 参数/配置、`401` token 无效或未生效、`404` 设备未注册、`timeout` 网络不可达/TLS 校验失败。部署包仍走既有 `/bundle`，含真实 token 的配置仍走既有 `/config`（admin 门禁与审计不变）；向导不新增设备侧写命令。

## 14. NSZ/NCZ 格式调研与边下边装路线 ADR（2026-12-22，本步不改业务代码）

> 本章回答 B5/B6 阻塞点：「平台 `PUSH`/内置安装器为何只能吃标准 PFS0 NSP，NSZ 怎么落地」。
> 本步只做调研、设计与文档，未改业务代码；可复现的原型脚本在 `/tmp`（未入库，见 §14.2.5）。
> 术语：**NSZ** = 压缩 NSP 容器（外层 PFS0）；**NCZ** = 压缩后的 NCA；**XCZ** = 压缩 XCI 容器；
> **NSPZ/XCIZ** = nsZip 块压缩变体（本仓不支持）。未发现名为 **NSV** 的标准 Switch 安装格式；
> 若目录/种子出现 `.nsv`，需单独识别（可能是视频容器或误标），不得按 NSZ 解析。

### 14.1 背景与问题定义

- 线上目录 7,387 条聚合条目里大量本体/补丁以 **NSZ** 分发（任务 28/30「[NSZ]」、Boomerang Fu 合集 `1dd5fbb4…` 主包+补丁均为 NSZ，见 17 B5/B6）。
- 现有安装闭环：平台 BT 下载 → 下载票据 → 设备 `PUSH <url> <path>` → 内置 `tseed_install_nsp` 解析安装。该安装器只解析标准 PFS0/NSP，**遇到 NCZ 无法解包**（源码证据见 §14.3.1）。
- 目标：在不破坏现有 `PUSH` 链路与安全边界的前提下，让 NSZ 内容可被安装；明确三条候选路线的取舍、推荐路线、分阶段实施计划与失败回退。

### 14.2 NSZ/NCZ 格式调研结论

#### 14.2.1 外层容器：与标准 NSP 同构

- NSZ 外层就是 **PFS0**（magic `PFS0`，文件计数 u32、字符串表大小 u32、保留 u32、条目表 `{offset:u64, size:u64, nameOffset:u32, reserved:u32}`，后跟字符串表与文件数据），与标准 NSP 一致（来源：nsz `Pfs0.py`、Switchbrew `PFS0` 段）。
- 同一容器内 **NCZ 与未压缩 NCA 可以混存**：不可压缩/已压缩/过小的 NCA 直通为 `.nca`，可压缩 NCA 变成 `.ncz`。
- 非 NCA 文件原样保留：`.tik`（票据，内含 titlekey/rightsId）、`.cert`（证书）、`.cnmt.xml`（元信息 XML）；控制 NCA 内的图标/nacp 不单独拆出。

#### 14.2.2 NCZ 内部布局（压缩 NCA）

依据 nicoboss/nsz `BlockCompressor.py`（写入侧）、`IndependentNczDecompressor.py` / `IndependentNczDecompressorConcise.py`（读取侧）与 Switchbrew NCA 规范核实：

1. **保留的 NCA 头**：NCZ 前 `0x4000` 字节与原 NCA 头逐字节一致（仍加密，不解开）。解压重建时这一段原样拷回。
2. **`NCZSECTN` 段表**（`0x4000` 起，magic 8B `NCZSECTN`）：
   - 段计数 u64；每个段 64B：`offset:u64`（在 NCA 内偏移，0x200 扇区粒度）、`size:u64`、`cryptoType:u64`、`padding:u64`、`cryptoKey:16B`、`cryptoCounter:16B`。
   - `cryptoType`（nsz `Crypto` 枚举）：`0`=错误/保留、`1`=明文 NONE、`2`=AES-XTS、`3`=AES-CTR、`4`=BKTR/AES-CTR EX；14.0.0+ 另有 SkipLayerHash 变体（见 Switchbrew `EncryptionType`）。解压侧对 `3/4` 走 AES-CTR 重加密，`1` 明文直通，`2` 按 XTS 口径。
   - **`cryptoKey`/`cryptoCounter` 已在压缩时派生并写入段表**；解压侧直接用，不再回解 NCA 头/key area。
3. **可选 `NCZBLOCK` 块表**（magic 8B `NCZBLOCK`）：版本 u8、类型 u8、保留 u8、块大小指数 u8（默认 2^14 = 16 KiB）、块数 u32、解压后大小 u64、每块压缩后大小 u32 列表。某块若压缩后 ≥ 原始大小则**直通不压**（块表大小记为原始值）。无 `NCZBLOCK` 时，段数据整体是**一条 zstd 流**（solid 压缩）。
4. **zstd 解压与重加密**：按段顺序消费 zstd 流；`cryptoType ∈ {3,4}` 的段按 AES-CTR 重新加密。CTR 计数器：nonce 取 `cryptoCounter[0:8]`，初始值 = `offset >> 4`（扇区/16 字节粒度）；解压输出偏移即 NCA 内偏移。
5. **校验**：重建后的整条 NCA 做 SHA-256，与文件名前缀的 32 hex 比对（`VERIFIED`/`MISMATCH`）；这是 nsz CLI 既有校验口径。

#### 14.2.3 密钥与 key generation

- 压缩侧（NSP→NSZ）需要：NCA 头 XTS 用的 `header_key`、key area 解包用的各代 `key_area_key`（按 NCA 头 `KeyGeneration`/`KeyAreaEncryptionKeyIndex` 选）、rights-managed NCA 的 titlekey（来自票据 `title.keys`/rightsId）。密钥清单与解析见 nsz `nut/Keys.py`、`Fs/Nca.py`。
- **解压侧（NSZ→NSP）**：段密钥/计数器已在 `NCZSECTN` 内嵌，独立解压参考实现全程不加载 `prod.keys`/`title.keys`（`IndependentNczDecompressor.py` 无 keys 引用）。
- key generation 处理在压缩侧完成；解压侧不做代际推导，直接消费内嵌段参数。

#### 14.2.4 哪些 NCA 不能被压缩 / 直通规则

- nsz 压缩条件（`BlockCompressor.py`）：内容类型为 `Program(0)` / `PublicData(5)`、大小 > `0x4000`、且已打包为 PFS0/ROMFS；不满足则直通为标准 NCA。
- Data 类型 delta 片段、CNMT NCA、控制 NCA 等通常直通；已压缩/不可压缩段在块级直通。
- 未压缩 NCA 在 NSZ 内就是标准 NCA，平台/设备无需任何解压即可交给现有安装器。

#### 14.2.5 本地样本实测（2026-12-22，只读 + /tmp 原型）

- 本机 `/Volumes/data/nsp/` 下 75 个 `.nsz` 样本批量扫描：**全部使用整包 zstd 流（无 `NCZBLOCK` 块表）**；每个 NSZ 含 1 个 `.ncz` + 若干直通 `.nca`/`.tik`/`.cert`/`.cnmt.xml`。
- 原型脚本（`/tmp/nsz_proto2.py`，`/tmp/nsz-proto-venv`，zstandard + pycryptodome，未入库）对 Boomerang Fu 补丁 NSZ（`010081A00EE62800` v1376256）端到端解包：
  - NCZ `174,300,590 B` → 解压 `247,974,400 B`，本机约 `1.05 s`；cert/tik/control/cnmt 等条目原样读出。
  - **原型局限（如实记录）**：原型重建 NCA 的 SHA-256 前缀与文件名 32 hex 未对齐，说明原型的段重组/CTR 口径仍有缺陷；**原型不作为生产转换器**，生产路线复用 nsz CLI 或经严格校验的最小实现（§14.5）。
- 既有实证：2026-12-21 FEVM1 用 `nsz 5.0.0` 解压主包/补丁 NSP，每条 NCA `VERIFIED`（见 §12.7、17 B6），证明现成转换器路径可用。

#### 14.2.6 第三方安装器现状（对照）

| 实现 | NSZ/XCZ 支持 | 运行形态 | 与本仓架构的关系 |
| --- | --- | --- | --- |
| Tinfoil（blawar/tinfoil） | 自带 NSZ/XCZ 解压安装，需 `keys.txt` | hbmenu nro | §9 权限墙下 sysmodule 不能远程拉起；不能作为本仓自动安装器 |
| DBI（rashevskyv/dbi） | 支持 NSP/NSZ/XCI/XCZ 本机/USB/HTTP 解压安装 | hbmenu nro | 同上；只能用户手动在 hbmenu 运行 |
| Awoo Installer（Huntereb，已停更） | 基于 Tinfoil，NSP/NSZ/XCI/XCZ | hbmenu nro | 同上，且项目 dead |
| nxdumptool | 从运行中标题导出未加密 NSP/NCA（生产侧工具，不消费 NSZ） | hbmenu nro | 与本仓下载→安装链路不相交 |

> 结论：第三方安装器都在设备上自带解压，但都是 hbmenu nro，受 §9 启动权限墙约束无法被 sysmodule 远程拉起；本仓全自动闭环仍需「NSZ 先变标准 NSP，再走内置安装器」，或在 sysmodule 内自做解压（路线②）。

### 14.3 现有链路盘点（源码证据）

#### 14.3.1 平台 `PUSH` 与内置安装器：只吃标准 PFS0 NSP

- 平台侧 `service/app/devices.py`：install 任务组装命令 `PUSH <nsp_url> <target>`（`_build_device_command`，action=`install` 必须带 `nsp_url`）；下载 job 经 `sync_download_jobs` 签发下载票据、回填任务 `nsp_url`，设备出站轮询领取。
- 设备侧 `device-agent/sysmodule/source/main.c`：`PUSH` 分支调 `curlDownload` 落盘后调用 `tseed_install_nsp(path, …)`（main.c 675/880/906/918 行）。
- 安装器源码（`tseed_install.cpp`、`nsp_header.cpp`、`cnmt_parser.cpp`）：
  - 入口只认 `PFS0` 外层；`nsp_header.cpp` 分类器虽识别 `.ncz` 扩展名，但安装循环按标准 NCA 字节直接写入占位内容，**没有 zstd 解压、没有 `NCZSECTN/NCZBLOCK` 解析、没有段密钥/CTR 处理分支**。
  - NCA 头解析、CNMT 解析、内容元数据比对均基于标准 NCA 布局；NCZ 在 `0x4000` 之后结构完全不同，直接喂入必然解析失败或装出损坏内容。
- 结论：**当前链路从平台到设备都没有 NSZ 感知**；NSZ 必须在到达内置安装器之前被转成标准 NSP。

#### 14.3.2 设备端能力与约束

- 已有：libcurl（TLS 校验、Range 续传、空闲退避，v38/v40 已真机闭环，见 15 §13.17/§13.19）、文件系统读写、内置 `ncm` 安装器、mbedTLS、zlib。
- 未链接：**zstd 库**（`Makefile.sysmodule` 当前 `LIBS = -lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lnx`，无 `-lzstd`）；devkitPro 构建容器 portlib 已含 zstd（`device-agent/tools/build_in_docker.sh` 注释），链上补 `-lzstd` 可行，但解压+重加密+流式安装的实现量与内存占用需单独 R&D。
- 约束（历史真机观测）：sysmodule 无 applet 会话（§9/§13.15）；内存/堆有限（2048 曾 `rc=-5 nomem`，后成功）；SD 剩余约 33 GiB（v40 `sdfree=35,814,309,888`）；Wi-Fi/桥接带宽约 1–3 MB/s 且间歇抖动；平台到设备支持 4 MiB 分片 Range 续传。

#### 14.3.3 平台端能力与约束

- libtorrent 2.1.3 引擎：任务/做种/分享/Range 下载链路成熟；下载产物落数据卷，可被后续步骤读取转换。
- 现状：服务镜像 `python:3.11-slim-bookworm`，依赖仅 `libtorrent/fastapi/uvicorn` 等；**无 zstandard/pycryptodome，也无 nsz 转换器**（`requirements.txt`、Dockerfile 核实）。
- 平台到设备的搬运仍受家庭内网/桥接带宽限制；NSZ 体积更小（压缩比常见 50–80%，见 nsz 文档），对下载侧有利，但转换后的 NSP 体积是安装/搬运口径。

### 14.4 三条路线对比

| 维度 | ① 平台侧边下边转 NSZ→NSP（平台解压/流式） | ② Switch sysmodule 端边下边解压/流式安装 | ③ 预转换保底（BT 完成后平台离线转 NSP 再推送） |
| --- | --- | --- | --- |
| 解压位置 | 平台 NAS/容器 | 设备 SD/内存 | 平台 NAS/容器（离线批处理） |
| 设备端改动 | 无（沿用现有 `PUSH`+内置安装器） | 大：新增 zstd 链接、NCZ 解析、段解密/重加密、流式 `ncm` 安装；需真机逐段验证 | 无 |
| 平台端改动 | 中：转换任务状态机、产物暂存、错误回退 | 小：下载链接不变 | 中：BT 完成后挂转换步骤，产物入暂存 |
| 内存压力 | 平台内存充足，可整包/分块解压 | 高：sysmodule 堆有限，历史 `nomem` 前科；zstd 解压缓冲 + 段缓冲叠加风险 | 低：离线转换，不占设备内存 |
| SD 占用 | 转换后 NSP 落 SD 一份（与现链路相同）；边下边转可避免 SD 双写 NSZ | 可流式不落整包 NSZ，但实现复杂；中途失败残留需清理 | 平台侧存 NSZ 源 + 转换 NSP；SD 仅装 NSP |
| 断点续传 | 平台下载已有 BT 续传；转换产物可重跑；设备搬运沿用 Range 续传 | 解压/流式安装中途断点恢复口径未定，风险高 | 转换可重跑；设备搬运 Range 续传 |
| 密钥暴露面 | 小：解压可消费内嵌段密钥；若复用 nsz CLI，keys 从环境变量/只读 secret 文件注入，不入库/日志/文档 | 最小：keys 读设备本地 `/switch/prod.keys`，**不上传平台**；但设备被攻破即暴露 | 同 ① |
| 失败回退 | 转换失败保留源 NSZ，任务置 `convert_failed`，可转 ③ 离线重转或报错 | 解压/安装失败需清理半成品，回退口径待定 | 转换失败保留源 NSZ + 报错状态，人工/重试重转 |
| 兼容性 | 产物是标准 NSP，内置安装器已实证可装（2048 NSP `rc=0`） | 需自证重建 NCA 与官方一致；第三方解压逻辑（Tinfoil/DBI）成熟但不可直接移植到 sysmodule | 同 ① |
| 实现复杂度 | 中（可先复用 nsz CLI，再评估内嵌最小解压） | 高（受限环境 + 密码学 + 流式安装 + 真机验证） | 中低（最稳的第一版） |
| 主要风险 | 平台转换依赖密钥注入口径；大体积 NSP 搬运慢 | 内存/稳定性/可维护性；sysmodule 改动必须真机闭环 | 平台磁盘双占；转换串行拖慢安装 |

### 14.5 推荐路线与分阶段实施计划

**总体推荐：以 ③ 预转换保底作为第一版最小闭环，平台侧转换后沿用现有 `PUSH` 链路；阶段 B 再做平台侧边下边转（①）降双占；阶段 C 把设备端流式解压（②）列为远期 R&D，不立项、不进入 v1 交付。**

理由：内置安装器已真机可装标准 NSP；平台侧解压内存/工具链成熟、密钥可控；设备端在 sysmodule 受限环境里自做 zstd+密码学+流式安装，风险与验证成本最高，放最后。

#### 阶段 A：预转换保底（最小闭环，优先落地）

1. **识别格式**：下载 job/任务记录源格式（`.nsp/.nsz/.xci/.xcz`）；NSZ 条目在下载完成后进入转换步骤。
2. **平台离线转换**：BT 完成 → 平台容器内调转换器（首选 nsz CLI `nsz -D`，PyPI `nsz 5.0.0`，镜像补 `zstandard/pycryptodome`；密钥只从环境变量/只读 secret 文件读取，见 §14.7）→ 产物标准 NSP 入暂存目录，算 SHA-256，过 nsz 既有 `VERIFIED` 口径校验。
3. **沿用现有推送**：转换产物生成无密码 HTTP 直链（分享票据口径同现有下载票据），设备 `PUSH` 下载 + 内置安装器，链路与 2048 NSP 闭环一致。
4. **失败回退**：
   - 转换失败/哈希不匹配/空间不足：**保留源 NSZ**，job 置 `convert_failed`（错误码见 §14.6），不产生半成品 NSP；允许重试重跑转换；连续失败转人工/报错状态。
   - 转换成功但设备安装失败：按现有安装失败口径回写，源 NSZ 与产物 NSP 暂存保留到超时清理。
5. **第一版验收**：Boomerang Fu 主包 NSZ → 平台转 NSP → 设备安装 `rc=0`、`APP LIST` 可见、启动不报错（对齐 B5 验收）。

#### 阶段 B：平台侧边下边转（优化，减双占/提速）

- 在阶段 A 转换器稳定后，评估流式/分块解压：边下载 NSZ 边按段解压重建 NSP，减少平台磁盘与 SD 的双写；保留整包预转换作为降级路径。
- 任务状态机新增 `converting` 态（§14.6）；转换产物与源 NSZ 的生命周期、断点重跑、磁盘水位纳入巡检。
- 边界：平台侧仍不暴露密钥；流式实现须保证重建 NCA 可被内置安装器接受，先小样本真机验证再放量。

#### 阶段 C：设备端流式解压（远期 R&D，备选，不进 v1）

- 仅当平台侧路线受带宽/存储持续阻塞时再评估：sysmodule 链 `-lzstd`，实现 `NCZSECTN/NCZBLOCK` 解析、段 AES-CTR 重加密、流式 `ncm` 安装；密钥读设备本地 `/switch/prod.keys`，**不上传平台、不入库**。
- 前置 R&D：堆占用实测、zstd 解压缓冲与段缓冲上限、半成品清理、断点口径；所有设备端改动按 §15 规则必须真机验证后才算完成。
- 现状结论：阶段 C 暂不立项，保留为架构备选。
- **2026-12-23 E6 R&D 评估回填**：可行性/风险收益评估已完成（基线 HEAD `3e75e58`/r79/v44），四路线对比、PoC 范围（PoC-1 工具链+堆基线探针、PoC-2 受控真机只读实测）、里程碑 M1–M4、待验证假设 E6-H1～H7 见 `docs/20-phase-c-streaming-install-rnd.md`；结论摘要 `docs/12` §19、验证债 `docs/13` §19。本轮未改设备端代码、未部署、未操作 Switch。

### 14.6 任务状态机、字段与错误码（设计口径，落地时回填 05/迁移）

**下载/安装 job 建议新增字段**（具体 DDL 随阶段 A 迁移落地）：

| 字段 | 含义 | 取值示例 |
| --- | --- | --- |
| `source_format` | 下载源容器格式 | `nsp` / `nsz` / `xci` / `xcz` / `unknown` |
| `converted_format` | 转换产物格式 | `nsp` / 空（直通） |
| `convert_state` | 转换子状态 | `none` / `pending` / `converting` / `done` / `convert_failed` |
| `convert_error` | 转换失败错误码与摘要（不含密钥/URL 明文） | 见下表 |
| `source_sha256` / `product_sha256` | 源 NSZ 与产物 NSP 摘要 | hex，空值允许 |

**状态机（阶段 A 口径）**：`downloading → converting → dispatching → dispatched → installing → done/failed`；直通 NSP 跳过 `converting`。转换失败进入 `convert_failed`，可重试回 `pending`；终态/过期按现有票据撤销与脱敏口径处理。

**新增错误码（提案，API 契约落地时入 05）**：

| 错误码 | 含义 | 触发 |
| --- | --- | --- |
| `TSB_CONVERT_FORMAT_UNSUPPORTED` | 容器格式不支持（如未知 `.nsv`、XCI/XCZ 未开放） | 识别到不可转换格式 |
| `TSB_CONVERT_NCZ_HASH_MISMATCH` | 重建 NCA SHA-256 与文件名校验不符 | nsz/校验口径 `MISMATCH` |
| `TSB_CONVERT_KEY_MISSING` | 转换器需要的密钥未注入（环境变量/secret 文件缺失） | 压缩侧/标题权利校验缺 key |
| `TSB_CONVERT_INSUFFICIENT_SPACE` | 暂存/产物空间不足 | 转换前水位检查失败 |
| `TSB_CONVERT_DECOMPRESS_ERROR` | zstd 解压/段结构解析失败 | NCZ 损坏或结构不支持 |

> 错误摘要不得包含密钥、内网地址明文、票据明文；URL 终态脱敏沿用 D22/D24 口径。

### 14.7 安全与凭据边界

- 设备端 `/switch/prod.keys`、`/switch/title.keys` 只留在设备本地；**禁止上传平台、入库、进日志、进文档示例、进提示词**。
- 平台侧转换若需密钥：只经环境变量（如 `NSZ_PROD_KEYS` 文件路径）或 NAS 本地只读配置文件注入；容器以只读挂载；密钥不写镜像、不进提交历史。
- 解压重建所需段密钥已内嵌 NCZ；默认路径优先不依赖平台持有 prod.keys。
- 文档/示例中的设备 IP、TitleID 之外的设备标识一律用示例值（对齐 AGENTS.md §3）。

### 14.8 待确认假设与风险

1. **NCZ 变体覆盖**：本地 75 样本全为整包 zstd、无 `NCZBLOCK`；块压缩 NCZ（`-B` 选项/XCZ 默认）与 14.0.0+ SkipLayerHash 段类型在本批样本中未出现，转换器实现需兼容或显式拒绝并报 `TSB_CONVERT_FORMAT_UNSUPPORTED`。
2. **原型 NCA 哈希未对齐**：`/tmp` 原型重建 NCA 校验未过，不能作为生产解压依据；阶段 A 以 nsz CLI `VERIFIED` 为准，后续若自研最小解压必须先过真实样本哈希校验。
3. **大体积搬运带宽**：转换后 NSP（本体常见数百 MB）经家庭内网/桥接到设备，1–3 MB/s 抖动带宽下安装时长与超时阈值需真机观测后调参（现有 `timeout_cleanup_sec=1800`）。
4. **合集选片**：种子内含本体+补丁+多 DLC 时，哪些条目随装、版本匹配口径沿用现有目录/CNMT 比对；NSZ 补丁与 NSP 主包混装的兼容性需真机验证。
5. **密钥注入运维**：平台侧 prod.keys 的注入、轮换、失效告警流程尚未设计；阶段 A 落地时补到 06 部署文档。
6. **NSV 归属**：未在 nsz 家族中查到 NSV；若线上出现该扩展名，先识别来源再定解析口径，禁止猜测实现。

### 14.9 参考来源

- nicoboss/nsz 仓库：https://github.com/nicoboss/nsz
- 段表/块表写入侧：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/BlockCompressor.py
- 独立 NCZ 解压参考（无 keys 引用）：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/IndependentNczDecompressor.py
- 精简解压参考：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/IndependentNczDecompressorConcise.py
- NCA 头/key area/titlekey 派生：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/Fs/Nca.py
- 密钥清单解析：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/nut/Keys.py
- 格式文档（NSZ/NCZ/XCZ/NSPZ）：https://raw.githubusercontent.com/nicoboss/nsz/master/docs/formats.md
- Switchbrew NCA 规范（头/段/加密类型/key generation）：https://switchbrew.org/wiki/NCA_Format
- nsz PyPI（5.0.0，依赖 zstandard/pycryptodome）：https://pypi.org/project/nsz/
- Tinfoil NUT 网络安装文档：https://blawar.github.io/tinfoil/network/
- DBI 格式支持说明（NSP/NSZ/XCI/XCZ）：https://dbiswitch.com/dbi-for-nintendo-switch-guide/
- Awoo Installer（GBAtemp 发布帖，基于 Tinfoil）：https://gbatemp.net/threads/awoo-installer-a-no-bullshit-nsp-nsz-xci-xcz-installer-based-on-tinfoil.551923/

### 14.10 落地记录（2026-12-22，阶段 A 平台侧预转换；未改设备端）

**已落地**：
- 转换器 `service/app/nsz_convert.py`：PFS0 解析；NCZ 段表 `NCZSECTN` 与可选块表 `NCZBLOCK` 解析；整包 zstd 流与块表两种读取；段 `cryptoType=1` 明文直通、`3/4` AES-CTR 重加密（nonce=段计数器前 8 字节，初始计数器=段偏移 `>>4`）；`0x4000` 保留头原样；重建后逐条 NCA 计算 SHA-256，与 NCZ 文件名前缀 32 hex 比对，不符即失败且不产出半成品。64 KiB 分块流式落盘/解密，不整包读入；实测 1.33 GB 产物样本峰值 RSS 约 157 MiB（主要为 zstd 解压窗口/原生库占用，非整包缓存），容器 1 GiB 限额内可承受，后续若压测超限再按段释放 zstd 上下文。
- 迁移 `020_device_nsz_convert.sql`：`device_download_jobs` 新增 `source_format/converted_format/convert_state/convert_error/source_sha256/product_sha256/product_path`；状态机新增 `converting`；历史行按 `unknown/none` 回填。
- 下载流水线集成（`app/devices.py`）：BT 完成后识别源格式；NSZ 进入 `converting → done → dispatching → dispatched → installing → done/failed`；直通 NSP 跳过转换，行为不变；产物 NSP 写入数据卷 `data/convert/<job_id>/`，沿用现有票据签发与 `PUSH` 安装链路；`GET /api/device-download-jobs` 返回全部转换字段。
- 失败回退与重试：转换失败置 `failed/convert_failed`，错误码+脱敏摘要入库，保留源 NSZ；`POST /api/device-download-jobs/{job_id}/retry` 仅允许 `convert_failed` 任务重试，清陈旧产物后回到 `converting/pending`。
- 依赖：`requirements.txt` 新增 `zstandard==0.26.0`、`pycryptodome==4.8.0`，Dockerfile 沿用 `pip install -r requirements.txt`；转换器默认路径不依赖平台持有 prod.keys。

**本机真实样本实测**（样本为只读本地素材，二进制/密钥未入库、未上传平台；哈希口径对照 nsz 5.0.0 参考解压结果）：

| 样本（脱敏） | 源 NSZ 体积 | 产物 NSP 体积 | 耗时 | NCA SHA-256 校验 |
| --- | --- | --- | --- | --- |
| Boomerang Fu 补丁 `010081A00EE62800` v1.3.6 | 175.5 MB | 249.2 MB | 0.91 s | 单条 NCA `ebb8029c…e2f2b9c5`，与参考解压逐字节一致 |
| Biped 2 更新 `01004240237F6800` v1.8.6 | 918.2 MB | 1.329 GB | 5.11 s | 单条 NCA `deb4c5e9…00e3b3`，与参考解压完整哈希一致 |

**「边下边转」结论（阶段 B 未实现，如实记录）**：本批 75 个样本全为整包 solid zstd 流——解压必须从 zstd 帧头顺序读到段尾，BT 分片按热度/peer 乱序到达，且 solid 流无法在缺前缀的情况下解出任意段内容；在下载完成前做增量解压需要先开启顺序下载（`sequential_download`）、再按已落盘字节流重组并增量喂给 zstd 解码器，收益（省一次落盘/双占）相对实现复杂度与乱序风险不划算。阶段 A 保留「下载完成即自动转换 → 票据 → `PUSH`」最小闭环；阶段 B 若重启，前置 R&D：顺序下载开关实测、solid zstd 增量读、断点/损坏回退口径，且不得在未验证时声称边下边转。

**未覆盖变体（显式拒绝，不报静默失败）**：段加密类型 `2`（XTS）与未识别 cryptoType、非 PFS0 容器、段表/块表截断，均报 `TSB_CONVERT_FORMAT_UNSUPPORTED` / `TSB_CONVERT_DECOMPRESS_ERROR`；`NCZBLOCK` 块表路径已实现，但本批样本无块压缩 NCZ，块表正确性待更多样本或真机闭环补测。

**遗留与下一步**：
1. 第 3 步真机闭环：候选镜像部署后，对在线设备（示例 `10.0.99.229:8099`）走「磁力下载 → 自动转换 → 票据推送 → 内置安装器 `rc=0` → `APP LIST` 可见」，观测大体积 NSP 搬运时长与 `timeout_cleanup_sec` 是否充足。
2. 阶段 C（设备端流式解压）仍为远期 R&D，本轮未改设备端；设备端任何改动按 §15 规则须容器构建 + 真机验证后才能提交。

#### 14.10.1 第 3 步真机窗口记录（2026-12-22，r63；主包安装未闭环）

> 口径：本轮实际链路是「**BT 下载完成 → 平台自动转换 → 票据 → `PUSH` → 内置安装器**」；阶段 B 边下边转未实现（见上节），任何文档/界面不得表述为边下边装或边下边转。

**已真机验证（生产 r63 eea94be / Release rev 142，设备 `sw-qodznsrvkt` v40）**：
- 格式识别与转换闭环：job #6（Boomerang Fu 主包 `010081a00ee62000`，合集 btih `1DD5FBB4…`）`source_format=nsz` → `converted_format=nsp`、`convert_state=done`；源 `93,550,455 B` → 产物 `427,721,476 B`，`1.881 s`；`source_sha256=645dbe25…85ecd4`、`product_sha256=a703104f…d25f76f2` 落库；产物 7 条目，main NCA 426,754,048 B / logo NCA 176,128 B / nacp NCA 783,360 B。
- 票据 → `PUSH` 下发：job 状态机 `downloading→converting→dispatched`，`device_task_id=39`；设备凭票据 URL 拉取产物，断点 `154,613,840/427,721,476`（约 36%），速率 67→522 KB/s 爬坡；容器本机拉票据约 654 MiB/s（后端非瓶颈，瓶颈在家宽上行/设备链路）。
- 失败回退与夹具：job #9 损坏 NSZ 夹具（20,480 B 随机字节）转换后 `state=failed`、`convert_state=convert_failed`，`convert_error=TSB_CONVERT_FORMAT_UNSUPPORTED: 源文件不是标准 PFS0 容器（NSP/NSZ）`；源夹具保留、无 `.part` 半成品；`POST /api/device-download-jobs/9/retry` 200 复位 `converting/pending`，错误清空、`source_format=nsz` 保留。
- 超时阈值：生产 `automation.timeout_cleanup_sec` 由 `1800` 调到 `3600`（运行时设置；代码默认值未改）。观察到口径缺口：任务行 `updated_at` 不随传输进度刷新，超时清理只看 `updated_at`，长传输未回终态会被清理（见 13 D27）。

**未闭环 / 未验证（不标 done）**：
1. 主包安装 `rc=0`、`APP LIST/APP NAME` 命中 `010081a00ee62000`、落盘与存储变化证据：未达成；产物 NSP 尚未被内置安装器真机接受验证。`af76c22`（选片 PATCH + 瞬时失败可重试）镜像构建等待离线节点，生产当前仍跑 eea94be 镜像。
2. `ERR no response` 根因未定位：sysmodule 经 loopback 8099 跑 `PUSH`，recv 0 字节即报错；设备日志心跳/任务轮询 `rc=28`（curl 超时），早前 `BOX_GATEWAY_NO_NODE 503`；平台日志不足以区分 sysmodule/bridge 阻塞还是网络断连，设备端日志未读回。
3. `NCZBLOCK` 块表路径无样本验证；阶段 B 边下边转未实现；阶段 C 设备端流式解压未立项；大文件带宽与通道稳定性待解。

**受控夹具与数据来源说明**：job #9 / 任务 #41 / 卷内 `data/aaaaaaaa…/broken.nsz` 为本轮受控测试夹具（DB 直写置 `converting/pending`，非自然 BT 任务），真机闭环后清理；合集样本为本地只读素材，二进制/密钥未入库、未上传平台；旧 FEVM1 解压产物备份在卷内 `data/_backup/1dd5…/`，未删除。

### 14.11 阶段 B 落地记录（2026-12-22，平台侧边下边转；本地/单测级，真机端到端待生产恢复）

**口径先讲清**：阶段 B 做到「**边下边转**」——BT 顺序下载期间按连续可读前缀增量重建标准 NSP，下载完成时产物基本就绪；**不是**「边下边装」——真正安装仍须完整 NSP 经 `PUSH` 下载完整后由内置安装器执行（那是阶段 C，未立项）。

**方案**：
- 引擎：NSZ 设备 job 开启 libtorrent `set_sequential_download(True)`（只对该 job；成功/失败/重试后复位 False）；`prefix_info` 从 piece 0 起连续命中折算出源文件可读前缀字节；引擎 `supports_streaming` 能力闸区分真实引擎与测试/Fake（测试不启流式线程）。
- 转换器：`convert_nsz_to_nsp_streaming(provider, ...)`，复用阶段 A 的 PFS0/NCZ 段表解析、AES-CTR 重加密与 NCA SHA-256 校验（同一 `stream_reader` 解压路径，保证两条路径产物逐字节一致）；`SourceProvider` 抽象连续前缀，后台线程执行，不阻塞 `_device_jobs_loop`。
- 产物口径：先写 body 临时文件（`.body.part`），全部条目重建且哈希通过后组装最终 `.part` 并原子改名；任意失败删除临时件、保留源 NSZ；乱序/缺口/格式异常/等待超时/`NCZBLOCK` 块表 → 回退阶段 A 整包转换，不丢闭环。
- 进度/字段：迁移 021 新增 `convert_mode`（`after_download|streaming`）、`convert_progress`、`convert_bytes`、`convert_total`；`GET /api/device-download-jobs` 透出转换模式与进度。

**本机真实样本实测（只读素材；流式 vs 阶段 A 产物 SHA-256 逐字节一致）**：

| 样本 | 源 NSZ | 产物 NSP | 阶段 A 耗时 / RSS | 流式耗时 / RSS（内存回放） | 流式耗时 / RSS（文件回灌） | 产物 SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| Boomerang Fu 补丁 v1.3.6 | 175.5 MB | 249.2 MB | 0.911 s / 35.7 MB | 1.247 s / 615.1 MB* | 1.109 s / 210.9 MB | `5f31faf9…b95b7bb70` 一致 |
| Biped 2 更新 v1.8.6 | 918.2 MB | 1.329 GB | 4.874 s / 161.7 MB | 8.313 s / 1.65 GB* | 19.508 s / 932.5 MB | `f67b49bb…f718ffc` 一致 |

\* 内存回放 RSS 含完整源文件缓冲，不代表生产；生产 `_EnginePrefixProvider` 按 `read_at` 从磁盘前缀读取，不整包驻留。

**已知性能/内存债**：文件回灌下大样本（1.33 GB）流式 RSS 与耗时高于阶段 A（Python 级前缀读取器使 zstd 解压窗口缓冲偏大）；正确性已由 NCA/整包 SHA-256 对齐保证，内存/耗时优化留待真机节点复测后再调（见 13 D29、17 B7）。

**边界与未验证**：
- 真实 BT 顺序下载 + 边下边转的在线重叠（下载与转换并行的时间/收益）尚未真机观测——生产节点离线，本轮仅本地回放/单测级验证。
- `NCZBLOCK` 块表 NCZ 在流式路径显式回退阶段 A（块随机读不适用前缀顺序流）；块表整包转换路径仍无样本验证（D28）。
- 阶段 C（设备端流式解压 / 下载中安装）未立项，不在本轮范围；设备端代码未改。

**回退口径**：流式 worker 任何异常（取消、超时、哈希不符、格式不支持、块表）→ job 置 `after_download/pending`，下载完成后走阶段 A 整包转换；阶段 A 失败再按既有 `convert_failed`/重试口径处理。

**部署进展（2026-12-22 19:55 CST）**：平台已部署 r64（rev 147，`BUILD_COMMIT=41c4458`，含阶段 B 代码与迁移 021，生产 `GET /api/device-download-jobs` 已透出 `convert_mode/convert_progress/convert_bytes/convert_total`）；节点 `fevm1` 自恢复并经 `placement.node=nas-agent-d3` 固定承载旧 49 GB 数据卷，`/healthz` commit MATCH。**仍未真机验证**：尚无真实 BT 顺序下载 + 边下边转在线重叠的耗时/收益观测（D29 维持 partial）；设备休眠离线，任务 #39 待唤醒后 retry 续传，阶段 B 真机端到端不得标 done。

**真机进展（2026-12-22 20:58 CST，r65 / rev 149）**：r65 修复终态脱敏后重试 install 任务重签票据并重建 `PUSH` 命令后，设备完成 Boomerang Fu 主包真机安装（job #10/任务 #40：92,897,225 B 处 `http 0 rc=7` 失败，retry 后 Range 续传至 427,721,476 B，`install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`，`APP LIST`/`APP NAME` 命中，任务/Job done）。但 job #10 源 torrent #38 在排队前已 seeding，转换实际走 `convert_mode=after_download`（11 s），**仍无真实 BT 顺序下载 + 边下边转在线重叠的耗时/收益观测**；阶段 B/D29 维持 partial，性能与 `NCZBLOCK` 回退样本待验。另发现固定 `/switch/agent/push.nsp` 仅按文件大小 Range 续传的跨产物前缀风险（D30），本轮通过删除旧断点规避，平台/设备侧未改代码。详见 `docs/12`、`docs/13` D29/D30。

**后续（2026-12-22 21:55 CST，r66 / rev 151 + job #11）**：因桌面占位问题，经 `APP DEL` 后以 job #11/任务 #42 重新干净安装成功（`install rc=0`、4 NCA 注册、`nsPushApplicationRecord rc=0`、任务/job done）；job #11 源 torrent 已 seeding，仍走 `convert_mode=after_download`，**阶段 B 真实 BT 顺序下载 + 边下边转在线重叠仍无真机观测**，D29 维持 partial。详见 §13.28。

**后续（2026-12-22 23:55 CST，r67 / `ea4646f`）**：用户确认 Boomerang Fu base+补丁可正常运行（D26/B5/B6 闭环）；D30 平台唯一推送路径与安装完成自动清理已上线并真机验证（job #14/任务 #45/#46），详见 §13.31。


### §13.32 2026-12-23 D32 事故与 v42 回滚（sysmodule TREE 栈溢出）

- v42（sha256 `b75bcf51…b4c40`，527,540 B）在 r68 窗口部署后，D31 真机复验派发 `fs_tree /switch 4`（只读）触发 Switch 蓝屏 `2168-0002 (0x4a8)`，Program `010000000000DBA2`；用户手动重启后因任务 #47 仍 pending 被再次取回而再次蓝屏。平台已取消 #47，停止一切设备远程操作。
- 根因：`treeWalk()` 递归帧内 `char subs[32][FS_MAX_PATH]`（约 24 KiB/帧）+ taskThread 64 KiB 栈，depth 4 超栈；v27 起既有，不是 v42 捕获修复引入；v42 改动（`tseed_send`/`g_disp_capture`/version）本身未见新增越界。D32 详见 `docs/13`。
- 处置：v41 从 r67 镜像核对提取（527,412 B / `98d2c259…3e5c`），本地 dist/打包脚本/平台资产回滚 v41；v43 修复方案为去除 `treeWalk` 栈上大数组（静态/堆/显式迭代栈）+ 深目录测试，构建与真机验证前不得再部署 v42。恢复步骤见 `docs/12` 第十一节；平台任务不再下发未经真机审核的 depth>2 TREE 测试载荷。


### §13.33 2026-12-23 D32 修复 v43（本地构建完成，待授权真机验证）

- `treeWalk()` 改为堆分配子路径缓冲（`malloc(32 * sizeof(char[FS_MAX_PATH]))` + `free`），不再把约 24 KiB 数组放进递归栈帧；`TREE_MAX_DEPTH=4`/`TREE_MAX_CHILDREN=32`，`cmdTree` 与 `treeWalk` 双重 clamp 深度，拼接前检查 `plen+1+elen < FS_MAX_PATH`（0x301），输出行按 600 B 截断。保留 v42 D31 回包捕获修复。
- 验证：`tools/test_sysmodule_treewalk.py`（宿主机 C 边界测试抽取真实函数，覆盖 depth=4/超 32 子目录/超长路径/深度 clamp）通过；`service/tests/test_sysmodule_v43_static.py` 通过；devkitPro 容器构建 `tseed-sys-v43.nsp` 527,990 B / sha256 `00fda357…4208` 无 warning。未部署：线上资产仍 v41，等用户授权一次部署+重启做真机 D31+D32 复验，回滚产物保留 v41 `98d2c259…3e5c`。


### §13.34 2026-12-23 v43 部署与 D31/D32 真机闭环

- r70（commit `8183ba5`，rev 159 running）资产为 v43（`527,990 B` / `00fda357…4208`）；设备一次 `switch_ctl.py deploy tseed-sys-v43.nsp` 后重启 `PONG v43 sd=1 tls=on boot=3919`，心跳 `firmware=v43 hbcode=200`。
- `TREE /switch 4` 直接执行 0.57s/74 行及平台任务 #48 执行均成功，8099 持续在线无蓝屏；任务 #48 期间 84 次并发普通 PING 全为单行 `PONG v43` 无污染，`result_msg` 无 PONG 且含 `TREE END lines=73`；#49 MKDIR done、#50 DEL 空目录 rc=0x202 平台 failed 一致，#47 未复活。D31/D32 真机闭环，回滚 v41 产物保留。


### §13.35 2026-12-23 r71 D28/D29 实测闭环（B7 收口）

- **真实 NCZ 首段 overlap 修正**：真实 nsz 5.0.0 生成的 NCZ 首段 offset=0xc00、跨 0x4000 不可压缩头边界；阶段 A `_decompress_ncz` 与阶段 B `_stream_ncz_body` 现在跳过 header 已覆盖的 overlap 前缀，`_decompressed_size` 改为 header 与各段末尾最大值（不再 `0x4000 + sum(section.size)` 重复计数），流式进度改为跨条目累计。真实 NCZBLOCK 样本（220,966 B / `f4349325…353e`）转换产物 331,468 B / `15d62934…b791`，3 条 NCA SHA-256 与原始 2048 NSP 逐条一致（nsz 5.0.0 `-D` 参考 NSP 自身也有同源 PFS0 尺寸膨胀，已如实以原始有效 NSP 为基准）。
- **真实 BT 在线重叠**：真实 solid NSZ（220,935 B / `59b0e436…94e5`）构造新 torrent（btih `c7ab6494…a706`，14×16KiB）与独立 seeder 容器/本地 tracker，限速 4096 B/s；生产 job #17/task #44 下载 120 s 期间 DB 持续可见 `convert_mode=streaming/convert_state=converting`，`convert_progress 0→0.049→0.178→0.474→0.729→0.778→1.0` 与 `downloaded_bytes` 同步增长；转换完成时 task 仍显示 204,551/220,935（1–2 s 后下载完成、2 s 后 job dispatched），产物 331,468 B / `15d62934…b791` 与阶段 A/本地流式一致；所有测试夹具、torrent、seeder 容器与产物已清理，未接触真实 Switch。
- **收口**：D28/D29 done，B7 done；r71（commit `c036187`，rev 161）已部署且 `/healthz` `r71/c036187`、设备资产仍 v43、settings 安全项不变。大样本 RSS/耗时优化与设备端阶段 C（流式解压/下载中安装）仍为后续演进项；设备空目录 `/switch/agent/tsb_v43_probe` 因 FTP 5000 拒连待清理。

### §13.36 2026-12-23 E5 设备 Token 轮换 / 重连协议（平台侧已落地；真机轮换/回滚闭环；v46 起设备侧免重启热重载）

> 对应 `docs/17` §E5、`docs/05` §E5。平台侧轮换/确认门禁/审计脱敏已实现并有单测；2026-12-23 真机闭环（D49）：rotate 旧 token 401/新 token 200、revert 恢复旧 token 200/新版 401、设备回滚后心跳 200 控制通道可用，最终恢复原始 provisioned token。**设备侧热重载（v46/r89 收口）**：sysmodule v46 `pollThread` 周期重读 `remote.conf`（size/mtime/sha256 变更检测 + 401 强制重读 + 锁内原子切换），写入新配置后下一轮即免重启热生效；真机 rotate/revert 两方向 boot 不变、心跳回 200。历史背景：v45 仅启动时 `loadRemoteConf()` 一次、缓存 token，配置写入须重启才生效（见下方「设备侧重连」历史口径与 `docs/13` §18 D49）。

**平台侧流程**

1. 管理员在设备卡片点「重置 Token」，前端二次确认弹窗；请求 `POST /api/devices/{device_id}/token/rotate`，体 `{"confirmed": true}`。缺确认服务端 400 `TSB_CONFIRM_REQUIRED`。
2. 平台生成新 token：`tsbd_` + `secrets.token_urlsafe(32)`；覆盖 `token_hash` / `token_enc` / `token_hint` / `token_rotated_at`，旧一版哈希/密文/提示串迁入 `prev_token_*` 列（仅保留最近一版），清空 `last_seen_at`，`link_state` 回 `pending`。**旧 token 所有请求立即 401**（无宽限窗口）。
3. 新 token 明文仅在本次响应与对应配置（`remote.conf` / 部署包）中返回一次；库内只存哈希/掩码提示串；审计日志不记录旧/新明文。
4. 审计动作 `device.token.rotate`，记录操作者、设备、时间，不落凭据。

**回滚（D49 安全网，闭环确认前可用）**

- 接口 `POST /api/devices/{device_id}/token/rotate/revert`，体 `{"confirmed": true}`；admin + danger 权限，走 `device.token_rotate` 限流；无保留上一版返回 409 `TSB_NO_PREV_TOKEN`。
- 回滚把 `prev_token_*` 恢复为当前 token 并清空 `prev_*`；被换下的新版立即失效。审计动作 `device.token.revert`，不落明文。
- 回滚层级：仅最近一版；回滚后再轮换，更早一版不再可恢复。
- 设备侧兜底：轮换前先下载/备份 SD 上既有 `remote.conf`（`GET /api/devices/{id}/config`）；若新配置上线失败，平台 revert 恢复旧 token 后，把备份配置写回 SD 对应路径即可按旧身份重连。

**设备侧重连（v46 热重载真机闭环；v45 历史口径留档）**

- v46 现状（真机复核，r89）：`pollThread` 5s 切片重读 `sdmc:/switch/agent/remote.conf`，按 size/mtime/sha256 检测变更；401 置重读标记下一轮强制重读；解析完整有效（`platform_url` + `token` 非空）才在配置锁内整体切换，解析/读取失败/SD flap 保留旧配置。把新配置替换到 SD 后，下一轮心跳即携带新 token，鉴权通过、`link_state` 回 online，**无需重启 sysmodule**；任务/传输线程配置未就绪时挂起等待，后补配置可被热重载捡到。
- 真机闭环（2026-12-23）：rotate 旧 token 401/新 token 200，PUT 新配置后约 5s 内日志 `remote: conf reloaded`、心跳回 200，boot 不变、`up_s` 单调；revert 恢复旧 token 200/被换下 401，备份配置逐字写回后再次热重载、心跳 200，boot 仍不变；最终身份回到原始 provisioned token。
- v45 历史口径（留档）：`pollThread` 启动时读一次 `remote.conf`，token/URL/CA 缓存于内存，主循环不重读；旧 token 被平台拒为 401 后按空闲退避重试，不蓝屏/崩溃；配置写入须受控重启才生效。该缓存留债已随 v46 收口。
- 安全约束：轮换期间在跑任务的票据/下载绑定旧设备身份，旧 token 失效后在途传输会被拒；建议在无在途任务时轮换。D49 真机闭环后最终恢复原始 provisioned token。

**降级与边界**

- 未配置「短宽限」：口径为旧 token 立即失效；上一版仅以密文/哈希保留单级回滚位（迁移 027 `prev_token_*`），不做双 token 并行宽限；如需宽限窗口（如 5 分钟双 token 并行），后续加 `previous_hash` + 过期时间并补设备端/单测。
- ACL 分级与限流为平台侧能力，不涉及设备端协议；设备自服务端点仍只认设备 token。

### §13.37 2026-12-24 v47 任务回包缓冲扩容（APP LIST 截断收口；r92 上线、已真机上机，closed）

> 对应 `docs/13` D51、`docs/12` §26。**协议未变**：`APP LIST`（无参）命令与回包行格式保持兼容，未新增分页/分块命令；本轮为设备内部缓冲与平台落库上限扩容，不改变任务调度、回包字段或解析契约。

**截断根因（三级链）**

1. 设备捕获缓冲 `g_disp_sink`（旧 8192 B）：进程内任务（`c<0`）回包经 `tseed_send` 按剩余空间钳制，全量 `APP LIST` 枚举中途截断（任务 #56 `len=8191`，止于 `010060f0…`）。
2. 设备任务结果缓冲 `g_task_resp`（旧 16384 B）：下游第二道闸。
3. 平台落库上限 `_MAX_RESULT_MSG`（旧 12000）：回包入库前切片，设备扩容后仍会在平台侧再截断。

真机全量列表直连 8099 只读探测：698 条 / 26,841 B，平均 ≈38.5 B/行；8099 命令通道与任务上报协议本身无分包/长度缺陷。

**口径（v47）**

- 设备：`g_disp_sink` / `g_task_resp` 各扩到 64 KiB（`DISP_SINK_CAP` / `TASK_RESP_CAP` 静态全局 BSS，不在 poll/worker 线程栈上放大数组）；捕获仍只认 `c<0 && g_disp_capture`，并发 `PONG`/普通 8099 查询不混入任务回包。64 KiB 相对 26.8 KiB 全量列表留约 2.4× 余量。
- 平台：`_MAX_RESULT_MSG` 12000 → 65536；`result_msg` 为 SQLite TEXT 无定长上限；视图层 `[:500]` 仅展示截断，不落库。
- 版本串：`PONG v47`、心跳 `firmware=v47`（3 处）、User-Agent `tseed-sys/v47`（7 处）、boot log `tseed-sys v47 boot`。
- 内存：v47 ELF `.bss` 4,926,184 B（含 4 MiB 内部堆 + 栈段 + 缓冲），BSS 净增 ≈106 KiB；NSP 体积不随 BSS 增长（531,673 B）。

**产物与状态**

- sysmodule v47 531,673 B / sha256 `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461`（sha1 `0a50cb485273696765557e994d973e32b6ccafc9`）；平台 r92/`3d10c69` rev 206 running、healthz commit MATCH。
- **真机闭环**：`deploy tseed-sys-v47.nsp --want v47` 安装/校验/备份/切换全 OK，REBOOT 后 `PONG v47 sd=1 tls=on hbcode=200 boot=4cdd`；后续 ping `PONG v47 sd=1 tls=on hbcode=200 boot=4cdd up_s=45 dl=0/0 fg=0 busy=0`。raw `APP LIST`（8099 直连，未走平台任务）26,841 B / 703 行、`count=698 sd_rc=0x00000000 nand_rc=0x00000000`，以 `# nand wr=2 tot=2`/`OK`/`END` 结束，`01179e9b38a60000` 命中、无 8191 截断、无 PONG/其他任务污染。本轮有效重启 +1，累计有效重启 8 次；v46 回滚包留档（`64fdd50e…36087`）。
- 残留边界：本轮 `APP LIST` 为 raw 直连（绕过 `c<0` 任务捕获缓冲），平台任务端到端（捕获→`result_msg` 入库→快照解析合并）由服务端单测 + 宿主 C 边界测试覆盖，下一次真实任务派发顺带观察。


### §13.38 2026-12-24 本机局域网联调一键脚本 + H2/H3 真机取证脚本（工具链）

> 不改设备端协议、不新增 8099 命令、不改 sysmodule；仅把 `docs/06 §6/§6.1` 的本机联调流程固化为可复用脚本，供后续真机窗口直接执行。

- **`tools/switch_local_lan.py`**（`start` / `switch` / `status` / `restore` / `stop`）：状态目录 `~/.tsb-local-lan/`（0700，`TSB_LAN_HOME` 可覆盖）；`env`/`state.json`/`backups/*.orig`/`local/remote.conf.local` 全部 0600，token 不打印（只显示长度与 sha256 前缀）。`switch` 前先 `ping` 8099，不可达即中止不写设备；写入前备份原 `/switch/agent/remote.conf` 并记 sha256，写入后等 dev 库设备 `online`，失败/超时自动回滚原备份并校验 sha256；`restore` 回读校验 sha256 一致并等 `PONG` `tls=on hbcode=200`；`stop` 仅杀命令行匹配本脚本 dev 数据目录的 uvicorn 进程。
- **`tools/switch_local_evidence.py`**（`h3` / `h2`）：`h3` 重启 dev 服务清空进程内 `diag_log_cache` 后冷启动调 `GET /api/devices/{id}/diagnostic-pack?format=json&await_log=true`（记录 available/reason/行数/字节/truncated/source/retried/耗时/脱敏残留），再做热态对比与 `log-refresh` 202 异步计时；`h2` 触发 `subdir=2020`（可覆盖）分层同步，轮询 `progress`（stage/dirs_enumerated/dirs_queued/current_subdir/files_pulled/bytes_pulled/cursor），对每个 synced 条目用控制台只读 `GET` 回比 SHA-256 与字节、下载回取哈希一致、重复触发无新增传输、`cleanup confirmed:true` 后设备源仍在。
- **真机执行记录（2026-12-24 16:27–16:45 CST，设备唤醒窗口）**：`switch_local_lan.py start`（dev 数据目录 `~/.tsb-local-lan/dev`，自动探测 `192.168.2.1`，新建 dev 设备 `sw-pddupufl5c`）→ `switch`（备份 294 B 原配置 sha256 `cf67e821…c749a5` → PUT 288 B 本机 conf，热重载 `tls=off`、dev 心跳 online，**0 重启**/boot 仍 `6c5d`）→ `evidence h3`（2 次冷启动：1 次 60.07s timeout、1 次 18.69s 成功 200 行/5,772 B/文件 1,375,373 B/retried=false/脱敏残留 0；热态 36.85–54.0s；log-refresh 37.3s success）→ `evidence h2`（首轮暴露 20s 切片与设备 LS 3–19s 冲突 → 修 `_ENUM_TICK_SEC=45s` + 瞬时失败游标重试一轮 → 重跑 `subdir=2020` done 60.44s：3 目录/1 文件 86,163 B/SHA-256 `622fa857…681b730` 与设备源一致/下载一致/重复触发新增传输 0/cleanup removed=1 且设备源仍在）→ `restore`（回读 sha256 与备份一致，PONG `tls=on hbcode=200` 生产心跳已接受）→ `stop`（8000 释放）。详见 `docs/13 §29/§30` 与 `docs/12 §44`。
- 经验：`stop` 遇到在途长轮询（`?wait=18`）时 uvicorn 优雅退出会超时，脚本在 6s 后自动升级 SIGKILL（已先校验命令行确为本脚本 dev 服务）；设备休眠/链路 flap 期间 `switch` 预检直接中止不写设备，写入后等待心跳超时会自动回滚原配置。
- **H3 收口口径（2026-12-24，docs/12 §46 / docs/13 §30）**：无协议变更（仍复用 v47 只读 `LS`/`GET`）；`await_log` / 后台刷新预算 60→**90s**（LS 45s），快速导出仍 10s / LS 3.5s 不动；实时抓取失败回落上次成功缓存并标 `cached=true` / `stale=true` / `fallback_reason`，后台预热一次（pending 去重、非阻塞、不递归）；结果带 `ls_ms` / `get_ms` / `attempts` / `attempt_count`。

### §13.39 2026-12-24 G3 相册根目录探测与可配置（平台侧，未改设备协议；未发版）

> 对应 docs/12 §47、docs/13 §29。**协议未变**：复用既有只读 `LS`（`fs_list`）探测候选根，未新增 8099 命令、未新增设备写命令、未改 sysmodule。

- **候选根探测**：素材同步开始/游标初始化时，对候选根按顺序各发一次只读 `fs_list`（纳入现有枚举预算/墙钟截止），选中第一个存在的根作为本轮相册根；选中根与候选清单写入 walk 游标 / summary（`album_root`、`album_roots`、`album_unavailable`），后续分片与重启恢复都以该根为起点。
- **失效候选不计噪声**：确认不存在/无权限的候选根记入 `candidate_dead`，**不进入 `dead` 缓存、不计入 `progress.dead_dirs`**；`dead_dirs` 只统计用户可见的真实死子目录。选中根后续失效（not_found/denied）时回落下一个未被标记的候选；无候选可回落才按死目录收口。
- **可配置根清单**：toml `[media] album_roots`（列表）或环境变量 `TSB_MEDIA_ALBUM_ROOTS`（逗号分隔）；默认 `["/Nintendo/Album", "/emuMMC/SD00/Nintendo/Album"]`（`/Nintendo/Album` 为实测有效根、优先，emuMMC 路径为候选）。白名单前缀 `/Nintendo/`、`/emuMMC/SD00/`、`/emuMMC/SD01/`；空串、相对路径、`..`/`.` 段、非法字符段、非白名单前缀或类型不符一律整体回退默认，不 fail loud。
- **兼容与透出**：旧游标/旧 summary 无 `album_root` 字段按未探测处理，首轮补探测；media-sync 状态接口透出顶层 `album_root`、`album_roots`；前端相册浏览器默认根取状态接口命中根，回落 `album_roots[0]`，再回落 `/Nintendo/Album`。
- **真机复核**：`subdir=2020` 一次 `state=done`、`album_root=/Nintendo/Album`、`dead_dirs=0`、1 文件 86,163 B / SHA-256 `622fa857…681b730`，下载回取与设备源回比一致；证据 `~/.tsb-local-lan/evidence/h2-20261224-095640.json/.md`（0600）。本轮未发版，已推送双远端。
