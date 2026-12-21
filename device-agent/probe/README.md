# device-agent/probe

放「一次性探针」的目录：每个子目录是一个最小可跑的 Switch 程序（nro 或 sysmodule），
只用来在真机上验证某个 API 能不能用，验证完把结论写回 `../sysmodule/README.md`，
代码留档避免以后重复踩。

## 已有探针

| 目录 | 验证什么 | 结果 |
| --- | --- | --- |
| `tlaunch/` | applet 上下文能不能启动已装游戏（`pmshellLaunchProgram` / `appletRequestLaunchApplication`）、能不能截图（`appletSaveCurrentScreenshot`） | 待真机 |
| `sshots/` | applet 上下文截图 API 逐条返回码：`perm`（`appletSetScreenShotPermission`）、`applet_save`（`appletSaveCurrentScreenshot`）、`capssu_init`/`capssu_save`（`caps:su` 1280×720 RGBA 图案缓冲）、`capsu_init`（`caps:u` 只读相册服务能否打开） | 待真机（devkitPro 容器构建通过：`sshots.nro` 155,648 B，sha256 `f50d6b19e0561edde6ce9f4836d6b9d0422cf3fae0b6867e14793cdd7ebe161d`；本轮 Switch 休眠离线未部署未运行） |

## 跑法

1. 构建：容器内 `bash device-agent/tools/build_in_docker.sh probe`（等价手动 `DEVKITPRO=/opt/devkitpro make`，devkitPro + libnx）
2. 部署：`python3 tools/switch_ctl.py` 的 `put()` 把 nro 推到 `sdmc:/switch/<name>.nro`
3. 真机：相册 → hbmenu → 选中该 nro
4. 读结果：日志写在 `sdmc:/switch/<name>.log`；摘要写在 `sdmc:/switch/agent/shot_probe.txt`（`sshots/`），用 sysmodule 的 `GET` 命令读回
