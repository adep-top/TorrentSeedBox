---
id: setup-001
title: repo-onboarding 接入：契约最小集与门基建落地
status: done
owner: unassigned
depends_on: []
touches:
  - AGENTS.md
  - docs/
  - scripts/
  - .tasks/
  - doc-contract.config.json
  - service/pyproject.toml
forbidden: []
context:
  docs:
    - AGENTS.md
    - docs/README.md
    - docs/gates.md
  code:
    - scripts/doc-gate.mjs
    - doc-contract.config.json
  tests:
    - docs/gates.md
  skills: []
---

# [setup-001] repo-onboarding 接入：契约最小集与门基建落地

## 背景

2026-12-31 按 `repo-onboarding` 技能九步对新仓库做首次接入（实战首测），把 19 篇散装 docs 纳入契约机器：

- `AGENTS.md` 重写为入口契约（单一真相源约定 / 8000 字符预算 / 门清单 / 四块提交格式 / 升级与禁区），保留原规则实质
- `docs/README.md` 新建为 docs/ 唯一索引（19 篇文档 + 根级文档）
- `scripts/doc-gate.mjs`（docs-contract 单文件门）+ `doc-contract.config.json`（entry.file=AGENTS.md，requiredHeadings 两节）
- `docs/gates.md` 机器门登记表（tests / lint / typecheck / doc-gate budget）+ 接入实跑记录
- `.tasks/` 任务单骨架：docs-001、web-001（均已在本轮收口），type-001（typecheck 清债，pending）；`docs/plans/` 规划文档
- `service/pyproject.toml` `[tool.mypy]` 补 `explicit_package_bases` + `mypy_path`，让 mypy 在无 `tests/__init__.py` 的项目里可运行
- typecheck 门实跑发现 382 errors 基线 → 已建 type-001 任务单，门表如实记红

本提交把上述接入脚手架纳入 git 历史（此前散落未提交）；接入流程发现的问题已分别落单。

## 验收（Gherkin）

```gherkin
场景: 契约最小集可复现
  假如 在仓库根执行 node scripts/doc-gate.mjs
  那么 exit 0 且 budget ≤ 8000 字符

场景: 任务单与门表入史
  假如 查看 git show --stat 本提交
  那么 AGENTS.md / docs/README.md / docs/gates.md / doc-contract.config.json / scripts/doc-gate.mjs / .tasks/ / docs/plans/ 均在列
  并且 service/pyproject.toml 的 mypy 配置改动在列
```
