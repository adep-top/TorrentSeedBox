# TorrentSeedBox 机器门清单

| 门 | 命令 | 通过判据 |
|---|---|---|
| tests | `cd service && .venv/bin/pytest -q` | exit 0（历史基线全量 302 passed） |
| lint | `cd service && .venv/bin/ruff check .` | exit 0 |
| typecheck | `cd service && .venv/bin/mypy .` | exit 0 —— 382→0 已清零（101 源文件 Success，type-001 全部批次落地） |
| doc-gate budget | `node scripts/doc-gate.mjs` | exit 0 且 budget 读数 ≤ 8000 字符 |
| 静态门 | （未启用：无依赖审计 / e2e 门，按需追加时更新本表并同步 CI 接线） | — |

## 接入实跑记录

| 日期 | 门 | 命令 | 结果 |
|---|---|---|---|
| 2026-12-31 | doc-gate | `node scripts/doc-gate.mjs` | exit 0（budget 3362/8000） |
| 2026-12-31 | tests | `cd service && .venv/bin/pytest -q` | **exit 1：2 failed**（`test_api.py::test_landing_page_standalone_html`、`test_tasks.py::test_landing_page_has_minimal_app_ui`，landing page standalone 断言 vs 实际 SPA 壳）——历史欠账，与本次接入无关（`git status` 仅含接入新增文件）；已建任务单 `.tasks/web-001.md` 修复 |
| 2026-12-31 | lint | `cd service && .venv/bin/ruff check .` | exit 0（All checks passed） |
| 2026-12-31 | tests | `cd service && .venv/bin/pytest -q` | **exit 0，无 FAILED**（727 collected）——web-001 修复后（commit 2b0b401：landing_fallback_client fixture 固定「缺构建入口回退 M1」场景，SPA 形态由既有 test_settings_ws_spa 用例覆盖；判定依据 `docs/plans/2026-12-31-web-001-landing-page.md`，回写 `docs/13-verification-debt.md` §54） |
| 2026-12-31 | typecheck | `cd service && .venv/bin/mypy .` | **exit 2：1 error**（`conftest.py` 被当作 "conftest" 与 "tests.conftest" 两个模块名，`tests/` 无 `__init__.py`，检查未跑起来）——已装 mypy 2.5.0（uv 装入 `.venv`，venv 本无 pip）；pyproject `[tool.mypy]` 补 `explicit_package_bases = true` + `mypy_path = "."` 解除阻塞 |
| 2026-12-31 | typecheck | `cd service && .venv/bin/mypy .` | **exit 1：382 errors / 57 files**（app 131 + tests 251）——检查能跑但门红色；已建 `.tasks/type-001.md` 清债，清完前此门不算绿 |
| 2026-12-31 | typecheck | `cd service && .venv/bin/mypy .` | **exit 0：Success: no issues found in 101 source files**——type-001 全批次（A1–A7 / T1–T6，14 批并行分批落地）清零 382 条；pytest / ruff 同轮 exit 0 |
| 2026-12-31 | 远端同步与看护 | 本地 main 39 提交推送双远端（Gitea origin 9570a3d→09c19be；GitHub 599740c→09c19be）；GitHub Actions CI run 52913342413 completed success（pytest/ruff/前端构建/文档一致性全过），Release run completed success 未发版（bump=none，v0.37.0 未动）；Gitea push 看护自动化（b7cfb71d，webhook id 3，events=push）已接线，实测触发后回填 |
