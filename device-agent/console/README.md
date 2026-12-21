# Tseed 控制台（P4 Web 控制面）

> 第一次使用？先看面向小白的 [上手指南](../GUIDE.md)：前置条件、SD 卡部署、启动控制台、
> 添加设备和日常操作都有逐步说明。本文偏实现与接口说明。

一台电脑上跑的控制台，用来把库里的游戏推到任意一台开着 `tseed` sysmodule 的 Switch 上，
设备端自己下载 + 安装，装完主页就有图标。零第三方依赖，只用 Python 标准库 + 一个单页 HTML。

## 启动

在仓库根目录打开终端：

```bash
python3 device-agent/console/app.py \
  --port 8088 \
  --library /path/to/你的游戏库目录 \
  --public-host 192.168.1.23 \
  --content-port 8899
```

然后浏览器打开 `http://127.0.0.1:8088`（或 `http://<电脑局域网IP>:8088`）。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--host` | `0.0.0.0` | 监听地址；只在本机用可改成 `127.0.0.1`（控制台无登录校验，见上手指南 §9） |
| `--port` | `8088` | 控制台自己的端口 |
| `--library` | 控制台目录下 `library/` | 游戏库根目录，会递归找 `.nsp` / `.xci` |
| `--public-host` | `192.168.2.1` | **Switch 能访问到的本机地址**，会被拼进下载 URL。写错设备端就下不动（最常见是写了 `127.0.0.1`） |
| `--content-port` | `8899` | 内容服务端口。控制台启动时会顺手拉起 `tools/http_range_server.py`；端口已被占用就直接复用，不报错 |
| `--assets` | `~/Movies/tseed-assets` | 素材库目录 |
| `--keep-file` | 关 | 安装完不删设备上的 `/switch/agent/push.nsp`（默认删） |

## 界面

- **设备**：名称 / IP / 在线状态 / 版本 / SD 可用 / 已运行秒数。点「移除」删掉该设备。
- **游戏库**：按目录分组显示，带搜索框和「只看本体」过滤（DLC/更新包多为 100KB 级，用体积粗筛）。
  每行右侧选设备 → 点「推送安装」。
- **任务**：进度条 + 状态 + 耗时。进度来自设备 `PING` 里的 `dl=done/total`，边下边涨。
- **控制台日志**：服务端事件流水。

## 设备文件（P6）

页面中部「设备文件」面板：选设备 → 输路径（或点 `/switch/agent`、`相册`、`SD 根` 快捷按钮）→ 打开。
目录可点进去；文件一行两个动作：**下载**（浏览器直接存盘）、**删除**（弹确认）。
「上传文件到当前目录」选本地文件后直接写进设备当前目录。

底层只用 v21 已有命令，不依赖新固件：

| 命令 | 用途 |
| --- | --- |
| `LS <path>` | 返回 `OK` + 每行 `F name size` / `D name 0` + `END` |
| `GET <path>` | 返回 `OK <size>` 头 + 裸字节，控制台边收边转发给浏览器 |
| `PUT <path> <size>` | 命令行之后紧跟 size 字节，设备回 `OK <...>` |
| `DEL <path>` | 回 `DEL rc=0x00000000` 表示成功 |
| `REBOOT` | 回 `REBOOTING` 后重启 |

## 已安装应用（P6 第二步，需设备端 v22+）

「已安装应用」面板：选设备 → 读取应用列表 → 每行给出名称 / TitleID / 本体版本 / 更新版本 /
DLC 数 / 位置（sd、nand），右侧「卸载」。标题栏顺带显示电量与剩余空间（`PWR`）。

- 名称不是从设备取的：设备端 `ns` 读接口返回 `0xe401`（见 sysmodule README），
  所以控制台用 `--library` 扫出来的文件名里的 TitleID 反查，库里没有的显示
  「（库里没有这个 TitleID）」，可按 TitleID 自行核对。
- 卸载是两段确认，服务端再要求 `confirm` 与 TitleID 完全一致；设备端按
  「本体 = 本体 + 更新、DLC = 单个 id」执行，存档不动。
- 实测：179 条应用 0.2 s 返回；删 `010081A00EE63001` 回
  `metas=1 contents=2`，本体与更新保留，重推 121 KB DLC 后恢复。

## 相册素材（P7 第一步）

「相册素材」面板：选设备 → 刷新 → 下拉框列出 `/Nintendo/Album/<年>/<月>/<日>` 里**真正有文件**的目录
（带条目数和体积）→ 表格列出当天图片/视频，可单个下载，也可「导出该目录为 zip」整包下载。

- 相册是三层目录（年/月/日），`dev_album()` 会往下钻到有文件的层，最多 3 层。
- 导出走服务端打 zip（`ZIP_STORED`，不压缩，jpeg/mp4 压了也没用），落在 `/tmp/tseed_exports/`，
  下载走 `/api/album/zip?name=`；视频多时这一步会慢，前端给了 15 分钟超时。
- 实测：`/Nintendo/Album/2020/10/17` 一张 86,163 B 的 jpg，导出 zip 86163 B，`unzip -l` 名字与大小都对。
- 空目录导出会直接报「这个目录里没有文件」，不会给个空 zip。

顺带把设备文件面板补上「新建文件夹」「改名（也能当移动用）」——对应设备端 v22 的 `MKDIR` / `MV`。

## 素材库（P7 第二步）

「相册素材」面板多了一个「收集到素材库」：选中某天的目录 → 起个名字（建议游戏名）→
设备上的文件被拉进素材库，改名成 `<名字>-<时间>-编号.<ext>`，一组一个文件夹。

「素材库」面板列出所有组，每组一个「拼竖版视频」按钮：

- 纯图片 → 轮播 mp4（每张 2 秒，无音轨）
- 有视频 → 视频按顺序拼接
- 两种情况都统一转成 **1080×1920 竖版**（等比缩放 + 黑边填充），h264 / yuv420p / +faststart，
  手机直接能播、能发。
- 依赖本机 `ffmpeg`（这次实测 9.0.2）；素材库默认 `~/Movies/tseed-assets`，可用
  `--assets` 或 `POST /api/config {"assets": ...}` 改。

实测：相册那张 86,163 B 的 jpg 收集进来后拼片，产出 4.0 s、1080×1920、h264、25,796 B 的 mp4，
`ffprobe` 参数都对。

## HTTP API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/config` | 当前配置 |
| GET | `/api/library[?refresh=1]` | 库清单（`name` / `rel` / `size` / `url`），`refresh=1` 强制重扫 |
| GET | `/api/devices` | 设备列表，每次请求都会实时 PING + INFO |
| POST | `/api/devices` | 新增设备 `{"ip":"10.0.99.229","name":"客厅 Switch"}` |
| POST | `/api/devices/remove` | 移除设备 `{"ip":"..."}` |
| POST | `/api/push` | 推送 `{"ip":"...","url":"http://...","name":"...","remote":"/switch/agent/push.nsp"}` |
| GET | `/api/jobs` | 任务列表（含 `state` / `done` / `total` / `result`） |
| GET | `/api/events` | 最近日志行 |
| GET | `/api/fs?ip=&path=` | 列设备目录，返回 `{path, entries:[{name,dir,size}]}` |
| GET | `/api/fs/download?ip=&path=` | 把设备文件流式转发给浏览器（`Content-Disposition` 附件） |
| POST | `/api/fs/upload?ip=&path=` | 请求体就是文件内容，直接写入设备 |
| POST | `/api/fs/delete` | `{"ip","path","confirm"}`，`confirm` 必须等于 `path` 才执行 |
| POST | `/api/reboot` | `{"ip"}`，等价于发 `REBOOT` |
| GET | `/api/apps?ip=` | 已安装应用，返回 `{apps:[{tid,name,app,patch,dlc,storage}],count}` |
| GET | `/api/power?ip=` | 电量/充电/剩余空间，`raw` 里是设备原始回包 |
| POST | `/api/app/uninstall` | `{"ip","tid","confirm"}`，`confirm` 必须等于 TitleID |
| GET | `/api/album?ip=` | 相册里有文件的目录（年月日、条目数、字节数）；根目录自动探测 `emuMMC/SD00/Nintendo/Album` 与 `Nintendo/Album` |
| GET | `/api/album/export?ip=&path=` | 把一个相册目录打成 zip，返回下载地址 |
| GET | `/api/album/zip?name=` | 下载上面打好的 zip |
| POST | `/api/fs/mkdir` | `{"ip","path"}` → 设备 `MKDIR` |
| POST | `/api/fs/rename` | `{"ip","src","dst"}` → 设备 `MV`，改名和移动同一个接口 |
| GET | `/api/assets` | 素材库分组列表（文件数、字节数） |
| GET | `/api/asset/file?path=` | 下载素材或合成好的 mp4（只能访问素材库内） |
| POST | `/api/asset/pull` | `{"ip","path","tag"}` 把相册目录收进素材库 |
| POST | `/api/asset/compose` | `{"group","mode"}` 拼 1080×1920 竖版 mp4（`auto`/`mix`/`slideshow`/`concat`） |
| GET | `/api/scenes` | 场景列表（定义见 `docs/15` §11.2） |
| GET | `/api/scenes/<id>` | 单条场景完整定义 |
| POST | `/api/scenes` | 新建/更新场景；带已存在的 `id` 走更新，否则生成 `scene-<时间>-<序号>`；动作类型/TitleID 非法返回 400 |
| DELETE | `/api/scenes/<id>` | 删除场景 |
| POST | `/api/scenes/<id>/run` | 后台线程跑一次场景，返回 `{ok, scene_id}` |
| GET | `/api/runs` | 场景运行记录（最近 50 条），每步含 `state`/`started_at`/`finished_at`/`msg`/`output` |
| GET | `/api/scenes/<id>/runs` | 单条场景的运行记录 |
| GET | `/api/assets/<group>/manifest` | 素材组 `manifest.json` 只读（schema 见 `docs/15` §11.5） |

场景定义持久化在同目录 `scenes.json`（与 `devices.json` 同口径，不入库）。

## 实现要点 / 踩过的坑

- **`/api/fs/delete`、`/api/reboot`、新加的 mkdir/rename 一度全被插进了 `do_GET` 里**，
  表现是 POST 一律 `not found`；挪回 `do_POST` 后又因为插在 `body = self._body()` 之前，
  一调用就 `UnboundLocalError`，连接被掐断（curl 报 `空回复`）。写新路由时先确认自己在哪个方法里、
  `body` 有没有解析出来。
- **素材库默认路径别放 `/Volumes/data` 根**：该卷根目录对当前进程不可写（`PermissionError`），
  换成 `~/Movies/tseed-assets` 正常。
- **设备的 `DEL` 删不掉目录**：对空目录回 `DEL rc=0x00000202`，只能删文件。所以「删除文件夹」
  在控制台先不做，避免给出一个必然失败的按钮。

1. **进度条会显示上一次任务的残留值**：设备端 `PING` 里的 `dl=` 是全局状态，装完后一直停在上次的数值。
   所以任务开始时先 PING 一次记基线，之后只有数值变了（或 `dst=1` 明确在下载）才更新进度；结束时用
   `PUSH dl=X Y ...` 的结果回填最终 `done/total`。
2. **sysmodule 的 accept 会偶发丢一次连接**（`errno=113` 那类抖动），单发 PING 容易误判离线。
   所以 `ping()` 带重试；`/api/devices` 用「单次快探测 + 上次成功状态缓存」兜底，界面会把离线设备标成
   「N 秒前还在」，并允许照样点推送（服务端在 push 前会重试 4 次）。
3. **安装期间 `INFO` 不应答**：设备端除 `PING`/`REBOOT` 外的命令都进单线程 job 队列，所以进度只能用 `PING` 探。
4. **前端轮询要防重入**：5s 一次设备、3s 一次任务、4s 一次日志，慢请求叠起来会把页面拖死（表现为页面卡住、
   快照失败）。所有 fetch 带 15s 超时，同一类请求上一次没回来就跳过这一轮。
5. **中文路径**：库文件名带中文/空格/方括号，URL 一律 `quote()`，设备端按原样 GET 即可。
6. **内容服务端口冲突不致命**：8088 被占时控制台直接起不来（`Address already in use`）；
   8899 被占时只提示「已在运行」，复用旧实例。
7. **上传走原始请求体**：前端把 `File` 直接当 `body`，后端在 `_body()`（JSON 解析）之前拦截，
   否则二进制会被当 JSON 解析掉。
8. **列表里的文件名可能含空格**：设备端格式是 `F <name> <size>`，控制台按最后一列切分，
   不要按第一个空格切。
9. 重启控制台前记得 `pkill -9 -f "console/app.py"`；`pkill` 不带 `-9` 有时杀不掉监听线程。

## 已验证

- 推送 121 KB DLC（Boomerang Fu Fresh Flavors）：1 s 完成，`install rc=0 id=0x010081A00EE63001 type=0x82 contents=1`，临时文件自动清理。
- 应用列表 `/api/apps`：179 条（含系统组件），0.2 s；`/api/power` 电量 100%、`sd_free` 正常。
- 卸载 `/api/app/uninstall`：错 `confirm` → 400；对 `confirm` → 设备回 `metas=1 contents=2`，列表里 DLC 数 1→0，本体仍在。
- 推送 248 MB 本体（sxs-vivitter）：70 s 端到端，进度条 18%→99% 实时跳动，`install rc=0 id=0x01007EE01D93A000 type=0x80 contents=4`。
- 推送 26.8 MB 本体（Cult of the Lamb，设备息屏离线后自动续上）：`install rc=0 id=0x01002E7016C46000 type=0x80 contents=3`。
- 设备文件：`/switch/agent` 与 SD 根列目录正常；下载 `config.ini`（49 B）内容正确；
  上传 19 B 文本 → `OK rc=0x00000000`；删除带错误 `confirm` 被拒、正确 `confirm` 删除成功。


## 混剪（`mix`）：图片 + 视频按时间串成一条

`auto` 模式现在按组里的素材类型自己选：**既有图片又有视频 → `mix`**，只有图片 → `slideshow`，
只有视频 → `concat`（也可以显式传 `mode=mix`）。

- 顺序：按文件名排序（Switch 的时间戳命名天然就是拍摄顺序），视频和图片混在同一时间线上。
- 归一化：每段先转成 1080×1920 / 30 fps / yuv420p / 48 kHz 立体声，图片 `-loop 1 -t 2`，
  视频保留原声、没有音轨就补静音，这样 concat 不会因为参数不一致错位。
- 竖屏构图：横屏素材不塞黑边，改成「放大模糊背景铺满 + 前景等比居中」（`VERTICAL_VF`），
  否则一条竖屏片子里内容只有中间一条细横带。
- 落盘：中间片段和 `list.txt` 在 `_out/seg-<组名>/`，成片 `_out/<组名>-mix-<时间戳>.mp4`。

真素材实测（1 段 5 s 视频 + 8 张截图）：20.9 s / 1080×1920 / 30 fps / 602,097 B，合成耗时 5.2 s。

## 相册根目录按机器自动探测

真机踩过一次：这台机器是**文件版 emuMMC**，相册在 `/emuMMC/SD00/Nintendo/Album`，
而 `/Nintendo/Album` 只有一张 2020 年的旧图——按旧路径扫会得出「没有素材」的错误结论。

现在 `dev_album()` 按 `["/emuMMC/SD00/Nintendo/Album", "/Nintendo/Album"]` 顺序探测，
第一个有子目录的就用它，返回体里的 `root` 就是实际使用的路径。取素材全程走网络，
`POST /api/asset/pull` 拉 11 个文件（4.0 MB）实测 2.2 s，不需要 USB「管理相册」。

## 一键成片（v28）

`POST /api/oneclick {ip, day?}`：挑相册最新一天（或指定 `YYYY/MM/DD`）→ 全量拉回素材库 → 自动拼 1080×1920 竖版
mp4 → 返回 `{group, pulled, video{name,bytes,inputs,mode}, url, seconds}`，前端直接播 + 下载。

真机实测：11 个文件 / 4,039,507 B → 704,314 B 成片，全过程 **22.1 s**（含网络拉取与 ffmpeg 合成）。
「相册素材」面板上就是那颗「⚡ 一键成片」按钮。

## 启动游戏（v28，applet 伴生）

sysmodule 开不了游戏（见 `../sysmodule/README.md` 的 `RUN2` 扫描），真正能开的是相册里跑着的
`tseed-bridge`。控制台只负责写队列文件，不直接调任何启动接口。

| 接口 | 说明 |
| --- | --- |
| `GET /api/launch?ip=` | 返回 `{queue:[{tid,name}], bridge:{alive,tick,launched,reason}}`；`alive` 靠 `bridge.beat` 心跳 1.2 s 内是否变化判断 |
| `POST /api/launch {ip,tid,name,action}` | `action=now` 覆盖队列（立刻开这款）、`append` 追加到队尾、`clear` 清空 |
| `GET /api/fg?ip=` | 返回 `{fg:TitleID}`，全 0 = 没有前台应用（桌面/相册）；用来核对「启动是不是真的成功」 |

点「▶ 启动」后前端会轮询 `/api/fg` 最多 12 s：前台变成目标 TitleID 才算 ✅；
一直不变就提示「已发出请求但没切过去，游戏本体可能不完整」——因为 `appletRequestLaunchApplication`
返回 `0x0` 只代表系统受理，不代表游戏能跑。

界面：「已安装应用」每行有「▶ 启动 / +队列」，上方「检查驾驶舱」显示 bridge 是否在前台、已启动几次、队列内容。

前提：Switch 上先从相册打开 `tseed-bridge` 并停在前台；游戏一起来 bridge 会被系统关闭，
退出游戏回桌面后需要再点一次它的图标（这是 applet 与 application 互斥导致的，见 `docs/15`）。

## 场景编排（P8，`docs/15` §11 模型）

「自动化 · 场景」面板：把一次创作任务编排成**有序动作序列**，后台线程按顺序执行，不引入并发步骤。

动作白名单（后端校验，未知类型保存即 400）：

| 类型 | 作用 | 关键参数 |
| --- | --- | --- |
| `launch` | 经 bridge 队列拉起游戏，轮询 `last_launch.txt` 判成功 | `title_id`（16hex）、`name` |
| `wait` | 固定等待 N 秒，或等到设备上线 | `seconds` / `until=online` |
| `pull_album` | 把相册目录收进素材库并写 manifest 骨架 | `path`、`tag`、`day`、`filter` |
| `compose` | 对指定素材组合成竖版 mp4，回填 manifest `output` | `group`、`mode` |
| `exit_app` | 发 `APP EXIT` 经 pgl 强杀当前前台应用（真机闭环见 13 D17）；桌面无前台应用时提示未终止 | 无参数 |
| `note` | 写一条标注进运行记录（有素材组时追加到 manifest `notes`） | `text` |

- 失败策略：`abort`（默认）任一步失败即中止，后续步骤留 `pending`；`continue` 失败步标 `skip` 继续。
- 每步状态 `pending → running → done/skip/fail`，开始/结束/失败都写进 `/api/events` 同源日志；运行记录只落内存与事件流，不入库。
- 无真机时动作返回明确错误（如「设备离线」），执行线程不崩。

### 素材 `manifest.json`

每组素材目录下一份 `manifest.json`（schema 见 `docs/15` §11.5）：`pull_album` 入库时写骨架
（`scene`/`device`/`captured_at`/`source`/`spec`/`inputs`，图片 `duration_sec=null`，视频尽力读时长、读不到留 `null`）；
`compose` 成功后回填 `output`（`file`/`mode`/`seconds`/`bytes`/`inputs`）。素材库每行有「manifest」按钮只读查看。
`exit_app` 为 pgl 强制退出（强杀后系统可能弹「软件已关闭」错误框，需按 OK 关弹窗；非干净退出）；主动截屏/连拍/录屏按 §11.3 边界不做。
