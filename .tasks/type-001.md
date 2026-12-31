---
id: type-001
title: 清零 mypy 基线并启用 typecheck 门
status: done
owner: unassigned
depends_on: []
touches:
  - service/app
  - service/tests
  - service/pyproject.toml
  - tools/
  - docs/gates.md
  - AGENTS.md
forbidden: []
context:
  docs:
    - docs/gates.md
    - AGENTS.md
  code:
    - service/app
    - service/tests
  tests:
    - service/pyproject.toml
  skills: []
---

# [type-001] 清零 mypy 基线并启用 typecheck 门

## 背景

2026-12-31 接入时启用 typecheck 门（不虚绿原则：登记的命令必须实跑 exit 0）：
- 当时 `.venv` 未装 mypy → 登记「未启用，owner 待办」
- 后续（同一轮遗留处理）用 `uv pip install --python .venv/bin/python mypy` 装入 mypy 2.5.0
- 首轮 `cd service && .venv/bin/mypy .` exit 2：`conftest.py` 双模块名（`tests/` 无 `__init__.py`）
- 已在 `service/pyproject.toml` `[tool.mypy]` 补 `explicit_package_bases = true` + `mypy_path = "."` 解除阻塞
- 解除后基线：**382 errors / 57 files（app 131 + tests 251），exit 1**，检查能跑但门红色

现状如实登记在 `docs/gates.md`（typecheck 行 + 实跑记录），本单就是把它清绿。

## 范围

- `service/app`、`service/tests` 的类型错误清理（以 mypy 真实输出为准，逐文件收敛），必要时 `service/pyproject.toml` 的 mypy 配置（收敛口径须有据：不得靠 `ignore_errors` / `# type: ignore` 批量掩盖、不得把 tests 排除出检查范围）
- 清完 `cd service && .venv/bin/mypy .` exit 0；`pytest -q` 全量保持 exit 0（修类型不许损坏行为）
- `docs/gates.md`：typecheck 行与实跑记录补绿

## 验收（Gherkin）

```gherkin
场景: typecheck 门实跑绿
  假如 执行 cd service && .venv/bin/mypy .
  那么 exit 0（0 errors）

场景: 清理过程不破坏测试基线
  假如 执行 cd service && .venv/bin/pytest -q
  那么 exit 0 且无 FAILED

场景: 不得用掩盖代替修复
  假如 审阅本单 diff
  那么 无 ignore_errors/批量 type: ignore 掩盖、未缩小检查范围（files/exclude 未把 tests 或 app 移出）
  并且 每处 # type: ignore 都有紧邻理由或删除
```
