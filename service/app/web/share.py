"""独立分享页 HTML（M1 用；不依赖 SPA `/assets/*`，直连 18080 与 Hub 网关都能渲染）。

`X-Adep-Direct-Base` 仅在短签名校验通过时生效（见 app/auth.py）；否则页面回退为 Hub
相对链接 `/s/{token}`，绝不信任客户端伪造的基地址。所有动态值经 HTML 转义。
"""

from __future__ import annotations

import html
from urllib.parse import quote, urlsplit

_TOKEN_PATH_SAFE = "-_"


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; background: #101418; color: #e8edf2; }}
  main {{ max-width: 720px; margin: 0 auto; padding: 48px 20px; }}
  h1 {{ font-size: 24px; margin: 0 0 8px; }}
  p {{ line-height: 1.7; color: #b8c2cc; }}
  a {{ color: #6cb6ff; }}
</style>
</head>
<body>
<main>
{body}
</main>
</body>
</html>
"""


def render_landing_page() -> str:
    body = (
        "<h1>TorrentSeedBox</h1>\n"
        "<p>Phase 1 S1 骨架已就绪；管理界面经 adep Hub 登录后访问。</p>"
    )
    return _page("TorrentSeedBox", body)


def render_share_page(token: str, direct_base: str | None) -> str:
    """渲染分享页骨架；有效 `direct_base` 时展示直连链接，否则回退 Hub 相对链接。"""
    safe_token_path = quote(token, safe=_TOKEN_PATH_SAFE)
    if direct_base is not None:
        href = f"{direct_base}/s/{safe_token_path}"
        link_mode = "direct"
        hint = "当前通过 Hub 注入的节点 IPv6 直连基地址生成下载入口。"
    else:
        href = f"/s/{safe_token_path}"
        link_mode = "relative"
        hint = "未取得有效直连基地址，使用 Hub 相对链接。"
    escaped_href = html.escape(href, quote=True)
    escaped_token = html.escape(token)
    title = html.escape(f"分享 {token}")
    body = (
        f"<h1>TorrentSeedBox 分享</h1>\n"
        f'<p id="share-token">分享令牌：<code>{escaped_token}</code></p>\n'
        f'<p id="direct-base-hint">{html.escape(hint)}</p>\n'
        f'<p><a id="direct-link" data-mode="{link_mode}" href="{escaped_href}">打开下载入口</a></p>\n'
        "<p>本页为独立 HTML（S1 骨架），后续单元在此展示文件列表与下载链接。</p>"
    )
    return _page(title, body)


def safe_direct_base_for_page(direct_base: str | None) -> str | None:
    """防御性检查：基地址只接受 http(s) 绝对 URL 且无路径（由 auth.normalize_direct_base 保证）。"""
    if direct_base is None:
        return None
    try:
        parts = urlsplit(direct_base)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or parts.netloc == "":
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        return None
    return direct_base.rstrip("/")
