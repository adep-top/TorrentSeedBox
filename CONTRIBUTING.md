# 参与贡献

感谢你愿意改进 TorrentSeedBox！提交 Issue 或 Pull Request 前，请先阅读以下约定。

## 仓库与反馈入口

- 代码托管在 GitHub：[yunqiangwu/TorrentSeedBox](https://github.com/yunqiangwu/TorrentSeedBox)，Issue 与 Pull Request 都在这里提交。
- 版本发布见 [Releases](https://github.com/yunqiangwu/TorrentSeedBox/releases)。当前是 `0.x` 版本线，1.0 之前环境变量、API 字段与数据库结构仍可能调整，变更会在 Release 说明里标注。

## 提交 Issue

- **缺陷反馈**：说明复现步骤、期望结果、实际结果，附上运行环境（操作系统/架构、是否 Docker、Python 版本、`/healthz` 返回的构建信息）与相关日志（注意隐去域名、密码、分享 token 等敏感信息）。
- **功能建议**：说明使用场景与想解决的问题，而不只是实现方案。
- **安全问题**：不要公开提 Issue，请按 [SECURITY.md](SECURITY.md) 私下报告。

## 本地开发

```bash
cd service
python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

前端：

```bash
cd service/web
bun install
bun run dev      # 开发模式（/api 等代理到 127.0.0.1:8080）
bun run build    # 生产构建到 dist/
```

后端独立模式本地启动（不依赖 adep）：

```bash
cd service
TSB_DATA_ROOT=/tmp/tsb-dev TSB_ADMIN_PASSWORD=dev-password \
  .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8080
```

不配置 `ADEP_GATEWAY_SECRET` 即自动进入 `standalone` 模式；需要验证 adep 网关模式时设置 `ADEP_GATEWAY_SECRET`（并可用 `TSB_AUTH_MODE=gateway` 显式指定），测试夹具 `tests/conftest.py` 中有签名示例。

## 提交 Pull Request

1. 从 `main` 拉出分支，保持改动聚焦；一个 PR 解决一件事。
2. 新增/修复行为请补充对应 pytest 用例；涉及前端交互请保证 `bun run build` 通过。
3. 提交前运行：

   ```bash
   cd service && .venv/bin/python -m pytest
   cd service/web && bun run build
   ```

4. 代码风格：
   - Python：3.11 类型标注（`from __future__ import annotations`），遵循现有模块划分（`config` / `auth` / `tasks` / `shares` / `catalog` / `publish` / `engine`）。
   - 前端：Vue 3 `<script setup>` + Naive UI，沿用现有视图结构。
   - 不在代码、日志、测试、文档中写入真实密钥、密码、令牌、个人域名或服务器地址。
5. 提交信息建议使用 `feat:` / `fix:` / `docs:` / `refactor:` / `test:` / `chore:` 前缀，正文说明动机与影响。
6. 保持向后兼容：涉及环境变量、数据库迁移、API 字段变更时请说明兼容策略（例如新增迁移文件而不是修改已有迁移）。

## 行为准则

请保持友善、尊重与建设性沟通，围绕问题本身讨论，不进行人身攻击、骚扰或歧视性言论。