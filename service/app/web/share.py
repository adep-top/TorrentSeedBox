"""独立页面（M1 最小 Web + 分享页；不依赖 SPA `/assets/*`，直连 18080 与 Hub 网关都能渲染）。

- 首页 `/`：最小管理页（输入磁力创建任务、进度轮询、暂停/恢复/重校验/删除、创建/撤销分享）；
- 分享页 `/s/{token}`：任务标题/进度、文件列表与下载链接；`X-Adep-Direct-Base` 仅在短签名
  校验通过时生效（见 app/auth.py），否则回退 Hub 相对链接，绝不信任客户端伪造基地址；
  直连 18080 无网关头时同样使用相对链接。所有动态值经 HTML 转义。
"""

from __future__ import annotations

import html
from typing import Any, Mapping
from urllib.parse import quote, urlsplit

_TOKEN_PATH_SAFE = "-_"

_STYLE = """
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; background: #101418; color: #e8edf2; }
  main { max-width: 960px; margin: 0 auto; padding: 32px 16px 64px; }
  h1 { font-size: 24px; margin: 0 0 8px; }
  h2 { font-size: 18px; margin: 28px 0 12px; }
  p { line-height: 1.7; color: #b8c2cc; }
  a { color: #6cb6ff; word-break: break-all; }
  code { background: #1c232b; padding: 1px 5px; border-radius: 4px; font-size: 0.92em; }
  form, .panel { background: #161c23; border: 1px solid #26303b; border-radius: 10px; padding: 16px; margin: 12px 0; }
  label { display: block; font-size: 13px; color: #8fa0b3; margin: 8px 0 4px; }
  input[type=text], input[type=password], textarea { width: 100%; background: #0e1318; color: #e8edf2; border: 1px solid #2b3642; border-radius: 6px; padding: 8px 10px; font: inherit; }
  textarea { min-height: 78px; resize: vertical; }
  button { background: #1f6feb; color: #fff; border: 0; border-radius: 6px; padding: 7px 12px; font: inherit; cursor: pointer; }
  button.secondary { background: #2b3642; }
  button.danger { background: #a83232; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .muted { color: #8fa0b3; font-size: 13px; }
  .error { color: #ff8c8c; white-space: pre-wrap; }
  .task { border-bottom: 1px solid #26303b; padding: 14px 0; }
  .task:last-child { border-bottom: 0; }
  .task-head { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; align-items: baseline; }
  .task-title { font-weight: 600; word-break: break-all; }
  .badge { display: inline-block; font-size: 12px; padding: 2px 8px; border-radius: 999px; background: #26303b; color: #c9d4df; }
  .badge.seeding { background: #1d4d2f; color: #8ce99a; }
  .badge.error { background: #5a1f1f; color: #ffb3b3; }
  .badge.downloading, .badge.fetching_metadata { background: #1d3b5c; color: #a5d8ff; }
  .progress { height: 8px; background: #26303b; border-radius: 999px; overflow: hidden; margin: 8px 0 4px; }
  .progress > i { display: block; height: 100%; background: #1f6feb; width: 0; }
  .meta { display: flex; gap: 14px; flex-wrap: wrap; font-size: 13px; color: #9fb0c3; }
  .share-item { padding: 8px 0; border-bottom: 1px solid #26303b; font-size: 13px; }
  .share-item:last-child { border-bottom: 0; }
  .upload-file { padding: 8px 0; border-bottom: 1px solid #26303b; }
  .upload-file:last-child { border-bottom: 0; }
  .hidden { display: none; }
  @media (max-width: 640px) { main { padding: 20px 12px 48px; } .meta { gap: 8px; } }
"""

_LANDING_BODY = """
<h1>TorrentSeedBox</h1>
<p class="muted">最小管理页（M1）：输入磁力创建下载/做种任务，查看进度并创建分享。管理登录由 Hub 网关负责。</p>
<p id="login-hint" class="error hidden">未登录或会话已失效：请经 Hub 登录后刷新本页。</p>

<form id="add-form">
  <label for="magnet">磁力链接（magnet:?xt=urn:btih:...）</label>
  <textarea id="magnet" name="magnet" placeholder="magnet:?xt=urn:btih:..." required></textarea>
  <label for="title">标题（可选）</label>
  <input id="title" name="title" type="text" maxlength="512" placeholder="留空则元数据就绪后使用种子名">
  <div class="row" style="margin-top:10px">
    <button type="submit" id="add-btn">添加任务</button>
    <span id="add-msg" class="muted"></span>
  </div>
</form>

<div class="panel" id="stats-panel"><span class="muted">系统状态加载中…</span></div>

<h2>任务</h2>
<div id="tasks"><p class="muted">加载中…</p></div>

<h2>分享</h2>
<div id="shares"><p class="muted">加载中…</p></div>
"""

_LANDING_SCRIPT = r"""
(() => {
  const stateLabels = {
    queued: '排队中', fetching_metadata: '获取元数据', downloading: '下载中', seeding: '做种中',
    paused: '已暂停', checking: '校验中', error: '错误'
  };
  const badgeClass = (s) => ['seeding','error','downloading','fetching_metadata'].includes(s) ? s : '';
  const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmtBytes = (n) => {
    n = Number(n || 0);
    if (n < 1024) return n + ' B';
    const units = ['KiB','MiB','GiB','TiB']; let i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
    return n.toFixed(n >= 100 ? 0 : 1) + ' ' + units[i];
  };
  const fmtRate = (n) => n > 0 ? fmtBytes(n) + '/s' : '0 B/s';
  const fmtPct = (p) => (Math.max(0, Math.min(1, Number(p || 0))) * 100).toFixed(1) + '%';
  const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString() : '—';

  async function api(path, options) {
    const opts = Object.assign({headers: {}}, options || {});
    if (opts.body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, opts);
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (res.status === 401) {
      document.getElementById('login-hint').classList.remove('hidden');
    }
    if (!res.ok) {
      const msg = (data && data.error && data.error.message) || ('HTTP ' + res.status);
      const code = (data && data.error && data.error.code) || '';
      throw new Error(code ? msg + '（' + code + '）' : msg);
    }
    return data;
  }

  function taskHtml(t) {
    const pct = Math.round(Math.max(0, Math.min(1, t.progress || 0)) * 100);
    const actions = [];
    if (t.state === 'paused') actions.push(`<button class="secondary" data-action="resume" data-id="${t.id}">恢复</button>`);
    else actions.push(`<button class="secondary" data-action="pause" data-id="${t.id}">暂停</button>`);
    actions.push(`<button class="secondary" data-action="recheck" data-id="${t.id}">重校验</button>`);
    actions.push(`<button data-action="share" data-id="${t.id}">创建分享</button>`);
    actions.push(`<button class="danger" data-action="delete" data-id="${t.id}">删除</button>`);
    const err = t.error ? `<div class="error">${esc(t.error)}</div>` : '';
    return `<div class="task">
      <div class="task-head">
        <div class="task-title">${esc(t.title)}</div>
        <span class="badge ${badgeClass(t.state)}">${esc(stateLabels[t.state] || t.state)}</span>
      </div>
      <div class="progress"><i style="width:${pct}%"></i></div>
      <div class="meta">
        <span>${fmtPct(t.progress)} · ${fmtBytes(t.downloaded_bytes)} / ${fmtBytes(t.total_size)}</span>
        <span>下载 ${fmtRate(t.dl_rate)}</span>
        <span>上传 ${fmtRate(t.ul_rate)}</span>
        <span>比率 ${Number(t.ratio || 0).toFixed(2)}</span>
        <span>Peers ${t.num_peers} / Seeds ${t.num_seeds}</span>
        <span>${t.seeding ? '做种已启用' : '仅下载'}</span>
        <span>分享 ${t.active_share_count || 0} 个</span>
      </div>
      ${err}
      <div class="row" style="margin-top:8px">${actions.join('')}</div>
    </div>`;
  }

  function shareHtml(s) {
    const statusMap = {active: '有效', revoked: '已撤销', expired: '已过期', exhausted: '已用完'};
    const direct = s.direct_url ? `<a href="${esc(s.direct_url)}" target="_blank" rel="noopener">${esc(s.direct_url)}</a>` : '<span class="muted">（当前请求无有效 IPv6 直连基地址）</span>';
    const revoke = s.status === 'active' ? `<button class="secondary" data-revoke="${s.id}">撤销</button>` : '';
    const exp = s.expires_at ? `到期 ${esc(fmtTime(s.expires_at))}` : '永久有效';
    const maxDl = s.max_downloads == null ? '不限次数' : `已下载 ${s.download_count}/${s.max_downloads}`;
    return `<div class="share-item">
      <div><strong>${esc(s.task_title || ('任务 ' + s.task_id))}</strong> · <span class="badge">${esc(statusMap[s.status] || s.status)}</span></div>
      <div>页面：<a href="${esc(s.page_url)}" target="_blank" rel="noopener">${esc(s.page_url)}</a></div>
      <div>直连：${direct}</div>
      <div class="muted">${exp} · ${maxDl} · 流量 ${esc(fmtBytes(s.traffic_bytes))}</div>
      <div class="row" style="margin-top:6px">${revoke}</div>
    </div>`;
  }

  let flash = '';
  function setFlash(text) { flash = text || ''; }

  async function refresh() {
    try {
      const [tasksRes, sharesRes, stats] = await Promise.all([
        api('/api/tasks'), api('/api/shares'), api('/api/system/stats')
      ]);
      const tasks = (tasksRes && tasksRes.items) || [];
      const shares = (sharesRes && sharesRes.items) || [];
      document.getElementById('tasks').innerHTML = tasks.length ? tasks.map(taskHtml).join('') : '<p class="muted">还没有任务。粘贴磁力链接开始第一个任务。</p>';
      document.getElementById('shares').innerHTML = (flash ? `<p class="muted">${esc(flash)}</p>` : '') + (shares.length ? shares.map(shareHtml).join('') : '<p class="muted">还没有分享链接。</p>');
      const counts = stats.task_counts || {};
      const countText = Object.entries(counts).map(([k, v]) => `${stateLabels[k] || k} ${v}`).join(' · ') || '无任务';
      document.getElementById('stats-panel').innerHTML =
        `<div class="meta"><span>引擎 ${stats.engine_ready ? '就绪' : '不可用'}</span><span>监听端口 ${esc(stats.listen_port)}</span><span>${esc(countText)}</span><span>磁盘剩余 ${esc(fmtBytes(stats.free_space))}</span><span>总下载 ${esc(fmtRate(stats.dl_rate))}</span><span>总上传 ${esc(fmtRate(stats.ul_rate))}</span></div>`;
    } catch (err) {
      document.getElementById('stats-panel').innerHTML = `<span class="error">${esc(err.message)}</span>`;
    }
  }

  document.getElementById('add-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const btn = document.getElementById('add-btn');
    const msg = document.getElementById('add-msg');
    const magnet = document.getElementById('magnet').value.trim();
    const title = document.getElementById('title').value.trim();
    btn.disabled = true; msg.textContent = '提交中…'; msg.className = 'muted';
    try {
      const body = {magnet};
      if (title) body.title = title;
      const res = await api('/api/tasks', {method: 'POST', body});
      msg.textContent = res.duplicate ? '该磁力任务已存在，已刷新列表。' : '任务已创建。';
      document.getElementById('magnet').value = ''; document.getElementById('title').value = '';
      await refresh();
    } catch (err) {
      msg.textContent = err.message; msg.className = 'error';
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById('tasks').addEventListener('click', async (ev) => {
    const btn = ev.target.closest('button[data-action]');
    if (!btn) return;
    const id = btn.dataset.id; const action = btn.dataset.action;
    btn.disabled = true;
    try {
      if (action === 'delete') {
        const deleteData = window.confirm('删除任务？点击“确定”同时删除已下载数据，点击“取消”仅移除任务。');
        await api(`/api/tasks/${id}?delete_data=${deleteData ? 'true' : 'false'}`, {method: 'DELETE'});
      } else if (action === 'share') {
        const share = await api(`/api/tasks/${id}/share`, {method: 'POST', body: {}});
        setFlash(`已创建分享：${share.page_url}`);
      } else {
        await api(`/api/tasks/${id}/${action}`, {method: 'POST', body: {}});
      }
      await refresh();
    } catch (err) {
      setFlash(err.message);
      await refresh();
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById('shares').addEventListener('click', async (ev) => {
    const btn = ev.target.closest('button[data-revoke]');
    if (!btn) return;
    btn.disabled = true;
    try {
      await api(`/api/shares/${btn.dataset.revoke}`, {method: 'DELETE'});
      await refresh();
    } catch (err) {
      setFlash(err.message);
      await refresh();
    } finally {
      btn.disabled = false;
    }
  });

  refresh();
  setInterval(refresh, 2000);
})();
"""


def _page(title: str, body: str, *, script: str = "") -> str:
    script_block = f"<script>\n{script}\n</script>\n" if script else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
{body}
</main>
{script_block}</body>
</html>
"""


def render_landing_page() -> str:
    return _page("TorrentSeedBox", _LANDING_BODY, script=_LANDING_SCRIPT)


def render_share_password_form(token: str, *, error: bool = False) -> str:
    """受密码保护的分享未验证时的入口页（不泄露标题/文件列表/下载链接）。"""
    safe_token = quote(token, safe=_TOKEN_PATH_SAFE)
    escaped_token = html.escape(token)
    action = html.escape(f"/s/{safe_token}/verify", quote=True)
    parts: list[str] = [
        "<h1>TorrentSeedBox 分享验证</h1>",
        f'<p id="share-token">分享令牌：<code>{escaped_token}</code></p>',
        '<p class="muted">该分享受访问密码保护，请输入密码后查看文件列表与下载链接。</p>',
    ]
    if error:
        parts.append('<p id="share-password-error" class="error">密码不正确，请重试。</p>')
    parts.append(
        f'<form id="share-password-form" method="post" action="{action}">'
        '<label for="share-password-input">访问密码</label>'
        '<input id="share-password-input" name="password" type="password" '
        'autocomplete="off" required autofocus>'
        '<p><button type="submit">验证并查看</button></p>'
        '</form>'
    )
    return _page("TorrentSeedBox 分享验证", "\n".join(parts))


def _format_bytes(value: int) -> str:
    amount = float(max(0, int(value or 0)))
    if amount < 1024:
        return f"{int(amount)} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        amount /= 1024
        if amount < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}" if amount < 100 else f"{amount:.0f} {unit}"
    return f"{amount:.0f} TiB"


def _link(token: str, path: str, direct_base: str | None) -> str:
    safe_token = quote(token, safe=_TOKEN_PATH_SAFE)
    quoted_path = "/".join(quote(part, safe="") for part in path.split("/"))
    if direct_base is not None:
        return f"{direct_base}/s/{safe_token}/{quoted_path}"
    return f"/s/{safe_token}/{quoted_path}"


def render_share_page(token: str, direct_base: str | None, context: Mapping[str, Any] | None = None) -> str:
    """渲染分享页：上下文包含任务状态与文件列表；有效 `direct_base` 时输出直连链接。"""
    context = context or {}
    safe_token = quote(token, safe=_TOKEN_PATH_SAFE)
    if direct_base is not None:
        root_href = f"{direct_base}/s/{safe_token}"
        link_mode = "direct"
        hint = "当前通过 Hub 注入的节点 IPv6 直连基地址生成下载入口。"
    else:
        root_href = f"/s/{safe_token}"
        link_mode = "relative"
        hint = "未取得有效直连基地址，使用 Hub 相对链接。"
    escaped_root = html.escape(root_href, quote=True)
    escaped_token = html.escape(token)
    title = html.escape(f"分享 {token}")
    state_labels = {
        "queued": "排队中",
        "fetching_metadata": "获取元数据",
        "downloading": "下载中",
        "seeding": "做种中",
        "paused": "已暂停",
        "checking": "校验中",
        "error": "错误",
    }
    task = context.get("task") or {}
    files = context.get("files") or []
    share = context.get("share") or {}
    state = str(task.get("state") or "")
    state_label = state_labels.get(state, state or "—")
    task_title = html.escape(str(task.get("title") or ""))
    progress = float(task.get("progress") or 0.0)
    progress_pct = round(max(0.0, min(1.0, progress)) * 100, 1)
    total_size = _format_bytes(int(task.get("total_size") or 0))

    parts: list[str] = [
        "<h1>TorrentSeedBox 分享</h1>",
        f'<p id="share-token">分享令牌：<code>{escaped_token}</code></p>',
        f'<p id="direct-base-hint">{html.escape(hint)}</p>',
        f'<p><a id="direct-link" data-mode="{link_mode}" href="{escaped_root}">打开下载入口</a></p>',
    ]
    if task_title:
        parts.append(f'<p id="share-title"><strong>{task_title}</strong></p>')
    if task:
        parts.append(
            f'<p id="share-status" class="muted">状态：{html.escape(state_label)} · 进度 {progress_pct}%'
            f' · 大小 {html.escape(total_size)}</p>'
        )
    expires_at = share.get("expires_at")
    max_downloads = share.get("max_downloads")
    download_count = share.get("download_count")
    if expires_at is not None or max_downloads is not None:
        extras: list[str] = []
        if expires_at is not None:
            extras.append(f"到期时间戳 {int(expires_at)}")
        if max_downloads is not None:
            extras.append(f"下载次数 {int(download_count or 0)}/{int(max_downloads)}")
        if extras:
            parts.append(f'<p class="muted">{html.escape(" · ".join(extras))}</p>')

    if files:
        rows: list[str] = []
        for item in files:
            raw_path = str(item.get("path") or "")
            if raw_path == "":
                continue
            href = html.escape(_link(token, raw_path, direct_base), quote=True)
            label = html.escape(raw_path)
            size_text = html.escape(_format_bytes(int(item.get("size") or 0)))
            rows.append(
                f'<li class="upload-file"><a class="file-link" href="{href}">{label}</a>'
                f' <span class="muted">（{size_text}）</span></li>'
            )
        if rows:
            parts.append(f'<p class="muted">文件列表（{len(rows)}）：</p>')
            parts.append(f'<ul id="share-files">{"".join(rows)}</ul>')
        else:
            parts.append('<p id="share-files-empty" class="muted">暂无可下载文件。</p>')
    else:
        if state in ("fetching_metadata", "queued", ""):
            parts.append('<p id="share-files-empty" class="muted">种子元数据尚未就绪，文件列表稍后可得。</p>')
        elif state == "error":
            parts.append('<p id="share-files-empty" class="error">任务处于错误状态，暂无可下载文件。</p>')
        else:
            parts.append('<p id="share-files-empty" class="muted">暂无可下载文件（可能尚未下载或数据已删除）。</p>')
    return _page(title, "\n".join(parts))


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
