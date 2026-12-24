# tseed-sys —— Switch 常驻 sysmodule（P3 底座）

当前**线上运行 v49**（2026-12-25 r115 部署两次；`PONG v49 sd=1 tls=on`、`hbcode=200`、`boot=486a`；L1 真实拾取锚点：任务取走时上报 `picked_at`/`poll_gap`/`device_now`，平台按 `device_now` 校准时基后落库，回包无锚点时与 v48 逐字节一致）。历史 v47（2026-12-24 r92，`boot=4cdd`，D51 `APP LIST` 截断修复）、v46（2026-12-23 r89，`boot=489e`，`remote.conf` 热重载免重启；v45 含本 PID 崩溃转储主动上报）为回滚保留版本。回滚产物保留：v47 `a35dd84ad3cb…c74c9a5`、v46 `64fdd50e…36087`、build#4 v45 `3d722d5e…195916`、build#3 `60c706a2…b5c1c`、v44 `e8620665…bcfd6f`/v43 `00fda357…4208`/v41 `98d2c259…3e5c`；v41 说明：2026-12-22，D27：长任务进程内调度 + 下载瞬时错误自动重试/Range 续传；v40 SD 挂载/空间检测透出 + 写盘前置失败 + FS 会话泄漏修复；v39 传输下载鉴权头；v38 起含 TLS 可配置证书校验、空闲轮询退避；真机验收状态见文末版本段。以 TorrentShopNX 为业务底座，但本目录只负责「常驻 + 可观测 + 可远程更新」，
下载/安装逻辑后续接入。

## 平台远程接入（v29）

- 启动 5 s 后读取 `sdmc:/switch/agent/remote.conf`（`platform_url`/`device_id`/`token`/`poll_interval_s`），缺失则保持纯内网 8099 模式。
- `pollThread` 经 libcurl + mbedtls 每 `poll_interval_s` 出站 `POST {platform_url}/api/devices/me/heartbeat`，上报 `idle`/`in_game`（pmdmnt 前台 TitleID）、`storage_free`、`uptime_s`、`firmware=v29`；`PING` 多返回 `hb=ok/err hbcode=`。
- 链接：`Makefile.sysmodule` 的 `LIBS` 加 `-lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lnx`。
- TLS 证书校验：`remote.conf` `tls_verify=on|off|auto`（默认 `auto`，SD 存在 CA bundle `/switch/agent/ca-bundle.crt` 才开启）；开启时 `VERIFYPEER=1 / VERIFYHOST=2` 并带 `CURLOPT_CAINFO`。未配 bundle 的 `auto` 模式回落不校验（兼容旧卡）。

## 部署形态

- 内容号：`010000000000bda2`（借用 MissionControl 的 npdm 作底座，只替换 pid 与 name）
- 启动方式：`atmosphere/contents/010000000000bda2/flags/boot2.flag` 存在即开机启动
- 产物：`main` + `main.npdm` 打成 PFS0 的 `exefs.nsp`，约 136 KB
- 用 `tools/switch_ctl.py deploy <nsp>` 远程推送，无需拔卡、无需 FTP

## 远程命令（TCP 8099，换行结尾，v25）

| 命令 | 说明 |
|---|---|
| `PING` | 返回 `PONG v14 sd= wok= lines= sent= ql= reopen= conns= jobs= peer= up=` |
| `PUT <path> <size>` | 紧接着发 size 字节，写入该路径 |
| `GET <path> [off] [len]` | 先回 `OK <off> <len>`，再发原始字节 |
| `CPY <src> <dst>` | 卡内复制（用于「暂存 → 安装」两段式） |
| `LS <path>` | 列目录，逐行 `F/D name size`，以 `END` 结束 |
| `DEL <path>` | 删文件 |
| `RMDIR <path>` | 删 `/switch/agent/` 下**空目录**（v44；非空/文件/越界拒绝，不递归删除；错误码 `notdir/nonempty/path_scope/path_escape/path_empty/path_long`） |
| `REBOOT` | `bpcRebootSystem()` 远程重启 |

UDP 9999 同时回传日志；**对端地址从最近一次 TCP 连接自动学习**，网段变化也不会失联。

## 线程模型（v14）

- `tcp`：只做 accept、读第一行；`PING`/`REBOOT` 就地应答，其余进 4 深度队列
- `worker`：单线程串行执行 `PUT/GET/CPY/LS/DEL`
- `writer`：延后 60 s 起，把日志补写到 `sd:/switch/agent/sys14.log`
- 三个线程都用**静态栈**，不走 `threadCreate(NULL)` 的堆分配

这样即使某条 fs 命令永久阻塞，也只会卡住 worker，`PING` 与 `REBOOT` 仍然可用。

## 踩过的坑（都有真机证据）

1. **堆不能大**：32 MB 静态 BSS 会让 sysmodule 在启动阶段数据中止（`2168-0002 / 010000000000bda2`），4 MB 稳定。
2. **`fsFsCreateFile` 不要带 size**：带 size 预分配会在某些目录下永久阻塞，改成「创建 0 字节 → 打开 → `fsFileSetSize`」。
3. **`fsFileWrite` 不会追加**：`FsOpenMode_Append` 不生效，必须自己算 offset。
4. **写目标文件前必须先 `SetSize`**：否则越过 EOF 写会失败（`CPY` 就是这样被卡住的）。
5. **UDP 失败要能自愈**：早期版本一次 `sendto` 失败就把 `send_ok` 永久置 false，日志从此全哑。
6. **`fsdevMountSdmc` 恒返回 `0x559`**：devoptab 在 sysmodule 里不可用，一律走 `fsOpenSdCardFileSystem`。
7. **多个 content 目录同时带 `boot2.flag` 会一起启动**，排查时先只留一个，否则蓝屏来源无法定位。

## 构建

```bash
# 容器化主路径（devkitPro 镜像，自动挂载上游树/borealis）
bash ../tools/build_in_docker.sh sysmodule

# 备选：在 Linux VM 的 devkitPro chroot 内
cd /tmp/sysv14 && make -f Makefile.sysmodule TARGET=syA \
  CONFIG_JSON=tseed-sys-a.json BUILD=build-A EXTRA_CFLAGS="-DHAVE_BPC" -j4
```

`sys_main.c` 与 `Makefile.sysmodule`、`tseed-sys-a.json` 需放在 `source/` 与工程根目录；
容器内 `make` 经 libnx `switch_rules` 规则自动产出 `nso`/`npdm`/`nsp`（`build_pfs0` 打 PFS0）。

## ⚠️ 打包 nsp 的致命细节（2026-12-21 踩过）

PFS0 的条目是 **24 字节/条**：`u64 offset | u64 size | u32 nameoff | u32 0`，
header 的第三个字段必须是**真实的字符串表长度**（不是 0）。

写成 20 字节条目或 stsize=0 时，Atmosphère 的 loader 会**静默跳过整个模块**继续开机：
没有蓝屏、没有崩溃报告、桌面一切正常，但进程不存在，TCP 8099 一律 `Connection refused`。
这种失败最容易被误判成"代码写崩了"。

一律用 `pack_nsp.py` 打包，打完用 hactool 验一遍：

```bash
python3 pack_nsp.py main.nso <已知可用的模板.nsp> out.nsp
hactool -t pfs0 out.nsp    # 必须能打印 Title ID 与两个文件
```

## v18–v20：安装链路搬进 sysmodule（P3 打通，2026-12-21）

真机结论：**不再需要相册/hbmenu/任何 nro**，sysmodule 直接完成
「NSP 文件 → NCM 内容写入 → CNMT 注册 → ns 推送」。两条命令：

```
INSTALL /switch/agent/xxx.nsp          # 装卡上现成的 NSP
PUSH <http-url> [/switch/agent/x.nsp]  # 下载到卡 + 立刻安装
```

实测：

| 用例 | 大小 | 结果 | 耗时 |
|---|---|---|---|
| `INSTALL vivitter.nsp` | 248 MB | `rc=0 id=0x01007EE01D93A000 v0 type=0x80 contents=4`，`nsPushApplicationRecord rc=0` | 18.3 s ≈ 13.5 MiB/s |
| `PUSH boxing.nsp`（拳击特工，卡上从未存在） | 661 MB | `rc=0 id=0x0100B410138C0000 v0 type=0x80 contents=3` | 201.7 s（下载 661 MB + 安装） |

关键事实（都是真机验证过的，不是推断）：

1. **C++/STL 在 sysmodule 里可用**。`std::string`/`std::vector` 正常，`-fno-rtti -fno-exceptions`
   不影响这套代码。`Makefile.sysmodule` 的 `SOURCES := source` 会自动编译同目录 `*.cpp`。
2. **`ncm` 服务权限没问题**：`ncmInitialize` / `ncmOpenContentStorage` /
   `ncmOpenContentMetaDatabase` 全部返回 0，`createPlaceHolder` → `writePlaceHolder`
   (512 KB 一块) → `flush` → `register` 全程通过。
3. **`ns` 权限也没问题**：`nsPushApplicationRecord`（cmd 16，`ContentStorageRecord` 24 字节）
   返回 0，主页图标立刻出现。**`es` 也拿到了**（`smGetService("es")` + cmd 1 导票，
   即便失败也只记日志不影响安装）。
4. **CNMT 不要自己解密 NCA**。走 Awoo 的路：所有 NCA 先 register，然后
   `ncmContentStorageGetPath` 拿路径 → `fsOpenFileSystemWithId(FsFileSystemType_ContentMeta)`
   → 目录里找 `*.cnmt` → 读出来的就是明文（实测 304 字节）。
5. **`required_system_version` 要清零**：vivitter 的 CNMT 写的是 `0x48010000`（固件 12.x 要求），
   Awoo 同样清零，否则低版本固件直接拒绝启动。
6. **上游 `InstallConfig.buffer_size` 64 MB 那套不用搬**：sysmodule 里 1 MB 读缓冲 + 512 KB
   写块就够，堆还是 4 MB。
7. **C++ 的 `goto` 会踩跨初始化跳转**：把整段流程塞进 lambda，用 `return` 退出，
   清理放 lambda 外面。
8. **远程重启偶尔失效**：v17 上发过重启指令之后进程没真正重启（`up_s` 一直涨），
   大概率卡在 `bpcRebootSystem`。v19/v20 上又正常。远程更新时以 `PONG` 的
   `boot=` / `up_s=` 变化为准，超时就让用户在主页手动重启，不要反复发命令。

踩坑补充：`GET /switch/agent/sysNN.log` 偶发读不出来（"job: GET" 之后无数据），
但同一版本 `GET exefs.nsp` 正常，日志以 UDP 9999 双写的那一份为准。

## v21：断点续传 + `INFO`（2026-12-21）

- `PUSH` 现在**自动续传**：目标文件已存在且有长度时，从该长度发 `Range:` 继续，不再从头下。
  服务器若忽略 Range 回 `200`，模块会自己把 offset 归零重来（不会写花文件）。
- `INFO` 给控制台用：`INFO v=21 ip=10.0.99.229 sd_total=… sd_free=… up_s=… dl=…/… dst=…`
- `fsFsGetTotalSpace` / `fsFsGetFreeSpace` 的参数顺序是 `(fs, path, s64* out)`，
  写成 `(fs, out, path)` 编译直接报错 —— 别照抄网上老例子的顺序。

真机证据（拳击特工 661,409,555 B，先 PUT 40 MB 头部做出断点）：

```
push: dl …/boxing.nsp -> /switch/agent/resume.nsp resume_from=41943040
dl: status=206 clen=619466515 total=661409555
push: install rc=0 id=0x0100B410138C0000 v0 type=0x80 contents=3
```

服务端日志对得上：`GET /boxing.nsp -> 206 bytes=41943040-661409554/661409555`，
只传了 619 MB，省掉 40 MB，安装照常成功。

`INFO` 实测：`sd_total=996512038912 sd_free=35953049600`（这台机器免费空间只剩 36 GB，
所以 661 MB 的临时包装完必须删）。


## v22–v25：应用管理 / 电源 / 文件补全（2026-12-21，全部真机验证）

新增文件 `source/tseed_manage.cpp`，v22 起编进固件：

| 命令 | 返回 | 真机结论 |
| --- | --- | --- |
| `PWR` | `PWR psm=… battery=100 raw=… charger=2 chg_en=1 pcb_mc=… sd_total=… sd_free=… ip=…` | ✅ 可用（充电器类型 2 = USB） |
| `PWR OFF` | `SHUTTING DOWN` 后 `spsmShutdown(false)` | ✅ 关机可用 |
| `APP LIST` | `OK` + 每行 `A <titleid> v=<ver> st=<sd\|nand> type=<80\|81\|82>` + `END` | ✅ 697 条 SD + 2 条 NAND，<0.2 s |
| `APP NAME <tid>` | `NAME <tid> rc=… v=<display> name=<…>` | ❌ `ns control data` 一律 `0xe401` |
| `APP DEL <tid>` | `APP DEL tid=… metas=N contents=M sd_rc=… nand_rc=… left=… ns_rc=…` | ✅ 删内容 + 删元数据都成功（`ns_rc` 恒 `0xe401`，不影响） |
| `SHOT` | `SHOT applet_rc=0x… capssu_init=0x… capssu_rc=0x…` | ❌ 见下 |
| `MKDIR <path>` | `MKDIR rc=0x00000000` | ✅ |
| `MV <src> <dst>` | `MV rc=0x…`（自动判断文件/目录） | ✅ |

### 三个必须记住的结论

1. **`ns` 的读接口在 sysmodule 里不可用**：`nsListApplicationRecord` 与
   `nsGetApplicationControlData` 都返回 `0x0000e401`。安装时用的 `ns:am2` 命令 16
   （push application record）反而是通的，所以别把「装得上」当成「查得到」。
   → 应用列表改走 `ncmContentMetaDatabaseListApplication`（不依赖 ns）；
   名字由控制台拿游戏库的 TitleID 反查，设备端不再取 NACP。
2. **列表缓冲要给够**：`LIST` 只填调用方给的数组，第一次用 96 条只看到 96 个，
   误以为游戏没装上。改成 `static NcmApplicationContentMetaKey keys[1024]` 后才看到 697 条。
3. **卸载的 id 语义**：`ncm` 里本体是 `tid`，更新是 `tid+0x800`，DLC 是另外的 id 段。
   v22 用 `[tid, tid+0xFFF]` 一把梭，把回旋镖 3 个 DLC 一起删了；
   v25 改成「本体（低 12 位为 0）删 `[tid, tid+0x7FF]`，DLC 精确匹配单 id」。
   真机复测：删 DLC `010081A00EE63001` → `metas=1 contents=2`，本体与更新原样保留。

### 截屏：结论是「纯 sysmodule 做不到」

```
SHOT applet_rc=0x00001159 capssu_init=0x00066cce capssu_rc=0x00000001
```

- `appletSaveCurrentScreenshot` → `0x1159`：解码为 libnx `Module_Libnx(345)/LibnxError_NotInitialized(8)`。sysmodule 未调 `appletInitialize`、applet 服务会话为空，libnx IPC 宏本地拦截直接返回 NotInitialized，IPC 未发出；不是系统拒绝截屏。
- `capssuInitialize()` → `0x66cce`：模块 206 / 描述 822，`smGetService("caps:su")` 服务端拒绝，`caps:su` 不给无 applet 资源身份的后台 sysmodule 开；`capssu_rc=1` 是初始化失败后的保留初值，保存路径未执行。
- applet 上下文既有真机证据：hbmenu nro 调 `appletSaveCurrentScreenshot()` 回 `0x0`，但系统弹「无法截屏」且相册不落盘（假成功）。

所以「自动截屏/自动录屏」在本架构里没有干净路径，只有 SysDVR 式抓帧（要 hook 显示链路，
工程量单独立项）。素材流水线改成「系统自己截图/录 30 s → 我们负责批量搬运 + 代码合成」。
applet 上下文复测探针见 `../probe/sshots/`（五条 rc 落盘 `sdmc:/switch/agent/shot_probe.txt`），待真机上线运行后回填返回码；存在可用路径再评估接 bridge 伴生闭环，全拒则维持上述方案 C。


## v26：读 NAND 相册（2026-12-21 真机验证）

为了找用户新录的素材，v26 把 `cmdLs`/`cmdGet` 抽成 `lsOn`/`getOn(c, FsFileSystem*, …)`，
并新增两条走 **BIS user 分区**（`fsOpenBisFileSystem(..., FsBisPartitionId_User, "")`）的命令：

| 命令 | 返回 | 真机结论 |
| --- | --- | --- |
| `LSN <path>` | 与 `LS` 同格式（目录列表） | ✅ 能列 NAND：根下有 `Album`，但**空目录** |
| `GETN <path> [off want]` | 与 `GET <path> [off want]` 同格式 | ✅ 通，但 NAND 上 `/Nintendo/Album` 回 `0x202`（不存在） |

`PING` 的 `ver=` 同步改成 `v26`，方便确认卡上是哪一版。

**这条线给出的结论**：素材不在 NAND 的 `Album` 里，也不在 SD 的 `/Nintendo/Album` 里
（SD 只有 2020 年的旧图）。真素材在 USB「管理相册」里以 `Album/TorrentShopNX` 子目录暴露，
说明相册的落盘位置与 `LS` 扫的层级不一致，远程纯网络搬运需要继续查挂载点。

产物：`sym-v26.nsp`（199,318 B，sha1 `1fcec9cb0bbe45d21036a6b0a6bbca2bce6b333c`；
包内 nsp 封装版部署到卡上为 199,215 B），源码 `source/main.c`。


## v27：无人值守四件套（2026-12-21 真机）

| 命令 | 返回 | 真机结论 |
| --- | --- | --- |
| `AWAKE ON/OFF` | `AWAKE set_rc=0x… disabled=0/1` | ❌ **实际无效**：`spsm` 命令 2 经核对 SwIPC 为 `Unknown2`（返回 u32），不是关闭自动休眠接口；返回 `0x0` 只是空操作。2026-12-22 真机复核：`awake.flag` 存在且日志打印“已关闭自动休眠”，Switch 息屏后仍休眠断网 |
| `TREE <path> [depth]` | 每目录一行 `D <path> files=n dirs=m` + `TREE END lines=n` | ✅ 靠它定位到相册真实位置（见 `docs/15`） |
| `RUN <tid>` | `RUN tid=… rc=0x… pid=… via=sd\|nand` | ❌ 后台启动应用被系统拦（见下 `RUN2` 扫描） |
| `RUN2 <tid>` | `RUN2 st=<存储> fl=<标志> rc=…` 逐个试 | ❌ 18 组全失败 |
| `KILL [tid]` | `KILL tid=… pid=… rc=0x…` | 未单独验证（依赖 RUN 先跑起来） |
| `PING` 新增 | `fg=<当前前台 TitleID>` | ✅ 未开游戏时为 `0000000000000000` |

## v28：`APP EXIT` 退出应用探针（2026-12-21 真机闭环）

新增 `APP EXIT` 命令，探测 sysmodule 上下文能否关闭前台应用。两条路径分别回传 init / pid / term rc：

| 命令 | 返回 | 状态 |
| --- | --- | --- |
| `APP EXIT` | `APP EXIT pgl_init=0x… pgl_pid=0x… pgl_term=0x…` / `psh_init=… psh_pid=… psh_term=…` / `APP EXIT END` | ✅ 真机闭环（`PONG v28`，boot=`57d8`，202,971 B，sha1 `47ff52eb…`）：桌面态双路径 init=0x0；前台 PICO PARK 时 `pgl_pid=0x86` `pgl_term=0x0` 成功终止游戏；`psh_pid=0` pmshell 取不到 pid |

- 仅当取到非 0 pid 才调 terminate；服务初始化被拒则 pid 留 0、不触发终止。
- 终止途径：`pglTerminateProcess(pid)` / `pmshellTerminateProcess(pid)`；`pmdmnt` 无 terminate 接口（只能读 pid）。
- **真机定性**：启动/终止权限墙不对称——§9 `pmshellLaunchProgram`（启动）18 组全拒，但 `pglTerminateProcess`（终止）经 pgl 服务可用；pmshell 在 sysmodule 取不到 application pid，不可用。
- **强杀遗留现象**：`pglTerminateProcess` 为直接终止进程，Switch 按「软件异常关闭」弹「由于发生错误，软件已关闭」错误框（感叹号 + OK），点 OK 后先闪游戏画面再回桌面；属强制退出，非干净退出。
- 旧 README 记的 `KILL [tid]` 未实装，由本探针承接其意图。

**开机自愈（已证伪）**：卡上存在 `/switch/agent/awake.flag` 时，sysmodule 起来 3 s 后仍会调 `spsm` 并打印
`boot: 已关闭自动休眠`，但 2026-12-22 真机复核发现该命令只是 `Unknown2` 空操作，**不能阻止系统自动休眠**；
Switch 息屏锁屏后 Wi-Fi 会断开、平台 45 s 无心跳后判离线，需要保持设备解锁或在后续版本另找系统级保活方案。

**命令与 flag 现状**：运行期 `AWAKE ON/OFF` 与 `awake.flag` 都只走 `spsm` cmd 2，而该命令并非自动休眠开关，因此两者都**没有实际保活效果**；`awake.flag` 仅作为历史兼容文件保留，后续若找到真正的系统级保活接口再重做（改动需部署 nsp + 重启复测 + 静置锁屏观测闭环）。

### `RUN2` 扫描结果：后台启动应用这条路走不通

| 存储 | flags 0/1/2 | 返回 |
| --- | --- | --- |
| `NcmStorageId_None(0)` | 全 | `0xa2400a08`（非法存储） |
| `SdCard(1)` | 全 | `0xa307d802` |
| `BuiltInUser(2)` / `BuiltInSystem(3)` / `3` / `4` | 全 | `0x00000408` |

结论：`pm:shell` 的 `LaunchProgram` 只服务 qlaunch 这条链路，后台 sysmodule 发起一律被拒；
启动/截图/录屏这些 applet 级动作，纯 sysmodule 无解（与 §「截屏」结论一致）。
要把「一键换游戏 + 录屏」做全，必须有一个 **app 级伴生组件**（原来 TorrentShopNX 就适合当这个角色）。

### 打包必踩的坑：npdm 头不能随便拿

`pack_nsp.py <nso> <模板 nsp> <输出>` 的模板**必须用能正常启动的那份**（我们一直用 `syo.nsp`，npdm 964 B）。
有一次顺手拿编译产物自带的 nsp 当模板，npdm 变成 1,096 B，结果卡上 `exefs.nsp` 被换掉后
**atmosphere 根本不拉起进程**：不开端口、不写日志、也不产生 crash report——最难查的那种「静默不启动」。
判据是 964 B 那份 npdm 里进程名是 `tseed-hF`，1,096 B 那份是 `tseed-sys`。

## 平台远程接入与任务执行（v30–v34，2026-12-22）

- 启动 5 s 后加载 `sdmc:/switch/agent/remote.conf`；`pollThread` 每 `poll_interval_s` 出站 `POST /api/devices/me/heartbeat`，上报 `idle` / `in_game`（pmdmnt 前台 TitleID）/ `installing`（任务执行中）、`storage_free`、`uptime_s`、`firmware=v30`、`capabilities=["install","remote"]`。
- `taskThread` 启动 8 s 后每 4 s 出站 `GET /api/devices/me/tasks`，取 `id` 与 `command`，连接本机 `127.0.0.1:8099` 执行并把回传（最多 16 KB）`POST /api/devices/me/tasks/{id}/report`（`done`/`failed`）。回写失败保留待回写状态重试，不重复执行设备动作；`REBOOT` / `PWR OFF` 应答后等待 1.2 s，留给任务线程完成回写。
- 支持的全部平台动作经同一 8099 命令通道：`PUSH`、`REBOOT`、`PWR`、`PWR OFF`、`APP LIST`、`APP DEL`、`LS`、`TREE`、`DEL`、`MKDIR`、`MV`、`SHOT`。
- `PUSH https://...` 走 `curlDownload`（libcurl + mbedtls）：支持 Range 续传，服务端返回 200 时自动从 0 重写；`g_dl_done/g_dl_total` 供 `PING` 的 `dl=` 与页面进度读取。PoC 仍关闭 TLS 证书校验。
- `PING` 返回 `PONG v34 ... hb=ok/err hbcode= tq=polls/ok rep= busy= last=<recent command>`（`firmware` 心跳字段同为 `v34`）。
- v31→v34 修复：adep 网关代理的下载响应为 `Transfer-Encoding: chunked`、没有 `Content-Length`，`dlCurlWriteCb` 现按需 `fsFileSetSize` 扩展文件（1 MiB 起步、倍增、单次上限 +64 MiB）后再以 ≤32 KiB 分块写入，失败时回缩到实际写入值，解决 `fsFileWrite 0x00307202 @0` 与 `ERR push dl http 200 rc=23`；Range 返回 416（本地 `push.nsp` 已完整）或 200 时自动从偏移 0 重下，失败/中断也回缩以保持续传偏移准确。
- v34 真机验收：331,480 B 的 2048 NSP 执行 `PUSH` 返回 `install rc=0 id=0x01179E9B38A60000`，`APP NAME` 返回 `2048 (nx.js)`；`/switch/agent/awake.flag` 补建后重启保留，已执行 `AWAKE ON`。
- 线程：新增 `taskThread`（独立静态栈 `g_stack_tasks`，与心跳线程各用独立 curl 句柄，安装阻塞心跳）。


## v35：心跳电量/充电上报与失败快速重试（2026-12-22 真机验证）

- `sendHeartbeat` 调 `psmGetBatteryChargePercentage` / `psmIsBatteryChargingEnabled`，payload 新增 `battery`（0-100 或 null）与 `charging`（bool/null），`firmware=v35`；`PING`/User-Agent 同步升到 v35。
- 心跳 CURL 超时收紧为 8 s / 连接 5 s；`pollThread` 发送失败后 3 s 重试（成功维持 `poll_interval_s` 默认 15 s），避免单次抖动叠加周期越过平台 45 s 离线 TTL。
- 真机部署（`tools/switch_ctl.py deploy`，517,501 B，sha1 `bb493e7eae8b8b5b2f60c78628c5a16dbed7b679`）重启后返回 `PONG v35`；平台设备接口显示 `firmware=v35`、`battery=100`、`charging=true`、`status=online`；远程 `power_info` 任务 #21 回传 done。
- 仍未解决：`awake.flag`/`AWAKE ON` 不能阻止息屏休眠断网（原因见 v27 段落更正）；长期保活方案待定。

## v36：SD 卡 / 相册文件上传下载（D1，2026-12-22，**未真机验收**）

- **传输线程**：新增 `transferThread`（独立栈 `g_stack_tr`），周期出站 `GET /api/devices/me/transfers` 领取本设备未终态任务；不再走 8099 `PULL` 命令回传大文件。协议与负载字段见 `docs/15` §3 v36 补充、`docs/05`「设备文件传输」。
- **upload（设备→平台）**：读本地文件按 256 KiB 分片 `POST /me/transfers/{id}/upload?offset=`（原始字节）；收到 409 偏移不连续时按平台回传期望偏移回退重试（上限 4 次）；完成后从本地文件重算 SHA-256 并 `report` 上报 `size/sha256`。
- **download（平台→设备）**：`GET /me/transfers/{id}/file`（复用 `httpDownload`，HTTPS + Range 续传）写到 `<target>.tsbtmp`；下载完成校验大小与 SHA-256，删旧目标后 `fsFsRenameFile` 原子替换；任一步失败回滚并删除临时文件，不在用户目录残留 `.tsbtmp`。
- **版本串**：心跳 `firmware`、四处 User-Agent、`PONG`、boot log 由 v35 升至 v36；`PING` 返回 `PONG v36 ...`。
- **构建产物（devkitPro 容器，未部署真机）**：`tseed-sys.nsp` 525,505 B，sha256 `0bb70217d15c6168cc9fc34d356f807b69c31e4048ca854e6918bc1af7ea671f`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh`（`SYS_VERSION=v36`）同步。
- **阻塞证据**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v36 未部署，上传/下载 I/O、小文件与 ≥100 MB 大文件 SHA-256 对账、取消/断网重试均未真机跑通。待设备在线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v36` 与心跳 `firmware=v36`，再跑传输闭环并把大小/哈希/耗时回填 `docs/12`/`docs/15`/`docs/17`。在此之前本版本不计入真机验收。

## v37：`APP EXIT` 退出状态收敛（D2，2026-12-22，**未真机验收**）

- **状态分类**：`APP EXIT` 回传首行 `APP EXIT status=<状态> rc=0x<错误码> pgl_init=… pgl_pid=… pgl_term=…`，随后一行 pmshell 明细 + `APP EXIT END`。状态枚举：
  - `no_foreground`：pgl 与 pmshell 都取不到前台 pid（桌面/无前台应用），未执行终止；
  - `exited`：至少一条路径 `terminate` 返回 0，进程已被终止（强杀，非干净退出）；
  - `failed`：取到 pid 但 `terminate` 返回非 0，`rc=` 带明确错误码（优先 pgl 错误码）。
- **已知行为（保留说明）**：`pglTerminateProcess` 为直接终止进程，系统可能弹「软件已关闭」错误框，需按 OK 后回桌面；`pmshell` 在 sysmodule 上下文通常取不到 application pid，不可用（真机结论见 `docs/15` §11.3 / §13.11）。
- **版本串**：心跳 `firmware`、四处 User-Agent、`PONG`、boot log 由 v36 升至 v37；`PING` 返回 `PONG v37 ...`。
- **构建产物（devkitPro 容器，未部署真机）**：`tseed-sys.nsp` 525,572 B，sha256 `cdaad6cc2eda6c3743bde5ae3935ae0663b9510186bed616b969bc85f7cbb316`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh`（`SYS_VERSION=v37`）同步。
- **阻塞证据**：本轮 Switch 息屏休眠，`10.0.99.229` 8099 TCP 超时、ICMP 2 包 100% 丢包，远程无法解锁；v37 未部署，`no_foreground / exited / failed` 三态与错误码、退出后回桌面链路均未真机跑通。待设备在线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v37` 与心跳 `firmware=v37`，再在前台游戏上执行退出并把状态/错误码回填 `docs/12`/`docs/15`/`docs/17`。在此之前本版本不计入真机验收。

## v38：TLS 校验可配置 + 空闲轮询退避（D5，2026-12-22，**未真机验收**）

- **TLS 证书校验**：七处出站 curl（心跳/任务回写/任务拉取/上传分片/上传回写/下载拉取/下载 NSP）统一走 `applyTlsOpts`。`remote.conf` 新增 `tls_verify=on|off|auto`（默认 `auto`）与 `ca_bundle_path`（默认 `/switch/agent/ca-bundle.crt`）；开启时 `VERIFYPEER=1 / VERIFYHOST=2` 并带 `CURLOPT_CAINFO`。`auto` 模式 SD 无 bundle 时回落不校验；设备 RTC 时间明显偏差会触发证书有效期校验失败。
- **空闲轮询退避**：任务线程基值 4 s / 上限 60 s，传输线程基值 5 s / 上限 60 s，空闲指数翻倍；有任务、待回写或心跳响应带 `wake:true`/`command` 时立即回基值。`PING` 末尾新增 `ti=<任务间隔 s> tri=<传输间隔 s> tls=on|off`。
- **保活 R&D（2026-12-22 二次评估固化，15 §13.23）**：sysmodule 上下文 `AppletType_None`、无 applet 会话，保活候选接口不可用；远程保活正在运行的游戏结构性不可行，前台 hbmenu 防休眠残余价值低、不立项；不保留假实现/假开关，真机探针复测项关闭（`docs/13` D21）。
- **版本串**：心跳 `firmware`、User-Agent、`PONG`、boot log 由 v37 升至 v38；`PING` 返回 `PONG v38 ...`。
- **构建产物（devkitPro 容器，未部署真机）**：`tseed-sys.nsp` 526,706 B，sha256 `a24c1433749e574e4832d6e6e441c7f66a27fd53abd91d0e1c390ccf1523f002`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh`（`SYS_VERSION=v38`）同步。
- **阻塞证据**：本轮 Switch 息屏休眠离线，`10.0.99.229` 8099 TCP 超时、ICMP 丢包；v38 未部署，正常请求通过/错误证书被拒、退避实跑间隔与请求量均未跑通。待设备在线后：`python3 tools/switch_ctl.py deploy device-agent/dist/tseed-sysmodule.nsp`，核对 `PONG v38` 与心跳 `firmware=v38`，回填 TLS 双向验证与退避观测到 `docs/12`/`docs/15`/`docs/17`（保活探针复测项已按 §13.23 关闭，不列入待真机清单）。在此之前本版本不计入真机验收。


## v39：平台→设备文件下载补设备鉴权头（D1，2026-12-22，**真机已部署验收**）

- **缺陷**：v38 真机实测平台→设备下载 transfer #2 失败 `下载失败: http 401 rc=0`——`trDownloadFile` 调用的 `httpDownload`/`curlDownload` 未携带 `X-Device-Token`，被平台 `/api/devices/me/transfers/{id}/file` 拒绝（设备上传分片/回写路径本来就带 token，仅该下载链接遗漏）。
- **修复**：`httpDownload`/`curlDownload` 新增 `const char* token` 参数：
  - HTTPS 分支 `curlDownload` 用 `curl_slist_append` 加 `X-Device-Token: <g_device_token>`，cleanup 前 `curl_slist_free_all`；
  - 明文 HTTP 分支 `httpDownload` 拼接 `X-Device-Token` 请求头；
  - `trDownloadFile` 传 `g_device_token`；`DL`/`PUSH` 等管理命令路径传 `NULL` 保持原行为。
- **版本串**：心跳 `firmware`、User-Agent、`PONG`、boot log 由 v38 升至 v39；`PING` 返回 `PONG v39 ...`。
- **构建产物（devkitPro 容器）**：`tseed-sys.nsp` 527,209 B，sha256 `5df27b74cb0cb7f336f1e2a97f95602f7c5caead83f8670b6bac891cbe2efaef`；bridge nro v2 221,184 B，sha256 `5582bfb90a31b0441a83000bcf3a41a6ef5de2614e893c0383ccf0b23c915216`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh`（`SYS_VERSION=v39`）同步。
- **真机验收（2026-12-22 解锁窗口）**：`tools/switch_ctl.py deploy` 推送 527,209 B，安装校验 OK，重启回 `PONG v39`（`tls=on`）；平台→设备下载 transfer #5（4113 B，`/switch/agent/v39_down.bin`）`done` `ok 4113 B`，拉回设备文件 sha256 `6c0d947ac2eb8a8ddbf65706511e772c8a72cfe2b0430f6b0396686e25eb51b0` 与 staging 一致；重试的历史 install 任务经 v39 下载 2048 NSP 331,480 B 成功（`PING dl=331480/331480`）。


## v40：SD 挂载/空间检测透出 + 写盘前置失败 + FS 会话泄漏修复（D23，2026-12-22，**真机已部署验收**）

- **背景**：D23 现象——100 MiB 平台→设备下载完成（设备端大小/SHA-256 校验通过并改名）后，8099 `LS`/`GET` 连续回 `ERR open 0x0000d401`；重启后 `PONG ... sd=0` 并离线。`0xd401` 按 libnx 结果码解码为 module=1（Kernel）、description=106（`KernelError_InvalidMemoryState`）。
- **代码缺陷（本轮审阅定位）**：`cmdCopy`、`PUT`、`DEL`、`MKDIR`、`MV` 五条 8099 命令在 `fsOpenSdCardFileSystem` 成功后**未配对 `fsFsClose`**，FS 会话逐条泄漏（`__nx_fs_num_sessions = 8`）；会话池耗尽后后续 FS 打开落到内核错误。`trDownloadFile` 自身各路径关闭齐全（此前审阅结论成立），但上述兄弟命令存在泄漏。本轮五条路径全部补齐 `fsFsClose`。
- **SD 状态检测**：新增 `sdRefreshStatus()` 探测挂载状态与总/剩余空间（`fsFsGetTotalSpace`/`fsFsGetFreeSpace`），全局缓存 `g_sd_mounted/g_sd_total/g_sd_free`；`PING` 在 `sd=` 后新增 `sdfree=`、`sdtotal=` 字段；心跳 JSON 新增 `sd`、`sd_free`、`sd_total`（`storage_free` 保留兼容）。
- **写盘前置失败**：`httpDownload`/`curlDownload`/`trDownloadFile`/`trUploadFile` 进入写盘路径前先过 `sdReadyForWrite(need, msg, msgl)`——未挂载回 `sd not mounted 0x…`，剩余空间不足回 `sd free <need> <need>`，不再把问题落成笼统的 `ERR open 0x…`；所有失败路径句柄照旧释放。
- **版本串**：心跳 `firmware`、User-Agent、`PONG`、boot log 由 v39 升至 v40；`PING` 返回 `PONG v40 ...`。
- **构建产物（devkitPro 容器，真机已部署）**：`tseed-sys.nsp` 527,680 B，sha256 `3bc0eba49b76aa1392c91dc68fb02acc05ea7f81c96b7fec948c989a7b155aab`；bridge nro v2 221,184 B；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh`（`SYS_VERSION=v40`）同步。
- **真机验收（2026-12-22 解锁窗口）**：`tools/switch_ctl.py deploy` 推送 527,680 B，三次校验 OK，重启后 `PONG v40 sd=1 sdfree=35,814,309,888 sdtotal=996,512,038,912 tls=on`；100 MiB `bigdown.bin` 拉回 104,857,600 B，sha256 `7264223ed5715d75a4c68cdefcaa9cba076581db6e1099eea16fc568e2d45cdb` 与 staged 一致；64 KiB 小文件 PUT/GET/DEL 回归 MATCH；5/5 `LS` 无 `0xd401`。证据回填 `docs/13` D23、`docs/15` §13.19、`docs/17` §D。


## 2026-12-23 事故备注（D32，v42 暂缓部署）

- v42（`e4abfe3`，527,540 B / sha256 `b75bcf51…b4c40`）修复 `tseed_send` 仅在 `c < 0` 捕获任务回包、缓冲 8192 B；该构建在真机部署后因只读任务 `TREE /switch 4` 触发蓝屏 `2168-0002 (0x4a8)`（Program `010000000000bda2`）。
- 根因是既有 `treeWalk()`（v27 引入）在递归栈帧内分配 `char subs[32][FS_MAX_PATH]`（~24 KiB/帧），叠加 `taskThread` 的 `STACK_POLL=0x10000`（64 KiB），depth 4 递归栈溢出；不是 v42 捕获改动新增。
- 处置：v42 已回滚，当前稳定版本回到 **v41**（527,412 B / sha256 `98d2c259…3e5c`）；`dist`/manifest/打包脚本已回退 v41，v42 产物仅作事故留存（`tseed-sys-v42-crash.nsp`，gitignore）。后续 v43 需先把 `treeWalk` 大数组移出栈/改为迭代并补深目录测试，重新构建并真机验证后才能部署。

## v41：长任务进程内调度 + 下载瞬时错误自动重试/Range 续传（D27，2026-12-22，**真机已部署验收**）

- **背景/根因**：D27 实证——设备网络掉线时 loopback 命令通道（`localExec` → 本机 8099）被协议栈复位，recv 读到 0 字节即回 `ERR no response`，而 worker 线程仍在后台下载，任务被提前置 failed；`curlDownload` 遇 `rc=56`（206 中途断流）直接失败退出，无重试/续传；平台任务行 `updated_at` 不随进度刷新，超时清理存在误杀风险。
- **长任务进程内调度**：`taskThread` 不再经 loopback 8099 发命令；新增命令回包内存缓冲（`dispSend` 收集），长任务下载/安装期间命令通道抖动不再误报 `ERR no response`，任务线程等真实命令结果再回写。心跳/PING 仍分线程，未回归。
- **下载重试 + 断点续传**：`curlDownload`/`httpDownload` 对 curl 码 7/18/28/35/52/56、HTTP 429/5xx 自动重试，指数退避 2/4/8/15/30 s、最多 6 次；每轮以实际落盘字节数发 Range（预分配全尺寸文件不用文件大小当断点）；服务端忽略 Range 回 200 则清空从头重下；重试耗尽才回原有 `http code rc=xx`；失败/断流保留部分文件、不覆盖已有完整文件；安装只在下载完整（大小匹配）后执行。
- **版本串**：心跳 `firmware`、User-Agent、`PONG`、boot log 由 v40 升至 v41；`PING` 返回 `PONG v41 ...`；`tools/package_device_assets.sh` `SYS_VERSION=v41`。
- **构建产物（devkitPro 容器，真机已部署）**：`tseed-sys.nsp` 527,412 B，sha256 `98d2c2598c6dd31f627d4fdf5966d022683f3fe122626e9a6263dfb5427e3e5c`；`device-agent/dist/`、`SHA256SUMS.txt`、`manifest.json` 由 `tools/package_device_assets.sh` 同步。
- **真机验收（2026-12-22，本机 Range 服务 `192.168.2.1:8899`）**：427,721,486 B 本地主包 NSP，传到 16%/70.7 MB 人为中断 10 s 后恢复；设备日志 `dl: done 72111376/427721486 state=3 attempt=0` → 重试 attempt 1–3 连接被拒 → `dl: status=206 clen=355610110 total=427721486`（断点续传）→ `dl: done 355610110/355610110 state=2 attempt=4`；`install: nsp size=427721486 files=7` → `esImportTicket rc=0x00000000 ok` → `push: install rc=0 id=0x010081A00EE62000 v0 type=0x80 contents=3`。另 59.0 MB vivitter 补丁 NSP `install rc=0 id=0x01007EE01D93A800 v65536 type=0x81 contents=4`。断点 `push.nsp` 154,613,840 B 全程保留。证据回填 `docs/13` D27、`docs/15` §13.27、`docs/17` B5/B6。
- **遗留显示口径**：续传期间 PING `dl=done/total` 分母取 206 分段长度（展示可 >100%），纯显示、不影响完整性判断，后续窗口修正。


## v43：D32 修复——`treeWalk()` 子路径缓冲移出递归栈（2026-12-23，**本地构建/测试完成，待用户授权部署**）

- **背景（D32 事故）**：v42 部署后只读任务 `TREE /switch 4` 触发蓝屏 `2168-0002 (0x4a8)`，Program `010000000000bda2`；根因不是 v42 捕获改动，而是 v27 起 `treeWalk()` 在递归栈帧内分配 `char subs[32][FS_MAX_PATH]`（libnx `FS_MAX_PATH=0x301=769`，约 24 KiB/帧），`taskThread` 栈仅 `STACK_POLL=0x10000`（64 KiB），depth 4 递归超过栈上限。
- **v43 修改（`source/main.c`）**：
  - `treeWalk()` 将 `subs` 改为按层堆分配 `malloc(TREE_MAX_CHILDREN * sizeof(*subs))`，返回前 `free(subs)`，不再占用递归栈；每层最多下钻 32 个子目录。
  - 新增 `TREE_MAX_DEPTH=4`、`TREE_MAX_CHILDREN=32`；`cmdTree` 和 `treeWalk` 双重 clamp 深度（`depth > 4` 强制为 4），避免直接控制台传入超大 depth。
  - 子路径拼接前显式校验 `plen + 1 + elen < FS_MAX_PATH`（`%767s` 与 769 B 实际上限一致），避免截断/越界；`snprintf(line, 600)` 按 `sizeof(line)-1` 截断后再 `dispSend`；根目录打开失败打印 `TREE rc=...`。
  - 保留 v42 的 `tseed_send` 仅在 `c < 0 && g_disp_capture` 捕获任务回包修复；版本串升 **v43**（PONG / firmware / User-Agent / boot log）。
- **本地验证**：
  - `python3 tools/test_sysmodule_treewalk.py`：宿主机 C 测试原样抽取 `treeWalk`，构造 40 个同级目录（截断到 32）、4 层嵌套、765 字符超长目录名、深度 99 clamp；结果 `rc=0 lines=929`、无越界/越深通过。
  - `cd service && .venv/bin/python -m pytest -q tests/test_sysmodule_v43_static.py`：2 passed（栈安全/边界/版本串）。
  - 容器构建 `bash device-agent/tools/build_in_docker.sh sysmodule` 成功无编译 warning；产物保留为 `device-agent/sysmodule/tseed-sys-v43.nsp`：**527,990 B**，sha256 `00fda357d2fd4558771be17929ea3ffcec23029e5fb2627926023e8cda714208`。
- **已部署与真机验证（2026-12-23）**：经用户授权，r70/rev 159 部署后资产为 v43（`device-agent/dist`/manifest/平台 `/api/device-assets` 均 v43）；设备执行一次 `tools/switch_ctl.py deploy device-agent/sysmodule/tseed-sys-v43.nsp` 后重启，核验 `PONG v43 sd=1 tls=on boot=3919`、心跳 `firmware=v43`。直接 `TREE /switch 4` 0.57s/74 行成功无蓝屏；平台任务 #48 运行期间 84 次并发 PING 全为单行 `PONG v43` 无污染，#48 done/result_code=0/result_msg 含 `TREE END lines=73` 无 PONG；#49/#50 终态与设备 rc 一致，#47 未复活。回滚产物保留 `device-agent/sysmodule/tseed-sys-v41.nsp`（527,412 B / `98d2c259…3e5c`；若需回滚，覆盖 SD `/atmosphere/contents/010000000000bda2/exefs.nsp` 后重启）。

## v44：安全 `RMDIR` + 崩溃防护配套（E3，2026-12-23，**已部署 r75/rev 169；D39 回滚演练复核完成**）

- **新增命令 `RMDIR <path>`**：仅允许删除 `/switch/agent/` 下空目录（可清理探针残留 `/switch/agent/tsb_v43_probe`）。先 `fsFsGetEntryType` 判类型（文件回 `RMDIR ERR notdir`），再枚举条目确认非空（非空回 `RMDIR ERR nonempty`），最后 `fsFsDeleteDirectory`；**不递归删除**。拒绝 `/`、`/switch`、agent 根、系统路径、`..`/`.` 穿越、反斜杠、空段、超长路径，分别回 `RMDIR ERR path_scope / path_escape / path_empty / path_long`；成功 `RMDIR rc=0x00000000`。
- **版本串**：`PONG`、心跳 `firmware`、User-Agent、boot log 由 v43 升至 v44；D31 回包捕获校验、D32 `treeWalk` 栈问题静态确认不回归。
- **本产物（线上 `/api/device-assets` v44）**：`device-agent/sysmodule/tseed-sys-v44.nsp` **528,843 B**，sha256 `e8620665ce8176d65db8f6f572d11e8e8002bc21831dc82c4fcc391732bcfd6f`；npdm 与 v43 基线一致（964 B，sha256 `0174fb65…a781e`）。回滚产物：v43 `tseed-sys-v43.nsp`（527,990 B / `00fda357…4208`，首选）、v41 `tseed-sys-v41.nsp`（527,412 B / `98d2c259…3e5c`，兜底）；哈希清单 `backups/artifact-manifest.json`。
- **测试**：宿主机 C 边界测试 `tools/test_sysmodule_rmdir.py`（空目录删除 / 非空 / 文件 / 越界 / `..` / `.` / 超长 / 缺参）通过；静态回归 `service/tests/test_sysmodule_v44_static.py` 通过；崩溃上报平台单测 `service/tests/test_crash_reports.py` 通过；服务全量 `pytest 395 passed`。

## v45：本 PID 崩溃转储主动上报（D41，2026-12-23，**build#4 已上机闭环**）

- **实现（`source/main.c`）**：复用既有心跳/设备 token 出站通道，待上报现场以心跳可选 `crash` 对象附带（`{"source":"sysmodule_dump","text":"…"}`）；扫描范围限定本 PID `010000000000bda2` `/atmosphere/crash_reports/`，文件名大小写不敏感匹配自己的转储，其他 TitleID 不读；读头部 ≤16KiB，`crashSignature()` 识别 `2168-0002`/`0x4a8`/`abort`/`panic`/`fatal`/`crash`，无信号不附带（避免误报刷屏）；SD 标记 `/switch/agent/crash_reported.mark` 去重，心跳 200 后写标记并清待上报，网络失败保留待上报下轮重试；待上报缓冲静态全局、转义缓冲走堆，不在栈上放大数组；心跳 body/esc 堆缓冲在送达后释放。
- **版本串**：`PONG v45`、心跳 `firmware=v45`、User-Agent `tseed-sys/v45`、boot log `tseed-sys v45 boot` 同步。
- **测试/构建**：宿主 C 边界 `tools/test_sysmodule_crash.py`（签名命中/普通日志/空文本、本 PID 文件名大小写匹配/其他 PID/空名、mark 清单匹配 CRLF/空白/空清单、追加空清单/已存在/双名）通过；静态 v45 断言 + 埋点存在性/缓冲不进栈检查通过；服务全量 `pytest` **437 passed**；容器 `build_in_docker.sh sysmodule` 构建成功，版本串核对无 v44 功能串残留。
- **真机（2026-12-23 18:25:39 CST，build#4 上机重启）**：18:24:55 UTC 备份基线 build#3（530,519 B / `60c706a2…b5c1c`），单次 `deploy tseed-sys-v45.nsp --want v45` 上传/暂存/安装/备份/切换/切换校验全 OK，`REBOOTING` 后回包 `PONG v45 sd=1 tls=on`、`hbcode=200`、boot `3567→5760`、心跳 `firmware=v45`、`sd_mounted=1`；`crash_reported.mark` **131 B 非 0**，含全部 4 份本 PID 转储名；`sys25.log` 16,171 行、v45 boot 标记 4 条，无 mark open/write/flush 错误，writer `wrc=0x00000000`。
- **产物/留债**：build#4 **530,805 B** / sha256 `3d722d5e6b884aba276678dbdccf725b8190098767a0b00153c50cc6dc195916`；平台 r88 `notify` 对 `device_crash` 窗口内重复项不再插 `device_events` deduped 行（首次 sent、窗口过后可重发；其他事件类型语义不变）。生产只读复核：基线 263 行（7 sent + 256 deduped）→ 稳态 280 行（11 sent + 269 deduped），4 份转储各 1 条 sent，10:26:32 后 7 分钟无新增，0 条 parse_failed；历史 269 条 deduped 为修复前累积保留未清理。v44/v43/v41 与 build#3 回滚产物保留。

## v46：`remote.conf` 热重载（D49 设备侧收口，2026-12-23，**r89 真机闭环**）

- **实现（`source/main.c`）**：配置抽为 `RemoteConf` 暂存/生效两段；`confParseText` 纯函数先填暂存结构，`platform_url` + `token` 均完整有效才在 `g_conf_mtx` 锁内整体切换到 `g_conf`；解析/读取失败、SD 未挂载/flap 一律保留旧配置不崩。`pollThread` 5s 切片周期检测 `remote.conf`：先比 size + mtime（`fsFsGetFileTimeStampRaw`），变化再读内容算 sha256 比对；心跳/任务/传输收到 401 置 `g_conf_reload_req`，下一轮强制重读。读取线程发请求前锁内快照到本地，不在锁内发 HTTP；任务/传输线程配置未就绪挂起等待，后补配置可被热重载捡到。
- **版本串**：`PONG v46`、心跳 `firmware=v46`、User-Agent `tseed-sys/v46`、boot log `tseed-sys v46 boot` 同步。
- **测试/构建**：新增宿主 C `tools/test_sysmodule_remoteconf.py`（解析完整/缺项/裁剪/TLS/轮询钳制 5–300/保留旧值边界，纯函数抽取）；静态 `service/tests/test_sysmodule_v44_static.py` 升 v46 断言 + 热重载埋点/快照/401 标记计数；服务全量 `pytest` **438 passed**、ruff/前端 build/readonly e2e 全过，宿主 C 四测（crash/rmdir/treewalk/remoteconf）PASS；容器 `build_in_docker.sh sysmodule` 干净重建无 warning。
- **真机（2026-12-23 r89）**：基线 v45 build#4（530,805 B / `3d722d5e…195916`）在线；单次 `deploy tseed-sys-v46.nsp --want v46` 上传/校验/备份/切换全 OK，伴随一次 sysmodule REBOOT，回包 `PONG v46 sd=1 tls=on hbcode=200`、boot `5760→489e`、`firmware=v46`、`sd_mounted=1`。受控 rotate：旧 token 401/新 token 200，PUT 新 `remote.conf` 后约 5s 内日志 `remote: conf reloaded`，心跳回 `hbcode=200`，**boot `489e` 未变、`up_s` 单调前进（免重启）**；revert 恢复旧 token 200/被换下 401，备份配置逐字写回（294 B / sha1 `b39ba9ef…c317`）后再次 `conf reloaded`、`hbcode=200`，boot 仍 `489e` 未变；最终身份回到原始 provisioned token。
- **产物**：v46 **531,801 B** / sha256 `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087`（sha1 `9631ffa90f078c93c35f58b1f0ad92bc3651f92e`）；zip `tseed-sdcard-v46.zip` 510,012 B / `3fc558c3…78657`。回滚保留：build#4 v45 `3d722d5e…195916`、build#3 `60c706a2…b5c1c`、v44 `e8620665…bcfd6f`、v43 `00fda357…4208`、v41 `98d2c259…3e5c`。重启记账：v46 部署 1 次 REBOOT，热重载两方向 0 次重启；v45 累计 4 次不变。

## v47：`APP LIST` 回包缓冲扩容（D51，2026-12-24，**r92 上线、已真机上机，closed**）

- **缺陷**：任务 #56 `APP LIST` 回包 `len=8191`、字母序止于 `010060f0…`，2048 测试 homebrew（`01179e9b38a60000`）未落入库快照（`APP NAME` 单查能命中）。三级截断链：① `g_disp_sink[8192]` 捕获缓冲（主截断点）；② `g_task_resp[16384]` 任务结果缓冲；③ 平台 `_MAX_RESULT_MSG=12000` 落库上限。真机全量列表直连探测 698 条 / 26,841 B，平均 ≈38.5 B/行；协议与回包行格式无缺陷，旧 `APP LIST` 调用保持兼容。
- **实现（`source/main.c`）**：`g_disp_sink` / `g_task_resp` 各扩到 64 KiB（`DISP_SINK_CAP` / `TASK_RESP_CAP` 静态全局 BSS，**不在线程栈上放大数组**）；捕获仍只认 `c<0 && g_disp_capture`，并发 `PONG`/普通 8099 查询不混入任务回包。64 KiB 相对 26.8 KiB 留约 2.4× 余量。平台侧 `_MAX_RESULT_MSG` 12000→65536。
- **版本串**：`PONG v47`、心跳 `firmware=v47`（3 处）、User-Agent `tseed-sys/v47`（7 处）、boot log `tseed-sys v47 boot`。
- **测试/构建**：新增宿主 C `tools/test_sysmodule_v47_sink.py`（抽取 `tseed_send`：捕获关闭走 socket、开启追加 NUL 收尾、超 64 KiB 钳到 `cap-1` 末字节 NUL、`c>=0` 隔离污染）；服务端 +4 例（大列表全量解析排序/污染排除/旧格式兼容/>12 KiB 完整落库）；静态断言升 v47 + 缓冲容量/BSS 全局/`c<0` 守卫。门禁 pytest **473 passed**、ruff/前端 build/readonly e2e 全过，宿主 C 五测 PASS；容器 `build_in_docker.sh sysmodule` 干净重建无 warning。
- **产物**：v47 **531,673 B** / sha256 `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461`（sha1 `0a50cb485273696765557e994d973e32b6ccafc9`）；zip `tseed-sdcard-v47.zip` 509,874 B / `52b24a6199f877fcf78c4290e6832fe85b7a3cad7c6c2ab96c7e25ca712c917e`。BSS 4,926,184 B（含 4 MiB 内部堆），本轮净增 ≈106 KiB，NSP 体积不随 BSS 增长。
- **状态（closed，真机闭环）**：授权重启窗口单次 `deploy tseed-sys-v47.nsp --want v47`（531,673 B / sha1 `0a50cb48…`）安装/校验/备份/切换全 OK，REBOOT 后 `PONG v47 sd=1 tls=on hbcode=200 boot=4cdd up_s=19`；后续只读 ping `PONG v47 sd=1 tls=on hbcode=200 boot=4cdd up_s=45 dl=0/0 fg=0 busy=0`。raw `APP LIST`（8099 直连，未走平台任务）**26,841 B / 703 行**、`count=698 sd_rc=0x00000000 nand_rc=0x00000000`，以 `# nand wr=2 tot=2`/`OK`/`END` 结束，`01179e9b38a60000` 命中、无 8191 截断、无 PONG/其他任务污染。本轮有效重启 **+1**，累计有效重启 **8 次**。残留边界：raw 直连绕过 `c<0` 任务捕获缓冲，平台任务端到端（捕获→入库→快照）由服务端单测 + 宿主 C 边界测试覆盖，下一次真实任务顺带观察。v46 回滚包留档 `backups/10-0-99-229-v46-64fdd50eadbb0.nsp`（531,801 B / `64fdd50e…36087`）。

## v48：任务通道长轮询 + 任务/心跳解耦（H1，2026-12-24，**r102 上线、已真机上机**）

- **根因**：旧任务线程空闲退避 base 4s / cap 60s 指数翻倍到 60s，`poll_interval_s` 只控心跳，派发后最坏要等一个退避周期才拾取；叠加平台短轮询，LS→GET 两跳局域网 18–24s。
- **实现（`source/main.c`）**：任务轮询与心跳解耦（心跳仍走 `poll_interval_s` 默认 15s，钳 5–300s）；任务请求 `GET /api/devices/me/tasks?wait=18`（`TASK_LONGPOLL_WAIT=18u`），curl 总超时 12s→25s；空闲退避 `TASK_POLL_BASE 4u→2u`、`TASK_POLL_CAP 60u→10u`；新增纯函数 `taskNextInterval(busy, activity, prev)`：忙时返回 0（回包后立即连拉）、有待重试回写回基值、空闲翻倍封顶。平台侧长轮询：有任务立即返回、无任务挂起到派发唤醒或超时、上限 25s、旧客户端不带 `wait` 立即返回兼容（见 `service/app/devices.py`、`docs/15`）。
- **版本串**：`PONG v48`、心跳 `firmware=v48`（3 处）、User-Agent `tseed-sys/v48`、boot log `tseed-sys v48 boot`；TLS、`remote.conf` 热重载、崩溃上报既有能力不变。
- **测试/构建**：宿主 C `tools/test_sysmodule_v48_backoff.py`（抽取 `taskNextInterval` 编译运行：busy=0 / activity=base / 空闲翻倍封顶，常量 2/10/18 交叉核对源码宏）；平台 8 例长轮询单测；静态断言升 v48；既有宿主 C 五测 PASS。门禁 pytest **580 passed**、ruff/前端 build/readonly e2e 全过；容器 `build_in_docker.sh sysmodule` 干净重建无 warning。
- **产物**：v48 **531,704 B** / sha256 `f84f3e93e1b61e1227bbd7ea407e2d399e83bf0409f2a10937fa5b81fc340dfe`（sha1 `9791c288b30751193cab7154f9b3acf1770422e8`）；bridge v2 221,184 B / `5582bfb9…216`；zip `tseed-sdcard-v48.zip` 509,995 B / `c50d811b…a2e9`（zip 含打包时间戳，哈希非确定）。
- **状态（真机闭环）**：单次 `deploy tseed-sys-v48.nsp --want v48` 上传/校验/备份/切换全 OK，伴随一次 sysmodule REBOOT；回包 `PONG v48 sd=1 tls=on hbcode=200 boot=6c5d`；局域网 dev 链路 APP LIST 端到端 5.10s→1.02s（26,840 B/703 行/698 条，无 PONG 污染）。本轮有效重启 **+1**，累计 **9 次**。v47 回滚包 `backups/10-0-99-229-v47-a35dd84ad3cb.nsp`（531,673 B / `a35dd84ad3cb…c74c9a5`），回滚 `python3 tools/switch_ctl.py rollback v47 --want v47`。G1/G3 残余耗时受 H2 枚举预算、H3 冷启动与部署后链路 flap 混杂，留待后续任务。


### E3 遗留债收口（2026-12-23，D39/D40/D41）

- **D39 失败/回滚真机演练（2 次重启）**：失败注入不重启——`preflight --expect v43` 基线不符 rc=1 无写入；不可达主机 `deploy` 备份阶段中止，审计 `backup failed`+`deploy aborted reason=backup_failed`，exefs 未破坏、坏候选未上机。`rollback v43 --want v43`（重启 #1，07:35:30 CST）→ `PONG v43 sd=1 tls=on`，exefs `00fda357…4208`；`deploy tseed-sys-v44.nsp --want v44`（重启 #2，07:40:56 CST）→ `PONG v44 sd=1 tls=on`，exefs `e8620665…bcfd6f`，心跳 `hbcode=200`。未关机、未二次重试重启。
- **D40 崩溃路径联调（本地受控闭环）**：真机只读核对 `sys25.log` 12,948 行/765,852 B、`/atmosphere/crash_reports/` 本 PID `010000000000bda2` 四个转储可读；夹具经 `/api/devices/me/crash`（本地 TestClient 临时 DB）落 `device_crash` critical（`2168-0002`/`0x4a8`/PID/摘要）进 metrics 时间线，无信号文本 `no_signal` 隔离、心跳 200 不阻塞；去重由单测覆盖（重复 `deduped`、仅 1 `sent`）。生产 `device_crash` 行待有管理员会话时复核。
- **D41 设备端主动崩溃上报（done，build#4 已上机闭环）**：v45 复用心跳通道扫描本 PID 转储、头部 ≤16KiB、签名识别、SD 标记清单去重、失败下轮重试、不阻塞主循环；宿主/静态测试 + 服务 437 passed。build#4 修复标记 0 字节/单名覆盖：先 `SetSize(清单长度)` 再 Write/Flush 并记录返回码，清单按行匹配追加；平台 r88 窗口内重复崩溃不落 deduped 行。详见 `docs/13` §16 D41 与上节 v45。
