"""D4 事件通知与自动化规则服务。

职责：
- 关键事件（安装完成/失败、设备上线/离线、文件传输完成、截图失败等）落 `device_events`，
  按开关分类、去重窗口与每分钟限流决定是否外发；推送失败不影响主流程（异常吞掉、计数留痕，
  日志与事件中不记录完整 Webhook URL / token）。
- 自动化规则：失败任务自动重试 N 次、超时任务清理、安装成功后可选自动关机（默认关闭，
  危险动作经任务下发并写审计）。

Webhook 只从环境变量 `TSB_FEISHU_WEBHOOK` 或 `<data-root>/config/config.toml` 的
`[alert].feishu_webhook` 读取（复用 `Settings.feishu_webhook`），不入库、不通过 API 回显。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from .config import Settings
from .db import connect, read_setting
from .errors import ApiError

_logger = logging.getLogger("tsb.notify")

_SEND_TIMEOUT_SEC = 5
_MAX_MESSAGE = 1000
_MAX_DETAIL = 6000
# 设备超过该秒数无心跳视为离线（与心跳轮询周期同口径，可被 D5 退避调整）。
_OFFLINE_AFTER_SEC = 90

# 事件类型 → 分类开关设置键
_CATEGORY_BY_EVENT: dict[str, str] = {
    "install_done": "on_install",
    "install_failed": "on_install",
    "device_online": "on_device_state",
    "device_offline": "on_device_state",
    "device_crash": "on_device_state",
    "device_crash_parse_failed": "on_device_state",
    "device_alert": "on_device_state",
    "transfer_done": "on_transfer",
    "transfer_failed": "on_transfer",
    "screenshot_failed": "on_screenshot_fail",
}

_TITLE_BY_EVENT: dict[str, str] = {
    "install_done": "安装完成",
    "install_failed": "安装失败",
    "device_online": "设备上线",
    "device_offline": "设备离线",
    "device_crash": "设备崩溃",
    "device_crash_parse_failed": "崩溃报告解析失败",
    "transfer_done": "文件传输完成",
    "transfer_failed": "文件传输失败",
    "screenshot_failed": "截图失败",
    "auto_action": "自动化动作已下发",
    "notify_test": "测试通知",
    "device_alert": "设备告警",
}

_DELIVERY_OK = {"sent"}
_DELIVERY_SKIPPED = {"skipped", "disabled", "unconfigured", "deduped", "rate_limited"}

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")


def _now() -> int:
    return int(time.time())


def _sanitize_error(exc: Exception) -> str:
    """异常文案去掉可能携带的 URL，避免 Webhook 地址落日志/事件。"""
    text = f"{type(exc).__name__}: {exc}"
    return _URL_RE.sub("<redacted>", text)[:300]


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


class NotificationService:
    def __init__(
        self,
        settings: Settings,
        *,
        sender: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.settings = settings
        self.sender = sender or _default_sender
        self._lock = threading.RLock()
        # 每分钟限流桶：{minute_bucket: count}
        self._rate_buckets: dict[int, int] = {}

    # —— 配置读取 ——

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _read_bool(self, conn: sqlite3.Connection, key: str, default: bool) -> bool:
        raw = read_setting(conn, key)
        return default if raw is None else bool(raw)

    def _read_int(self, conn: sqlite3.Connection, key: str, default: int, lo: int, hi: int) -> int:
        raw = read_setting(conn, key)
        try:
            value = int(raw) if raw is not None else default
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    def _read_list(self, conn: sqlite3.Connection, key: str) -> list[str]:
        raw = read_setting(conn, key)
        if isinstance(raw, (list, tuple)):
            return [str(item).strip() for item in raw if str(item).strip()]
        return []

    def config(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            return {
                "enabled": self._read_bool(conn, "notify.enabled", True),
                "on_install": self._read_bool(conn, "notify.on_install", True),
                "on_device_state": self._read_bool(conn, "notify.on_device_state", True),
                "on_transfer": self._read_bool(conn, "notify.on_transfer", True),
                "on_screenshot_fail": self._read_bool(conn, "notify.on_screenshot_fail", True),
                "rate_limit_per_minute": self._read_int(conn, "notify.rate_limit_per_minute", 20, 1, 600),
                "dedup_window_sec": self._read_int(conn, "notify.dedup_window_sec", 600, 10, 3600),
                "device_offline_cooldown_minutes": self._read_int(
                    conn, "notify.device_offline_cooldown_minutes", 360, 30, 10080
                ),
                "retry_failed": self._read_bool(conn, "automation.retry_failed", False),
                "max_retries": self._read_int(conn, "automation.max_retries", 1, 0, 5),
                "timeout_cleanup_sec": self._read_int(conn, "automation.timeout_cleanup_sec", 1800, 0, 86400),
                "on_install_done_action": self._read_action(conn),
                "retry_devices": self._read_list(conn, "automation.retry_devices"),
                "retry_actions": self._read_list(conn, "automation.retry_actions"),
                "retry_window_sec": self._read_int(conn, "automation.retry_window_sec", 0, 0, 86400),
                "retry_max_concurrent": self._read_int(conn, "automation.retry_max_concurrent", 2, 1, 20),
                "retry_snapshot_at": self._read_int(conn, "automation.retry_snapshot_at", 0, 0, 10**12),
                "webhook_configured": bool((self.settings.feishu_webhook or "").strip()),
            }
        finally:
            conn.close()

    def _read_action(self, conn: sqlite3.Connection) -> str:
        raw = read_setting(conn, "automation.on_install_done_action")
        value = str(raw or "none").strip()
        return value if value in ("none", "shutdown") else "none"

    def _webhook(self) -> str | None:
        webhook = (self.settings.feishu_webhook or "").strip()
        return webhook or None

    # —— 限流 / 去重 ——

    def _over_rate_limit(self, cap: int) -> bool:
        now_bucket = _now() // 60
        with self._lock:
            # 清理过期桶
            for bucket in list(self._rate_buckets):
                if bucket != now_bucket:
                    self._rate_buckets.pop(bucket, None)
            count = self._rate_buckets.get(now_bucket, 0)
            if count >= cap:
                return True
            self._rate_buckets[now_bucket] = count + 1
            return False

    def _deduped(self, conn: sqlite3.Connection, dedup_key: str, window_sec: int) -> bool:
        if not dedup_key:
            return False
        cutoff = _now() - window_sec
        row = conn.execute(
            "SELECT created_at FROM device_events WHERE dedup_key = ? AND delivery = 'sent'"
            " AND created_at >= ? ORDER BY id DESC LIMIT 1",
            (dedup_key, cutoff),
        ).fetchone()
        return row is not None

    # —— 事件落库与外发 ——

    def _insert_event(
        self,
        *,
        device_id: str,
        event_type: str,
        level: str,
        message: str,
        detail: Any,
        delivery: str,
        dedup_key: str,
    ) -> dict[str, Any]:
        detail_text = json.dumps(detail or {}, ensure_ascii=False)
        if len(detail_text) > _MAX_DETAIL:
            detail_text = detail_text[:_MAX_DETAIL]
        message = message[:_MAX_MESSAGE]
        now = _now()
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO device_events (device_id, event_type, level, message, detail,"
                " delivery, dedup_key, created_at, delivered_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    device_id,
                    event_type,
                    level if level in ("info", "warning", "critical") else "info",
                    message,
                    detail_text,
                    delivery,
                    dedup_key,
                    now,
                    now if delivery in _DELIVERY_OK else None,
                ),
            )
            conn.commit()
            event_id = cur.lastrowid
            if event_id is None:
                raise ApiError(500, "TSB_EVENT_INSERT_FAILED", "事件写入未返回 lastrowid")
            event_id = int(event_id)
        finally:
            conn.close()
        return {
            "id": event_id,
            "device_id": device_id,
            "event_type": event_type,
            "level": level,
            "message": message,
            "detail": detail or {},
            "delivery": delivery,
            "dedup_key": dedup_key,
            "created_at": now,
        }

    def notify(
        self,
        *,
        device_id: str,
        event_type: str,
        level: str = "info",
        message: str,
        detail: Any = None,
        dedup_key: str | None = None,
        persist_deduped: bool = True,
    ) -> dict[str, Any]:
        """记录事件并按规则决定是否外发；任何发送异常都不向上抛出。

        ``persist_deduped=False``（仅崩溃事件启用）：冷却窗口内命中去重的重复项
        不再向 ``device_events`` 落 ``deduped`` 行，避免设备每 15s 重发导致事件表
        无限膨胀；首次仍 ``sent``，窗口过后仍可重新 ``sent``。其他事件类型保持既有
        语义（去重行照常落库）。
        """
        cfg = self.config()
        key = dedup_key or ""
        delivery = "pending"
        webhook = self._webhook()
        detail_map = detail if isinstance(detail, Mapping) else {}
        is_offline_alert = event_type == "device_offline" or (
            event_type == "device_alert"
            and str(detail_map.get("alert_type") or "") == "device_offline"
        )
        # 离线通知（维护巡检 device_offline 与可观测性 device_alert）共用长冷却窗口，
        # 避免设备心跳抖动时每 10 分钟/30 分钟反复推送同一句「设备离线（心跳超时）」。
        dedup_window = int(cfg["dedup_window_sec"])
        if is_offline_alert:
            dedup_window = max(dedup_window, int(cfg["device_offline_cooldown_minutes"]) * 60)

        if not cfg["enabled"]:
            delivery = "disabled"
        elif webhook is None:
            delivery = "unconfigured"
        else:
            category = _CATEGORY_BY_EVENT.get(event_type)
            if category and not cfg[category]:
                delivery = "skipped"
            elif self._deduped(self._connect(), key, dedup_window):
                delivery = "deduped"
            elif self._over_rate_limit(cfg["rate_limit_per_minute"]):
                delivery = "rate_limited"
            else:
                title = _TITLE_BY_EVENT.get(event_type, event_type)
                payload = {
                    "msg_type": "text",
                    "content": {"text": f"【TorrentSeedBox】{title}\n{message}"},
                }
                try:
                    self.sender(webhook, payload)
                    delivery = "sent"
                except Exception as exc:  # 推送失败不影响主流程
                    delivery = "failed"
                    message = f"{message}（发送失败：{_sanitize_error(exc)}）"
                    _logger.warning("通知发送失败（已脱敏）：%s", _sanitize_error(exc))

        if delivery == "deduped" and not persist_deduped:
            # D41：崩溃事件冷却窗口内的重复项不落库；返回结果仍标明 deduped，
            # 便于调用方与测试核对去重命中。事件行不重复插入。
            return {
                "id": None,
                "device_id": device_id,
                "event_type": event_type,
                "level": level,
                "message": message,
                "detail": detail_map,
                "delivery": delivery,
                "dedup_key": key,
                "created_at": _now(),
            }
        return self._insert_event(
            device_id=device_id,
            event_type=event_type,
            level=level,
            message=message,
            detail=detail,
            delivery=delivery,
            dedup_key=key,
        )

    def test_send(self) -> dict[str, Any]:
        """管理员手动测试发送；不回显 Webhook 地址。"""
        webhook = self._webhook()
        if webhook is None:
            return {
                "ok": False,
                "delivery": "unconfigured",
                "message": "未配置 Webhook：请在部署环境变量 TSB_FEISHU_WEBHOOK 或 config.toml [alert].feishu_webhook 中填写",
            }
        try:
            self.sender(
                webhook,
                {
                    "msg_type": "text",
                    "content": {"text": "【TorrentSeedBox】测试通知\n这是一条来自 TorrentSeedBox 的测试通知，说明 Webhook 可用。"},
                },
            )
            return {"ok": True, "delivery": "sent", "message": "测试通知已发送"}
        except Exception as exc:
            safe = _sanitize_error(exc)
            _logger.warning("测试通知发送失败（已脱敏）：%s", safe)
            return {"ok": False, "delivery": "failed", "message": f"发送失败：{safe}"}

    # —— 活动摘要查询 ——

    def list_activity(self, device_id: str, limit: int = 20) -> dict[str, Any]:
        bounded = max(1, min(200, int(limit)))
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM device_events WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                (device_id, bounded),
            ).fetchall()
            total = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM device_events WHERE device_id = ?",
                    (device_id,),
                ).fetchone()["c"]
            )
        finally:
            conn.close()
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                detail = json.loads(row["detail"]) if row["detail"] else {}
            except (ValueError, TypeError):
                detail = {}
            items.append(
                {
                    "id": int(row["id"]),
                    "event_type": str(row["event_type"]),
                    "level": str(row["level"]),
                    "message": str(row["message"]),
                    "detail": detail,
                    "delivery": str(row["delivery"]),
                    "created_at": int(row["created_at"]),
                }
            )
        return {"items": items, "total": total, "limit": bounded}
