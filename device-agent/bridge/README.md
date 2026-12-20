# tseed-bridge（Switch 端 applet 伴生）

## 它解决什么问题

纯 sysmodule 没有 applet 上下文，`pmshellLaunchProgram` 在真机上恒失败
（nand `0x408`、sd `0xac47d802`、none `0xac000a08`）。真机上唯一能启动游戏的接口是
`appletRequestLaunchApplication()`，它要求调用方是 Applet / Application —— 也就是这个程序。

## 怎么跑

1. 把 `tseed-bridge.nro` 放到 `sdmc:/switch/tseed-bridge.nro`（控制台 `PUT` 或 FTP 都行）
2. Switch 上：**相册 → hbmenu → tseed-bridge**，停在它的界面（它会显示「TSEED BRIDGE v1」）
3. Web 控制台「已安装应用」里点某款游戏的「▶ 启动」

它会：读 `sdmc:/switch/agent/queue.txt` 第一行 → 消费掉 → `appletRequestLaunchApplication(tid)`
→ 系统把本 applet 关掉、把游戏拉起来。所以「游戏一起来 bridge 就没了」是设计，不是崩溃。

## 队列与心跳

| 文件 | 内容 | 谁写 |
| --- | --- | --- |
| `sdmc:/switch/agent/queue.txt` | 每行 `16进制TitleID 名字`，`#` 开头为注释 | Web（`POST /api/launch`） |
| `sdmc:/switch/agent/bridge.beat` | `tick 已启动次数`，每 2 s 刷一次 | bridge 自己（Web 据此判断它是否在前台） |
| `sdmc:/switch/bridge.log` | 每次启动的 tid/名字/返回码 | bridge 自己 |

按 `+` 键退出。

## 能力与边界

| 能做 | 不能做 |
| --- | --- |
| 按队列启动任意已安装游戏（含连续排队多款） | 游戏运行中再切下一款（applet 与 application 互斥） |
| 靠心跳让 Web 知道自己在不在前台 | 截屏/录屏：`appletSaveCurrentScreenshot` 返回 `0x0` 但系统拒绝且不落盘 |
| 与 sysmodule 通过 SD 文件解耦，互不依赖 | 绕过开机后的「选择用户」锁屏（那在 sysmodule 之前发生） |

## 构建

devkitPro + libnx：

```bash
export DEVKITPRO=/opt/devkitpro
make            # 产出 tseed-bridge.nro
```

探针版本在 `../probe/tlaunch/`（就是它第一次证明了 `appletRequestLaunchApplication` 可用）。
