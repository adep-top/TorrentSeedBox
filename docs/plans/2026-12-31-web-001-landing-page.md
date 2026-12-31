# web-001 · 首页形态判定与测试修复计划

## 1. 背景与动机

[任务单](../../.tasks/web-001.md)与[门表实跑记录](../gates.md)记载，2026-12-31 全量 pytest 退出码为 1，仅两条首页测试失败。它们要求独立 HTML，但本机 FastAPI 的 `GET /` 返回了带 JS、CSS 引用的 SPA 入口。同一份源码的测试结果会受本地是否留有前端构建产物影响。

**判定：有可读的构建入口时优先服务 SPA，缺少入口时保留 standalone 最小页。** 2026-12-19 的 S6 提交明确引入这两条路径。修复应为测试指定各自的静态目录，保持线上行为。本稿只做静态核实，下面的实施与验收均待执行。

## 2. 目标与非目标

- 让两个旧用例稳定验证无构建入口的 M1 页面，同时用可控的构建样本验证 SPA 入口及其资源确实由服务返回。一次 pytest 运行必须覆盖两种形态。
- 全量 pytest 恢复退出码 0，并按任务单回写依据与实测结果。无需开发机预先构建前端或清空已有产物。
- 范围限于 FastAPI 首页的响应契约。Vue 挂载后的交互、网关引流与登录、独立分享页、部署和发布流程均不变。

## 3. 现状核实

以 `9570a3d` 为源码基线，时间为北京时间。下表按提交顺序追溯。

| 时间 | 提交 | 路由、构建与测试的变化 |
| --- | --- | --- |
| 12-19 04:54 | `551c110`（S1） | `service/app/main.py` 的根路由直接调用 `render_landing_page()`。`test_api.py` 同步新增 `test_landing_page_standalone_html`，要求 HTML 含产品名且无 `/assets/`。 |
| 12-19 05:40 | `bd81a9f`（M1） | `service/app/web/share.py` 加入最小管理 UI，根响应加 `no-store`。`test_tasks.py` 新增 `test_landing_page_has_minimal_app_ui`，检查三个元素、任务 API 和无外部资产。 |
| 12-19 06:31 | `6ac4148`（S6，分叉点） | 引入 `Settings.frontend_dir`、`_index_html()`、SPA 优先返回和 `/assets/*`。Vite 将资源写到 `dist/assets`，Docker 将 `/web/dist` 复制到 `/app/static`。同次提交的测试变更只有新增 `service/tests/test_settings_ws_spa.py`，含指定临时目录的 SPA 用例。两条旧测试均未补上「无入口」前提。 |
| 12-19 06:43 起 | `5c7ddd7`、`de74480` | 前者增加资源 HEAD 及测试，后者将 `service/static/` 纳入忽略规则。追溯根路由至基线，S6 的选择顺序未变。12-28 的 `1e378e6` 调整网关与 Worker 的引流行为，未改 FastAPI 首页。 |

**意图与产物分开核实。** S6 同步写入的 [接口设计「静态资源与前端路由」](../05-api-design.md#静态资源与前端路由)明确写出无产物时根路径回退 M1。[进度记录](../12-implementation-progress.md)的 S6 实测写有首页 `id="app"`、`/assets/index-*.js|css` 和 JS 请求 200。源码模板 `service/web/index.html` 引用 `/src/main.js`，带哈希的 URL 来自 Vite 构建。所有本地可达分支的 `service/static/`、`service/web/dist/` 均无产物提交记录，不能给某个哈希文件指定首次提交。

**本机失败路径。** `service/tests/conftest.py` 的 `settings` 直接实例化 `Settings`，未传 `static_dir`。`service/app/config.py` 的 `frontend_dir` 因而指向 `service/static`。其中 `index.html` 引用的 `index-BwBor1Hb.js` 和 `index-DxUgUQD1.css` 与报错一致，两个文件都在 `assets/` 下。本机 `service/web/dist` 的文件名不同。[Web 评审 §0.1](../18-web-ui-review.md)使用的是后者，文中的 standalone 指鉴权模式。[CI 与 Release §1](../16-release-and-ci.md)及两个工作流表明，CI 后端与前端分作业，Release 先测后构建，后端用例不能假定本地目录状态。

**分支边界。** `service/app/main.py:2649–2663` 只检查入口文件，入口不存在或读取抛出 `OSError` 时回退。入口可读但某个资源缺失时，该资源返回 404，首页仍服务入口。其他 SPA 路由无入口时走 `_spa_index()` 返回 404。

可从仓库根目录复核：

```bash
git log -p -G 'landing_page|_index_html|/assets/|frontend_dir' 9570a3d -- service/app/main.py service/app/config.py service/tests/test_api.py service/tests/test_tasks.py service/tests/test_settings_ws_spa.py
git diff --name-only 6ac4148^ 6ac4148 -- service/tests/
git show 6ac4148 -- service/Dockerfile service/web/vite.config.js service/web/index.html docs/05-api-design.md docs/12-implementation-progress.md
git log --all -p -- service/static/ service/web/dist/
git check-ignore -v service/static/index.html service/web/dist/index.html
```

## 4. 方案分步

1. **记录基线。** 实施时按 [AGENTS.md §5、§10](../../AGENTS.md) 在隔离 worktree 领单，记录 `git rev-parse HEAD`、`git status --porcelain` 和 `git check-ignore -v service/static/index.html`。另用 `test -f service/static/index.html` 记录入口是否存在。干净 worktree 可能无法重现原失败，保留门表中的原始记录。
2. **隔离无产物场景。** 在 `service/tests/conftest.py` 新增仅供这两条用例显式请求的函数级 fixture `landing_fallback_client`。用 `dataclasses.replace(settings, static_dir=tmp_path / "empty-static")` 复制冻结配置，创建空目录。用同一份新配置构造 `FakeTorrentEngine` 和 `create_app`，沿用 `with TestClient(...) as client` 与 `yield` 管理生命周期。保持原有共享 `client`、`settings` 不变。
3. **保留两条回退断言。** `service/tests/test_api.py::test_landing_page_standalone_html` 与 `service/tests/test_tasks.py::test_landing_page_has_minimal_app_ui` 改用上述客户端，保留原节点名及所有断言。前者补验 `Cache-Control: no-store`，后者继续检查实际表单、列表与任务 API。
4. **复用有产物场景。** 保留 `service/tests/test_settings_ws_spa.py::test_spa_static_assets_and_fallback` 的独立临时入口、脚本和样式。该用例已有根页、资源内容、MIME、缓存、HEAD 和缺失资源断言。与两个回退用例一起定向执行，避免重复搭建 SPA 样本。

   ```bash
   cd service && .venv/bin/pytest -q \
     tests/test_api.py::test_landing_page_standalone_html \
     tests/test_tasks.py::test_landing_page_has_minimal_app_ui \
     tests/test_settings_ws_spa.py::test_spa_static_assets_and_fallback
   ```

5. **全量验证与回写。** 逐条执行第 5 节命令。按第 8 节对齐回写范围后，在 [验证债](../13-verification-debt.md) 记录分叉提交、现场原因、两种形态与实际结果。提交说明按四块填写 `[web-001] .tasks/web-001.md`、逐项证据、涉及目录与依赖影响、回滚方法。提交后核对 `git show --stat` 和隔离工作树的 `git status --porcelain` 空输出。

## 5. 验收判据

以下命令从仓库根目录执行，括号将目录切换限制在子 shell 内。分别记录退出码和摘要。全量通过以退出码 0 且无 `FAILED` 为准，302 passed 仅为历史量级。Ruff 要求退出码 0，文档门要求退出码 0 且预算读数不超过 8,000 字符。

```bash
(cd service && .venv/bin/pytest -q)
(cd service && .venv/bin/ruff check .)
node scripts/doc-gate.mjs
```

```gherkin
场景: landing page 行为意图有明确判定
  假如 已查 git 历史与相关文档（16-release-and-ci / 18-web-ui-review）
  那么 「standalone HTML 还是 SPA 壳」的判定结论写进了回写文档并附证据
  并且 两个测试按判定结果修改或代码按判定恢复

场景: 有构建入口时服务 SPA 和静态资源
  假如 临时静态目录含 index.html 和测试用 JS、CSS
  当 客户端请求 GET /
  那么 返回 200、text/html 和 Cache-Control: no-cache
  并且 页面含 id="app" 和样本脚本路径，按该路径请求得到 200、text/javascript、预期脚本文本和 immutable 缓存
  并且 样本 CSS 返回 200 和 text/css，缺失资源返回 404

场景: 缺少构建入口时回退 standalone
  假如 临时静态目录中没有 index.html
  当 客户端请求 GET /
  那么 返回 200、text/html 和 Cache-Control: no-store
  并且 页面含 TorrentSeedBox、id="add-form"、id="tasks"、id="shares" 和 /api/tasks
  并且 页面不含 /assets/

场景: 全量测试恢复绿
  假如 执行 cd service && .venv/bin/pytest -q
  那么 exit 0 且无 FAILED
```

## 6. 红线与不做的事

- 本轮只新增本规划文件。实施建议只改测试和约定的回写文档，不改 `service/app`、前端、CI、门表或鉴权逻辑。
- 禁止清理、移动或覆盖开发机的 `service/static` 和 `service/web/dist`，禁止提交构建产物或在测试中写死本机哈希。
- 不按现场文件或响应内容临时选择断言，不跳过、标记预期失败或放宽为任一形态都能通过。不以定向测试替代全量。

## 7. 回滚锚点

调查基线为 `9570a3d`，行为依据为 `6ac4148`。实施时以第 4 节记录的实际起点为准。若新增 fixture 影响其他用例，使用 `git revert <web-001修复提交SHA>` 单独撤销修复与对应回写，再复跑定向和全量测试。回滚会恢复原先对本机产物的依赖，须如实记录结果。无需回退 S6、删除静态目录或回滚生产镜像。

## 8. 待拍板点

**共 1 项，涉及实施范围。** 首页形态已有代码、同期文档和测试相互印证，产品意图无待决项。

任务单要求回写 `docs/13-verification-debt.md` 或 `docs/18-web-ui-review.md`，但当前 `touches` 只列了三个 `service/` 子目录。建议协调者在实施前将前者纳入范围，集中记录验证债与消除证据。本轮不改任务单。

另有门表口径差异。核实时 `AGENTS.md` §3 仍写测试门未启用，`docs/gates.md` 已登记 pytest、Ruff 和文档门。全量 pytest 是任务单独立验收条件，按第 5 节逐项实测即可，门表与指南的同步留给接入任务。
