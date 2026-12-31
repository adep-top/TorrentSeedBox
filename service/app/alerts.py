"""运行告警闭环：聚合磁盘/引擎/任务/目录源/图片镜像/发布异常，去重冷却并推送飞书机器人。

Webhook 只能来自环境变量 `TSB_FEISHU_WEBHOOK` 或 `<data-root>/config/config.toml` 的
`[alert] feishu_webhook`，不写入数据库，也不通过 API 返回。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from .config import Settings
from .db import connect, read_setting, write_settings

_SEND_TIMEOUT_SEC = 5


def _now() -> int:
    return int(time.time())


def _default_sender(url: str, payload: Mapping[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(request, timeout=_SEND_TIMEOUT_SEC) as response:
        response.read(4096)


class AlertService:
    def __init__(
        self,
        settings: Settings,
        tasks: Any,
        engine: Any,
        media: Any | None = None,
        catalog: Any | None = None,
        publish: Any | None = None,
        *,
        sender: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.settings = settings
        self.tasks = tasks
        self.engine = engine
        self.media = media
        self.catalog = catalog
        self.publish = publish
        self.sender = sender or _default_sender
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _config(self, conn: sqlite3.Connection) -> tuple[bool, int]:
        enabled_raw = read_setting(conn, "alert.enabled")
        enabled = True if enabled_raw is None else bool(enabled_raw)
        cooldown_raw = read_setting(conn, "alert.cooldown_minutes")
        try:
            cooldown = int(cooldown_raw) if cooldown_raw is not None else 15
        except (TypeError, ValueError):
            cooldown = 15
        return enabled, max(1, min(1440, cooldown))

    def collect_issues(self) -> dict[str, dict[str, str]]:
        issues: dict[str, dict[str, str]] = {}
        conn = self._connect()
        try:
            min_free_raw = read_setting(conn, "bt.min_free_space_gb")
            try:
                min_free_gb = int(min_free_raw) if min_free_raw is not None else 50
            except (TypeError, ValueError):
                min_free_gb = 50
            if min_free_gb > 0:
                usage = shutil.disk_usage(self.settings.data_root)
                if usage.free < min_free_gb * 1024**3:
                    issues["disk_low"] = {
                        "level": "warning",
                        "message": (
                            f"数据卷剩余空间 {usage.free / 1024**3:.1f} GiB，低于阈值 {min_free_gb} GiB"
                        ),
                    }
            error_count = conn.execute(
                "SELECT COUNT(*) AS c FROM tasks WHERE state = 'error'"
            ).fetchone()
            count = int(error_count["c"] or 0)
            if count > 0:
                issues["task_errors"] = {
                    "level": "warning",
                    "message": f"{count} 个任务处于 error 状态，请到任务页处理",
                }
            source_errors = conn.execute(
                "SELECT name, last_error FROM catalog_sources "
                "WHERE enabled = 1 AND hidden = 0 AND last_status = 'error' ORDER BY id ASC"
            ).fetchall()
            if source_errors:
                names = "、".join(str(row["name"]) for row in source_errors[:5])
                issues["catalog_sources"] = {
                    "level": "warning",
                    "message": f"{len(source_errors)} 个目录上游源同步失败：{names}",
                }
            auto_publish = read_setting(conn, "publish.auto_publish")
            published = conn.execute(
                "SELECT COUNT(*) AS c FROM published_catalogs WHERE enabled = 1"
            ).fetchone()
            if auto_publish is not False and int(published["c"] or 0) == 0:
                issues["publish_missing"] = {
                    "level": "warning",
                    "message": "已开启目录自动发布但尚无有效发布版本",
                }
        finally:
            conn.close()
        if not bool(getattr(self.engine, "ready", False)):
            issues["engine_unavailable"] = {
                "level": "critical",
                "message": "下载引擎未就绪（libtorrent 不可用）",
            }
        if self.media is not None:
            try:
                health = self.media.health()
                # 仅对持续降级（失败已超过宽限期且仍在保持窗口内）的主机告警，
                # 避免冷却到期与再次失败之间反复触发/恢复刷屏。
                degraded = health.get("sustained_degraded_hosts") or []
                if degraded:
                    issues["media_hosts"] = {
                        "level": "warning",
                        "message": f"图片镜像冷却中：{'、'.join(degraded[:5])}",
                    }
            except Exception:
                pass
        return issues

    def _record_event(
        self, kind: str, key: str, level: str, message: str, delivery: str
    ) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO alert_events (kind, key, level, message, delivery, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (kind, key, level, message, delivery, _now()),
            )
        finally:
            conn.close()

    def _send(self, url: str, title: str, message: str) -> None:
        payload = {
            "msg_type": "text",
            "content": {"text": f"【TorrentSeedBox】{title}\n{message}"},
        }
        self.sender(url, payload)

    def evaluate(self) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                enabled, cooldown_min = self._config(conn)
            finally:
                conn.close()
            now = _now()
            issues = self.collect_issues()
            conn = self._connect()
            try:
                prev = read_setting(conn, "alert.state")
            finally:
                conn.close()
            if not isinstance(prev, dict):
                prev = {}
            prev_active_raw = prev.get("active")
            prev_active = prev_active_raw if isinstance(prev_active_raw, dict) else {}
            sent_raw = prev.get("sent")
            sent = sent_raw if isinstance(sent_raw, dict) else {}
            webhook = (self.settings.feishu_webhook or "").strip() or None
            events: list[dict[str, Any]] = []
            new_sent = dict(sent)
            notifications: list[tuple[str, str, str, str, str]] = []

            for key, issue in issues.items():
                message = str(issue.get("message") or key)
                level = str(issue.get("level") or "warning")
                prior = prev_active.get(key)
                transition = None
                if not isinstance(prior, dict):
                    transition = "triggered"
                elif str(prior.get("message") or "") != message:
                    transition = "changed"
                else:
                    last_sent = int(sent.get(key) or 0)
                    if last_sent > 0 and now - last_sent >= cooldown_min * 60:
                        transition = "reminder"
                if transition is None:
                    continue
                notifications.append((transition, key, level, message, "active"))
            for key, prior in prev_active.items():
                if key in issues or not isinstance(prior, dict):
                    continue
                notifications.append(
                    ("resolved", key, str(prior.get("level") or "info"), str(prior.get("message") or key), "resolved")
                )

            for transition, key, level, message, mode in notifications:
                title = {
                    "triggered": "告警触发",
                    "changed": "告警更新",
                    "reminder": "告警持续",
                    "resolved": "告警恢复",
                }.get(transition, transition)
                if not enabled:
                    delivery = "disabled"
                elif not webhook:
                    delivery = "unconfigured"
                else:
                    try:
                        self._send(webhook, f"{title} · {key}", f"[{level}] {message}")
                        delivery = "sent"
                        if mode == "resolved":
                            new_sent.pop(key, None)
                        else:
                            new_sent[key] = now
                    except Exception as exc:  # 发送失败保留冷却，下次重试
                        delivery = "failed"
                        message = f"{message}（飞书发送失败：{exc}）"
                self._record_event(transition, key, level, message, delivery)
                events.append(
                    {
                        "kind": transition,
                        "key": key,
                        "level": level,
                        "message": message,
                        "delivery": delivery,
                        "created_at": now,
                    }
                )

            state = {"active": issues, "sent": new_sent, "last_check": now}
            conn = self._connect()
            try:
                write_settings(conn, {"alert.state": state})
            finally:
                conn.close()
            return {
                "enabled": enabled,
                "webhook_configured": bool(webhook),
                "active": issues,
                "events": events,
                "checked_at": now,
            }

    def status(self, limit: int = 20) -> dict[str, Any]:
        conn = self._connect()
        try:
            enabled, cooldown_min = self._config(conn)
            state = read_setting(conn, "alert.state")
            rows = conn.execute(
                "SELECT kind, key, level, message, delivery, created_at FROM alert_events "
                "ORDER BY id DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
        finally:
            conn.close()
        if not isinstance(state, dict):
            state = {}
        active_raw = state.get("active")
        active = active_raw if isinstance(active_raw, dict) else {}
        return {
            "enabled": enabled,
            "webhook_configured": bool((self.settings.feishu_webhook or "").strip()),
            "cooldown_minutes": cooldown_min,
            "active": active,
            "active_count": len(active),
            "last_check": state.get("last_check"),
            "events": [dict(row) for row in rows],
        }
