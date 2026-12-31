# TorrentSeedBox — AI 协作者指南

> **v0.1**（2026-12-31）· 历史版本 `git log -- AGENTS.md`。
> ⚠️ **体量硬上限 8,000 字符**（门 `node scripts/doc-gate.mjs` 的 budget 检查）：加内容前先问「每个会话都需要吗」，不是就放 `docs/`。
> 冲突优先级：代码/测试/门禁 > 各唯一真相源 > 本文件；发现文档与实现不一致，先改文档并在提交说明点名。

## 1. 项目是什么

TorrentSeedBox 下载加速盒子：把家里 NAS 变成「做种 + 加速」盒子，平台侧（`service/`，FastAPI）管种子任务与策略，Switch 端（`device-agent/`）是常驻 sysmodule + 远程控制台。对标物与需求细节唯一真相源是 `docs/01-requirements.md`。

## 2. 技术栈速查（详见 `docs/02-tech-stack.md`，版本唯一真相源是 `service/requirements.txt` 与各 lockfile，本文不抄清单）

- 平台侧：Python 3 + FastAPI（`service/`），uvicorn 启动，`service/Dockerfile` 打镜像
- 设备端：Switch sysmodule（`device-agent/sysmodule/`）+ 控制台（`device-agent/console/`），构建入口 `device-agent/Makefile`
- 部署形态：`docker-compose.yml` 单机编排（NAS 侧），Switch 端走真机推送
- 凭据只走环境变量 / `~/.config`，任何 secret 不进仓库

## 3. 必跑命令（质量门，不过不允许提交）

> **本节是门清单的唯一权威**（与 `docs/gates.md` 登记表保持集合相等）。改任一侧不同步当场红。

```bash
node scripts/doc-gate.mjs   # 文档契约门（当前配置：budget）
```

- 测试门：`cd service && .venv/bin/pytest -q`（全量，exit 0 为准）与 lint 门 `cd service && .venv/bin/ruff check .` 已启用，登记与实跑记录见 `docs/gates.md`。typecheck：`cd service && .venv/bin/mypy .` 已登记但**当前红（382 errors 基线，任务单 `.tasks/type-001.md` 清债中）**——清完前不许声称 typecheck 通过。
- 文档契约门是单文件 Node 脚本（`scripts/doc-gate.mjs`），与项目语言无关；CI / 本机均需 Node ≥18。

## 4. 目录与所有权边界

| 路径 | 内容 |
| --- | --- |
| `service/` | 平台侧 TorrentSeedBox（FastAPI），做种盒子业务 |
| `device-agent/` | Switch 端常驻 sysmodule（`sysmodule/`）与控制台（`console/`） |
| `tools/` | 本机辅助脚本（`switch_ctl.py`、`http_range_server.py`） |
| `docs/` | 需求、架构、接口、进度、验证债；索引见 `docs/README.md` |
| `deploy/`、`scripts/` | 部署与运维脚本；`scripts/doc-gate.mjs` 是契约门 |

跨目录改动要在任务里预声明（任务单 `touches`）；共享收口点单列，多任务都要碰的文件「一波一单」。

## 5. 任务工作流

领单（`.tasks/`）→ 自隔离（worktree）→ 写代码 → 自验证（跑门 + 实测）→ 提交 → 收尾。没读懂需求 = 停下升级，禁猜；收尾必须有效果侧证据，「说了」≠「做了」。

**需求变更必须「代码 + 文档」同步落地**（强制）：需求/验收变 → `docs/01-requirements.md`；架构/协议变 → `docs/03-architecture.md`、`docs/05-api-design.md`；进度/验证结论 → `docs/12-implementation-progress.md`、`docs/13-verification-debt.md`；部署/运维变 → `docs/06-deployment.md`。只交代码不改文档 = 任务未完成；确无文档影响时在提交说明写明理由（如纯重构、纯格式化）。设备端协议与踩坑写进 `device-agent/README.md` 与 `device-agent/console/README.md`。

## 6. 硬规则（放错位置会炸的事实）

- Switch sysmodule 改动必须真机验证才算完成：`PING` 的 `boot=`/`up_s=` 变过才算真重启成功。
- 控制台改动至少跑通一次真机推送或真机读写，把 `curl` 输出/日志贴进提交说明。
- 危险操作（删除、卸载、关机、格式化）必须有二次确认与审计日志，不得静默执行。
- 长期文档（飞书版方案等）与仓库 `docs/` 分叉时，以仓库 `docs/` 为准，并同步修订另一份。
- Switch 真机联调依赖本地网络与设备在线；设备不在线时不要伪造成「已验证」。

## 7. 禁区（违反 = 提交直接拒收 / 回滚）

- 跳过质量门提交；门挂了还在提交说明里宣称通过。
- token、密钥、账号密码写进代码、提示词、提交历史、文档示例（只走环境变量 / `~/.config`）。
- 内网真实 IP、家庭宽带账号、设备序列号等隐私进仓库；文档示例用占位值（如 `10.0.99.229`）。
- 提交构建产物、临时日志、`.env`、大二进制（游戏包、nsp）。
- 一次提交混多件事；顺手大重构不单独提交且不写原因。

## 8. 升级（Escalation）——什么时候必须停下来

出现以下情况停止推进、任务留言、打 needs-human：验收判据互相矛盾；需要跨 service/ 与 device-agent/ 两个域的大改动；要新增付费依赖；门挂了且根因不在本任务范围；需要动真实设备做破坏性操作。不要升级的情况：单文件小修、门失败根因明确且在本任务范围内。

## 10. 提交说明规范（四块格式）

1. **任务关联**：`[<任务 id>]` + 任务文件路径（`.tasks/…`）
2. **自验证证据**：每个门与每条验收的实际输出（不适用的写明原因；测试门未启用期间写替代验证）
3. **影响面**：触及目录（须与任务单 `touches` 一致）、是否跨域、是否含 schema/依赖变更
4. **回滚方式**：一句话（revert 到哪个提交 / 配置回退方法）

提交后必做 self-review：`git status --porcelain` 应为 0 行，`git show --stat` 与影响面逐条对上。

## 11. 上下文路由表

| 要做什么 | 读什么 |
| --- | --- |
| 需求 / 验收 | `docs/01-requirements.md` |
| 架构 / 协议 | `docs/03-architecture.md`、`docs/05-api-design.md` |
| 部署 / 运维 | `docs/06-deployment.md`、`docker-compose.yml` |
| 进度 / 已知缺陷 | `docs/12-implementation-progress.md`、`docs/13-verification-debt.md` |
| Switch 远程控制 | `docs/15-switch-remote-control-design.md` |
| 找其他文档 | `docs/README.md`（唯一索引） |
| 历史任务 | `.tasks/` |
