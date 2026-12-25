"""操作审计日志：解析写接口动作并持久化到 `audit_logs`。

设计要点：
- 由 HTTP 中间件统一记录所有 `/api/*` 写方法（POST/PUT/PATCH/DELETE），新增写接口无需逐个埋点；
- 只记录路径与动作，不保存请求体（避免令牌、密码、分享口令等敏感内容入库）；
- 分片上传（`PUT /api/library/uploads/{id}/chunk`）逐片写入过于嘈杂，跳过不记；
- 只读账号被拒（403）同样入账，便于管理员发现越权尝试；
- 写入失败只记日志，不影响业务请求本身。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .db import connect

_logger = logging.getLogger("tsb.audit")

# 动作键 → 中文展示名；新动作在此登记（未登记的兜底为“写操作”）
ACTION_LABELS: dict[str, str] = {
    "auth.login": "账号登录",
    "auth.logout": "退出登录 / 切换账号",
    "settings.update": "修改系统设置",
    "publish.settings": "修改发布配置",
    "publish.rebuild": "重建目录发布",
    "publish.token.rotate": "轮换发布访问令牌",
    "publish.rollback": "回滚目录发布版本",
    "task.create": "创建下载任务",
    "task.import": "导入已有数据做种",
    "task.import_batch": "批量扫描导入做种",
    "task.update": "修改任务",
    "task.pause": "暂停 / 取消排队任务",
    "task.resume": "恢复任务",
    "task.recheck": "重校验任务",
    "task.delete": "删除任务",
    "share.create": "创建分享",
    "share.revoke": "撤销分享",
    "source.create": "新增上游源",
    "source.update": "修改上游源",
    "source.delete": "删除上游源",
    "source.test": "测试上游源",
    "source.sync": "同步上游源",
    "catalog.sync": "同步全部上游源",
    "collections.refresh": "刷新游戏合集",
    "library.upload.start": "开始上传文件",
    "library.upload.complete": "完成上传文件",
    "library.upload.cancel": "取消上传文件",
    "library.game.create": "新建自建游戏",
    "library.game.update": "修改自建游戏",
    "library.game.delete": "删除自建游戏",
    "library.game.image.add": "添加游戏图片",
    "library.game.image.remove": "移除游戏图片",
    "library.publish": "发布自建游戏",
    "alerts.check": "立即检查告警",
    "device.create": "添加 Switch 设备",
    "device.rename": "重命名 Switch 设备",
    "device.token.rotate": "重置设备 Token",
    "device.token.revert": "回滚设备 Token 到上一版",
    "device.delete": "删除 Switch 设备",
    "device.dispatch": "向设备下发任务",
    "device.config.download": "下载设备配置",
    "device.bundle.download": "下载设备部署包",
    "device.bundle.create": "创建合集安装",
    "device.bundle.cancel": "取消合集安装",
    "device.bundle.retry": "重试合集安装",
    "device.bundle.review": "合集计划项人工复核放行",
    "device.transfer.create": "创建设备文件传输",
    "device.transfer.cancel": "取消设备文件传输",
    "device.transfer.clear_finished": "清空已结束设备文件传输",
    "device.transfer.download": "下载设备已上传文件",
    "device.media_sync.run": "媒体素材增量同步",
    "device.media_sync.cleanup": "清理平台媒体归档副本",
    "device.media_sync.download": "下载已同步媒体素材",
    "device.auto_shutdown": "设备自动关机（自动化规则）",
    "device.auto_cleanup": "自动清理临时推送文件",
    "device.task_retry": "重试设备任务",
    "device.acl.update": "修改设备 ACL 授权",
    "device.acl.revoke": "撤销设备 ACL 授权",
    "device.events_prune": "清理设备历史事件",
    "device.diagnostic_pack": "导出设备诊断包",
    "device.diagnostic_log_refresh": "刷新设备诊断日志缓存",
    "device.app_library_export": "导出已安装应用清单",
    "device.onboarding_conf_download": "下载接入向导配置模板",
    "settings.retry_failed_enabled": "开启失败任务自动重试",
    "settings.retry_failed_disabled": "关闭失败任务自动重试",
    "settings.auto_shutdown_enabled": "开启安装完成自动关机",
    "settings.auto_shutdown_disabled": "关闭安装完成自动关机",
    "maintenance.cleanup_preview": "维护清理 dry-run 预演",
    "maintenance.cleanup_run": "维护清理执行",
    "maintenance.inspect_check": "维护巡检立即评估",
    "media.auto_sync_enabled": "开启定时相册同步",
    "media.auto_sync_disabled": "关闭定时相册同步",
    "media.auto_sync_config": "修改定时相册同步参数",
    "backup.run": "手动触发 SQLite 在线备份",
    "backup.verify": "校验备份文件完整性",
    "notify.test": "测试通知发送",
    "api.write": "写操作",
}

_SKIP_AUDIT_RE = re.compile(
    r"^(?:/api/library/uploads/[^/]+/chunk|/api/devices/[^/]+/transfers/\d+/staging)$"
)

# 单任务重试端点：业务层 `_requeue_task` 已写带操作者/原因/次数的审计事件，
# 中间件不再自动入账，避免重复条目。
_RETRY_RE = re.compile(r"^/api/devices/[^/]+/tasks/\d+/retry$")

# ACL 授权/撤销端点：业务层显式入账（含授权对象与权限分级 detail），中间件不重复记录。
_ACL_RE = re.compile(r"^/api/devices/[^/]+/acl(?:/[^/]+)?$")

# (method, path 正则) → (动作键, target 组号或 None)
_RULES: list[tuple[str, re.Pattern[str], str, int | None]] = [
    ("POST", re.compile(r"^/api/auth/login$"), "auth.login", None),
    ("POST", re.compile(r"^/api/auth/logout$"), "auth.logout", None),
    ("PUT", re.compile(r"^/api/settings$"), "settings.update", None),
    ("PUT", re.compile(r"^/api/publish/settings$"), "publish.settings", None),
    ("POST", re.compile(r"^/api/publish/rebuild$"), "publish.rebuild", None),
    ("POST", re.compile(r"^/api/publish/access-token/rotate$"), "publish.token.rotate", None),
    ("POST", re.compile(r"^/api/publish/releases/(\d+)/rollback$"), "publish.rollback", 1),
    ("POST", re.compile(r"^/api/tasks$"), "task.create", None),
    ("POST", re.compile(r"^/api/tasks/import$"), "task.import", None),
    ("POST", re.compile(r"^/api/tasks/import/batch$"), "task.import_batch", None),
    ("PATCH", re.compile(r"^/api/tasks/(\d+)$"), "task.update", 1),
    ("POST", re.compile(r"^/api/tasks/(\d+)/pause$"), "task.pause", 1),
    ("POST", re.compile(r"^/api/tasks/(\d+)/resume$"), "task.resume", 1),
    ("POST", re.compile(r"^/api/tasks/(\d+)/recheck$"), "task.recheck", 1),
    ("DELETE", re.compile(r"^/api/tasks/(\d+)$"), "task.delete", 1),
    ("POST", re.compile(r"^/api/tasks/(\d+)/share$"), "share.create", 1),
    ("DELETE", re.compile(r"^/api/shares/(\d+)$"), "share.revoke", 1),
    ("POST", re.compile(r"^/api/catalog/sources$"), "source.create", None),
    ("PUT", re.compile(r"^/api/catalog/sources/(\d+)$"), "source.update", 1),
    ("DELETE", re.compile(r"^/api/catalog/sources/(\d+)$"), "source.delete", 1),
    ("POST", re.compile(r"^/api/catalog/sources/(\d+)/test$"), "source.test", 1),
    ("POST", re.compile(r"^/api/catalog/sources/(\d+)/sync$"), "source.sync", 1),
    ("POST", re.compile(r"^/api/catalog/sync$"), "catalog.sync", None),
    ("POST", re.compile(r"^/api/catalog/collections/refresh$"), "collections.refresh", None),
    ("POST", re.compile(r"^/api/library/uploads$"), "library.upload.start", None),
    ("POST", re.compile(r"^/api/library/uploads/([^/]+)/complete$"), "library.upload.complete", 1),
    ("DELETE", re.compile(r"^/api/library/uploads/([^/]+)$"), "library.upload.cancel", 1),
    ("POST", re.compile(r"^/api/library/games$"), "library.game.create", None),
    ("PUT", re.compile(r"^/api/library/games/(\d+)$"), "library.game.update", 1),
    ("DELETE", re.compile(r"^/api/library/games/(\d+)$"), "library.game.delete", 1),
    ("POST", re.compile(r"^/api/library/games/(\d+)/images$"), "library.game.image.add", 1),
    (
        "DELETE",
        re.compile(r"^/api/library/games/(\d+)/images$"),
        "library.game.image.remove",
        1,
    ),
    ("POST", re.compile(r"^/api/library/publish$"), "library.publish", None),
    ("POST", re.compile(r"^/api/system/alerts/check$"), "alerts.check", None),
    ("POST", re.compile(r"^/api/maintenance/cleanup/preview$"), "maintenance.cleanup_preview", None),
    ("POST", re.compile(r"^/api/maintenance/cleanup/run$"), "maintenance.cleanup_run", None),
    ("POST", re.compile(r"^/api/maintenance/inspect/check$"), "maintenance.inspect_check", None),
    ("POST", re.compile(r"^/api/backups/run$"), "backup.run", None),
    ("POST", re.compile(r"^/api/backups/([^/]+)/verify$"), "backup.verify", 1),
    ("POST", re.compile(r"^/api/devices$"), "device.create", None),
    ("PATCH", re.compile(r"^/api/devices/([^/]+)$"), "device.rename", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/token/rotate$"), "device.token.rotate", 1),
    (
        "POST",
        re.compile(r"^/api/devices/([^/]+)/token/rotate/revert$"),
        "device.token.revert",
        1,
    ),
    ("PUT", re.compile(r"^/api/devices/([^/]+)/acl$"), "device.acl.update", 1),
    ("DELETE", re.compile(r"^/api/devices/([^/]+)/acl/([^/]+)$"), "device.acl.revoke", 2),
    ("DELETE", re.compile(r"^/api/devices/([^/]+)$"), "device.delete", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/dispatch$"), "device.dispatch", 1),
    ("GET", re.compile(r"^/api/devices/([^/]+)/config$"), "device.config.download", 1),
    ("GET", re.compile(r"^/api/devices/([^/]+)/bundle$"), "device.bundle.download", 1),
    (
        "GET",
        re.compile(r"^/api/devices/([^/]+)/onboarding/conf$"),
        "device.onboarding_conf_download",
        1,
    ),
    ("POST", re.compile(r"^/api/devices/([^/]+)/bundles/preview$"), "device.bundle.create", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/bundles$"), "device.bundle.create", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/bundles/(\d+)/cancel$"), "device.bundle.cancel", 2),
    ("POST", re.compile(r"^/api/devices/([^/]+)/bundles/(\d+)/retry$"), "device.bundle.retry", 2),
    (
        "POST",
        re.compile(r"^/api/devices/([^/]+)/bundles/(\d+)/items/(\d+)/retry$"),
        "device.bundle.retry",
        3,
    ),
    (
        "POST",
        re.compile(r"^/api/devices/([^/]+)/bundles/(\d+)/items/(\d+)/review$"),
        "device.bundle.review",
        3,
    ),
    ("POST", re.compile(r"^/api/devices/([^/]+)/transfers$"), "device.transfer.create", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/transfers/clear-finished$"), "device.transfer.clear_finished", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/transfers/(\d+)/cancel$"), "device.transfer.cancel", 2),
    ("GET", re.compile(r"^/api/devices/([^/]+)/transfers/(\d+)/download$"), "device.transfer.download", 2),
    (
        "POST",
        re.compile(r"^/api/devices/([^/]+)/diagnostic-pack/log-refresh$"),
        "device.diagnostic_log_refresh",
        1,
    ),
    ("POST", re.compile(r"^/api/devices/([^/]+)/media-sync/cleanup$"), "device.media_sync.cleanup", 1),
    ("POST", re.compile(r"^/api/devices/([^/]+)/media-sync$"), "device.media_sync.run", 1),
    (
        "GET",
        re.compile(r"^/api/devices/([^/]+)/media-sync/items/(\d+)/download$"),
        "device.media_sync.download",
        2,
    ),
]


def should_skip_audit(method: str, path: str) -> bool:
    """逐分片上传不逐条入账，避免日志被上传分片淹没；单任务重试由业务层显式入账。"""
    method_upper = method.upper()
    return (
        (method_upper == "PUT" and bool(_SKIP_AUDIT_RE.fullmatch(path)))
        or (method_upper == "POST" and bool(_RETRY_RE.fullmatch(path)))
        or (method_upper in ("PUT", "DELETE") and bool(_ACL_RE.fullmatch(path)))
    )


def resolve_action(method: str, path: str) -> tuple[str, str, str]:
    """按 (方法, 路径) 解析动作键、中文名称与目标（如任务/源/版本 ID）。"""
    upper = method.upper()
    for rule_method, pattern, action, target_group in _RULES:
        if rule_method != upper:
            continue
        match = pattern.fullmatch(path)
        if match is None:
            continue
        target = match.group(target_group) if target_group is not None else ""
        return action, ACTION_LABELS.get(action, action), target or ""
    return "api.write", ACTION_LABELS["api.write"], ""


def result_for_status(status_code: int) -> str:
    if 200 <= status_code < 400:
        return "ok"
    if status_code in (401, 403):
        return "denied"
    return "error"


def record_request(
    db_path: Path,
    *,
    method: str,
    path: str,
    status_code: int,
    actor_email: str = "",
    actor_user_id: str = "",
    actor_role: str = "guest",
) -> None:
    """写入一条审计记录；失败只打日志，不影响业务响应。"""
    if should_skip_audit(method, path):
        return
    action, _label, target = resolve_action(method, path)
    result = result_for_status(status_code)
    detail = f"{method.upper()} {path}"
    try:
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO audit_logs "
                "(created_at, actor_email, actor_user_id, actor_role, action, method, path, "
                " target, status_code, result, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(time.time()),
                    actor_email or "",
                    actor_user_id or "",
                    actor_role if actor_role in ("admin", "readonly", "guest") else "guest",
                    action,
                    method.upper(),
                    path,
                    target,
                    int(status_code),
                    result,
                    detail,
                ),
            )
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        _logger.exception("写入审计日志失败：%s %s", method, path)


def record_event(
    db_path: Path,
    *,
    action: str,
    method: str,
    path: str,
    target: str = "",
    status_code: int = 200,
    actor_email: str = "",
    actor_user_id: str = "",
    actor_role: str = "admin",
    detail: str = "",
) -> None:
    """显式记录一条审计事件（用于 GET 下载等中间件不自动覆盖的敏感操作）；失败不影响业务。"""
    result = result_for_status(status_code)
    try:
        conn = connect(db_path)
        try:
            conn.execute(
                "INSERT INTO audit_logs "
                "(created_at, actor_email, actor_user_id, actor_role, action, method, path, "
                " target, status_code, result, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(time.time()),
                    actor_email or "",
                    actor_user_id or "",
                    actor_role if actor_role in ("admin", "readonly", "guest") else "guest",
                    action,
                    method.upper(),
                    path,
                    target,
                    int(status_code),
                    result,
                    detail or f"{method.upper()} {path}",
                ),
            )
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        _logger.exception("写入审计事件失败：%s %s", method, path)


def _row_to_item(row: Mapping[str, Any]) -> dict[str, Any]:
    action = str(row["action"])
    return {
        "id": int(row["id"]),
        "created_at": int(row["created_at"]),
        "actor_email": str(row["actor_email"] or ""),
        "actor_user_id": str(row["actor_user_id"] or ""),
        "actor_role": str(row["actor_role"] or "guest"),
        "action": action,
        "action_label": ACTION_LABELS.get(action, action),
        "method": str(row["method"]),
        "path": str(row["path"]),
        "target": str(row["target"] or ""),
        "status_code": int(row["status_code"]),
        "result": str(row["result"]),
        "detail": str(row["detail"] or ""),
    }


def _query(
    conn: sqlite3.Connection,
    *,
    limit: int,
    action: str | None,
    result: str | None,
    actor: str | None,
) -> tuple[list[dict[str, Any]], int]:
    where: list[str] = []
    params: list[Any] = []
    if action:
        where.append("action = ?")
        params.append(action)
    if result:
        where.append("result = ?")
        params.append(result)
    if actor:
        where.append("actor_email LIKE ?")
        params.append(f"%{actor}%")
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    total_row = conn.execute(f"SELECT COUNT(*) AS n FROM audit_logs {clause}", params).fetchone()
    total = int(total_row["n"]) if total_row is not None else 0
    rows = conn.execute(
        f"SELECT * FROM audit_logs {clause} ORDER BY id DESC LIMIT ?",
        [*params, limit],
    ).fetchall()
    return [_row_to_item(row) for row in rows], total


def list_audit_logs(
    db_path: Path,
    *,
    limit: int = 100,
    action: str | None = None,
    result: str | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    """倒序查询审计日志；limit 限制在 1–200。"""
    bounded = max(1, min(int(limit), 200))
    clean_action = (action or "").strip() or None
    clean_result = (result or "").strip() or None
    if clean_result not in (None, "ok", "denied", "error"):
        clean_result = None
    clean_actor = (actor or "").strip() or None
    conn = connect(db_path)
    try:
        items, total = _query(
            conn,
            limit=bounded,
            action=clean_action,
            result=clean_result,
            actor=clean_actor,
        )
    finally:
        conn.close()
    return {
        "items": items,
        "total": total,
        "limit": bounded,
        "actions": [
            {"value": key, "label": label} for key, label in ACTION_LABELS.items()
        ],
    }