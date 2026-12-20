# AGENTS.md — 本仓库的协作规则

面向所有在本仓库里干活的 AI/人。规则优先于个人习惯；与 `CONTRIBUTING.md` 冲突时以本文件为准。

## 1. 需求变更必须「代码 + 文档」同步落地（强制）

**任何需求的新增、修改、删减，除了改代码，都必须在同一轮里把文档回写到位。** 只交代码不改文档，视为任务未完成。

- 改什么文档，按内容归位：
  - 需求/范围/验收标准变化 → `docs/01-requirements.md`（平台侧）或 `docs/15-switch-remote-control-design.md`（Switch 远程控制侧）
  - 架构、模块边界、协议变化 → `docs/03-architecture.md`、`docs/05-api-design.md`，Switch 端协议写进 §3 的协议表
  - 阶段、优先级、排期变化 → `docs/07-roadmap.md`、`docs/15-…` 的「实施阶段」
  - 部署、启动参数、运维流程变化 → `docs/06-deployment.md` 与对应组件的 `README.md`
  - 接口实现进度、已知缺陷、验证结论 → `docs/12-implementation-progress.md`、`docs/13-verification-debt.md`
- 设备端（`device-agent/`）的协议命令、踩坑、真机数据，写进 `device-agent/README.md` 与 `device-agent/console/README.md`。
- 提交前自检三问：
  1. 这次改动让哪个文档的说法过时了？
  2. 新增的命令/接口/参数，文档里有对应条目吗？
  3. 实测得到的新数字（速度、耗时、失败码）有没有回写？
- 提交信息里如果只动了代码没动文档，需要说明「文档无需变更」的理由（例如纯重构、纯格式化）。
- 长期文档（设计稿、飞书版方案）与仓库文档出现分叉时，以仓库 `docs/` 为准，并同步修订另一份。

## 2. 代码与验证

- Switch 端 sysmodule 改动必须真机验证后才算完成；`PING` 的 `boot=`/`up_s=` 变过才算真重启成功。
- 控制台（`device-agent/console/`）改动至少跑通一次真机推送或真机读写，再把 `curl` 输出/日志贴进提交说明。
- 危险操作（删除、卸载、关机、格式化）必须有二次确认与审计日志，不得静默执行。
- 只改与需求相关的文件，不做顺手的大重构；重构要单独一次提交并写清原因。

## 3. 凭据与隐私

- token、密钥、账号密码只走环境变量或 `~/.config` 下配置文件，禁止写进代码、提示词、提交历史、文档示例。
- 提交前自查：内网 IP、家庭宽带账号、序列号、TitleID 之外的设备标识不要进仓库。
- 设备 IP 之类的调试信息在文档里用示例值（如 `10.0.99.229`）即可，不要贴真实公网信息。

## 4. 提交规范

- 一次提交一件事，信息用 `类型(模块): 说明`，例如 `feat(console): 文件管理面板`、`fix(sysmodule): 续传 416`。
- 提交说明里写「为什么」，不只写「改了什么」；有实测数据的把数字写上。
- 不提交构建产物、临时日志、`.env`、大二进制（游戏包、nsp）。

## 5. 目录速查

| 路径 | 内容 |
| --- | --- |
| `service/` | 平台侧 TorrentSeedBox（FastAPI），做种盒子业务 |
| `device-agent/` | Switch 端常驻 sysmodule（`sysmodule/`）与控制台（`console/`） |
| `tools/` | 本机辅助脚本（`switch_ctl.py`、`http_range_server.py`） |
| `docs/` | 需求、架构、接口、进度、验证债；Switch 远程控制设计见 `15-switch-remote-control-design.md` |
| `deploy/`、`scripts/` | 部署与运维脚本 |
