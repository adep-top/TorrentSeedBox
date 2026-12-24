# TorrentSeedBox 设备端 Agent

Switch 上跑的无 UI 安装器：把下发的 NSP 装进系统，出现在主页。

> 第一次部署使用先看 [**GUIDE.md**](GUIDE.md)（小白上手指南）；本文与 `sysmodule/`、`console/`、
> `bridge/` 的 README 偏实现、协议与踩坑记录。

## 为什么基于 TorrentShopNX

安装链路上真正难的部分（placeholder → 写数据 → `ncmContentStorageRegister` →
写并提交 content meta → `nsPushApplicationRecord`）在
[TorrentShopNX](https://github.com/Langegen/TorrentShopNX) 里已经跑通并适配过本固件。
这里只复用它的安装核心，不链接 borealis UI，改成可被远程驱动的 headless 形态。

复用的编译单元（见 `Makefile` 的 `TSNX_CPP`）：

- `installer/hybrid_nsp_installer.*` — 双线程流水线（采集 → 环形缓冲 → 写入 → 收尾注册）
- `installer/ncm_installer.*` — placeholder / register / meta db
- `installer/cnmt_parser.*`、`nsp_header.*`、`xci_header.*`、`ncz_parser.*`
- `installer/ticket_installer.*`（票据 → ES）、`ns_ext.*`（ns 应用记录）
- `datasource/file_data_source.*`（本地文件源；HTTP 源是下一步）
- `buffer/ring_buffer.*`、`utils/log.*`、`utils/nacp_text.*`、`engine/engine_log.c`

上游 `hybrid_nsp_installer.cpp` 直接 `#include <borealis.hpp>`。我们的改造写在
`tools/patch_tsnx.py`，只有两处：摘掉 UI 头、把 ModKit 提示弹窗换成一行日志。
其余源码原样编译，方便跟上游同步（`git pull` 后重跑 make 即可）。

## 构建

需要 devkitPro（devkitA64 + libnx），并准备好 TorrentShopNX 源码：

```bash
# 上游源码树放在与本仓库同级的 works/ 目录（对齐 build_in_docker.sh 的 TSNX_ROOT 默认值）
#   本仓库：<works>/TorrentSeedBox/device-agent
#   上游：  <works>/TorrentShopNX/
git clone https://github.com/Langegen/TorrentShopNX ../works/TorrentShopNX
export DEVKITPRO=/opt/devkitpro
make TSNX_ROOT=/path/to/TorrentShopNX
```

产物 `tseed-agent.nro`。除 TorrentShopNX 源码外还要两样（随上游仓库就位，非 submodule，无需单独初始化）：

- 它的 `include/`（`switch_posix_compat.h`）
- `_external/borealis/library/include`（只为了 `nlohmann/json.hpp`，编译期头文件，不链接 borealis）

`source/tsnx_stubs.cpp` 补了上游放在 `main.cpp` / `switch_utils.cpp` 里的几个符号
（`g_appExiting`、`g_switch_service_mutex`、`backgroundBoostBegin/End`、`getConsoleSdkVersion`）。
其中 boost 顺带做"安装期间禁自动休眠"，长任务不会中途被系统挂起。

## 运行

1. 把 `.nsp` 放进 `sdmc:/switch/agent/`（有多个时用配置指定）
2. 相册 → hbmenu/sphaira → `switch/agent/tseed-agent.nro`
3. 结果看 `sdmc:/switch/agent/result.txt` 与 `log.txt`

配置 `sdmc:/switch/agent/config.ini`：

```ini
nsp=sdmc:/switch/agent/test.nsp   ; 留空则自动用该目录下第一个 .nsp
storage=sd                        ; sd | nand
```

## 已知限制

- 只支持文件源；HTTP 下载后安装（`RemoteDataSource` + switch-curl）已落地；边下边流式解压安装未实现（口径见 15 §14.10，阶段 B/C）。
- 退出用 `_exit(0)` + 系统默认 exit-to-home，不经 hbmenu 回收链。
- `result.txt` 只有结论，过程在 `log.txt`。

## 常驻 sysmodule 与远程协议（E3）

常驻 sysmodule 在 `sysmodule/`（TCP 8099 命令通道 + UDP 9999 日志回传），协议口径与版本历史见 `sysmodule/README.md`。截至 E3（2026-12-23）：

- **v49（2026-12-25，L1 真实拾取锚点，已真机上机）**：任务线程解析到 `command` 后、执行 `runTaskLocal` **之前**抓取设备 epoch 秒作 `picked_at`，并算出 `poll_gap`（上次取任务回包→本次取走秒数，首次为 -1 不带）；任务回包体新增顶层可选键 `picked_at` / `poll_gap` / `device_now`（回包发出时刻），**仅在值有效时追加**，无锚点回包体与 v48 逐字节一致（旧平台零感知，`tools/test_sysmodule_v49_report_anchor.py` 覆盖）；平台用 `device_now` 折算设备 RTC 与服务器时基偏差后落库（真机实测 Switch RTC 快约 16s），越界/偏差 >1h 整条丢弃；PONG 末尾追加 `pa=%lld pg=%lld` 便于核对。v49 产物 532,313 B / sha256 `6bfdd0d66c7fc89c4542e85015cf5838ca5a586bc50fea5fe8bc9f62b84d38e3`；真机两次 deploy（首版缺 `device_now`，`PONG v49 sd=1 tls=on hbcode=200 boot=531c`→修复版 `boot=486a`），累计有效重启 11 次；dev 链路真实纯拾取延迟 real p50 0.0s / max 1.0s。回滚保留 v48 `f84f3e93…340dfe`。
- **v48（2026-12-24，H1 任务通道长轮询 + 任务/心跳解耦，已真机上机）**：任务轮询与心跳解耦（心跳仍走 `poll_interval_s` 默认 15s）；任务请求带 `?wait=18` 走平台长轮询，空闲退避收紧 base 2s / cap 10s，忙时回包后立即连拉；任务 curl 总超时 25s；版本串升 v48。v48 产物 531,704 B / sha256 `f84f3e93e1b61e1227bbd7ea407e2d399e83bf0409f2a10937fa5b81fc340dfe`（sha1 `9791c288b30751193cab7154f9b3acf1770422e8`）；bridge v2 221,184 B / `5582bfb9…216`；zip `tseed-sdcard-v48.zip` 509,995 B / `c50d811b…a2e9`。真机：`deploy tseed-sys-v48.nsp --want v48` 一次重启上机，`PONG v48 sd=1 tls=on hbcode=200 boot=6c5d`；局域网 dev 链路 APP LIST 端到端 5.10s→1.02s；累计有效重启 9 次。v47 回滚包留档 `a35dd84ad3cb…c74c9a5`，回滚 `python3 tools/switch_ctl.py rollback v47 --want v47`。
- **v47（2026-12-24，修复 `APP LIST` 回包截断 D51，closed；已真机上机）**：设备捕获缓冲 `g_disp_sink`/任务缓冲 `g_task_resp` 各扩到 64 KiB（静态 BSS、不占线程栈；捕获仍只认 `c<0`，隔离并发 PONG/查询），平台落库上限 12000→65536；版本串升 v47。v47 产物 531,673 B / sha256 `a35dd84ad3cbcfc73c52a557e2f92b2760b425912f85178998ce3aee0b2f8461`（sha1 `0a50cb485273696765557e994d973e32b6ccafc9`）。真机：`deploy tseed-sys-v47.nsp --want v47` 一次重启上机，`PONG v47 sd=1 tls=on hbcode=200 boot=4cdd`；raw `APP LIST` 26,841 B/703 行、`count=698`、`01179e9b38a60000` 命中、无截断/污染；累计有效重启 8 次。v46 回滚包留档 `64fdd50e…36087`。
- 线上当前 **v49**；历史 v47（2026-12-24 r92，`PONG v47 … hbcode=200`，`boot=4cdd`）为回滚保留版本。v46（2026-12-23 r89 一次 sysmodule REBOOT 部署；`PONG v46 sd=1 tls=on`，`hbcode=200`，`boot=489e`）为回滚保留版本。v46 `remote.conf` 热重载：`pollThread` 5s 切片按 size/mtime/sha256 检测配置变更，401 强制重读，解析完整有效才锁内原子切换，失败/SD flap 保留旧配置；真机 rotate/revert 免重启热重载（boot 不变、up_s 单调）。v45 复用心跳通道做本 PID 崩溃转储主动上报（头部 ≤16KiB、SD 标记清单去重、失败下轮重试、不阻塞主循环）；v44 安全 `RMDIR <path>`（仅 `/switch/agent/` 下空目录，越界/文件/非空拒绝，不递归）。回滚产物保留：v47 `a35dd84ad3cb…c74c9a5`、v46 `64fdd50e…36087`、build#4 v45（`3d722d5e…195916`）、build#3（`60c706a2…b5c1c`）、v44（`e8620665…bcfd6f`）/v43（`00fda357…4208`）/v41（`98d2c259…3e5c`）。
- 升级前备份、失败回滚（首选 v43、兜底 v41）与审计脚本在仓库 `tools/switch_ctl.py`，步骤见 `docs/06` E3 节；崩溃解析/脱敏/去重/上报在平台侧 `service/app/crash_reports.py`，事件 `device_crash`。
- **D39 回滚演练（2026-12-23 完成，2 次重启）**：失败注入不重启中止（preflight 基线不符 rc=1；不可达主机 deploy 备份阶段中止，审计 `aborted/backup_failed`，exefs 未破坏）；`rollback v43 --want v43` 一次重启回 v43；`deploy tseed-sys-v44.nsp --want v44` 一次重启恢复 v44；未关机、未二次重试重启。
- **D40 崩溃路径联调（本地受控闭环，2026-12-23）**：真机只读核对 `sys25.log` 12,948 行/765,852 B、`/atmosphere/crash_reports/` 本 PID `010000000000bda2` 转储可读；夹具经 `/api/devices/me/crash` 落 `device_crash` critical（`2168-0002`/`0x4a8`/PID/摘要）进 metrics 时间线，无信号文本隔离、心跳 200 不阻塞；去重由单测覆盖。生产 `device_crash` 行待有管理员会话时复核。
- **D41 设备端主动崩溃上报（done，2026-12-23 18:25 CST）**：v45 复用心跳/设备 token 通道扫描本 PID `010000000000bda2` 转储、头部 ≤16KiB、签名识别 `2168-0002`/`0x4a8`/`abort`/`panic`/`fatal`/`crash`、失败下轮重试、不阻塞主循环。build#4 修复标记持久化：`crashSaveMark` 先 `SetSize(清单长度)` 再 Write/Flush 并记录返回码，mark 为换行分隔已上报清单（`crashMarkContains`/`crashMarkAppend`），扫描跳过清单内任意转储；宿主 C 边界 `tools/test_sysmodule_crash.py` 补清单匹配/追加断言，服务 `pytest` 437 passed。真机复核：mark 131 B 含 4 份本 PID 转储名，平台 r88 窗口内重复崩溃不落 deduped 行、稳态无新增事件行；历史 deduped 行为修复前累积保留。详见 `docs/13` §16 D41。
- 纪律：部署/重启/关机/安装均需主代理报备后执行；不自动关机、不改 `on_install_done_action=none`、不删用户正式游戏。
- **Token 轮换/重连（E5；v46 起设备侧免重启热重载）**：平台重置 token 后旧 token 立即 401；设备按既有空闲退避继续重试，不蓝屏/崩溃。v46 起把新 `remote.conf`（或部署包内 `switch/agent/remote.conf`）替换到 SD 卡对应路径后，`pollThread` 下一轮（5s 内）检测到变更并锁内切换，下次心跳携带新 token 即鉴权通过、`link_state` 自动回 online，**无需重启 sysmodule**；解析/读取失败保留旧配置。真机闭环（2026-12-23 r89）：rotate 旧 401/新 200、revert 旧 200/新 401，心跳回 200，boot 不变。轮换期间在跑任务绑定旧身份可能被拒，建议无在途任务时轮换；协议口径见 `docs/15` §13.36。最终设备保持原始 provisioned token。
