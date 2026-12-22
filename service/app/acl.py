"""单设备访问控制（ACL）：按身份 + 设备授予分级权限。

设计口径（docs/17 §E5，docs/05-api-design.md）：
- 权限分级：`view`（查看设备/历史/应用/活动/传输记录）、`transfer`（文件传输下发/取消）、
  `install`（安装/磁力/合集安装下发）、`danger`（重启/关机/卸载/退出游戏/文件删除移动/
  重置 Token/删除设备）。
- 身份键：网关模式用归一化邮箱（`actor_kind='email'`）；独立部署会话用 subject（`subject`）。
- 管理员（`settings.is_admin_email` / standalone 会话）全权 bypass，不查 ACL。
- **默认语义兼容**：某身份在 ACL 表中没有任何条目时，沿用现状——只读账号可查看现有设备、
  不可写；一旦为该身份配置了任意条目，即进入「最小权限」模式：只可见/可操作被授权的设备。
- 不存凭据：ACL 只存邮箱/用户标识与权限列表，不存 token、密码或 URL。
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from .auth import GatewayIdentity
from .db import connect
from .errors import ApiError

VIEW = "view"
TRANSFER = "transfer"
INSTALL = "install"
DANGER = "danger"

ALL_PERMISSIONS = (VIEW, TRANSFER, INSTALL, DANGER)

# dispatch 动作 → 所需权限；未列入的只读/查询类动作归 view。
ACTION_PERMISSION: dict[str, str] = {
    "install": INSTALL,
    "note": VIEW,
    "power_info": VIEW,
    "app_list": VIEW,
    "fs_list": VIEW,
    "fs_tree": VIEW,
    "album_list": VIEW,
    "screenshot": VIEW,
    "app_exit": DANGER,
    "app_uninstall": DANGER,
    "fs_delete": DANGER,
    "fs_mkdir": TRANSFER,
    "fs_move": DANGER,
    "reboot": DANGER,
    "shutdown": DANGER,
}

# 动作分级展示名（审计/前端复用）
PERMISSION_LABELS: dict[str, str] = {
    VIEW: "查看",
    TRANSFER: "文件传输",
    INSTALL: "安装下发",
    DANGER: "危险操作",
}


def normalize_email(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip().lower()


def _validate_permissions(permissions: Any) -> list[str]:
    if not isinstance(permissions, list):
        raise ApiError(400, "TSB_INVALID_REQUEST", "permissions 须为权限数组")
    clean: list[str] = []
    for item in permissions:
        if not isinstance(item, str) or item not in ALL_PERMISSIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"非法权限：{item!r}")
        if item not in clean:
            clean.append(item)
    if VIEW not in clean:
        # 任何被授权的设备至少保留查看权限，避免 grant 后设备从列表消失却无提示。
        clean.insert(0, VIEW)
    return clean


@dataclass(frozen=True)
class AclActor:
    kind: str
    key: str

    @property
    def is_empty(self) -> bool:
        return not self.key


def actor_from_identity(identity: GatewayIdentity | None, *, standalone_subject: str = "") -> AclActor:
    """从请求身份解析 ACL 身份键；匿名/空身份返回空 AclActor（不参与授权）。"""
    if identity is None:
        return AclActor("subject", "")
    if identity.email and identity.email != "admin":
        return AclActor("email", normalize_email(identity.email))
    return AclActor("subject", str(identity.user_id or standalone_subject or ""))


class AclService:
    def __init__(self, settings: Any) -> None:
        self.settings = settings

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 查询 ——

    def _rows_for(self, conn: sqlite3.Connection, actor: AclActor) -> list[sqlite3.Row]:
        if actor.is_empty:
            return []
        return conn.execute(
            "SELECT * FROM device_acl WHERE actor_kind = ? AND actor_key = ?",
            (actor.kind, actor.key),
        ).fetchall()

    def _row_to_item(self, row: sqlite3.Row) -> dict[str, Any]:
        try:
            permissions = json.loads(str(row["permissions"] or "[]"))
        except (ValueError, TypeError):
            permissions = []
        if not isinstance(permissions, list):
            permissions = []
        return {
            "id": int(row["id"]),
            "actor_kind": row["actor_kind"],
            "actor_key": row["actor_key"],
            "device_id": row["device_id"],
            "permissions": permissions,
            "created_at": int(row["created_at"]),
            "created_by": row["created_by"],
        }

    def list_for_device(self, device_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM device_acl WHERE device_id = ? ORDER BY id ASC", (device_id,)
            ).fetchall()
            return [self._row_to_item(row) for row in rows]
        finally:
            conn.close()

    def has_any_entry(self, actor: AclActor) -> bool:
        conn = self._connect()
        try:
            return self._rows_for(conn, actor) != []
        finally:
            conn.close()

    def allowed_device_ids(self, actor: AclActor) -> set[str] | None:
        """返回被授权的设备 ID 集合；无任何条目返回 None（语义=不限制，沿用现状）。"""
        conn = self._connect()
        try:
            rows = self._rows_for(conn, actor)
            if not rows:
                return None
            return {str(row["device_id"]) for row in rows}
        finally:
            conn.close()

    def permissions_for(self, actor: AclActor, device_id: str) -> list[str]:
        conn = self._connect()
        try:
            rows = self._rows_for(conn, actor)
            for row in rows:
                if str(row["device_id"]) == device_id:
                    try:
                        perms = json.loads(str(row["permissions"] or "[]"))
                    except (ValueError, TypeError):
                        perms = []
                    return perms if isinstance(perms, list) else []
            return []
        finally:
            conn.close()

    def can(self, actor: AclActor, device_id: str, permission: str) -> bool:
        """判断身份对某设备是否具备指定权限。

        - 匿名身份：False；
        - 该身份在 ACL 中完全没有条目：沿用现状（view 对已登录只读身份开放，写权限 False，
          由中间件兜底）；
        - 已配置 ACL：仅被授权设备按条目判断；未授权设备一律 False（最小权限，防跨设备 IDOR）。
        """
        if actor.is_empty:
            return False
        perms = self.permissions_for(actor, device_id)
        if perms:
            return permission in perms
        if not self.has_any_entry(actor):
            return permission == VIEW
        return False

    # —— 管理写入（仅管理员路由调用） ——

    def grant(
        self,
        device_id: str,
        actor_kind: Any,
        actor_key: Any,
        permissions: Any,
        actor: str = "",
    ) -> dict[str, Any]:
        kind = str(actor_kind or "").strip()
        if kind not in ("email", "subject"):
            raise ApiError(400, "TSB_INVALID_REQUEST", "actor_kind 须为 email 或 subject")
        key = normalize_email(actor_key) if kind == "email" else str(actor_key or "").strip()
        if not key:
            raise ApiError(400, "TSB_INVALID_REQUEST", "授权对象标识不能为空")
        clean_perms = _validate_permissions(permissions)
        now = int(time.time())
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO device_acl (actor_kind, actor_key, device_id, permissions, created_at, created_by)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(actor_kind, actor_key, device_id) DO UPDATE SET"
                " permissions = excluded.permissions, created_at = excluded.created_at,"
                " created_by = excluded.created_by",
                (kind, key, device_id, json.dumps(clean_perms, ensure_ascii=False), now, actor),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM device_acl WHERE actor_kind = ? AND actor_key = ? AND device_id = ?",
                (kind, key, device_id),
            ).fetchone()
            return self._row_to_item(row)
        finally:
            conn.close()

    def revoke(self, entry_id: Any, device_id: str) -> bool:
        try:
            entry_pk = int(entry_id)
        except (TypeError, ValueError):
            raise ApiError(400, "TSB_INVALID_REQUEST", "ACL 条目 ID 非法") from None
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM device_acl WHERE id = ? AND device_id = ?", (entry_pk, device_id)
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
