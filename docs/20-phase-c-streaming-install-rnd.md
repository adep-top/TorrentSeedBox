# 20 阶段 C 设备端流式解压 / 边下边装 R&D 评估（E6）

> 对应 `docs/17` §E6、`docs/07` Phase 5 E6、`docs/15` §14.5 阶段 C。
> **基线**：HEAD `3e75e58`，平台 r79，设备 sysmodule v44；评估日期 2026-12-23。
> **本轮口径**：只做 R&D 评估与文档回填；**不改 sysmodule、不改平台运行代码、不部署、不操作/重启/关机 Switch、不 commit/push**。所有设备端改动须在后续独立任务中经容器构建 + 真机验证闭环后才算落地（沿用 `docs/15` 规则）。
> 仓库实测数字均来自 `docs/12`/`docs/13`/`docs/15` 与 `device-agent/` 源码；外部事实在 §14 给出来源 URL，未能在本轮核实的明确标注「待验证」，不臆造协议数值。

## 1. 评估范围与非目标

### 1.1 评估问题

1. Switch sysmodule / 自制环境可用的解压与安装能力：libnx 与系统服务、zstd 解码、AES-CTR、NCM/安装器限制、安装 API 是否需要 title 授权。
2. 端侧 CPU / 内存 / 存储约束：sysmodule 内存区与堆限制、Socket/TLS 缓冲、NCA 分段与 PFS0 布局对流水线的影响。
3. NSZ 分块与流式可解性：NCZ / NCZBLOCK、块表、需要 keys 的安全边界。
4. 边下边装：下载范围与 HTTP Range / 断点、转换与安装流水线、失败恢复、对现有 v44 链路的兼容边界。
5. 四条候选路线的收益 / 成本 / 风险 / 依赖对比，最小 PoC 范围、里程碑、验证指标、安全合规、回滚灰度与工作量粗估，给出推荐结论。

### 1.2 非目标（本轮明确不做）

- 不写设备端解压 / 流式安装实现，不改 `Makefile.sysmodule`、不新增链接库。
- 不部署生产、不升级/重启/关机 Switch、不安装任何游戏。
- 不修改 `on_install_done_action=none`、`timeout_cleanup_sec=3600` 等既有运行设置。
- 不处理 XCI/XCZ 容器；不引入第三方安装器远程拉起；不上传设备本地 `prod.keys`/`title.keys`。

## 2. 现状基线（仓库实测数据）

### 2.1 平台侧转换链路与实测性能 / 内存

平台转换器 `service/app/nsz_convert.py`（阶段 A 预转换 + 阶段 B 边下边转，`docs/15` §14.10/§14.11）：

- 外层 PFS0 解析；NCZ `NCZSECTN` 段表与可选 `NCZBLOCK` 块表解析；整包 zstd 流与块表两种读取。
- 段 `cryptoType=1` 明文直通；`3/4` 走 AES-CTR 重加密（nonce=段计数器前 8 字节，初始计数器=段偏移 `>>4`）；`0x4000` 保留头原样。
- 重建后逐条 NCA 计算 SHA-256，与 NCZ 文件名前缀 32 hex 比对，不符即失败且不产出半成品；64 KiB 分块流式落盘/解密，不整包读入。
- 内存口径（E1 优化后，`docs/12` §14）：转换器自身缓冲为单块 `CHUNK_SIZE`（64 KiB）；zstd 解压窗口跟随帧内 `window_size` 逐 NCZ 释放；同一时刻仅一个 NCZ 解压（`MAX_CONCURRENT_NCZ=1`）。

**真实样本实测（隔离环境，只读素材；数据引自 `docs/12` §14）**：

| 样本 | 源 NSZ 体积 | 产物 NSP 体积 | 阶段 A 耗时 / 峰值 RSS | 阶段 B 耗时 / 峰值 RSS | 备注 |
| --- | --- | --- | --- | --- | --- |
| BotW DLC Master Trials `01007EF00011F001 v196608` | 1,059,002,315 B | 1,393,188,015 B（参考 NSP） | 优化后 3.823 s / 152,228 KB；基线 4.211 s / 152,172 KB | 优化后 3.610 s / 153,296 KB（≈149.9 MiB，较基线阶段 B 峰值降约 85%）；基线 4.338 s / 1,056,060 KB | solid NCZ、单段 CTR（off=0x4000，size 1,393,164,288，crypto=3），zstd 窗口 128 MiB；4 个直通条目 |
| Hollow Knight Silksong `010013C00E930000 v0` | 1,901,110,250 B | 2,492,438,796 B | 5.586 s / 29,312 KB | 5.278 s / 31,420 KB | solid NCZ 三段（明文 98,304 B / CTR 2,424,225,792 B / CTR 66,977,792 B），zstd 窗口 8 MiB；直通 6 条目 |

早期真机/样本数据（`docs/15` §14.10、`docs/17` B5/B6）：

- Boomerang Fu 主包 `010081A00EE62000`：NSZ `93,550,455 B` → NSP `427,721,476 B`，转换 `1.881 s`；`source_sha256=645dbe25…85ecd4`、`product_sha256=a703104f…d25f76f2`。
- 补丁 `010081A00EE62800` v1507328：NSZ `212,451,601 B` → NSP `303,362,830 B`；另有 175.5 MB → 249.2 MB / 0.911 s 的参考样本。
- Biped 2 更新 `01004240237F6800`：918.2 MB → 1.329 GB，阶段 A 4.874 s / 161.7 MB；阶段 B 文件回灌 RSS 932.5 MB（Python 级前缀读取器使 zstd 窗口缓冲偏大，属已知内存债，见 `docs/13` §14）。

**阶段 B 在线重叠已闭环**：D29 真实 BT 顺序下载 + 边下边转在线重叠已于 r71 真机观测（`docs/15` §13.35）；D28 真实 NCZBLOCK 样本 220,966 B / `f4349325…353e` 转换产物 331,468 B / `15d62934…b791`，3 条 NCA SHA-256 与原始 NSP 逐条一致。

### 2.2 设备端链路与实测约束（源码 + 真机证据）

**链路现状**（`docs/15` §12.2/§14.3.1、`device-agent/sysmodule/source/main.c`）：

- 平台下发 install 任务 → 设备出站轮询领取 → `PUSH <url> <path>`：`curlDownload` 落盘到 SD → 调用 `tseed_install_nsp(path, …)` 走内置安装器。
- 网络栈：libcurl + mbedtls；支持明文 HTTP/1.1 与 HTTPS；TLS 证书校验可配（`remote.conf` `tls_verify=on|off|auto` + CA bundle）；下载支持 Range 续传，服务端忽略 Range 回 200 时自动从 0 重写；chunked 响应按需 `fsFileSetSize` 扩展（1 MiB 起步、倍增、单次上限 +64 MiB）后以 ≤32 KiB 分块写入。
- 下载重试（v41）：curl 码 7/18/28/35/52/56、HTTP 429/5xx 自动重试，指数退避 2/4/8/15/30 s、最多 6 次；每轮以实际落盘字节数发 Range；安装只在下载完整（大小匹配）后执行。

**内存 / 栈 / 会话约束**（`main.c`、`device-agent/sysmodule/README.md`）：

| 项 | 现状数值 / 口径 | 源码与证据 |
| --- | --- | --- |
| 进程堆 | 自定义 inner heap `HEAP_SIZE = 4 MiB`（`__libnx_initheap` 覆盖，fake heap 指向静态数组）；未走 `svcSetHeapSize` 申请系统堆 | `main.c:18,30-35`；README 踩坑：32 MB 静态 BSS 会在启动阶段数据中止（`2168-0002 / 010000000000bda2`），4 MB 稳定 |
| 线程栈 | writer 32 KiB、tcp 32 KiB、worker 128 KiB、poll 64 KiB、tasks 64 KiB、tr 128 KiB；全部静态栈，不走 `threadCreate(NULL)` 堆分配 | `main.c:21-24,37-42`；README 线程模型 |
| FS 会话数 | `__nx_fs_num_sessions = 8` | `main.c:28` |
| 下载写块 | 32 KiB 分块缓冲 | `main.c:252,355,624` |
| 安装器缓冲 | 读块 1 MiB（`kChunk`）；`writePlaceHolder` 单次 ≤512 KiB | `tseed_install.cpp:99,179` |
| 历史内存故障 | 2048 NSP 曾 `rc=-5 nomem`，后成功；sysmodule 堆有限是既有约束 | `docs/15` §14.3.2；README v20 |

**存储 / 带宽实测**：

- SD 剩余约 35.6–35.8 GiB（v40 `sdfree=35,814,309,888`；Boomerang 闭环后 `sdfree≈35.6–35.7 GiB`，`docs/15` §13.19/§13.31）；SD 总容量约 996.5 GB。
- 家庭内网 / 桥接带宽约 1–3 MB/s 且间歇抖动；历史跨机 tailscale 中继约 16 KB/s（RTT 48 ms）。平台到设备支持 4 MiB 分片 Range 续传口径。
- 安装闭环真机证据：Boomerang 主包 427,721,476 B 安装 `install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`；2048 nx.js NSP 331,480 B `rc=0`；DLC `010081A00EE63001` 等 `rc=0`。

### 2.3 既有安装器能力边界（源码证据）

`tseed_install.cpp` / `nsp_header.cpp` / `cnmt_parser.cpp` 的流水线：

1. 入口只认 `PFS0` 外层；`nsp_header.cpp` 分类器虽识别 `.ncz` 扩展名，但安装循环按标准 NCA 字节直接写入占位内容。
2. `createPlaceHolder` → `writePlaceHolder`（512 KiB 块）→ `flush` → `register`；`esImportTicket`（es cmd 1 导票，失败只记日志不影响安装）；CNMT 回读走 ContentMeta fs；`ncmContentMetaDatabaseSet/Commit`；`nsPushApplicationRecord`（ns:am2 cmd 16）。
3. **没有** zstd 解压、`NCZSECTN/NCZBLOCK` 解析、段密钥/CTR 处理分支；NCA 头解析、CNMT 解析、内容元数据比对均基于标准 NCA 布局。NCZ 在 `0x4000` 之后结构完全不同，直接喂入必然解析失败或装出损坏内容（`docs/15` §14.3.1）。

真机已证：本 sysmodule 上下文 `ncm` / `es` / `ns` 服务初始化与调用返回 0（`docs/15` §v18–v20 结论；`tseed_install.cpp`），安装 API 权限在当前 npdm 下可用。

## 3. 外部能力调研

### 3.1 运行环境（CPU / 内存 / 存储）

- Switch SoC 为定制 NVIDIA Tegra X1：4× ARM Cortex-A57 @ 1.02 GHz（2019 固件后部分加载场景可提频），4 GB LPDDR4 RAM；存储为 32 GB 内置闪存 + microSDXC 扩容（来源见 §14）。
- 本仓 sysmodule 是后台系统模块（`AppletType_None`，无 applet 会话）；内存来自系统/应用池划分，并非独占 4 GB。
- **待验证**：当前 npdm（964 B，复用 MissionControl 底座）下，进程可向内核申请的堆上限；`svcSetHeapSize` 可扩缩堆，大小须为 `0x200000`（2 MiB）对齐（libnx svc.h，§14）。本仓现状用静态 4 MiB fake heap，未调用 `svcSetHeapSize`。
- **待验证（固件版本相关）**：Atmosphere 侧注记称固件 20.0.0 起自定义系统模块可用内存减少约 10 MB（系统模块最多只能从 applet 池借 14 MB，原 40 MB）。本机固件版本与该注记的对应关系本轮未核实，立项前须在真机 `svcGetResourceLimit*` / 堆申请实测复核。

### 3.2 可用软件栈

| 能力 | 现状 | 外部事实与来源 |
| --- | --- | --- |
| zstd 解码 | 未链接；`Makefile.sysmodule` `LIBS = -lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lnx`，无 `-lzstd` | devkitPro switch portlibs 提供 `switch-libzstd`（镜像索引可见 1.5.7 包）；构建容器注释已列 zstd 为常用 portlib（`device-agent/tools/build_in_docker.sh:5`）。**待验证**：本机/容器 portlib 内 zstd 头文件与静态库实际就位、链接体积与运行时依赖 |
| AES-CTR / 密码学 | mbedTLS 已链；段密钥/计数器内嵌 `NCZSECTN`，解压重建标准 NSP 本身不需要 `prod.keys`/`title.keys`（`docs/15` §14.2.3） | AES-CTR 重加密可复用 mbedtls；CTR 口径与平台转换器一致（nonce/counter 见 §2.1）。**待验证**：设备端 mbedtls 版本对所需 AES 模式的支持与性能 |
| TLS / Socket | libcurl + mbedtls 已真机闭环（心跳/任务/传输/下载） | 出站 HTTPS 可达；TLS 校验、退避、Range 续传既有实现可复用；Socket 缓冲大小本轮未在源码中核定，列入 PoC 基线测量 |
| NCM / 安装 API | 真机 `ncm`/`es`/`ns` 调用 rc=0 | 安装走 `ncmContentStorage` placeholder + register + meta db + ns 记录；当前 npdm 服务访问控制已覆盖这些服务（README v18–v20）。**未见需要额外 title 授权**的证据；该口径为当前固件/Atmosphere 实测，官方安装链路（eShop）权限模型不在本仓范围内 |

### 3.3 权限墙与第三方安装器

- 第三方 nro 安装器（DBI、Tinfoil、Awoo-Installer、Goldleaf、tinwoo）在卡上全部是 hbmenu nro；`pmshellLaunchProgram` 18 组全拒，bridge 仅 `appletRequestLaunchApplication` 按 TitleID 启动已装 application。**远程无法加载 nro 安装器直装 NSZ**（`docs/15` §12.3 E2、§14.2.6）。
- 第三方安装器自带 NSZ/XCZ 解压（DBI 支持 NSP/NSZ/XCI/XCZ 本机/USB/HTTP；Tinfoil 需 `keys.txt`），但不能移植为 sysmodule 远程链路；它们仅保留人工 hbmenu 手动兜底。
- sysmodule 上下文既有不可用能力（不再重复尝试）：无 applet 会话；`ns` 读接口（`nsListApplicationRecord`/`nsGetApplicationControlData`）返回 `0xe401`；截屏/录屏、后台启动应用被系统拦截（`docs/15` §13.15/§13.16/§v27 RUN2）。

## 4. NSZ/NCZ 分块结构与流式可解性

### 4.1 容器与段布局（引自 `docs/15` §14.2）

- **外层 NSZ**：标准 PFS0（magic `PFS0`，文件计数 u32、字符串表大小 u32、保留 u32、条目表 `{offset:u64, size:u64, nameOffset:u32, reserved:u32}`），与标准 NSP 一致；NCZ 与未压缩 NCA 可混存；`.tik/.cert/.cnmt.xml` 原样保留。
- **NCZ 内部**：
  1. 前 `0x4000` 字节与原 NCA 头逐字节一致（仍加密，不解开），解压重建时原样拷回。
  2. `NCZSECTN` 段表（`0x4000` 起，magic 8B）：段计数 u64；每段 64B：`offset:u64`（NCA 内偏移，0x200 扇区粒度）、`size:u64`、`cryptoType:u64`、`padding:u64`、`cryptoKey:16B`、`cryptoCounter:16B`。
  3. `cryptoType`：`1`=明文 NONE、`2`=AES-XTS、`3`=AES-CTR、`4`=BKTR/AES-CTR EX；14.0.0+ 另有 SkipLayerHash 变体（Switchbrew EncryptionType）。
  4. 可选 `NCZBLOCK` 块表（magic 8B）：版本 u8、类型 u8、保留 u8、块大小指数 u8（默认 2^14=16 KiB）、块数 u32、解压后大小 u64、每块压缩后大小 u32 列表；某块压缩后 ≥ 原始大小则直通不压。
  5. zstd 解压与重加密：按段顺序消费 zstd 流；`cryptoType∈{3,4}` 按 AES-CTR 重加密；CTR 计数器 nonce 取 `cryptoCounter[0:8]`，初始值 = `offset >> 4`；解压输出偏移即 NCA 内偏移。
  6. 校验：重建整条 NCA 做 SHA-256，与文件名前缀 32 hex 比对（`VERIFIED`/`MISMATCH`）。

### 4.2 两种读法与流式可解性

- **Solid zstd（无 `NCZBLOCK`）**：段数据整体是一条 zstd 流。解压必须从帧头顺序读到段尾；**缺前缀时无法解出任意段内容**；BT 分片按热度/peer 乱序到达，下载完成前做增量解压需要先开启顺序下载（`sequential_download`），再按已落盘字节流重组并增量喂给 zstd 解码器（`docs/15` §14.10「边下边转」结论；阶段 B 已在平台侧部分落地，D29 在线重叠闭环）。
- **NCZBLOCK 块表**：块级随机读在结构上可行（块表记每块压缩后大小，可定位到任意块）；但本仓平台转换器的流式路径对块表显式回退阶段 A（块随机读不适用前缀顺序流，`docs/15` §14.11）。
- **样本覆盖现状**：本机 75 个 NSZ 样本全部为整包 zstd 流、无 `NCZBLOCK`；真实块压缩 NCZ 仅有 D28 小块样本（220,966 B）；大样本块压缩帧、XTS 段、SkipLayerHash 变体未在本批样本出现（`docs/15` §14.8、`docs/13` §14）。
- **端侧流式含义**：若在设备上解压，solid 流要求下载前缀连续可达；可按「已解压段 → 直接喂 NCM placeholder 写入」的流水线组织，但段缓冲、zstd 窗口缓冲与 NCA 重加密缓冲叠加在 4 MiB 现状堆内，是路线 ① 的首要内存风险（见 §5.1）。

### 4.3 密钥与安全边界

- 解压侧（NSZ→NSP）：段密钥/计数器已内嵌 `NCZSECTN`；独立解压参考实现全程不加载 `prod.keys`/`title.keys`（nsz `IndependentNczDecompressor.py` 无 keys 引用）；key generation 处理在压缩侧完成，解压侧不做代际推导。
- 压缩侧（NSP→NSZ）与标题权利校验需要：NCA 头 XTS 的 `header_key`、key area 各代 `key_area_key`、rights-managed NCA 的 titlekey（`docs/15` §14.2.3）。
- 设备本地 `/switch/prod.keys`、`/switch/title.keys` 只留设备本地；**禁止上传平台、入库、进日志、进文档示例、进提示词**（`docs/15` §14.7、AGENTS.md §3）。
- 平台侧若需密钥：只经环境变量或 NAS 本地只读配置文件注入，容器只读挂载；密钥不写镜像、不进提交历史。

## 5. 候选路线对比

> 路线编号按本评估口径：① 设备端边下边解压直装；② 平台预转换 + 分段流式推送；③ 混合（平台轻量重排 / 端侧局部解压）；④ 保持现状优化。`docs/15` §14.4 的三路线表对应 ①/②/③ 的既有平台形态。

### 5.1 路线 ①：设备端边下边解压直装

**形态**：设备出站下载 NSZ（NCZ）流 → 端内 zstd 解压 + 段 AES-CTR 重加密 → 重建 NCA 直接喂 `ncmContentStorage` placeholder 写入/注册；不落整包 NSP（或仅落最小临时件）。

| 维度 | 评估 |
| --- | --- |
| 收益 | ① 省平台存储：不在 NAS/容器落转换后 NSP；② 省 SD 双写：NSZ 体积常见为 NSP 的 50–80%（nsz 文档口径），不先存整包 NSP 再装；③ 理论上减少「下载完 → 再转换 → 再推送」的串行等待；④ 密钥不出设备（解压段密钥内嵌，不依赖平台持有 prod.keys） |
| 成本 | 设备端改动大：链接 `switch-libzstd`、实现 `NCZSECTN/NCZBLOCK` 解析、段 CTR 重加密、与现有 `tseed_install` 的 placeholder 写入衔接；C/C++ 侧无 JSON 解析复用（沿用既有最小口径）；需真机逐段验证 |
| 风险 | **内存风险最高**：zstd 解压窗口（样本观测到 128 MiB 帧窗口）+ 段缓冲 + 重加密缓冲 + 安装器 1 MiB 读块 / 512 KiB 写块叠加，现状 4 MiB 堆明显不足；历史 `nomem` 前科；栈/堆边界再次踩 D32 类蓝屏风险（递归大缓冲、栈上数组）；解压/流式安装中途断点恢复口径未定；半成品清理与装坏回退复杂；设备被攻破即暴露本地密钥；维护成本高（格式变体、固件版本、库升级） |
| 依赖 | 构建容器 portlib zstd 就位并可链接；真机堆上限/资源限制实测；解压正确性须过真实样本 NCA SHA-256 对齐；受控真机验证窗口 |
| 兼容边界 | 既有 `PUSH`/票据/安装回写协议不改；对 v44 是纯增量能力；失败须能回退到「平台转标准 NSP 再推送」（路线 ②）；XCI/XCZ、XTS 段、未识别 cryptoType 显式拒绝，不报静默失败 |
| 主要不确定项 | 端侧解压吞吐相对 1–3 MB/s 抖动带宽是否富余；4 MiB（或可申请的更大堆）能否容纳 zstd 窗口缓冲；solid 流在设备下载抖动下的断点续解压口径 |

### 5.2 路线 ②：平台预转换 + 分段流式推送（现状已落地）

**形态**：BT 下载完成 → 平台转标准 NSP（阶段 A 离线转换；阶段 B 边下边转已部分落地）→ 票据 + 无密码 HTTP 直链 → 设备 `PUSH` Range 续传下载完整 NSP → 内置安装器安装。

| 维度 | 评估 |
| --- | --- |
| 收益 | 设备端零改动；安装器已真机实证可装标准 NSP（2048 NSP、Boomerang 主包/补丁 `rc=0`）；平台内存/工具链成熟、密钥可控；转换产物可哈希校验、可重跑、可缓存复用 |
| 成本 | 平台磁盘双占（NSZ 源 + 转换 NSP 暂存）；搬运口径是转换后 NSP 体积（本体常见数百 MB），受家庭上行/桥接带宽限制；阶段 A 转换串行拖慢安装；阶段 B 在线重叠虽已闭环，但大样本流式 RSS/耗时仍是已知内存债 |
| 风险 | 大文件 PUSH 通道稳定性（D26/D27 历史断流/重试）；超时阈值 `timeout_cleanup_sec=3600` 对超大本体是否充足需真机观测；平台存储水位 |
| 依赖 | 既有转换器、票据、Range 续传、重试/自动清理链路（已在生产）；合集编排（E2）已落地 |
| 兼容边界 | 对 v44 完全兼容；不新增设备端协议；直通 NSP 行为不变 |
| 可优化点 | 分段/并行推送、产物预排序与缓存复用、阶段 B 流式转换降双占、超大本体水位与超时调参、块表 NCZ 大样本补测 |

### 5.3 路线 ③：混合——平台轻量重排 / 端侧局部解压

**形态**：平台侧做格式重排（如把 NCZ 重组为更易流式消费的布局、补齐/规范化块表、或产出中间态容器）；端侧只做局部解压/直通，或在平台完成大部分转换后设备承接轻量后处理。

| 维度 | 评估 |
| --- | --- |
| 收益 | 把复杂格式处理留在内存充足、工具链成熟的平台；端侧实现量与内存风险低于 ①；可作为 ① 落地前的过渡形态 |
| 成本 | 平台需新增重排/规范化逻辑与中间态格式口径；端侧仍需引入解压/解密最小能力（若要端侧解压）；两段式契约需版本化 |
| 风险 | solid zstd 无法靠平台重排变成随机可读（前缀依赖不变）；若端侧仍做局部解压，§5.1 的内存/密码学风险仅部分下移；中间态安全边界（校验、签名、版本）需补齐 |
| 依赖 | 平台转换器可扩展出重排/规范化输出；端侧最小解压探针先行验证 |
| 兼容边界 | 可回退路线 ②；未验证前不对外承诺端侧解压能力 |
| 定位 | ① 的降级备选；不优先立项，除非 ① PoC 显示端侧局部解压在内存/吞吐上可行 |

### 5.4 路线 ④：保持现状优化

**形态**：不引入设备端解压；继续在平台侧优化转换、推送、合集编排与可观测性。

| 维度 | 评估 |
| --- | --- |
| 收益 | 风险最低、设备端零变更；现有闭环（转换→票据→PUSH→安装→续传/重试/清理）已生产验证；E1 内存优化、E2 合集、E4 告警、E5 权限已落地 |
| 成本 | 不解决平台存储双占与大体积 NSP 搬运瓶颈；端侧能力边界维持现状 |
| 风险 | 低；主要为既有验证债（D28 大样本块表、D29 在线重叠大样本复测、D35 多件合集真机等） |
| 适用 | 带宽/存储瓶颈未持续恶化、或 ① PoC 数据不达门槛时的默认形态 |

### 5.5 路线对比汇总

| 维度 | ① 设备端流式解压直装 | ② 平台预转换+分段推送 | ③ 混合重排/局部解压 | ④ 现状优化 |
| --- | --- | --- | --- | --- |
| 设备端改动 | 大（zstd/NCZ/CTR/流式安装） | 无 | 小–中（最小解压探针） | 无 |
| 平台端改动 | 小 | 中（已落地，可优化） | 中–大（重排/中间态） | 小 |
| 内存压力（设备） | 高（4 MiB 现状堆 + zstd 窗口叠加） | 低 | 中 | 低 |
| 平台存储 | 省（不落转换 NSP） | 双占 | 部分省 | 双占 |
| 断点恢复 | 口径未定，风险高 | 成熟（Range 续传/重试） | 部分沿用 | 成熟 |
| 正确性自证 | 需 NCA SHA-256 对齐官方/参考解压 | 已实证（标准 NSP 安装） | 同 ② 为主 | 已实证 |
| 实现复杂度 | 高（受限环境 + 密码学 + 流式安装 + 真机验证） | 中低（最稳第一版） | 中 | 低 |
| 主要风险 | 内存/稳定性/可维护性/密钥暴露面 | 平台双占、大文件搬运慢 | 复杂度两段化、风险部分下移 | 瓶颈不消除 |

## 6. 边下边装流水线拆解与失败恢复

### 6.1 目标流水线（若后续立项）

```
[平台] 目录选游戏 → libtorrent 下载 NSZ（可顺序下载）
        →（②）转标准 NSP /（③）重排中间态
        → 下载票据（哈希入库、24h 过期、终态状态机、偏移连续性、路径穿越校验）
[设备] 出站轮询领取 →（①/③）端内解压/重加密 → NCM placeholder 流式写入
        → flush → register → esImportTicket → CNMT 回读 → nsPushApplicationRecord
        → 结果回写平台（done/failed + rc + 脱敏摘要）
```

现有 `PUSH` 流水线已覆盖：出站领取、HTTPS 下载、Range 续传、重试退避、落盘后安装、票据校验、安装回写、唯一路径 `tsb_push_job_<id>.nsp` 与安装完成自动清理（D30 真机闭环）。

### 6.2 断点 / 失败恢复口径（现状与待补）

- **下载断点**：已支持——按本地实际落盘字节发 Range；200 响应清空从头重下；断流保留部分文件、不覆盖已有完整文件；安装只在大小匹配后执行（v41）。
- **转换断点（平台侧）**：阶段 A 转换可重跑；阶段 B 失败删除半成品、保留源 NSZ；`convert_failed` 可重试复位（既有口径，`docs/15` §14.6/§14.10）。
- **解压/安装断点（路线 ① 待定义）**：solid zstd 流中途失败后的续解压口径、已注册 NCA 与半成品 placeholder 的清理、装坏回退到路线 ② 的判定条件、失败任务在平台侧的终态/重试语义，**本轮未定，须在立项设计中补齐并真机验证**。
- **失败隔离**：单项失败不污染后续项；合集逐项独立终态/rc/结果（E2 既有口径）。

### 6.3 对 v44 的兼容边界

- 既有协议（命令集、票据、回写 JSON、心跳字段）不改；新能力以增量命令/能力位呈现，未验证不进默认链路。
- 设备端任何改动按 `docs/15` 规则：容器构建 → 静态/宿主机测试 → 授权真机验证 → 真机闭环后才可标 done；保留 v43/v41 回滚产物。
- 不自动关机、不改 `on_install_done_action=none`、不删除用户正式游戏；危险操作二次确认 + 审计口径沿用 E5。

## 7. 最小 PoC 范围与非目标

### 7.1 PoC-1：工具链 + 堆/解压基线（宿主机交叉编译，不触真机安装）

- 目标：在 devkitPro 构建容器内为 sysmodule 工程链接 `switch-libzstd`，编译一个**只读探针** NSO（不挂安装器、不写 NCM）。
- 探针内容：从 SD 读取一个受控本地 NCZ 样本 → 解析 `NCZSECTN` → 按段喂 zstd 解码器 → 统计解压字节、段缓冲峰值、堆峰值（`svcGetResourceLimitCurrentValue`/malloc 水位）、CPU 耗时；**不做 CTR 重加密、不写 placeholder、不安装**。
- 交付：探针二进制 + 基线测量记录（堆峰值、栈占用、解压速率、样本哈希对齐口径）；不上生产、不下发真机安装任务。

### 7.2 PoC-2：受控真机内存/稳定性实测（只读探针）

- 前提：用户授权真机窗口；保留 v43/v41 回滚产物；先报备主代理。
- 内容：PoC-1 探针经既有 `switch_ctl.py deploy` 流程部署到受控设备，跑小样本 NCZ 只读解压；观测堆/栈峰值、CPU、温度/功耗无异常、`PING` 不污染、无蓝屏；探针完成后清理临时件。
- 边界：PoC-2 不安装游戏、不写 NCM、不导入票据；失败按回滚流程处理。

### 7.3 明确非目标（PoC 阶段不做）

- 不实现端侧 AES-CTR 重加密与流式 placeholder 写入（留待 M4 立项后）。
- 不做 NSZ 在线商店/推荐；不处理 XCI/XCZ；不移植第三方安装器。
- 不在设备本地长期存放密钥副本；不上传设备密钥到平台。

## 8. 里程碑与验证指标

| 里程碑 | 内容 | 出口指标（建议门槛，立项时校准） |
| --- | --- | --- |
| M1 工具链与基线 | zstd portlib 就位、探针可编译；测得现状堆/栈/缓冲基线 | 探针构建无 warning；记录堆峰值/栈占用/解压速率基线；依赖清单明确 |
| M2 解压正确性（宿主机/模拟器级） | 探针段解析 + zstd 解码输出与 nsz 5.0.0 参考解压逐字节比对；NCA SHA-256 对齐文件名前缀 | 受控样本 NCA SHA-256 全部 MATCH；损坏/截断/未识别格式显式报错；无半成品产出 |
| M3 受控真机内存/性能 | PoC-2 真机只读解压实测 | 堆峰值在可申请预算内；无蓝屏/无任务回包污染；解压吞吐相对 1–3 MB/s 带宽有富余；温度/功耗无异常 |
| M4（仅 M1–M3 达标后评估）流式安装 PoC | 端侧重加密 + placeholder 流式写入 + 安装闭环 | 真实样本安装 `rc=0`、`APP LIST`/`APP NAME` 命中、NCA 落盘与哈希一致；失败可回退路线 ②；真机闭环后再谈放量 |

**验证指标口径**：不伪造峰值内存/速率；未真机观测的项标 open；转换/安装正确性以 NCA/整包 SHA-256 对齐为准；所有设备端结论须有真机或宿主机抽取测试证据。

## 9. 安全与合规

- **密钥边界**：`prod.keys`/`title.keys` 只留设备本地或平台只读 secret 注入；不入库、不进日志、不进响应明文、不进文档示例与提示词（AGENTS.md §3、`docs/15` §14.7）。
- **内容校验**：解压重建 NCA 必须过 SHA-256 校验；安装链路沿用 ncm 注册/meta 提交/ns 记录；版本与签名校验依赖系统安装器既有口径；未校验内容不得写入 placeholder。
- **来源合规**：仅处理用户自有/已获授权的素材；不提供绕过版权保护的工具链；设备端不内置任何标题密钥。
- **审计与最小权限**：安装/删除/卸载等动作走 E5 二次确认门禁与审计脱敏；设备 token 仅存哈希；新能力默认关闭，灰度后放量。
- **隐私**：文档/示例中的设备 IP 用示例值（如 `10.0.99.229`）；内网拓扑、家庭宽带账号、TitleID 之外的设备标识不进仓库。

## 10. 回滚与灰度

- **回滚产物**：v43（527,990 B / `00fda357…4208`，首选）、v41（527,412 B / `98d2c259…3e5c`，兜底）保留在 `device-agent/sysmodule/`；哈希清单见 `backups/artifact-manifest.json`。
- **灰度顺序**：M1–M3 仅探针/受控设备 → 小样本只读观测 → M4 单样本安装闭环 → 再评估放量；每步保留回退到路线 ② 的能力。
- **事故预案**：参照 D32 教训（栈溢出蓝屏 `2168-0002 (0x4a8)`）——设备端递归/大缓冲必须移出栈、补深目录/大块边界测试；出现蓝屏立即停止远程操作、取消在途任务、按备份产物回滚。
- **部署纪律**：任何 sysmodule 部署/重启/关机须先报备主代理；不自动关机；回滚演练未触发前（D39）不在生产走失败升级路径。

## 11. 工作量粗估（R&D 口径，不含生产放量）

| 路线 | 粗估（人日，含真机验证窗口） | 说明 |
| --- | --- | --- |
| ① 设备端流式解压直装 | 13–20 | 工具链/探针 2–3；段解析+zstd 解码 3–4；CTR 重加密+流式 placeholder 衔接 3–5；真机调试/内存调优 3–5；文档与回归 1–2 |
| ② 平台预转换 + 分段推送优化 | 2–4 | 分段/并行/缓存/超时水位优化；大样本块表补测 |
| ③ 混合重排/局部解压 | 6–10 | 平台重排/中间态 3–4；端侧最小解压探针 2–3；契约/校验/回归 1–3 |
| ④ 现状优化 | 1–2 | 既有验证债收口与参数调优 |

> 粗估为规划级，未含固件版本兼容、第三方库升级与不可预见真机问题；立项时按 M1 基线重新校准。

## 12. 推荐结论与门槛条件

**结论（2026-12-23）**：

1. **当前维持路线 ② + ④**：平台预转换标准 NSP、沿用既有 `PUSH` 链路是已真机闭环、风险最低的形态；阶段 B 边下边转已部分落地，继续在平台侧优化双占、搬运与合集编排。
2. **路线 ①（设备端流式解压直装）列为远期 R&D，本轮不立项、不实施**；其设备端内存/密码学/流式安装风险最高，须先过 PoC-1/PoC-2 两个最小验证。
3. **路线 ③ 作为 ① 的降级备选**：仅当 PoC 显示端侧局部解压可行、且平台重排能显著降双占时再评估。

**进入 ① 立项的门槛条件（建议）**：

- M1–M3 达标：zstd 探针可编译、样本 NCA SHA-256 对齐、真机堆/栈峰值在预算内、解压吞吐相对带宽有富余；
- 现状瓶颈被实测证实为平台存储双占或大体积 NSP 搬运等待，且路线 ②/④ 的优化无法缓解；
- 明确端侧断点续解压、半成品清理与失败回退口径，并通过受控真机验证；
- 安全边界复核通过：密钥不出设备/平台只读注入、内容哈希与签名校验、审计脱敏齐全。

**若不满足门槛**：维持 ②/④，将设备端流式解压保留为架构备选，不在 v1 交付（与 `docs/15` §14.5 阶段 C 既有口径一致）。

## 13. 待验证假设清单（对应 `docs/13` §19）

| ID | 待验证假设 / 问题 | 验证方式 | 状态 |
| --- | --- | --- | --- |
| E6-H1 | 本仓 sysmodule 在当前 npdm/固件下可申请的堆上限（`svcSetHeapSize` 可用规模）；4 MiB fake heap 之外的资源余量 | PoC-1 探针 + 真机 `svcGetResourceLimit*` 实测；核对本机固件与 Atmosphere 20.0.0 内存缩减注记的对应关系 | 待验证 |
| E6-H2 | devkitPro switch portlib `switch-libzstd` 头文件/静态库在构建容器就位，链接体积、运行时依赖与 zstd 解码性能 | 容器内编译探针；核对库版本、`.a` 体积与解压吞吐 | 待验证 |
| E6-H3 | 设备端 mbedtls AES-CTR 支持与性能是否满足段重加密口径 | 探针段级基准测试；对照平台转换器 CTR 口径 | 待验证 |
| E6-H4 | solid zstd 流在设备下载抖动/断流下的断点续解压可行性与缓冲口径 | PoC-1/2 模拟断流；定义续解压状态与清理规则 | 待验证 |
| E6-H5 | `NCZBLOCK` 大样本块压缩帧、XTS 段、14.0.0+ SkipLayerHash 变体在端侧（及平台转换器）的覆盖与显式拒绝口径 | 收集真实样本补测；不支持项显式报错而非静默失败 | 待验证 |
| E6-H6 | 端侧流式 placeholder 写入能否与现有 `tseed_install` 流水线衔接（缓冲/偏移/注册时序） | M4 立项后受控实现 + 真机安装闭环 | 待验证 |
| E6-H7 | 超大本体（数百 MB–GB 级）在 1–3 MB/s 抖动带宽下的搬运时长与 `timeout_cleanup_sec` 充足性 | 真机大样本观测；必要时调参（不改 `on_install_done_action=none`） | 待验证 |

## 14. 参考来源

**仓库内（实测/源码）**：

- `docs/15` §12 远程安装流水线、§14 NSZ/NCZ 格式调研与边下边装 ADR、§13.35 D28/D29 闭环记录
- `docs/12` §14 E1 大样本压测数据；`docs/13` §14 E1 残余观察项
- `device-agent/sysmodule/source/main.c`、`tseed_install.cpp`；`device-agent/sysmodule/README.md`；`device-agent/README.md`
- `service/app/nsz_convert.py`；`docs/17` §E6；`docs/07` Phase 5 E6

**外部上游 / 官方文档**：

- nicoboss/nsz 仓库：https://github.com/nicoboss/nsz
- 段表/块表写入侧：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/BlockCompressor.py
- 独立 NCZ 解压参考（无 keys 引用）：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/IndependentNczDecompressor.py
- 精简解压参考：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/IndependentNczDecompressorConcise.py
- NCA 头/key area/titlekey 派生：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/Fs/Nca.py
- 密钥清单解析：https://raw.githubusercontent.com/nicoboss/nsz/master/nsz/nut/Keys.py
- NSZ/NCZ/XCZ/NSPZ 格式文档：https://raw.githubusercontent.com/nicoboss/nsz/master/docs/formats.md
- Switchbrew NCA 规范（头/段/加密类型/key generation）：https://switchbrew.org/wiki/NCA_Format
- Switchbrew NPDM（SystemResourceSize/内存预留）：https://switchbrew.org/wiki/NPDM
- libnx svc 接口（`svcSetHeapSize` 堆扩缩、0x200000 对齐）：https://switchbrew.github.io/libnx/svc_8h.html
- nsz PyPI（5.0.0，依赖 zstandard/pycryptodome）：https://pypi.org/project/nsz/
- devkitPro switch portlibs 镜像索引（含 `switch-libzstd`）：https://wii.leseratte10.de/devkitPro/switch/
- Tinfoil NUT 网络安装文档：https://blawar.github.io/tinfoil/network/
- DBI 格式支持说明（NSP/NSZ/XCI/XCZ）：https://dbiswitch.com/dbi-for-nintendo-switch-guide/
- Awoo Installer（GBAtemp 发布帖，基于 Tinfoil）：https://gbatemp.net/threads/awoo-installer-a-no-bullshit-nsp-nsz-xci-xcz-installer-based-on-tinfoil.551923/
- Switch 硬件规格（Tegra X1 / 4×Cortex-A57 / 4 GB LPDDR4）：https://en.wikipedia.org/wiki/Nintendo_Switch
- Atmosphere 固件 20.0.0 起系统模块内存缩减注记（转载，待在真机复核）：https://psxtools.de/forum/index.php?thread/77015-cfw-atmosph%C3%A8re-nx/

> 标注「待验证」的外部口径，本轮未在本机固件/真机上复核；立项前须以真机测量与上游文档为准，不引用未核实的协议数值。
