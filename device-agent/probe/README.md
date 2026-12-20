# device-agent/probe

放「一次性探针」的目录：每个子目录是一个最小可跑的 Switch 程序（nro 或 sysmodule），
只用来在真机上验证某个 API 能不能用，验证完把结论写回 `../sysmodule/README.md`，
代码留档避免以后重复踩。

## 已有探针

| 目录 | 验证什么 | 结果 |
| --- | --- | --- |
| `tlaunch/` | applet 上下文能不能启动已装游戏（`pmshellLaunchProgram` / `appletRequestLaunchApplication`）、能不能截图（`appletSaveCurrentScreenshot`） | 待真机 |

## 跑法

1. 构建：`DEVKITPRO=/opt/devkitpro make`（devkitPro + libnx）
2. 部署：`python3 tools/switch_ctl.py` 的 `put()` 把 nro 推到 `sdmc:/switch/<name>.nro`
3. 真机：相册 → hbmenu → 选中该 nro
4. 读结果：日志写在 `sdmc:/switch/<name>.log`，用 sysmodule 的 `GET` 命令读回
