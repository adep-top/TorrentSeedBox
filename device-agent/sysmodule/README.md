# tseed-sys —— Switch 常驻 sysmodule（P3 底座）

当前版本 **v14**。以 TorrentShopNX 为业务底座，但本目录只负责「常驻 + 可观测 + 可远程更新」，
下载/安装逻辑后续接入。

## 部署形态

- 内容号：`010000000000bda2`（借用 MissionControl 的 npdm 作底座，只替换 pid 与 name）
- 启动方式：`atmosphere/contents/010000000000bda2/flags/boot2.flag` 存在即开机启动
- 产物：`main` + `main.npdm` 打成 PFS0 的 `exefs.nsp`，约 136 KB
- 用 `tools/switch_ctl.py deploy <nsp>` 远程推送，无需拔卡、无需 FTP

## 远程命令（TCP 8099，换行结尾）

| 命令 | 说明 |
|---|---|
| `PING` | 返回 `PONG v14 sd= wok= lines= sent= ql= reopen= conns= jobs= peer= up=` |
| `PUT <path> <size>` | 紧接着发 size 字节，写入该路径 |
| `GET <path> [off] [len]` | 先回 `OK <off> <len>`，再发原始字节 |
| `CPY <src> <dst>` | 卡内复制（用于「暂存 → 安装」两段式） |
| `LS <path>` | 列目录，逐行 `F/D name size`，以 `END` 结束 |
| `DEL <path>` | 删文件 |
| `REBOOT` | `bpcRebootSystem()` 远程重启 |

UDP 9999 同时回传日志；**对端地址从最近一次 TCP 连接自动学习**，网段变化也不会失联。

## 线程模型（v14）

- `tcp`：只做 accept、读第一行；`PING`/`REBOOT` 就地应答，其余进 4 深度队列
- `worker`：单线程串行执行 `PUT/GET/CPY/LS/DEL`
- `writer`：延后 60 s 起，把日志补写到 `sd:/switch/agent/sys14.log`
- 三个线程都用**静态栈**，不走 `threadCreate(NULL)` 的堆分配

这样即使某条 fs 命令永久阻塞，也只会卡住 worker，`PING` 与 `REBOOT` 仍然可用。

## 踩过的坑（都有真机证据）

1. **堆不能大**：32 MB 静态 BSS 会让 sysmodule 在启动阶段数据中止（`2168-0002 / 010000000000bda2`），4 MB 稳定。
2. **`fsFsCreateFile` 不要带 size**：带 size 预分配会在某些目录下永久阻塞，改成「创建 0 字节 → 打开 → `fsFileSetSize`」。
3. **`fsFileWrite` 不会追加**：`FsOpenMode_Append` 不生效，必须自己算 offset。
4. **写目标文件前必须先 `SetSize`**：否则越过 EOF 写会失败（`CPY` 就是这样被卡住的）。
5. **UDP 失败要能自愈**：早期版本一次 `sendto` 失败就把 `send_ok` 永久置 false，日志从此全哑。
6. **`fsdevMountSdmc` 恒返回 `0x559`**：devoptab 在 sysmodule 里不可用，一律走 `fsOpenSdCardFileSystem`。
7. **多个 content 目录同时带 `boot2.flag` 会一起启动**，排查时先只留一个，否则蓝屏来源无法定位。

## 构建

```bash
# 在 VM 的 devkitPro chroot 内
cd /tmp/sysv14 && make -f Makefile.sysmodule TARGET=syA \
  CONFIG_JSON=tseed-sys-a.json BUILD=build-A EXTRA_CFLAGS="-DHAVE_BPC" -j4
```

`sys_main.c` 与 `Makefile.sysmodule`、`tseed-sys-a.json` 需放在 `source/` 与工程根目录；
`make` 产出 `syA.nso`，再与 `main.npdm` 手写 PFS0 打包为 `exefs.nsp`。

## ⚠️ 打包 nsp 的致命细节（2026-12-21 踩过）

PFS0 的条目是 **24 字节/条**：`u64 offset | u64 size | u32 nameoff | u32 0`，
header 的第三个字段必须是**真实的字符串表长度**（不是 0）。

写成 20 字节条目或 stsize=0 时，Atmosphère 的 loader 会**静默跳过整个模块**继续开机：
没有蓝屏、没有崩溃报告、桌面一切正常，但进程不存在，TCP 8099 一律 `Connection refused`。
这种失败最容易被误判成"代码写崩了"。

一律用 `pack_nsp.py` 打包，打完用 hactool 验一遍：

```bash
python3 pack_nsp.py main.nso <已知可用的模板.nsp> out.nsp
hactool -t pfs0 out.nsp    # 必须能打印 Title ID 与两个文件
```
