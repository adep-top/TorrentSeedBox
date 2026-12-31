# type-001 · 清零 mypy 基线并启用 typecheck 门

## 1. 背景与动机

[任务单](../../.tasks/type-001.md)要求把已登记的 typecheck 门从红色清到零错误。此前 `conftest.py` 被解析成两个模块，mypy 以 2 退出。补齐包根后检查能跑完，**本轮仍为 exit 1，382 条错误，涉及 57 个文件**。其中 161 条来自同一种测试客户端访问方式。先修共享类型边界，再改调用点，可以减少重复工作，也能避免把真实的返回值错误混入批量替换。

本文是 2026-12-31 的实施计划。只采集了 mypy 基线和导入路径对照数据。pytest、ruff 与文档门的状态引用[门表实跑记录](../gates.md#接入实跑记录)，本轮未重跑。以下修复、验收及门表更新均待实施。

## 2. 目标与非目标

- 保留 `cd service && .venv/bin/mypy .` 全量入口，在 app 和 tests 都受检的前提下达到 exit 0。保持全量 pytest 和 ruff 绿，保留现有测试和业务行为，按实测结果更新门表。
- 实施范围按任务单 `touches` 限定为 `service/app`、`service/tests`、`service/pyproject.toml` 和 `docs/gates.md`。范围外的关联项见 §8，未拍板前不改。
- 不升级 Python 或框架，不推行全仓 strict，不调整接口、数据库、设备协议、CI 或部署。没有证据表明统一补全无注解函数能消除本轮主因。

## 3. 现状核实

### 3.1 如何复核

仓库 HEAD 为 `9044b00eb26d9353c08287357f1e48dc0536ff43`，采样前工作区干净。下文 `app/`、`tests/`、`pyproject.toml` 相对 `service/`，`tools/` 相对仓库根。实跑 `.venv/bin/mypy --version` 为 `mypy 2.5.0 (compiled: yes)`。在仓库根执行 `cd service && .venv/bin/mypy .`，末行如下。

```text
Found 382 errors in 57 files (checked 101 source files)
```

按每条 `: error: ` 计数，排除 note 和汇总。按路径和末尾方括号错误码交叉统计，同一行可有多条，如 `app/maintenance.py:384` 有两条 `dict-item`。复核者可在独立 shell 从仓库根采样，先记录原始退出码，再聚类。

```bash
cd service || exit 1
log=$(mktemp)
.venv/bin/mypy . >"$log" 2>&1
rc=$?
tail -1 "$log"
printf 'exit %s\n' "$rc"
awk '/: error: / {split($1,p,"/"); print p[1], $NF}' "$log" | sort | uniq -c | sort -nr
awk -F: '/: error: / {print $1}' "$log" | sort | uniq -c | sort -nr
```

`pyproject.toml:39–45` 指定 Python 3.11、`check_untyped_defs = true`、`warn_unused_ignores = true`、`disallow_untyped_defs = false`、`explicit_package_bases = true` 和 `mypy_path = "."`。保留这些设置的效果。[门表第 15–20 行](../gates.md#接入实跑记录)中，最近一次 tests 为 727 collected、exit 0、无 FAILED，lint 为 exit 0。表头的历史 302 passed 不作本轮样本量。

### 3.2 错误码与文件分布

| 错误码 | app | tests | 合计 |
| --- | ---: | ---: | ---: |
| attr-defined | 2 | 167 | 169 |
| arg-type | 55 | 9 | 64 |
| union-attr | 27 | 19 | 46 |
| unused-ignore | 14 | 14 | 28 |
| misc | 2 | 15 | 17 |
| func-returns-value | 0 | 13 | 13 |
| index | 2 | 10 | 12 |
| assignment | 11 | 0 | 11 |
| call-overload | 10 | 0 | 10 |
| dict-item | 3 | 0 | 3 |
| return-value | 2 | 1 | 3 |
| import-not-found | 0 | 2 | 2 |
| operator | 2 | 0 | 2 |
| str-unpack | 1 | 0 | 1 |
| var-annotated | 0 | 1 | 1 |
| **合计** | **131（21 文件）** | **251（36 文件）** | **382（57 文件）** |

前三码共 279 条，占 73.0%。本轮 `name-defined`、`no-untyped-call`、`import-untyped` 均为 0。文件按各域错误数降序列到 10 条以上。

| app 文件 | 条数与主要错误 | tests 文件 | 条数与主要错误 |
| --- | --- | --- | --- |
| observability.py | 29，含 19 arg-type | test_bundles.py | 71，全为 attr-defined |
| nsz_convert.py | 16，含 7 call-overload、5 arg-type | test_media_sync.py | 40，含 36 attr-defined |
| tasks.py | 15，含 13 arg-type | test_media_auto_sync.py | 23，含 9 unused-ignore、8 func-returns-value |
| devices.py | 15，含 6 unused-ignore、3 call-overload | test_devices.py | 21，全为 attr-defined |
| config.py | 13，7 union-attr、6 arg-type | test_device_log_fetch.py | 11，全为 attr-defined |
| 其余 16 文件 | 43 | test_download_queue.py | 11，全为 union-attr |
| — | — | 其余 30 文件 | 74 |

### 3.3 共同根因与反例

- **客户端边界。** 逐行比对诊断与 `client.app.state`，13 个文件的 161 个位置完全一致，占总数 42.1%。例见 `tests/test_bundles.py:472–474`、`tests/test_media_sync.py:95`、`tests/test_devices.py:779`。本机 Starlette 的 `starlette/testclient.py:447,459–464` 接受 ASGI 应用并保存可调用对象，静态类型不承诺有 state。`app/main.py:446` 的工厂实际返回 FastAPI，见 `tests/conftest.py:50–52`。另 6 条测试 attr-defined 来自 `pytest.raises(Exception)` 后读取 status/code（`tests/test_security_ratelimit.py:27–30`、`tests/test_security_ratelimit_shared.py:40–47`），实际抛出 `ApiError`（`app/ratelimit.py:55,129`）。
- **可空值与重复取值。** `app/config.py:353–356,473,481` 在条件和结果两处调用 get，前一次判型不能保证后一次非空，连带 13 条。相同形态见 `app/alerts.py:178–179`、`app/maintenance.py:506–507`、`app/diag_log_cache.py:131`、`app/tasks.py:833–839`。另一类是确实允许空结果，`app/engine.py:83,1078` 的 status 返回可空快照，`tests/test_download_queue.py:71–72` 等 19 处直接读 state，和客户端问题分开处理。
- **签名与数据结构。** `app/tasks.py:438–457` 的 _view 要求 Mapping，12 个调用点传 sqlite3.Row（如 865、974、1217）。`app/observability.py:117–130` 允许空样本返回 None，14 处 round 接收可空值（如 518–525、1118–1123）。同文件 468 声明二元组，551 返回三元组，585、612 按三个值解包，合计 3 条。`app/nsz_convert.py:429–457` 把两种计划写成同一 `dict[str, object]`，丢失 entry 和数值字段类型，导致 3 条 assignment 和 7 条 call-overload。另 5 条参数错误来自自定义读写器与 BinaryIO 的差异，剩下 1 条来自 224、239 的 object 成员访问。
- **测试替身与生成器。** 15 条测试 misc 均是 yield 函数标成产出值或 None，如 `tests/conftest.py:50,56`、`tests/test_prune_device_events.py:49–54`、`tests/test_security_ratelimit.py:17–20`。13 条 func-returns-value 均误用 append 的返回值，如 `tests/test_media_auto_sync.py:132` 以 append 接 or，`tests/test_nsz_convert.py:324` 还让回调返回元组。前者同一行另有 unused-ignore。
- **导入路径。** `tests/test_docs_consistency.py:11–14` 和 `tests/test_prune_device_events.py:16–19` 在运行时插入仓库 tools 目录，两份脚本都在。仅对单次进程执行 `cd service && MYPYPATH=../tools .venv/bin/mypy .`，得到 **exit 1，381 条 / 57 文件，仍检查 101 个源文件**。逐条对照，仅这两个 import-not-found 消失，新增 `tools/prune_device_events.py:214` 的 arg-type（`int(cursor.lastrowid)` 收到 `int | None`）。单补路径净减 1，不能据此宣布清零。

## 4. 方案分步

### 4.1 派单与验证方式

按 [AGENTS.md §3、§5、§10](../../AGENTS.md) 领单、隔离 worktree、记录实施前 SHA、环境版本及全量基线。每批按根因处理，同文件内顺带清理命中的冗余 ignore。下面的数字是本轮诊断归属，预估修复量按原诊断计，不保证一次修改净减同样多。出现连带错误要记录增减明细，不能以别处少报抵消新增错误。

每批都执行以下三条，从仓库根分别起 shell。第一条以 A1 为例，其他批次把用例路径替换为表中最后一列，多文件以空格分隔，花括号按 zsh/bash 展开。每轮合并后另跑 §5 全量验收。G 批直接执行 §5。

```bash
cd service && .venv/bin/pytest -q tests/test_{config,maintenance,diag_log_refresh,diagnostic_pack}.py
cd service && .venv/bin/mypy .
cd service && .venv/bin/ruff check .
```

### 4.2 先收敛 app

| 批次与原错误数 | 修复边界与要保留的行为 | 45 分钟单 | 定向 pytest 用例 |
| --- | --- | --- | --- |
| A1 配置和缓存 30 | config 13、alerts 5、maintenance 7、diag_log_cache 3、diagnostic_pack 2。局部变量只取一次再判型，保留空字典回退。单独约束 summary 的映射类型（maintenance:384），同时判定 log_cache 与结果（diagnostic_pack:272–290）。 | 可，1 单 | `tests/test_{config,maintenance,diag_log_refresh,diagnostic_pack}.py` |
| A2 统计值 29 | observability 先修 14 处 round、成对样本（1032–1044、1073–1075）和可空速率（1437、1439），保留空值与有效零值。再修三元组、浮点上下界（99、190）和告警字典（1768–1993）。 | 拆 17 + 12，串行 | `tests/test_{observability,channel_trend,health_panel}.py` |
| A3 数据库行 18 | tasks 15，_view 显式接收实际可按列访问的 Row 和既有 Mapping，并收窄 variants。bundles:253,914 与 notifications:230 共 3 处确认 INSERT 后 lastrowid 非空，缺失走明确失败路径，禁止虚构 ID。 | 可，1 单 | `tests/test_{tasks,download_queue,bundles,notifications}.py` |
| A4 目录元数据 10 | catalog 6、collections 2、contentmeta 1、library 1。分离可空查找值与循环变量（catalog:2176,2188,2289、collections:202），收窄文本和列表、检查 catalog:701 插入 ID，给目录项区分文件大小和文本（library:217–224）。 | 可，1 单 | `tests/test_{catalog,collections,library,app_library}.py` |
| A5 设备快照 15 | devices 的 prefix 字段按生产者形状校验（2425–2452），明确时间偏差、平均值、错误文本和文件大小分支（195、3447、3610、3945–3989），保留已知大小可跳过 LS 的行为，删 6 条失效忽略。 | 可，1 单，优先复测两条取大小路径 | `tests/test_{devices,device_log_fetch,engine}.py` |
| A6 转换边界 16 | nsz_convert 先用 kind 区分两个 TypedDict，消除 10 条并复查 338、361、370 的旧忽略。再按实际 read/seek/tell、write 签名定义最小 Protocol，给已有 encrypt 调用精确接口，保持流式、整包及校验逻辑不变。 | 拆 10 + 6，串行 | `tests/test_nsz_convert.py` |
| A7 接口签名 13 | main 5、shares 3、onboarding 1、settings 2、media 1、trackers 1。按只读 scope、实际 JSONResponse 和模板占位值修签名（main:248,619,2475–2481、onboarding:141–155,168），保留 201、响应体和 OpenAPI 契约。Range 哨兵收窄为 Literal（shares:519–528,570–599），保留 416 分支。删本组冗余忽略。 | 可，1 单 | `tests/test_{api,bundles,shares,onboarding,settings_ws_spa,media,trackers}.py` |

A1–A7 共 **131 条**，文件不重叠，可并行。A2、A6 各由一位负责人按顺序处理两单。A5 若需调整 `app/engine.py` 的 prefix_info 契约，先确定该文件的唯一负责人，并在 T5 复核 `tests/test_engine.py:429`，避免重复计数。

### 4.3 再收敛 tests 与门表

| 批次与原错误数 | 修复边界与要保留的行为 | 45 分钟单 | 定向 pytest 用例 |
| --- | --- | --- | --- |
| T1 fixture 15 | 按产出类型标为 `Iterator[T]`，包括连接、路径和 `Iterator[None]`。保留 yield 前后的初始化和清理。由此批独占 conftest，提供共享的 `app_for(client: TestClient) -> FastAPI`，在返回前用 isinstance 检查同一个 client.app。 | 可，1 单 | `tests/test_{api,app_library,backups,channel_trend,health_panel,maintenance,media_auto_sync,observability,onboarding,prune_device_events,security_ratelimit,security_ratelimit_shared,security_ratelimit_concurrency,standalone_auth}.py` |
| T2 FastAPI 状态 161 | 用 T1 助手在消费点取得原应用，优先在函数内复用。只改 fixture 返回注解无法改变显式 TestClient 参数。按 bundles 71、media_sync 36、其余 11 文件 54 分开，复核同一实例及生命周期。 | 拆 3 单，可并行 | 依次为 `tests/test_bundles.py`、`tests/test_media_sync.py`、`tests/test_{devices,device_log_fetch,diag_log_refresh,shares,diagnostic_pack,device_job_timeline,maintenance,collections,security_acl,media,catalog}.py` |
| T3 替身与可空结果 34 | media_auto_sync 22，余下 maintenance 5、media_sync 4、nsz_convert 2、backups 1。用具名函数先记录调用再显式返回，保留回调顺序，对 state、terminal 先断言存在再索引，修正模拟超时返回 None 的注解（media_sync:307–318），清 10 条失效忽略。 | 拆 22 + 12，可分开 | `tests/test_media_auto_sync.py`、`tests/test_{maintenance,media_sync,nsz_convert,backups}.py` |
| T4 状态与异常 25 | 19 次 status 读取各自保存快照并断言非空，保留每次状态变迁后的重读。6 条异常属性改用具体 ApiError，保留 429 与错误码断言。 | 可，1 单 | `tests/test_{download_queue,settings_ws_spa,tasks,security_ratelimit,security_ratelimit_shared}.py` |
| T5 参数与容器 14 | auth 4、gateway_logout 6 用 TypedDict 或显式形参约束用例字段和转发参数（75–86、31–32）。再处理 admin_access:78 空容器、observability:518 Mapping、engine:429 嵌套列表、trackers:154 旧忽略。 | 可，1 单 | `tests/test_{auth,gateway_logout,admin_access,observability,engine,trackers}.py` |
| T6 本地模块 2 | 按 §8 决策保留当前根并追加 tools 搜索路径，核实两个导入都解析到仓库脚本。新增的 1 条另记，修复后再验收。仅此批改 mypy 配置。 | 路径与复核 1 单，跨目录另计 | `tests/test_{docs_consistency,prune_device_events}.py` |
| G 全量验收 0 | 审阅全量 diff 和所有剩余 ignore，实跑后更新门表 typecheck 行并追加日期、版本、受检数、命令和退出码，保留历史红记录。更新后复跑 §5。 | 预留 1 单，受全量耗时影响 | §5 四条命令 |

T1–T6 共 **251 条**。先合 T1，再并行 T2、T4、T5 和 T3 的 22 条。T3 余下 12 条等 T2 的 media_sync、maintenance 改动落定。T6 在 T1 后单独集成，避免其他批次基线因路径变化而漂移。G 最后独占门表。

合计 **14 批（7 批 app、6 批 tests、1 批收口），计划 19 个 45 分钟工作单**，满额约 14 小时 15 分钟人时。按重复修改量、共享文件和定向验证估算，未实测单批耗时，未含待拍板的外部单、排队或衍生诊断。时间不足按同一文件串行续单，保留差异与剩余诊断，不能省略验证。


## 5. 验收判据

**中间检查。** 每单目标诊断消失，定向 pytest、全量 ruff 均 exit 0。对照每次全量 mypy 的路径、错误码和消息，行号跟随 diff 校正。未清完允许记录 exit 1 的进度，exit 2 表示检查未完成。每轮合并都要保持全量 pytest exit 0、无 FAILED，核查收集数与既有节点，不能靠少跑用例达标。

| 检查点 | 按原始诊断推算的剩余数 | 必须核对 |
| --- | ---: | --- |
| A1–A7 完成 | 251 | app 清零，tests 无新增未解释错误 |
| T1、T2 完成 | 75 | 测试生成器 misc 与 ASGI state 错误都清零 |
| 再完成 T3–T5 | 2 | 仅剩两个本地导入，28 条 unused-ignore 全部消除 |
| T6 补路径后、外部项未处理 | 1 | 若与对照一致，仅剩 tools/prune_device_events.py:214，门仍红 |
| G 收口 | 0 | 全量通过，历史记录与新结果可追溯 |

并行时按实际合入的批次重算，表中数字只用于核账。最终从仓库根分别执行下列命令，保存每条真实退出码。

```bash
(cd service && .venv/bin/mypy .)
(cd service && .venv/bin/pytest -q)
(cd service && .venv/bin/ruff check .)
node scripts/doc-gate.mjs
```

按[任务单 Gherkin](../../.tasks/type-001.md#验收gherkin)逐项验收。

1. **typecheck 门实跑绿。** mypy exit 0、0 errors，核查原 101 个受检源文件仍在覆盖范围内。数量变化逐项解释，不能只看总数。
2. **清理过程不破坏测试基线。** 全量 pytest exit 0 且无 FAILED，对照 727 collected。ruff exit 0，文档门 exit 0 且 budget ≤ 8000 字符。
3. **不得用掩盖代替修复。** 以实施前 SHA 对整个变更集做 `git diff <起点SHA> --` 和 `git diff --stat <起点SHA> --`，并用 `git status --porcelain` 补查新增文件。检查 files/exclude、模块覆盖、依赖与测试节点，逐行复核 `rg -n 'type: *ignore' service/app service/tests` 的全部结果，满足 §6。

依 [AGENTS.md §3、§10](../../AGENTS.md) 在各门绿前只交接隔离差异及证据，不提交红门版本。提交说明含 `[type-001] .tasks/type-001.md`、四门与各场景实测、目录/跨域/schema/依赖影响及回滚方式。提交后 `git status --porcelain` 应为空，`git show --stat` 对齐已批准的 touches。

## 6. 红线与不做的事

- 不启用 `ignore_errors`，不通过 files、exclude、跳过导入、关闭错误码、降低现有检查强度、批量 `Any` 或无依据 cast 消音。保留 app 和 tests 的完整检查，不删除断言、不引入 skip/xfail 抵消回归。
- 本轮静态扫描共 36 处 `# type: ignore`，28 处被报未使用，直接删除并复跑。另 8 处也须逐一删除或紧邻写明具体理由。除 A6 的 3 处，余下是 `app/engine.py:131`、`tests/nsz_fixture.py:107`、`tests/test_backups.py:150`、`tests/test_bundles.py:1298`、`tests/test_trackers.py:360`。分别检查可选导入、关键字参数、方法替身及空引擎前提。保留时须精确到错误码，说明运行时保障和无法用普通类型表达的原因。
- **本轮不建议任何 per-module override。** 两条缺失导入均有本地源码，路径修复能让检查器读到真实签名。屏蔽 import 或跳过该模块会漏掉已验证的第 214 行问题。客户端、可空值、生成器和读写器都有可表达的契约，不能按测试目录或包放宽。若后续确有第三方缺型，先核实已安装版本、匹配的内联类型或 stub，安装后须证明调用仍被检查。任何拟议局部例外须另列准确模块、诊断证据、替代方案、覆盖损失和撤销条件，提交协调者决定。

## 7. 回滚锚点

本稿以 `9044b00` 为复核锚点。实施前重新记录 `git rev-parse HEAD`，如已变化，先刷新文件行号和聚类。每批留存起点 SHA、独立差异、原始输出和定向测试结果。未提交时在隔离区只撤本批差异，先撤依赖方再撤共享助手。已提交时对本任务提交按逆序 `git revert`，避免覆盖并行工作。

路径与外部修复联动回退，保留原有包根设置。若回滚使门再次变红，同步恢复门表当前状态并追加回退实测，保留历史。复跑 §5 并与对应锚点比较，回到本稿基线意味着 382 条错误、exit 1，不能标绿。

## 8. 待拍板点

以下 **3 项** 由协调者决定。前两项涉及任务边界，第三项涉及开发环境的长期维护成本。

1. **T6 如何覆盖仓库工具。** 建议先为 `tools/prune_device_events.py:214` 明确授权扩展 touches 或另立前置单，验证写审计后的 ID，再将 `mypy_path` 配为保留 `.` 并追加 `../tools` 的列表，复测审计与 dry-run。若维持原范围且外部文件未修，保留红门并登记依赖，不能以禁查 tools 或只在本机设置环境变量交付。
2. **谁同步门状态。** `AGENTS.md:26` 仍写明 382 条、当前红，任务单只允许更新 `docs/gates.md`。可在 G 前扩展文档范围，也可由协调者另单同步 §3 及所需进度记录。应与门表同轮交付，保持命令集合一致。
3. **libtorrent 的类型边界。** `pyproject.toml:11` 固定运行依赖，本机 `.venv/bin/python` 的 `find_spec("libtorrent")` 返回 None，`app/engine.py:123–133` 延迟导入且已有单行 import-not-found 忽略。本轮没有证据证明该库没有可用 stub。可保留这一处并紧邻说明容器与本机差异、导入失败路径和复核条件，或另单在匹配环境核实类型支持并移除忽略。后者需额外环境验证，不计入 382 条净修复，不默认引入新依赖。

## 协调者拍板（2026-12-31）

- **#1 tools 范围**：扩展 type-001 `touches` 纳入 `tools/`（含 `prune_device_events.py`），门覆盖全仓 Python 面，不留死角；`mypy_path` 按规划 T6 方案保留 `.` 并追加 `../tools`（修改 `service/pyproject.toml` 属任务单 touches）。
- **#2 门状态同步**：type-001 文档范围扩为 `docs/gates.md` + `AGENTS.md` §3，与门表同轮交付，保持命令集合一致。
- **#3 libtorrent 边界**：保留 `app/engine.py` 的单行 import-not-found 忽略并加紧邻说明（容器与本机差异、导入失败路径、复核条件：libtorrent 一旦装 stub/类型支持即移除该忽略）；不引入新依赖，不另立环境验证单。
