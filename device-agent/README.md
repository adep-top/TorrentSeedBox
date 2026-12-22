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

- 线上稳定 **v43**；**v44 为本地候选**，新增安全 `RMDIR <path>`（仅 `/switch/agent/` 下空目录，越界/文件/非空拒绝，不递归），未上传/未部署。
- 升级前备份、失败回滚（首选 v43、兜底 v41）与审计脚本在仓库 `tools/switch_ctl.py`，步骤草稿见 `docs/06` E3 节；崩溃解析/脱敏/去重/上报在平台侧 `service/app/crash_reports.py`，事件 `device_crash`，真机联调债见 `docs/13` §16。
- 纪律：部署/重启/关机/安装均需主代理报备后执行；不自动关机、不改 `on_install_done_action=none`、不删用户正式游戏。
- **Token 轮换/重连（E5，平台侧落地，sysmodule 未改动）**：平台重置 token 后旧 token 立即 401；设备按既有空闲退避继续重试，不蓝屏/崩溃。把新 `remote.conf`（或部署包内 `switch/agent/remote.conf`）替换到 SD 卡对应路径，下次心跳携带新 token 即鉴权通过、`link_state` 自动回 online。轮换期间在跑任务绑定旧身份可能被拒，建议无在途任务时轮换；协议口径见 `docs/15` §13.36。本轮/测试未替换生产设备当前 token。
