"""设备接入与远程下发队列（B6 阶段 1，平台侧骨架）。

- 设备主动出站注册，平台签发高熵设备 token；库内只存 token 的 SHA-256 哈希，
  明文仅在注册响应返回一次（设备后续请求携带 `X-Device-Token`）。
- 下发任务：admin 分发（install/note），设备出站轮询领取、逐步回写状态与结果。
- 设备身份与用户会话/网关签名隔离；本模块只做数据与业务校验，HTTP 鉴权接入见 main.py。
- 设备端轮询协议与真机验证边界见 `docs/15-switch-remote-control-design.md` §12；
  未真机验证前不新增设备端命令。
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from collections.abc import Mapping
from typing import Any

from .config import Settings
from .db import connect
from .errors import ApiError

_DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ACTIONS = ("install", "note")
_STATES = ("dispatched", "downloading", "installing", "done", "failed")
_TERMINAL_STATES = ("done", "failed")
_MAX_TEXT = 256
_MAX_URL = 2048
_MAX_CAP_LEN = 4096


def _now() -> int:
    return int(time.time())


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _clean_text(value: Any, limit: int, field: str) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > limit:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 长度须不超过 {limit}")
    return text


class DeviceService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _connect(self):  # type: ignore[no-untyped-def]
        return connect(self.settings.db_path)

    # —— 注册与鉴权 ——

    def register(
        self,
        device_id: str,
        hostname: str = "",
        firmware: str = "",
        capabilities: Any = None,
    ) -> dict[str, Any]:
        device_id = _clean_text(device_id, 64, "device_id")
        if not _DEVICE_ID_PATTERN.fullmatch(device_id):
            raise ApiError(400, "TSB_INVALID_REQUEST", "device_id 须为 1~64 位字母/数字/-/_")
        hostname = _clean_text(hostname, _MAX_TEXT, "hostname")
        firmware = _clean_text(firmware, _MAX_TEXT, "firmware")
        if capabilities is None:
            capabilities = []
        if not isinstance(capabilities, list) or not all(isinstance(c, str) for c in capabilities):
            raise ApiError(400, "TSB_INVALID_REQUEST", "capabilities 须为字符串数组")
        cap_text = ",".join(capabilities)
        if len(cap_text) > _MAX_CAP_LEN:
            raise ApiError(400, "TSB_INVALID_REQUEST", "capabilities 过长")

        conn = self._connect()
        try:
            row = conn.execute("SELECT id, token_hash FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            now = _now()
            if row is None:
                token = secrets.token_urlsafe(32)
                conn.execute(
                    "INSERT INTO devices (device_id, token_hash, hostname, firmware, capabilities, created_at, last_seen_at, status)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'online')",
                    (device_id, _hash_token(token), hostname, firmware, cap_text, now, now),
                )
                conn.commit()
                return {"device_id": device_id, "token": token, "registered": True}
            # 已存在：保留原 token，仅刷新展示信息与心跳
            conn.execute(
                "UPDATE devices SET hostname = ?, firmware = ?, capabilities = ?, last_seen_at = ?, status = 'online'"
                " WHERE device_id = ?",
                (hostname, firmware, cap_text, now, device_id),
            )
            conn.commit()
            return {"device_id": device_id, "token": None, "registered": False}
        finally:
            conn.close()

    def authenticate(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        token = token.strip()
        if not token:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT device_id, hostname, firmware, capabilities, status, created_at, last_seen_at"
                " FROM devices WHERE token_hash = ?",
                (_hash_token(token),),
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE devices SET last_seen_at = ?, status = 'online' WHERE device_id = ?", (_now(), row["device_id"]))
            conn.commit()
            return self._device_view(row)
        finally:
            conn.close()

    # —— 任务分发与回写 ——

    def dispatch(
        self,
        device_id: str,
        action: str,
        title_id: str = "",
        title: str = "",
        nsp_url: str = "",
    ) -> dict[str, Any]:
        device_id = _clean_text(device_id, 64, "device_id")
        action = str(action or "install").strip()
        if action not in _ACTIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"action 须为 { '/'.join(_ACTIONS) }")
        title_id = _clean_text(title_id, 32, "title_id").lower()
        title = _clean_text(title, _MAX_TEXT, "title")
        nsp_url = _clean_text(nsp_url, _MAX_URL, "nsp_url")
        if action == "install":
            if not nsp_url:
                raise ApiError(400, "TSB_INVALID_REQUEST", "install 任务须提供 nsp_url")
            if not (nsp_url.startswith("http://") or nsp_url.startswith("https://")):
                raise ApiError(400, "TSB_INVALID_REQUEST", "nsp_url 须为 http/https 直链")
        conn = self._connect()
        try:
            exists = conn.execute("SELECT 1 FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if exists is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备未注册")
            now = _now()
            cur = conn.execute(
                "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'dispatched', ?, ?)",
                (device_id, action, title_id, title, nsp_url, now, now),
            )
            conn.commit()
            return self._task_view(conn.execute("SELECT * FROM device_tasks WHERE id = ?", (cur.lastrowid,)).fetchone())
        finally:
            conn.close()

    def pending_tasks(self, device_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM device_tasks WHERE device_id = ? AND state = 'dispatched' ORDER BY id ASC",
                (device_id,),
            ).fetchall()
            return [self._task_view(r) for r in rows]
        finally:
            conn.close()

    def report_task(
        self,
        device_id: str,
        task_pk: int,
        state: str,
        result_code: int = 0,
        result_msg: str = "",
        detail: Any = None,
    ) -> dict[str, Any]:
        state = str(state or "").strip()
        if state not in _STATES:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"state 须为 { '/'.join(_STATES) }")
        if not isinstance(result_code, int):
            raise ApiError(400, "TSB_INVALID_REQUEST", "result_code 须为整数")
        result_msg = _clean_text(result_msg, _MAX_TEXT, "result_msg")
        detail_text = ""
        if detail is not None:
            import json

            detail_text = json.dumps(detail, ensure_ascii=False)
            if len(detail_text) > _MAX_CAP_LEN:
                raise ApiError(400, "TSB_INVALID_REQUEST", "detail 过长")
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM device_tasks WHERE id = ? AND device_id = ?", (task_pk, device_id)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_TASK_NOT_FOUND", "任务不存在或不属于该设备")
            reported = _now() if state in _TERMINAL_STATES else None
            conn.execute(
                "UPDATE device_tasks SET state = ?, result_code = ?, result_msg = ?, detail = ?, updated_at = ?, reported_at = COALESCE(?, reported_at)"
                " WHERE id = ?",
                (state, result_code, result_msg, detail_text, _now(), reported, task_pk),
            )
            conn.commit()
            return self._task_view(conn.execute("SELECT * FROM device_tasks WHERE id = ?", (task_pk,)).fetchone())
        finally:
            conn.close()

    # —— 管理查询 ——

    def list_devices(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM devices ORDER BY id ASC").fetchall()
            return [self._device_view(r) for r in rows]
        finally:
            conn.close()

    def device_tasks(self, device_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM device_tasks WHERE device_id = ? ORDER BY id DESC", (device_id,)).fetchall()
            return [self._task_view(r) for r in rows]
        finally:
            conn.close()

    # —— 视图 ——

    def _device_view(self, row: Mapping[str, Any]) -> dict[str, Any]:

        caps = [c for c in str(row["capabilities"] or "").split(",") if c]
        return {
            "device_id": row["device_id"],
            "hostname": row["hostname"],
            "firmware": row["firmware"],
            "capabilities": caps,
            "status": row["status"],
            "created_at": row["created_at"],
            "last_seen_at": row["last_seen_at"],
        }

    def _task_view(self, row: Mapping[str, Any]) -> dict[str, Any]:
        import json

        try:
            detail = json.loads(row["detail"]) if row["detail"] else {}
        except (ValueError, TypeError):
            detail = {}
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "action": row["action"],
            "title_id": row["title_id"],
            "title": row["title"],
            "nsp_url": row["nsp_url"],
            "state": row["state"],
            "result_code": row["result_code"],
            "result_msg": row["result_msg"],
            "detail": detail,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "reported_at": row["reported_at"],
        }
