---
id: docs-001
title: 对齐验证债与待办看板的状态口径
status: done
owner: unassigned
depends_on: []
touches:
  - docs/
forbidden: []
context:
  docs:
    - docs/13-verification-debt.md
    - docs/17-backlog.md
    - AGENTS.md
  code:
    - docs/13-verification-debt.md
    - docs/17-backlog.md
  tests:
    - docs/gates.md
  skills: []
---

# [docs-001] 对齐验证债与待办看板的状态口径

## 背景

`docs/13-verification-debt.md` 内部状态口径自相矛盾：D30 表内行已标 **done**（2026-12-22 r67 部署 + 真机复验：job 唯一路径 `tsb_push_job_<id>.nsp`、自动 fs_delete 清理、302 passed），但文末「状态」汇总行仍写 **D30 维持 open（本轮人工删 push.nsp 规避，未修代码）**。`docs/17-backlog.md` 顶部声称是「未完成项的统一入口」，但 A1–A7 全部 done 仍占主表，未完成项（D26/D29/D31 等）埋在验证债文档里。

验收标准互相矛盾时（表内 vs 汇总行），在本单先写明冲突点再动手，不许静默择一。

## 范围

- 只改 `docs/13-verification-debt.md` 与 `docs/17-backlog.md` 两个文件的**状态文字**：
  1. 13 的文末汇总行与表内逐项对齐（D30 改为 done 口径并引用 r67 证据；D26/D29/D31 维持各自现状并复核表述）。
  2. 17 的分组按「当前实际未完成」重排或加显式指引：done 项移入历史段或明确标注，未完成项给出来源链接（指向 13 的对应行），消除「入口全是 done 项」的误导。
- 不新增/删除文档，不改任何代码。

## 验收（Gherkin）

```gherkin
场景: 状态口径对齐
  假如 读者打开 docs/13-verification-debt.md
  那么 每个债项的表内状态与文末汇总行一一对应
  并且 D30 的汇总表述引用 r67/commit ea4646f 的证据
  而且 docs/17-backlog.md 的未完成项能一步找到对应验证债条目
  而且 全文不出现同一债项两种矛盾状态
```
