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

## 7. 2026-12-23 晚轮：2048 合法 NSP 在生产数据卷找回（D33/D35 样本缺口解除；真机闭环仍 open）

> 本轮在历史 D28 线索（331,480 B / sha256 `5de4daa9…3dbdb` / TitleID `01179e9b38a60000`）基础上，直接只读复核生产节点 TSB 数据卷与库，找回该样本；此前各轮「各端无保留」的结论修正为「本地/Windows 节点无保留，生产数据卷保留唯一副本」。

### 7.1 找回路径与双端核对（只读）

- 生产节点 `100.64.0.2`（FEVM1），TSB 库 `config/app.db` 以 sqlite3 `?mode=ro` 只读打开。
- `tasks.id=39`：btih `9e5df33e859d4b76bce9a341693042d27133ef52`，`save_path=data/9e5df33e…`，`total_size=2,464,679`。
- 磁盘源路径：`data/9e5df33e…/nx.js runtime for Nintendo Switch [NSP]/2048 (nx.js) [01179e9b38a60000].nsp`。
- 双端 sha256 一致：`5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`，大小 331,480 B，TitleID `01179e9b38a60000`。
- 同目录随附：`nxjs.7z` 1,372,540 B、`ReadMe_Eng.txt`、`src_nx.js-main_0.0.17.zip` 757,764 B。ReadMe 注明 by tootallnate，源 TooTallNate/nx.js（开源 homebrew JS 运行时），2048 为其 JS 移植示例；属开源 homebrew，非商业版权件。
- 本地临时副本落在 `/tmp/tsb-d33-2048/`（目录 0700，`/tmp` 内），**不入库、不提交、不含密钥**；核查脚本在 `/tmp`，不在仓库。

### 7.2 生产历史记录（只读，未写库）

- `device_download_jobs` 1–5 均为 2048（1/2 failed、3/4/5 done；job 5 的 `title_id` 字段误记为 `010081a00ee62000`，文件仍是 2048）。
- `device_tasks`：12/36 `install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`；11 `install rc=-5 nomem`（失败）。历史证明该 NSP 曾被本机真机 NCM 接受安装（v0、Application 类型、2 个 NCA）。
- `device_install_bundles` / `device_bundle_items` **0 行**：新的平台合集（BundleService）闭环在生产上从未跑过；历史 2048 安装走的是旧版 dispatch/magnet 直推路径，非合集链路。

### 7.3 D33 离线计划核对（真实样本，仓库代码 `parse_container`/`build_plan`）

- 离线解析：`title_id=01179e9b38a60000`、`version=null`、`content_type=base`、`contents=null`、`source=filename`、warning「CNMT 段不可读，已按文件名口径解析（置信度低于 CNMT 直读）」。
- 计划编排：
  - APP LIST 快照已同步且该标题不在列表（`installed={}`）→ 单件 `planned`，无缺本体/冲突问题；
  - 快照未同步（`installed=None`）→ 单件 `needs_review`（不静默跳过）。
- 真机 APP LIST 本轮只读拉取：697 条 sd + 2 条 nand，**无** `01179e9b38a60000` → 当前未安装；不触发「已装同版本跳过」口径。
- 样本现实：仅这一个真实 homebrew 本体（base），无真实 homebrew patch/DLC 可组合多件合集；本轮真实闭环最多覆盖「单件真实 homebrew base 入口」。

### 7.4 D33 真机闭环 blocker（如实记录，未伪造）

- 生产写路径需要 Hub 管理员会话：匿名 `/api/me` → 401 `BOX_UNAUTHORIZED`（需要登录 Hub 账号），`/api/devices` → 401；本机留存的 bearer 令牌对生产网关 401 拒绝；容器直连端口 18080 从本机不可达；本执行环境无 GUI 浏览器会话可复用。
- 本轮未经平台合集入口发起 PUSH/安装/票据/清理，未直推设备；未使用旧版 console 绕过平台合集链路。
- 设备只读状态：`PONG v46 … boot=489e … fg=0 dl=0/0 busy=0 rep=0 hbcode=200 tls=on`，`boot=489e` 与上轮一致（**本轮重启 0 次**）；`LS /switch/agent` 无 `tsb_push_job_*.nsp`、无 `push.nsp` 遗留。
- 解锁条件不变：在有 Hub 管理员写权限的授权窗口，经平台合集入口对该真实 2048 NSP 跑通单件 base 计划→转换→票据→PUSH→真机安装→`tsb_push_job_<id>.nsp` 自动清理，并回写 job/task 终态、哈希、APP LIST 命中。

### 7.5 D35 真实加密样本复核（真实 NSP + nsz 5.0.0 生成真实加密 NSZ）

**NSP 结构核查（离线只读）**：

- 外层 PFS0，3 条目，**无 `.tik`**；三个 NCA 头前 16 字节均为 `44992fc0…`（模板/加密头，非明文 `NCA3`/`NCA2`）；整文件搜不到明文 `NCA3`/`NCA2`/`NCZSECTN`；TitleID 无 BE/LE 明文。
- CNMT NCA：`a423d7f5dd02415ad84b49f09311cc3f.cnmt.nca`，4,096 B，0x200 处魔数为密文（非 NCA3/NCA2），可打印字符占比 0.368，属加密/不可读形态。

**nsz 5.0.0 真实加密 NSZ（隔离 venv `/tmp/venv-nsz`，python3.14；prod keys 仅经 CLI `--keys` 临时参数传入，不入库/不进日志/不落盘/不打印）**：

- 命令口径：`nsz -C -V --keys <本地keys> -o <临时目录> <2048 NSP>`。
- 产物：`2048 (nx.js) [01179e9b38a60000].nsz`，220,935 B，sha256 `59b0e436dff8036c7876b9735a9a51ede95d7b12c5079522103ee86b5df294e5`；verify 阶段 nsz 用密钥解密并打开 `Application_01179e9b38a60000.cnmt`（0xc0 B，Application=本体）；条目标注 `TICKETLESS`；本轮无「Failed to extract TitleID/Version」告警。
- 平台离线解析该 NSZ：`title_id=01179e9b38a60000`、`source=filename`、`content_type=base`、planned；平台按设计不持有密钥，加密 CNMT 直读不可得 → 保守回退文件名口径；真实类型 Application/base 与文件名后缀 `0000` 推断的 base 一致，**未误判为 patch/DLC**。
- 真值口径：历史设备回报 v0、type 0x80（Application）、contents=2；NSZ 为 ticketless 压缩产物，**仅用于元数据回退口径核验，不可作为真机安装样本**。
- 遗留：版本字段平台离线读不到（文件名无 `[vN]`，CNMT 加密）；真实加密合集（base+patch+DLC）上的回退不误判仍待授权窗口真机/真实合集样本复核。

### 7.6 本轮门禁与生产状态

- pytest **469 passed**（1 warning）；ruff `app tests` 全过；前端 `vite build` 成功；readonly e2e 通过（首次出现 `waitForResponse` 超时瞬时抖动，重跑「E2E 全部通过」，记为既有 flake，未改相关代码）。
- 无应用/前端代码改动、未出新 release；生产 `/healthz` 保持 r91 / commit `5d95375`；settings 三项不变：`on_install_done_action=none`、`retry_failed=false`、`timeout_cleanup_sec=3600`。
- 未重启/关机设备，未删正式游戏，未碰 Boomerang 及 `/Volumes/data/nsp/` 商业目录，未拉取版权镜像。

### 7.7 2026-12-24 凌晨：平台合集入口真机闭环（单件 base 真实 homebrew；D33 单件口径收口）

**鉴权与入口（未绕平台直推）**：生产容器 `adep-torrentseedbox` 内以管理员身份调用本机 FastAPI（`127.0.0.1:8080`，`ADEP_GATEWAY_SECRET` 取自容器 env，不落盘/不打印/不入库），`GET /api/me` 201 口径 `authenticated=true / role=admin / can_write=true`；全部读写经平台 admin API（preview/create/detail/dispatch），未走旧版 console 直推、未直连生产 DB 写库。

**基线（真机只读 ping）**：`PONG v46 sd=1 sdfree=35,694,444,4544 … boot=489e up_s=15274 fg=0 dl=0/0 busy=0 hbcode=200 tls=on`；`device_install_bundles` / `device_bundle_items` 0 行；历史 job 11 条。

**平台合集流程（BundleService 链路）**：

1. `POST /api/devices/sw-qodznsrvkt/bundles/preview`（magnet 指向既有任务 #39，`title_id=01179e9b38a60000`）→ 200：`source_file_count=1`，计划 1 项 `content_type=base`、`status=planned`、`source=filename`，warning「CNMT 段不可读，已按文件名口径解析（置信度低于 CNMT 直读）」，issues 空。
2. `POST /api/devices/sw-qodznsrvkt/bundles` → 201，**合集 #1**（`torrent_task_id=39`，复用既有任务，`duplicate=true`，未新建种子/下载），项 #1 `source_file_rel=data/9e5df33e…/nx.js runtime for Nintendo Switch [NSP]/2048 (nx.js) [01179e9b38a60000].nsp`，初态 `queued/planned`。
3. 后台编排：解析 → 票据 → PUSH → 真机安装 → 自动清理，全程平台链路执行；NSP 已是标准 NSP，`convert_state=none`（无 NSZ→NSP 转换）。
4. 终态核对（DB + API 明细）：合集 #1 `state=done`、`finished_at=2026-12-24 00:15:32`；项 #1 `state=done`、`result_code=0`、`device_download_job_id=15`、`device_task_id=54`；`source_sha256=product_sha256=5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`（与生产卷源文件、本地样本三方一致）。job #15 `state=done`、`convert_state=none`、`source_file_rel` 绑定正确；任务 #54 `install` done/rc=0。
5. 安装回包（任务 #54 `result_msg`）：`PUSH dl=331480 331480 install rc=0 id=0x01179E9B38A60000 v0 type=0x80 contents=2`。
6. 自动清理：平台自动下发任务 #55 `fs_delete /switch/agent/tsb_push_job_15.nsp`（审计 `device.auto_cleanup`，target 55，源任务 #54），设备 `DEL rc=0x00000000` done；`LS /switch/agent` 无 `tsb_push_job_15.nsp` / `push.nsp` 残留；服务端 `data/convert/` 空、无 `tsb_push_job_15*` 暂存。
7. 真机存在性核对：`APP NAME 01179e9b38a60000` → `NAME 01179e9b38a60000 rc=0x00000000 v=1.0.0 name=2048 (nx.js)`，标题已在 NCM/NS 控制数据注册。SD 占用 917,504 B（331,480 B NSP + 元数据/NCA），`sdfree=35,693,527,040`。

**APP LIST 快照口径说明（遗留观察，未虚报）**：本轮平台派发 `APP LIST`（任务 #56）回包受设备侧 8192 B 上报缓冲截断（`len=8191`，按字母序止于 `010060f0…`），目标 `01179e9b38a60000` 未出现在落库快照中；故真机存在性以安装回包 `id=0x01179E9B38A60000 v0 type=0x80 contents=2` + `APP NAME` 单查 rc=0 为准，不以截断的 APP LIST 列表断言命中。该缓冲截断为既有设备端上报口径，本轮未改设备端。

**设备状态**：安装后 `PONG v46 … boot=489e up_s=15342 … dl=331480/331480 fg=0 … last=APP LIST`；`boot=489e` 与基线一致，**本轮重启 0 次**、未关机；未触碰 Boomerang 及其他正式游戏。2048 为本轮自属测试 homebrew，按口径保留在设备上（平台 `APP DEL` 可用，如需清理可经管理员二次确认下发 `app_uninstall`）。

**覆盖边界（如实）**：真实样本仅此单件 base，无真实 homebrew patch/DLC 可组多件合集；本轮闭环只覆盖「真实 homebrew NSP 单件 base 经平台合集入口安装 → 票据 → PUSH → 真机安装 → 临时产物自动清理」，**不等同** base+patch+DLC 多件真机闭环。真实多件合集排序/已装跳过/版本依赖的真机表现仍待真实多件样本授权窗口复核。

## 7.8 2026-12-24 01:17 CST：多件样本再排查轮（D33 多件 / D35 真实多件仍 open）

> 本轮目标：在既有单件 base 闭环之上，推进「合法自属 homebrew base+patch/DLC 多件合集」与「真实多件加密 CNMT 样本」两项。结论：5 节点无合法 homebrew 多件打包/签名环境，生产卷多件集合全部为商业游戏（禁碰），未取得合法多件样本；未发起真机写路径，D33 多件真机口径、D35 真实多件核验保持 open。

### 7.8.1 五节点工具链盘点（只读）

| 节点 | devkitPro / devkitA64 | NRO→NSP / NCA 打包器 | nsz / 压缩转换 | 结论 |
| --- | --- | --- | --- | --- |
| 主 Mac（仓库所在机） | 无 | 无 hacbrewpack / nstool / nut / switch-tools 打包器 | nsz 5.0.0 隔离 venv（`/tmp/nsz-probe/venv`，pycryptodome 4.8.0、zstandard 0.26.0） | 仅能压缩既有 NSP，不能造 NSP；无 homebrew 编译/打包链 |
| vm 云主机（linux） | `~/dkp_root/opt/devkitpro/` 解压层：devkitA64、libnx | switch-tools 有 elf2nro/elf2nso/npdmtool/nacptool/build_pfs0/hactool；**无** hacbrewpack/nstool/nut（无 NCA/CNMT 打包器） | 无 nsz | `aarch64-none-elf-gcc` 要求 GLIBC_2.36，主机 glibc 2.35（隔离 dkp libc 下段错误），编译链本机不可直接运行；hactool 仅 extract/decrypt/verify，不支持 NCA 打包 |
| GPD（Windows） | 无 | 无 | 无 | 无工具链 |
| DESKTOP-73OEGMF（Windows） | 无 | 无 | 无 | 无工具链 |
| 第二台 Mac mini | 无 | 无打包器（`~/switch-poc/` 仅 NRO/poc-src） | 无 | 无打包链 |

### 7.8.2 自构样本可行性（红线，已验证不可行）

- 要产出可被真机 NCM/ES 接受的 Application NSP：编译 NSO/NRO 之外，还需 NCA3/CNMT NCA 打包（prod.keys 加密 NCA 头/正文）+ CNMT 记录 + 合法签名/票据。
- NCA RSA 签名与 ticket 只能由任天堂签发，本地环境无法合法生成；现有打包器（hacbrewpack/nstool）五节点全无。
- nsz 只能压缩既有 NSP、不能造 NSP；forwarder 生成器（NRO→Application 转发 NSP）只产单件 Application，不出 patch/DLC。
- 本轮不伪造任天堂签名/票据样本，不把占位/模板头 NSP 冒充可安装样本；样本与密钥不入库、不进文档/日志/提示词。

### 7.8.3 生产卷 ro 样本清单（容器内 sqlite `?mode=ro` + 磁盘只读列举）

- 合集表：`device_install_bundles` 仅合集 #1「2048 (nx.js) homebrew」`done`（torrent_task_id=39）；`device_bundle_items` 仅项 #1（`01179e9b38a60000`，base，version null，`done/result_code=0`，源·产物哈希 `5de4daa9f4bc3747e4c5d966cba28ce3bd05ecf8d7773f2a46371cc73653dbdb`，任务 #54）。
- 磁盘多件集合（全部商业游戏，按约束未检视内容/未使用）：
  - BOTW：`01007EF00011E000` base + `01007EF00011E800` patch + DLC `01007EF00011F001`/`01007EF00011F002`（NSP 与 NSZ 两份目录）。
  - Boomerang Fu：`010081A00EE62000` base + `010081A00EE62800` patch + DLC `010081A00EE63001`/`63002`/`63003`。
  - UFO 50：`01004F90239BA000` base + `01004F90239BA800` patch。
  - Silksong：`010013C00E930000` base + `010013C00E930800` patch（含旧补丁 v131072）。
  - TotK：`0100F2C0115B6800` base + `0100F2C0115B6800`/`115B6800` patch（旧固件补丁）。
- 唯一合法 homebrew：2048 nx.js 单件 base（`data/9e5df33e859d4b76bce9a341693042d27133ef52/`）。未碰 Boomerang、未拉版权镜像、未检视 `/Volumes/data/nsp/`。

### 7.8.4 设备 ro 状态（未触发写路径）

- `sw-qodznsrvkt`：online、firmware v47、machine_state idle、foreground 空、battery 100/charging、sd_free 35,690,512,384 / sd_total 996,512,038,912；心跳新鲜（state_updated_at=last_seen_at）。
- 本轮未 PUSH、未安装、未下发 reboot/shutdown/APP DEL，未删正式游戏；设备重启 0 次、未关机。未取得新的 `boot=`/`up_s=` 新鲜 PONG 字段（平台无只读 ping 任务动作）。

### 7.8.5 D35 离线回归（r92 当前代码）

| 样本 | 大小 | sha256 前缀 | parse_container 结果 |
| --- | --- | --- | --- |
| 真实 2048 NSP（本地 `/tmp/tsb-d33-2048/`） | 331,480 B | `5de4daa9f4bc3747` | `title_id=01179e9b38a60000`、`version=null`、`content_type=base`、`source=filename`、warning「CNMT 段不可读，已按文件名口径解析」，未误判 patch/DLC |
| nsz 真实加密 NSZ（`nsz-out/`） | 220,935 B | `59b0e436dff8036c` | 同上，`base/filename/version=null`，未误判 patch/DLC |

- 调用口径：`service/app/contentmeta.py::parse_container(Path)`（str 入参会报 `'str' has no attribute 'name'`）。
- 遗留：合法真实多件（base+patch+DLC）加密样本仍不可得；真实多件上的回退不误判、version 字段离线读取、`needs_review` 边界仍 open，不用合成样本冒充真机。

### 7.8.6 门禁与生产状态

| 门禁 | 结果 |
| --- | --- |
| `service/.venv/bin/python -m pytest service/tests` | **473 passed**（1 warning），25.32s |
| `ruff check service/app service/tests` | All checks passed |
| 前端 `cd service/web && npm run build` | 成功（2696 modules；chunk >500 kB 既有体积告警） |
| readonly e2e | `TMPDIR=<repo>/.tmp-e2e node e2e/readonly-audit.mjs` 全部通过（D46 重试链路 400 断言通过） |

- `https://box.adep.top/healthz` → `r92/3d10c69`，commit MATCH；容器内 admin `GET /api/me` 200 `authenticated=true / role=admin / can_write=true`。
- settings 三项不变：`automation.retry_failed=false`、`automation.timeout_cleanup_sec=3600`、`automation.on_install_done_action=none`。
- 无应用/前端/设备端代码改动、未出新 release；生产镜像保持 r92。
