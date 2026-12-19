# 安全策略

## 支持的版本

仅最新 `main` 分支与最新 Release 接受安全修复。

## 报告安全问题

请不要通过公开 Issue 报告安全漏洞。请使用仓库托管平台提供的私密安全报告渠道（例如 GitHub 的 "Report a vulnerability"）联系维护者，并尽量包含：

- 受影响的版本/提交与部署模式（standalone / gateway）；
- 复现步骤或最小 PoC；
- 影响评估（未授权访问、任意文件读取/写入、SSRF、拒绝服务等）。

我们会在确认后尽快回复并协调修复与披露时间。

## 部署安全建议

- **独立部署**
  - 使用强管理员密码，优先使用 `TSB_ADMIN_PASSWORD_HASH` 而不是明文 `TSB_ADMIN_PASSWORD`；`.env` 权限设为 `600` 且不要提交到版本库。
  - 对外暴露时置于 HTTPS 反向代理之后，并把 `TSB_PUBLIC_BASE_URL` 设为 https 地址（登录 Cookie 会自动加 `Secure`）。
  - 登录接口对同一来源的连续失败有限流（5 分钟 10 次），仍建议在反代层额外限速。
  - 数据卷包含下载数据与 SQLite 数据库，请限制宿主机访问权限并做好备份。
- **adep 平台**
  - `ADEP_GATEWAY_SECRET` 只通过 `secretRefs` 注入，不要写入 `env`、镜像或仓库；定期轮换时同步更新 Hub 与 Agent 配置。
  - 保持 Service 端口仅在网关/私有网络内可达，仅按需暴露 IPv6 直连与 BitTorrent 端口。
- **通用**
  - 不需要的公开分享链接及时撤销；需要对外限制时启用分享访问密码、过期时间与下载次数上限。
  - 目录发布访问令牌启用后，对外目录接口需要携带令牌，避免索引被随意抓取。
  - 关注上游依赖（FastAPI、libtorrent、Starlette、Vue 等）的安全公告，及时重建镜像。