# D33 真机合集安装 — 样本排查与本轮证据（2026-12-23）

## 结论（如实口径）

- **D33 保持 open**：本轮在 5 个本地节点 + 公开渠道排查后，**未取得授权合法、可被真实 Switch NCM/ES 接受的最小 homebrew NSP**；未构造/伪造签名样本，未对真机 PUSH/安装/重启/关机，未删除任何正式游戏、未触碰 Boomerang。
- 平台侧合集编排（识别→计划→转换→票据→PUSH→安装→自动清理→逐项终态/哈希落库）仍由既有单测夹具覆盖（见 `docs/13` §15 D33 行）；本轮新增的是「本地候选样本结构判定 + 设备只读状态复核」证据。
- 设备 `sw-qodznsrvkt`（`10.0.99.229:8099`）本轮先两轮不可达（`TimeoutError: timed out`、`OSError: [Errno 65] No route to host`，TCP closed），后恢复只读探测成功；`boot=489e` 与上一轮一致（**重启次数 0**）。

## 1. 样本排查矩阵

### 1.1 主 Mac（`/Volumes/data/works/TorrentSeedBox` 所在机，外置盘 disk5s1）

`/Volumes/data/nsp/` 为商业正式游戏目录，按约束全程**未检视、未使用**。

`/Volumes/data/switch相关/`（2.6 GiB）下仅 4 个 NSP，均判定为非可安装样本：

| 文件 | 大小 | sha256 前缀 | 结构判定 | 结论 |
| --- | --- | --- | --- | --- |
| `…/大气层…/hbmenu.nsp` | 363,736 B | `69cb4fd666a800a4…` | 外层 PFS0@0、@157400；**无 `.tik`**；整文件搜不到明文 `NCA3`/`NCA2` 魔数 | repack/前端打包，NCM ContentMeta fs 回读 CNMT 会失败，不可安装 |
| `…/atmosphere/hbl.nsp` | 40,946 B | — | NSO0/NPDM exefs 布局，无 CNMT NCA | 非应用安装包 |
| `…/atmosphere/contents/00FF0000636C6BFF/exefs.nsp` | — | — | NSO0/NPDM exefs | 非应用安装包 |
| `…/atmosphere/contents/420000000007E51A/exefs.nsp` | — | — | NSO0/NPDM exefs | 非应用安装包 |

仓库内 NSP 全部为平台自有 sysmodule 构建（`tseed-sys-v*.nsp`、`sy*.nsp`、`backups/`），是 Agent 自身产物，不作为 D33 合集测试样本。

平台解析器离线探测 `hbmenu.nsp`（`service/app/contentmeta.py::parse_container`）：`title_id=""`、`version=None`、`content_type="unknown"`、`source="guess"`，保守回退，未误判为 base/patch/DLC，无 warning 落库。

### 1.2 云主机 vm（linux）

`/home/user/tseed/sync`、`/home/user/tseed/out` 均为 `sy*.nsp` sysmodule 构建；`/home/user/Downloads` 为空；无遗留 homebrew NSP。

### 1.3 GPD（windows，`D:\Downloads\酸菜鱼大气层整合包1.11.1-v1.2\附加包\前端\`）

8 个 repack 前端 NSP（279,256–312,024 B），结构共性：**全部不含 `.tik`**；NCA 头前 32 字节跨文件完全相同（模板头 `44992fc005090c468c47b9aad4e49586484f327cb668a9632c00c8d8dcf63b89`）；无明文 `NCA3`/`NCA2`；多数 CNMT 内层 PFS0 不可读。

| 文件 | 大小 | sha256 前缀 | 可解析 CNMT |
| --- | --- | --- | --- |
| `DBI.nsp` | 295,640 B | `c08e6594bfdb0570…` | 不可读（DBI 闭源免费件，非开源） |
| `HB App Store.nsp` | 312,024 B | `90cc98176f4f0a5a…` | tid `015E377F75C70000` v0 type 128 |
| `hbmenu.nsp` | 295,640 B | `8e2cff39ff8a374b…` | 不可读 |
| `JKSV.nsp` | 295,640 B | `bc1f6114cf354494…` | 不可读 |
| `Moonlight.nsp` | 312,024 B | `e3206356710abf37…` | 不可读 |
| `NX Activity Log.nsp` | 295,640 B | `cc51d0d4ce51578a…` | 不可读 |
| `Safe Reboot Shutdown.nsp` | 312,024 B | `fe12be44c7cffef2…` | 不可读 |
| `USB File Transfer.nsp` | 279,256 B | `f7567bc9cad0b9b5…` | tid `0198589903A60000` v0 type 128 |

`D:\ns\nsfile\AMS1.12.3…\` 另有 `hbl.nsp`/`hbmenu.nsp`，同类 repack 前端。`D:\BaiduNetdiskDownload\` 下为商业游戏（Cuphead、ASTRAL CHAIN 异界锁链、Unspottable 拳击特工），**排除未用**。

### 1.4 DESKTOP-73OEGMF（windows，Z: SMB 挂载本机 NAS 外接盘）

- `Z:\wyq\hand\data\Users\wuyun\Downloads\RetroArch_[018D0000E58E4000].nsp`，331,480 B / sha256 `129b71585b210c4ec43fb15be9cf74cfffbe35d401e3556e40bdd6a1a2887670`，tid `018D0000E58E4000`；**无 ticket**，CNMT 内层 PFS0 不可读，无可读 CNMT 记录。与历史 D28 旧 2048 NSP（331,480 B / `5de4daa9…3dbdb`）体积相同但哈希不同，非同一文件。
- `Z:\wyq\hand\data\BaiduNetdiskDownload\Wizard of Legend 2 [B+U131072].nsp` 为商业游戏，**排除未用**。

### 1.5 第二台 Mac mini（`client:1072024:859141309732296`）

`/Users/yunke/switch-poc/` 下三个同哈希 sysmodule exefs NSP（99,441 B / `1b4b87f7521e…`，NSO0/NPDM）；`poc-server/files/fake.nsp` 272,634,121 B（排除）；`~/Downloads/tsb-switch-sw-qodznsrvkt/tseed-sysmodule.nsp`（201,400 B，自有 sysmodule）。无可安装 homebrew 样本。

### 1.6 公开渠道可达性

- `github.com` 200；`api.github.com` 403（未鉴权限流）。
- `XorTroll/Awoo-Installer`、`tomvita/DBI`、`simontime/NX-Activity-Log`、`vsa-dev/hb-appstore` 仓库 404；`XorTroll/Goldleaf`、`J-D-K/JKSV` 200 但 release 仅 NRO、无 `.nsp` 资产。
- 未从外网拉取任何版权镜像/商业游戏样本。

## 2. 可安装性判定依据（静态代码复核，未对真机写任何东西）

设备安装器 `device-agent/sysmodule/source/tseed_install.cpp` 流程：NCA 逐条写入 NCM ContentStorage → 有 ticket 则 `esImportTicket`（失败忽略）→ 通过 ContentMeta fs 回读 CNMT，找不到 `.cnmt` 返回 -7 → `nsPushRecord` 写应用记录。

据此：上述 repack/前端 NSP 无 `.tik`、NCA 为模板头且无明文 NCA3/NCA2、CNMT 内层 PFS0 不可读，无法被系统 ContentMeta fs 打开，**不构成可安装样本**。该结论由源码静态复核得出，未在真机试装。

## 3. 设备只读证据（`sw-qodznsrvkt` v46）

- 先两轮探测：`TimeoutError: timed out`；`OSError: [Errno 65] No route to host`；`nc -z -G 5 10.0.99.229 8099` TCP closed。10.0.99.x 子网本轮从主 Mac 一度不可路由。按保护纪律未反复重试、未重启、未关机。
- 恢复后只读 PING（两轮，数字取最后一轮）：
  `PONG v46 sd=1 sdfree=35695558656 sdtotal=996512038912 wok=1 lines=1590 sent=144 ql=0 reopen=141 conns=25 jobs=9 peer=192.168.2.1 up=1 ue=114 up_s=7593 boot=489e dl=0/0 dst=0 fg=0000000000000000 hb=221/1357 hbcode=200 tq=1422/0 rep=0 busy=0 last=- ti=60 tri=60 tls=on`
  - `fg=0`、`dl=0/0`、`busy=0`、`rep=0`、无活动任务；`boot=489e` 未变（本轮**重启 0 次**）；`hbcode=200`、`tls=on`。
- `LS /switch/agent`：无 `tsb_push_job_*.nsp`、无 `push.nsp` 遗留；既有历史测试产物（control-preset.nsp、v27/v28/v39/v43–v46 探针、bigdown.bin、tsb_r61_dl.bin 等）为前几轮遗留，本轮未删除、未改动。
- 未 PUSH、未安装、未下发 reboot/shutdown、未删正式游戏、未碰 Boomerang。

## 4. 门禁结果（本轮）

| 门禁 | 结果 |
| --- | --- |
| `service/.venv/bin/python -m pytest` | 干净复跑 **463 passed**（1 warning）。全量排序下 `test_observability.py` 两处冷却/去重用例（`test_alert_rules_offline_storage_consecutive_failures`、`test_alert_dedup_then_resolve_when_condition_clears`）偶发 1–2 例失败；隔离运行与单文件运行（27 passed）均通过，记为既有 flake，本轮未改相关代码 |
| `.venv/bin/ruff check app tests` | All checks passed |
| 前端 `cd service/web && npm run build` | `vite build` 成功（9.14s；chunk >500 kB 为既有体积告警） |
| readonly e2e | `TMPDIR=<repo>/.tmp-e2e node e2e/readonly-audit.mjs` 全部通过（只读身份无写请求、写按钮隐藏；管理员身份控件可用；D46 重试链路 400/禁止重试断言通过） |

## 5. 生产状态

- `https://box.adep.top/healthz` → `{"status":"ok","service":"torrentseedbox","version":"0.2.0","build":{"ref":"r90","commit":"3b7c5c2",…}}`，commit MATCH；本轮**无应用/前端代码改动、未出新 release**。
- settings 三项保持不变：`on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600`（本轮未编辑配置、未部署）。
- 生产 TSB 库位于 NAS Agent 节点；从当前云主机（47.119.137.242）仅能看到 adep-app/pool 运行容器，TSB 数据卷不在该主机，本轮未做生产 DB 实时直读；设备行/合集表/历史 job 的实时复核待节点可达后补。

## 6. 后续可执行获取清单（解锁 D33）

### 6.1 合规公开 homebrew 候选（需在上机前离线校验）

优先找 GitHub Releases **直接发布 `.nsp` 资产**、许可证为开源（GPL/MIT/ISC）、声明可在 Atmosphere 安装的小体积 homebrew；常见方向：

- 2048 / 极简益智类：`fmkj/switch-2048`、`NTF-2048`（NX 移植 2048）等社区仓库（需先核实仓库存在性与 release 资产）。
- 工具类：`XorTroll/Goldleaf`（NRO 为主，历史上有第三方 NSP 打包，须核验来源）、`J-D-K/JKSV`（同上）。
- NRO→NSP 转换链路：hb-appstore 下载的 NRO 经 `nro2nsp`/homebrew 打包工具生成 NSP，并生成 homebrew ticket；产物须过 6.2 校验后才可上机。

> 注意：DBI、Moonlight 等部分件为闭源免费/专有软件；即便可安装，也需单独评估授权口径，默认不作为 D33 样本。

### 6.2 自构路径（devkitPro，不伪造签名/票据）

1. 备 devkitPro（`dkp`/`devkitpro` 容器或 `pacman -S devkitpro-pkgbuild-helpers`）+ libnx 工具链，写一个最小 homebrew（窗口打印/输入回环即可）。
2. 编译出 NRO（走 `nxlink`/NRO 加载可在 Atmosphere 直接运行验证）；要打成 NSP 需 `npdm` + 自签名 NCA + 合法 ticket 生成工具。
3. **红线**：无 prod keys/ticket 环境下不得用占位 NCA/模板头 NSP 冒充可安装样本；自构产物必须通过 6.2 校验并在授权窗口真机试装成功，才算真机闭环。

### 6.3 上机前离线校验清单（样本必须全部满足）

- 容器为 PFS0，条目含主 NCA/CNMT NCA，且**包含 `.tik` 票据**；
- CNMT NCA 头部可读明文 `NCA3`/`NCA2` 魔数（magic @0x200），内层 PFS0 可解析出 `*.cnmt`；
- 平台 `parse_container` 能识别出非空 `title_id`、版本与 base/patch/DLC 类型，而非 `unknown/guess`；
- 体积小（建议 <5 MiB）、无商业版权内容；
- 授权窗口内先跑「已装同版本跳过 / 重复安装安全项」路径，再逐项安装→终态→`tsb_push_job_<id>.nsp` 自动清理；全程不重启/关机、不改 `on_install_done_action`、不删正式游戏。

### 6.4 解锁后需要回填的证据

真机逐项安装的 job/task 编号、`install rc`、TitleID/版本/类型、NCA 注册条数、`esImportTicket` rc、产物哈希、`fs_delete` 清理回执、`APP LIST/APP NAME` 命中结果；设备侧 `tsb_push_job_*` 无残留；`boot=`/`up_s=` 前后对照证明未重启。
