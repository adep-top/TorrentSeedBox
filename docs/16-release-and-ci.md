# 16 CI 与 Release 发布流水线

> 本文记录仓库的 GitHub Actions 流水线、Release 资产清单与发版流程。
> 平台侧（做种盒子）的部署基线见 [`06-deployment.md`](06-deployment.md)；
> Switch 设备端能力与真机结论见 [`15-switch-remote-control-design.md`](15-switch-remote-control-design.md)。

## 1. 两条流水线概览

| 工作流 | 文件 | 触发 | 作用 |
| --- | --- | --- | --- |
| **CI** | `.github/workflows/ci.yml` | 推送到 `main`、向 `main` 提 PR | 后端 pytest 把关 + 前端生产构建 |
| **Release** | `.github/workflows/release.yml` | 推送到 `main`（按提交自动定版）；推送 `v*` tag；`workflow_dispatch` 手动触发 | 门禁（后端 pytest + ruff + 前端构建）→ 自动提交版本号并打 tag → 创建 GitHub Release → 挂载设备端资产（沿用上一版二进制重新打包） |

### 1.1 CI 作业

| Job | 环境 | 步骤 | 阻断条件 |
| --- | --- | --- | --- |
| `backend` | Ubuntu + Python 3.11 | 装运行/测试依赖（不做 editable 安装、不装 libtorrent）→ `ruff check app` → `pytest -q` → 文档一致性静态校验 `tools/check_docs_consistency.py` | lint、测试或文档漂移/登记缺口即阻断 |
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
- **文档一致性校验已纳入阻断**：`tools/check_docs_consistency.py`（纯标准库、不连库不起服务）静态比对 docs 的 settings 键、`/api` 路由、迁移 `.sql`、审计·限流动作标签 vs 代码注册项；分 `DOC_DRIFT`（文档漂移，改文档）/`CODE_GAP`（代码登记缺漏，只报告不改代码语义）/INFO 三档，有差异退出码 1。本地复跑：`cd service && .venv/bin/python ../tools/check_docs_consistency.py`；CI backend job 同一步骤作为门禁。

### 1.2 Release 作业

两个 job：`plan`（判定要不要发、发哪个版本）→ `release`（门禁 + 发版，`plan` 判 `skip` 时跳过）。

1. **`plan`**（`tools/release_next.py plan`）：
   - 推 `v*` tag（或 `workflow_dispatch` 指定 tag）→ `mode=tag`；该 tag 的 Release 已存在则 `skip`。
   - 推 `main` → `mode=auto`：按 Conventional Commits 定版（`feat`→minor、`fix`/`perf`→patch、
     破坏性变更 1.0+→major / 0.x→minor；仅 `docs`/`test`/`chore` → `skip`）；HEAD 是 `chore(release):`
     版本提交时跳过。
2. **门禁**：后端 `ruff check app` + `pytest -q`，前端 `bun install && bun run build`；任一失败即阻断发版。
3. **自动定版（仅 `mode=auto`）**：`tools/release_next.py bump` 改写三处版本号 → 提交
   `chore(release): vX.Y.Z` → 打 annotated tag `vX.Y.Z` → 推送 `main` 与 tag。推送用工作流自带
   `GITHUB_TOKEN`，这类推送不会再触发新的 workflow，不会自我循环。
4. **设备端资产**：从上一个 Release 下载 `tseed-sysmodule.nsp`、`tseed-bridge.nro` 与 `manifest.json`
   （读出实际版本号），用 `SYS_SRC/BRIDGE_SRC/SYS_VERSION/BRIDGE_VERSION` 覆盖后调
   `tools/package_device_assets.sh` 重新打包（含 `tseed-sdcard-vXX.zip` 一键安装包）；
   下载/打包失败不阻断发版（`continue-on-error`，此时仅发源码归档）。
5. **创建 Release**：`mode=auto` 时用 `tools/release_next.py notes` 按类型分组生成变更说明（顶部标出推荐下载的一键安装包），
   `gh release create` 挂载 `device-agent/dist/*`；`mode=tag` 时用 `--generate-notes` 创建空白 Release
   （资产事后 `gh release upload --clobber` 补传）。Release 已存在时跳过创建。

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
破坏性变更要在 Release 说明里标注。版本号当前散落在 `service/pyproject.toml`、`service/web/package.json`
与 `service/app/__init__.py`（`__version__`，由 `/healthz` 回显）三处，发版时一并对齐；
自动发版由 `tools/release_next.py bump` 统一改写，本地发版时也可直接调该脚本。

### 3.2 方式一：本地脚本发版（设备端有新二进制时用，可挂设备端资产）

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

tag 推送触发 `release.yml`：跑门禁 → 建 Release；若该 tag 的 Release 已由本地脚本建好（§3.2 的路径），
工作流检测到已存在会直接跳过。此路径 CI 环境无设备端二进制，**设备端资产需事后补传**：

```bash
bash tools/package_device_assets.sh
gh release upload v0.2.0 device-agent/dist/* --clobber
```

### 3.4 自动发版（CI/CD，默认路径）

推送到 `main` 后 `release.yml` 自动完成定版、改版本号、提交、打 tag、建 Release（规则实现见 `tools/release_next.py`）：

| 自上个 tag 以来的提交 | 下一版本 |
| --- | --- |
| 含破坏性变更 `type!:` / `type(scope)!:` | 1.0+ 升 major；0.x 升 minor |
| 含 `feat:` | 升 minor（如 0.3.0 → 0.4.0） |
| 含 `fix:` / `perf:`（无 feat） | 升 patch（如 0.3.0 → 0.3.1） |
| 仅 `docs` / `test` / `chore` / `ci` / `refactor` / `style` | 不发版（`plan` 判 `skip`） |
| `chore(release):` 版本提交自身 | 忽略 |

- **设备端资产**：自动发版沿用上一个 Release 的 `tseed-sysmodule.nsp` / `tseed-bridge.nro` 重新打包
  （版本号取上一版 `manifest.json`），适用于只改平台 / 前端 / 文档 / 测试的版本。
- **设备端有新二进制时**（如 sysmodule 升版）：在本地构建并真机验证后，按 §3.2 用 `publish_release.sh vX.Y.Z`
  建好带新资产的 Release 再推 tag；该 tag 触发 `release.yml` 时会发现 Release 已存在而跳过。
  也可等自动发版完成后执行 `gh release upload vX.Y.Z device-agent/dist/* --clobber` 替换资产。
- **手动触发**：Actions → Release → Run workflow；`tag` 留空 = 按 `main` 自动定版，填已有 tag = 只补建该 tag 的 Release。
- **本地预演**：`python3 tools/release_next.py plan --repo .` 查看下一版本；`python3 tools/test_release_next.py` 跑定版脚本自测。
- **权限与循环**：`main` 无分支保护，工作流用自带 `GITHUB_TOKEN`（`permissions.contents: write`）推送版本提交与 tag；
  这类推送不会再触发新的 workflow，`plan` 也会忽略 `chore(release):` 提交，不会自我循环。
  门禁已在该次 `release` job 内跑过（pytest + ruff + 前端构建）。

### 3.5 核对资产完整性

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
| `tseed-sysmodule.nsp` | v46 | `remote.conf` 热重载（轮询内重读配置，token 轮换 / 回滚免重启生效）；在此基础上已含 v41 长任务调度与 Range 续传、v42/v43 treeWalk 栈溢出修复（D32）、v44 RMDIR / 升级备份回滚 / 主动崩溃上报（D41）、v45 崩溃标记持久化与清单去重（build#4）。产物 `tseed-sys-v46.nsp` 531,801 B，sha256 `64fdd50eadbb08d4cda017f5806dbce1c97222b81e687703a05579d299c36087`；2026-12-23 真机回 `PONG v46 sd=1 tls=on hbcode=200`（部署 1 次重启，boot `489e`），rotate / revert 两次热重载 0 重启闭环（见 `docs/12` §二十二）；源码在 `device-agent/sysmodule/source/main.c` 对齐 v46 |
| `tseed-bridge.nro` | v2 | 含 `last_launch.txt` 启动结果回写；旧版无该文件，发布时以 v2 为准；源码对齐 v2。2026-12-21 真机链路闭环：队列写 `01004ea00df70000 PICO PARK` → bridge 消费 → `appletRequestLaunchApplication rc=0x0` → 前台进入游戏，`last_launch.txt` 回写 `01004ea00df70000 PICO PARK rc=0x0 ok`，心跳 `bridge.beat=0 1`；容器构建 nro 221184B，与真机在位版同大小同界面串（sha1 差异属构建环境） |

> **自动发版的口径**：`release.yml` 自动发版时沿用上一个 Release 的 `tseed-sysmodule.nsp` / `tseed-bridge.nro` 重新打包，
> 不构建新二进制；设备端有新产物时须按 §3.2 本地脚本发版或 `gh release upload --clobber` 替换资产。
> 发版前请以 Release 内 `manifest.json` 的实际版本为准，勿按文档最新能力推断随附产物版本。

## 6. 与 adep Hub 部署链路的关系

- GitHub Actions 只负责**开源仓库的测试把关与 Release 分发**。
- 生产镜像构建、adep Hub 上的 Service 部署走既有 Hub 构建 API / Agent 托管链路（见 `06-deployment.md`），
  不由本仓库的 GA 工作流触发；两条链路互不依赖。
