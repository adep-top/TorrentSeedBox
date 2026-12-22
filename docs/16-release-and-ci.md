# 16 CI 与 Release 发布流水线

> 本文记录仓库的 GitHub Actions 流水线、Release 资产清单与发版流程。
> 平台侧（做种盒子）的部署基线见 [`06-deployment.md`](06-deployment.md)；
> Switch 设备端能力与真机结论见 [`15-switch-remote-control-design.md`](15-switch-remote-control-design.md)。

## 1. 两条流水线概览

| 工作流 | 文件 | 触发 | 作用 |
| --- | --- | --- | --- |
| **CI** | `.github/workflows/ci.yml` | 推送到 `main`、向 `main` 提 PR | 后端 pytest 把关 + 前端生产构建 |
| **Release** | `.github/workflows/release.yml` | 推送 `v*` tag；或 `workflow_dispatch` 手动指定 tag | 后端测试把关 → 创建 GitHub Release → 挂载设备端资产（若存在） |

### 1.1 CI 作业

| Job | 环境 | 步骤 | 阻断条件 |
| --- | --- | --- | --- |
| `backend` | Ubuntu + Python 3.11 | 装运行/测试依赖（不做 editable 安装、不装 libtorrent）→ `ruff check app` → `pytest -q` | lint 或测试失败即阻断 |
| `frontend` | Ubuntu + Bun 1.3.14 | `bun install` → `bun run build` | 构建失败即阻断 |

- 后端单测注入 `FakeTorrentEngine`，不依赖真实 libtorrent 会话；libtorrent 仅在真实运行时装。
- CI 不做 `pip install -e .`：`service/` 是 `app` + `web` 的 flat-layout，setuptools 无法判定单包；
  测试依赖由流水线显式安装（与 `service/pyproject.toml`、`requirements.txt` 同版本）：fastapi、uvicorn、
  websockets、pillow、`zstandard==0.26.0`、`pycryptodome==4.8.0`，加 pytest、httpx、ruff；
  `release.yml` 的 Backend test gate 用同一份运行时依赖清单。后续新增依赖（如 NSZ 转换的
  zstandard/pycryptodome）须同步两条工作流，否则 `test_devices.py`、`test_nsz_convert.py` 等会在收集阶段报
  `ModuleNotFoundError`。测试经 `pythonpath=["."]` 导入 `app`。
- **ruff 已纳入阻断**：历史告警已清（未用导入/变量、重复字典键、未定义名、typing 现代导入、
  可折叠 if、三元等价替换等）；`SIM105`（try/except/pass 容错兜底）在 pyproject 显式忽略，
  `tasks.py` 内 sqlite3.Row 的列名判断用 `row.keys()`，对 SIM118 做了文件级豁免。

### 1.2 Release 作业

1. 拉取全量历史，装后端依赖并跑 `pytest -q`（发版前把关）。
2. 调 `tools/package_device_assets.sh` 打包设备端资产（含 `tseed-sdcard-vXX.zip` 一键安装包）；**CI 环境没有设备端二进制时该步跳过**（`continue-on-error`），不阻断发版。
3. `softprops/action-gh-release@v2` 创建/更新 Release：自动生成变更说明，
   挂载 `device-agent/dist/*`；`fail_on_unmatched_files: false`，资产缺失不报错。

## 2. Release 资产清单

| 资产 | 来源（本地） | 部署位置 / 用途 | 进源码仓库 |
| --- | --- | --- | --- |
| **`tseed-sdcard-vXX.zip`** | `tools/package_sdcard_bundle.py` 生成（打包脚本内调用） | **默认分发物**：包内已是 SD 卡最终目录结构（`atmosphere/…` + `switch/…` + `安装说明.txt`），解压后整目录拖到卡根目录即可完成安装，不用改名 / 不用建空 flag | 否 |
| `tseed-sysmodule.nsp` | `device-agent/sysmodule/` 下真机验证过的 sysmodule 产物 | 常驻后台服务；部署为 `atmosphere/contents/010000000000bda2/exefs.nsp`（单文件 / 脚本路径用） | 否 |
| `tseed-bridge.nro` | `device-agent/bridge/` 下真机验证过的伴生程序 | applet 伴生；部署为 `/switch/tseed-bridge.nro`（单文件 / 脚本路径用） | 否 |
| `install_sdcard.py` | `tools/install_sdcard.py`（入库脚本，打包时拷入 dist） | 脚本化兜底：自动探测 SD 卡、摆目录、写 flag、哈希校验与备份；用法见 GUIDE.md §3 方式 B | 是（脚本本体） |
| `SHA256SUMS.txt` | 打包脚本生成 | 上述三个资产的 sha256 校验和（脚本不纳入校验和） | 否 |
| `manifest.json` | 打包脚本生成 | 资产来源、版本、大小、哈希、打包 commit，以及 `sdcard_bundle` 包内目录结构 | 否 |
| 源码归档（tarball/zip） | GitHub 自动生成 | 平台侧服务源码 | — |

> 一键安装包的包名带 sysmodule 版本（如 `tseed-sdcard-v40.zip`），方便用户核对装的是哪一版；
> 生成逻辑在 `tools/package_sdcard_bundle.py`（零第三方依赖，`zipfile` 写包，空 flag 以 0 字节条目写入）。

> 设备端二进制不进 git（`.gitignore` 覆盖 `device-agent/**/*.nsp`、`*.nro`、`device-agent/dist/`），
> 原因见 §4。

## 3. 版本号与发版流程

### 3.1 版本号

遵循 SemVer：`vMAJOR.MINOR.PATCH`（如 `v0.2.0`）。0.x 阶段环境变量、API 字段与数据库结构仍可能调整，
破坏性变更要在 Release 说明里标注。版本号当前散落在 `service/pyproject.toml` 与 `service/web/package.json`，
发版时两处一并对齐。

### 3.2 方式一：本地脚本发版（推荐，可挂设备端资产）

前置：`gh auth login`（账号有 contents 写权限）；设备端产物已放到打包脚本默认源路径。

```bash
# 1. 打包设备端资产到 device-agent/dist/（可先单独跑核对）
bash tools/package_device_assets.sh

# 2. 打 tag、创建 Release 并上传资产（本地测试把关 + 打包 + gh release create）
bash tools/publish_release.sh v0.2.0

# 3. 确认无误后把 tag 推送到两个远端（会再触发 release.yml 跑测试把关）
bash tools/publish_release.sh v0.2.0 --push
```

脚本行为：

- 有 `service/.venv` 时先跑后端 pytest；`--skip-test` 可跳过本地测试（CI 仍会把关）。
- tag 已存在则复用，不覆盖。
- 可用 `--notes <FILE>` 指定 Release 说明，否则用 `--generate-notes` 自动生成。
- 源产物路径可用环境变量覆盖：`SYS_SRC` / `BRIDGE_SRC`。

### 3.3 方式二：直接推 tag

```bash
git tag -a v0.2.0 -m "Release v0.2.0"
git push origin v0.2.0
git push github v0.2.0
```

tag 推送触发 `release.yml`：跑测试 → 建 Release。此路径 CI 环境无设备端二进制，
**设备端资产需事后补传**：

```bash
bash tools/package_device_assets.sh
gh release upload v0.2.0 device-agent/dist/* --clobber
```

### 3.4 核对资产完整性

```bash
cd device-agent/dist
shasum -a 256 -c SHA256SUMS.txt
```

`manifest.json` 记录了每个资产的来源文件、版本、大小与 sha256，用于核对 Release 资产与本地产物一致。

## 4. 为什么设备端二进制不进仓库

- sysmodule / bridge / agent 由 devkitPro（devkitA64 + libnx）工具链交叉编译，
  还依赖上游 TorrentShopNX 源码树与 borealis 头文件；GitHub Actions 难以直接复现该构建链。
- `.nsp` / `.nro` 是真机二进制，体积与更新频率都不适合进 git；按惯例走 Release 分发。
- 源码与构建脚本在 `device-agent/`，产物通过 Release 或控制台推送安装；
  构建方法见 `device-agent/sysmodule/README.md`、`device-agent/bridge/README.md` 与
  `device-agent/tools/build_in_docker.sh`（容器化主路径）；`build_in_chroot.sh` 为 Linux chroot 备选。

### 4.1 容器化构建环境（2026-12-21 本机实证）

- **镜像**：devkitPro 官方 `devkitpro/devkita64:20260219`（本机经华为云 SWR 同步源拉取，
  镜像含 devkitA64 GCC 15.2.0、libnx、portlibs：switch-curl / mbedtls / zlib / zstd）。
- **上游源码树获取**：`git clone https://github.com/Langegen/TorrentShopNX ../works/TorrentShopNX`（与本仓库同级 `works/` 目录，对齐 `build_in_docker.sh` 的 `TSNX_ROOT` 默认值）；borealis 头在上游 `_external/borealis/library/include`，随仓库就位（非 submodule）。
- **上游挂载**（容器内固定布局，对齐各 Makefile 的 `../works` 相对路径）：
  - 设备端 `device-agent/` → `/app/agent`
  - 上游 `TorrentShopNX/` → `/app/works/TorrentShopNX`
  - borealis 头 `_external/borealis/` → `/app/works/_external/borealis`
- **Hub 镜像构建上下文**：`python3 tools/package_service_tar.py -o /tmp/tsb-service.tar` 生成 GNU_FORMAT 未压缩 tar（排除 `.venv`/`node_modules`/`.pytest-tmp` 等，并把 `device-agent/dist/` 内 nsp/nro/install_sdcard.py/SHA256SUMS.txt/manifest.json 注入 `device-assets/`，由 Dockerfile 打入镜像 `/app/device-assets`）。
- **一条命令**：`bash device-agent/tools/build_in_docker.sh [bridge|sysmodule|agent|all]`
  - `bridge` → `tseed-bridge.nro`（纯 C，仅链 libnx）
  - `sysmodule` → `tseed-sys.nsp`（C++，仅链 libnx；nso/nsp 由 libnx `switch_rules` 模式规则生成，**npdm 预置复用基线 964B 文件** `tseed-sys.npdm`，不再由 npdmtool 按 json 重新生成——后者产物会被 atmosphere 静默拒绝）
  - `agent` → `tseed-agent.nro`（需上游 TSNX 树 + borealis 头 + portlibs）
- **实测结果**：三目标在容器内均编译打包成功产出 nro/nsp；bridge nro 与随附 v2 真机产物同大小（221184 B），
  sysmodule nsp 结构为 `main.npdm` + `main`。sysmodule 源码已回填 v27 并真机闭环（2026-12-21，见 §5）；
  bridge 源码对齐 v2 且真机链路闭环（2026-12-21，队列→消费→`rc=0x0`→前台进入游戏→`last_launch.txt` 回写，见 §5）。打包脚本 `tools/package_device_assets.sh` 默认源/版本已回填 v28/v2，本机收集→manifest→SHA256SUMS 复算通过；agent 目标上游树在 CI 不可复现，产物纳入 Release 前仍需 Switch 真机复验。
- **网络备注**：Docker Hub 直连被墙，sjtu/ustc 镜像 TLS 不通；可用源为华为云 SWR 同步镜像，
  第三方代理（1ms.run / dockerproxy）manifest 可达但大镜像层下载受限。

## 5. 设备端产物口径（如实记录）

当前随 Release 打包的设备端产物版本（见 `manifest.json`）：

| 资产 | 产物版本 | 说明 |
| --- | --- | --- |
| `tseed-sysmodule.nsp` | v28 | 在 v27 回填（AWAKE 保活、TREE 目录树、PING `fg=` 前台 TitleID、awake.flag 开机自愈）基础上新增 `APP EXIT` 退出应用命令；2026-12-21 容器构建 + 真机闭环，产物 `tseed-sys.nsp`（202,971B，sha1 `47ff52eb1b45c67a0bbc47ee994ad0d5284600b8`），真机回 `PONG v28`（boot=`57d8`）；前台 PICO PARK 实测 `pgl_pid=0x86 pgl_term=0x0` 强杀成功、`fg=0` 回桌面（带「软件已关闭」错误框，OK 后回桌面），pmshell 取不到 pid 不可用；npdm 预置基线 964B（`preset.npdm.bin`，tseed-hF/handle 128），后缀刻意避开 libnx `%.npdm` 模式规则被 npdmtool 覆盖 |
| `tseed-bridge.nro` | v2 | 含 `last_launch.txt` 启动结果回写；旧版无该文件，发布时以 v2 为准；源码对齐 v2。2026-12-21 真机链路闭环：队列写 `01004ea00df70000 PICO PARK` → bridge 消费 → `appletRequestLaunchApplication rc=0x0` → 前台进入游戏，`last_launch.txt` 回写 `01004ea00df70000 PICO PARK rc=0x0 ok`，心跳 `bridge.beat=0 1`；容器构建 nro 221184B，与真机在位版同大小同界面串（sha1 差异属构建环境） |

> **已知分叉**：`docs/15` 与控制台文档记录的 v28（bridge 伴生启动、一键成片）能力，其设备端源码尚未回填到本仓库 `device-agent/source`，
> 磁盘上对应产物为真机验证版。把这部分源码补齐并重新真机验证属单独任务，不在 CI/CD 改动范围内。
> 发版前请以 `manifest.json` 的实际版本为准，勿按文档最新能力推断随附产物版本。

## 6. 与 adep Hub 部署链路的关系

- GitHub Actions 只负责**开源仓库的测试把关与 Release 分发**。
- 生产镜像构建、adep Hub 上的 Service 部署走既有 Hub 构建 API / Agent 托管链路（见 `06-deployment.md`），
  不由本仓库的 GA 工作流触发；两条链路互不依赖。
