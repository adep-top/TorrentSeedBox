"""合集一键安装编排服务（E2，docs/17 §E2）。

职责：
- 解析合集源（磁力 / 目录内 NSP/NSZ）的 ContentMeta，按 TitleID 归组并生成
  base → 最高版本 patch → DLC 的安装计划；
- 每条计划项复用既有 `device_download_jobs` 链路（NSZ 转换 → 票据 → PUSH → install
  → 续传/重试 → 自动清理 `tsb_push_job_<id>.nsp`），逐项串行执行；
- 项级终态独立记录（result_code/result_msg/产物哈希/失败原因），失败隔离不污染其他项；
- 合集终态聚合、取消、单项/整体重试；审计与事件/通知接入，不泄露凭据。

约束（与 E1 一致）：不修改 `on_install_done_action=none`、不自动关机、不删除用户正式游戏。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .audit import record_event
from .config import Settings
from .contentmeta import (
    CollectionPlan,
    ContentMeta,
    _is_same_or_newer,
    build_plan,
    detect_container_format,
    parse_container,
)
from .db import connect
from .devices import _parse_app_list, _sha256_file_path
from .errors import ApiError
from .tasks import parse_btih

_logger = logging.getLogger("tsb.bundles")

_BUNDLE_STATES = ("queued", "installing", "done", "failed", "canceled")
_ITEM_TERMINAL = ("done", "failed", "skipped", "canceled", "conflict")
#: 可自动安装的在途状态；`needs_review` 须人工复核，不自动建 job。
_ITEM_ACTIVE = ("planned", "installing")
#: 终态后不再被计划刷新覆盖的项状态。
_ITEM_PERSISTED = ("done", "failed", "canceled")


def _now() -> int:
    return int(time.time())


class BundleService:
    def __init__(
        self,
        settings: Settings,
        tasks: Any | None = None,
        devices: Any | None = None,
        notifier: Any | None = None,
    ) -> None:
        self.settings = settings
        self.tasks = tasks
        self.devices = devices
        self.notifier = notifier

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 源文件与已装快照 ——

    def _files_for_task_row(self, row: sqlite3.Row) -> list[tuple[Path, str, str]]:
        """列出 torrent 任务保存目录内全部 NSP/NSZ 文件；返回 `(绝对路径, 相对路径, 格式)`。"""
        root = self.settings.data_root.resolve()
        save_rel = str(row["save_path"] or f"data/{row['btih']}").strip()
        save_dir = (root / save_rel).resolve()
        if root not in save_dir.parents and save_dir != root:
            raise ApiError(500, "TSB_TASK_PATH_INVALID", "任务保存路径越界")
        out: list[tuple[Path, str, str]] = []
        if save_dir.is_file():
            fmt = detect_container_format(save_dir.name)
            if fmt != "unknown":
                out.append((save_dir, save_dir.relative_to(root).as_posix(), fmt))
        elif save_dir.is_dir():
            for path in sorted(save_dir.rglob("*")):
                if not path.is_file():
                    continue
                fmt = detect_container_format(path.name)
                if fmt == "unknown":
                    continue
                resolved = path.resolve()
                if root in resolved.parents:
                    out.append((resolved, resolved.relative_to(root).as_posix(), fmt))
        return out

    def _list_source_files(self, torrent_task_id: int) -> list[tuple[Path, str, str]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (torrent_task_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(404, "TSB_TASK_NOT_FOUND", "下载任务不存在")
        return self._files_for_task_row(row)

    def _existing_task_row(self, conn: sqlite3.Connection, payload: Mapping[str, Any]) -> sqlite3.Row | None:
        """只读查找既有 torrent 任务（按 magnet btih 或 game_id 反查 magnet）；不创建任何 DB 行。"""
        task_payload, _name, _title_id = self._parse_payload(payload)
        magnet = str(task_payload.get("magnet") or "").strip()
        if magnet:
            btih = parse_btih(magnet)
            if btih is None:
                return None
            return conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
        game_id = task_payload.get("game_id")
        if game_id not in (None, ""):
            row = conn.execute("SELECT magnet FROM games WHERE id = ?", (game_id,)).fetchone()
            if row is None:
                return None
            btih = parse_btih(str(row["magnet"] or ""))
            if btih is None:
                return None
            return conn.execute("SELECT * FROM tasks WHERE btih = ?", (btih,)).fetchone()
        return None

    def _installed_snapshot(self, device_id: str) -> dict[str, list[dict[str, Any]]] | None:
        """最近一次 `APP LIST` 回传快照；从未同步返回 `None`（计划项进入 needs_review）。"""
        conn = self._connect()
        try:
            latest = conn.execute(
                "SELECT result_msg FROM device_tasks"
                " WHERE device_id = ? AND action = 'app_list'"
                " ORDER BY id DESC LIMIT 1",
                (device_id,),
            ).fetchone()
        finally:
            conn.close()
        if latest is None:
            return None
        apps = _parse_app_list(str(latest["result_msg"] or ""))
        snapshot: dict[str, list[dict[str, Any]]] = {}
        for app in apps:
            snapshot.setdefault(app["title_id"], []).append(
                {"version": int(app["version"] or 0), "type": str(app["type"] or "")}
            )
        return snapshot

    # —— 入参校验与计划构建 ——

    @staticmethod
    def _parse_payload(payload: Mapping[str, Any]) -> tuple[dict[str, Any], str, str]:
        """解析合集创建请求；返回 `(torrent_task_payload, 名称, title_id)`。"""
        task_payload: dict[str, Any] = {}
        name = str(payload.get("title") or "").strip()
        title_id = str(payload.get("title_id") or "").strip().lower()
        if title_id and (
            len(title_id) != 16 or any(ch not in "0123456789abcdef" for ch in title_id)
        ):
            raise ApiError(400, "TSB_INVALID_REQUEST", "title_id 须为 16 位十六进制 TitleID")
        if payload.get("game_id") not in (None, ""):
            raw_game_id = payload["game_id"]
            task_payload["game_id"] = (
                int(raw_game_id) if isinstance(raw_game_id, str) and raw_game_id.isdigit() else raw_game_id
            )
            if payload.get("variant_id") not in (None, ""):
                task_payload["variant_id"] = payload["variant_id"]
        else:
            magnet = str(payload.get("magnet") or "").strip()
            if not magnet.lower().startswith("magnet:?"):
                raise ApiError(400, "TSB_INVALID_REQUEST", "须提供 magnet 磁力链接或 game_id")
            task_payload["magnet"] = magnet
            if name:
                task_payload["title"] = name
        return task_payload, name, title_id

    def _build_plan_for_files(self, device_id: str, files: list[tuple[Path, str, str]]) -> CollectionPlan:
        metas: list[ContentMeta] = [parse_container(path) for path, _rel, _fmt in files]
        installed = self._installed_snapshot(device_id)
        return build_plan(metas, installed)

    def preview(self, device_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """解析合集源并返回计划（严格只读，不落库）；供前端确认前展示 base/patch/DLC 顺序与跳过项。

        只复用已存在的 torrent 任务/目录文件；无既有任务时返回空计划 + 明确 issue，
        不创建任何 DB 行、不产生下载任务。
        """
        self._require_device(device_id)
        _task_payload, name, title_id = self._parse_payload(payload)
        conn = self._connect()
        try:
            row = self._existing_task_row(conn, payload)
            files = self._files_for_task_row(row) if row is not None else []
        finally:
            conn.close()
        plan = self._build_plan_for_files(device_id, files)
        issues = list(plan.issues)
        if not files:
            issues.append("源文件尚未下载：创建合集后将先下载任务并自动解析安装计划")
        return {
            "name": name,
            "title_id": title_id,
            "plan": CollectionPlan(items=plan.items, issues=tuple(issues), summary=plan.summary).to_dict(),
            "source_file_count": len(files),
        }

    def _require_device(self, device_id: str) -> sqlite3.Row:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备未注册")
        return row

    # —— 合集创建 / 查询 / 取消 / 重试 ——

    def create_bundle(self, device_id: str, payload: Mapping[str, Any], actor: str = "") -> dict[str, Any]:
        self._require_device(device_id)
        if self.tasks is None:
            raise ApiError(500, "TSB_DEVICE_PIPELINE_UNAVAILABLE", "平台任务服务不可用")
        task_payload, name, title_id = self._parse_payload(payload)
        torrent_task, duplicate = self.tasks.create_task(task_payload)
        torrent_task_id = int(torrent_task["id"])
        files = self._list_source_files(torrent_task_id)
        plan = self._build_plan_for_files(device_id, files)
        if not files:
            # 源文件尚未落盘：合集先入队，后台同步在文件出现后再解析计划并落库计划项。
            plan = CollectionPlan(
                items=plan.items,
                issues=("源文件尚未下载，下载完成后将自动解析安装计划",),
                summary=plan.summary,
            )

        now = _now()
        source_payload = dict(payload) if isinstance(payload, Mapping) else {}
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO device_install_bundles"
                " (device_id, name, torrent_task_id, source_payload, state, summary, error, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                (
                    device_id,
                    name or str(torrent_task.get("title") or torrent_task.get("btih") or ""),
                    torrent_task_id,
                    json.dumps(source_payload, ensure_ascii=False),
                    json.dumps(plan.summary, ensure_ascii=False),
                    "；".join(plan.issues),
                    now,
                    now,
                ),
            )
            bundle_id = cur.lastrowid
            if bundle_id is None:
                raise ApiError(500, "TSB_BUNDLE_INSERT_FAILED", "合集写入未返回 lastrowid")
            bundle_id = int(bundle_id)
            for item in plan.items:
                rel = next((rel for path, rel, _fmt in files if path == item.file_path), "")
                conn.execute(
                    "INSERT INTO device_bundle_items"
                    " (bundle_id, position, title_id, file_name, source_file_rel, content_type,"
                    " version, contents, state, skip_reason, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        bundle_id,
                        item.position,
                        item.title_id,
                        item.file_name,
                        rel,
                        item.content_type,
                        item.version,
                        item.contents,
                        item.status,
                        item.reason,
                        now,
                        now,
                    ),
                )
            conn.commit()
        finally:
            conn.close()
        record_event(
            self.settings.db_path,
            action="device.bundle.create",
            method="POST",
            path=f"/api/devices/{device_id}/bundles",
            target=str(bundle_id),
            actor_email=actor,
            actor_role="admin",
            detail=f"创建合集安装 #{bundle_id}（{plan.summary['total']} 项；duplicate={duplicate}）",
        )
        return self.get_bundle(bundle_id)

    def list_bundles(self, device_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if device_id:
                rows = conn.execute(
                    "SELECT id FROM device_install_bundles WHERE device_id = ? ORDER BY id DESC LIMIT 100",
                    (device_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id FROM device_install_bundles ORDER BY id DESC LIMIT 100"
                ).fetchall()
        finally:
            conn.close()
        return [self.get_bundle(int(row["id"])) for row in rows]

    def _bundle_row(self, bundle_id: int) -> sqlite3.Row:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM device_install_bundles WHERE id = ?", (bundle_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(404, "TSB_BUNDLE_NOT_FOUND", "合集任务不存在")
        return row

    def get_bundle(self, bundle_id: int) -> dict[str, Any]:
        row = self._bundle_row(bundle_id)
        conn = self._connect()
        try:
            items = conn.execute(
                "SELECT * FROM device_bundle_items WHERE bundle_id = ? ORDER BY position ASC, id ASC",
                (bundle_id,),
            ).fetchall()
            event_rows = conn.execute(
                "SELECT id, event_type, level, message, detail, delivery, created_at"
                " FROM device_events WHERE device_id = ? ORDER BY id DESC LIMIT 80",
                (str(row["device_id"]),),
            ).fetchall()
        finally:
            conn.close()
        try:
            summary = json.loads(str(row["summary"] or "{}"))
        except (ValueError, TypeError):
            summary = {}
        try:
            source_payload = json.loads(str(row["source_payload"] or "{}"))
        except (ValueError, TypeError):
            source_payload = {}
        return {
            "id": int(row["id"]),
            "device_id": str(row["device_id"]),
            "name": str(row["name"] or ""),
            "torrent_task_id": int(row["torrent_task_id"]) if row["torrent_task_id"] else None,
            "state": str(row["state"]),
            "summary": summary,
            "error": str(row["error"] or ""),
            "source_payload": source_payload,
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
            "finished_at": int(row["finished_at"]) if row["finished_at"] else None,
            "items": [self._item_view(item) for item in items],
            "timeline": self._bundle_timeline(bundle_id, event_rows),
        }

    @staticmethod
    def _bundle_timeline(bundle_id: int, event_rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        """过滤出与本合集相关的事件（detail.bundle_id 或文案 `#<id>`）；detail 兼容 JSON/纯文本。"""
        timeline: list[dict[str, Any]] = []
        for event in event_rows:
            raw_detail = str(event["detail"] or "{}")
            try:
                detail: Any = json.loads(raw_detail)
            except (ValueError, TypeError):
                detail = raw_detail
            related = (
                isinstance(detail, dict) and detail.get("bundle_id") == bundle_id
            ) or (isinstance(detail, str) and f"#{bundle_id}" in detail)
            if not related:
                continue
            timeline.append(
                {
                    "id": int(event["id"]),
                    "event_type": str(event["event_type"]),
                    "level": str(event["level"]),
                    "message": str(event["message"]),
                    "detail": detail,
                    "delivery": str(event["delivery"]),
                    "created_at": int(event["created_at"]),
                }
            )
        return timeline[:30]

    @staticmethod
    def _item_view(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "bundle_id": int(row["bundle_id"]),
            "position": int(row["position"]),
            "title_id": str(row["title_id"] or ""),
            "file_name": str(row["file_name"] or ""),
            "source_file_rel": str(row["source_file_rel"] or ""),
            "content_type": str(row["content_type"] or "unknown"),
            "version": int(row["version"]) if row["version"] is not None else None,
            "contents": int(row["contents"]) if row["contents"] is not None else None,
            "state": str(row["state"]),
            "skip_reason": str(row["skip_reason"] or ""),
            "result_code": int(row["result_code"] or 0),
            "result_msg": str(row["result_msg"] or ""),
            "source_sha256": str(row["source_sha256"] or ""),
            "product_sha256": str(row["product_sha256"] or ""),
            "device_download_job_id": int(row["device_download_job_id"]) if row["device_download_job_id"] else None,
            "device_task_id": int(row["device_task_id"]) if row["device_task_id"] else None,
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    @staticmethod
    def _require_bundle_device(row: sqlite3.Row, device_id: str) -> None:
        """跨设备访问校验：路径 device_id 必须与合集归属一致，否则 404（防 IDOR）。"""
        if str(row["device_id"]) != device_id:
            raise ApiError(404, "TSB_BUNDLE_NOT_FOUND", "合集任务不存在")

    def cancel_bundle(
        self,
        bundle_id: int,
        device_id: str,
        confirmed: Any,
        actor: str = "",
    ) -> dict[str, Any]:
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "取消合集为显式操作，须二次确认（confirmed=true）")
        row = self._bundle_row(bundle_id)
        self._require_bundle_device(row, device_id)
        if str(row["state"]) == "canceled":
            return self.get_bundle(bundle_id)
        conn = self._connect()
        try:
            items = conn.execute(
                "SELECT * FROM device_bundle_items WHERE bundle_id = ?", (bundle_id,)
            ).fetchall()
            for item in items:
                if str(item["state"]) in _ITEM_PERSISTED:
                    continue
                # 在途安装项保留到设备回写终态；未启动项直接取消。
                new_state = "canceled" if str(item["state"]) != "installing" else "installing"
                conn.execute(
                    "UPDATE device_bundle_items SET state = ?, skip_reason = ?, updated_at = ? WHERE id = ?",
                    (new_state, "合集已取消" if new_state == "canceled" else str(item["skip_reason"] or ""), _now(), int(item["id"])),
                )
            conn.execute(
                "UPDATE device_install_bundles SET state = 'canceled', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                ("合集已取消", _now(), _now(), bundle_id),
            )
            conn.commit()
        finally:
            conn.close()
        record_event(
            self.settings.db_path,
            action="device.bundle.cancel",
            method="POST",
            path=f"/api/devices/{row['device_id']}/bundles/{bundle_id}/cancel",
            target=str(bundle_id),
            actor_email=actor,
            actor_role="admin",
            detail=f"取消合集安装 #{bundle_id}",
        )
        return self.get_bundle(bundle_id)

    def retry_bundle(
        self,
        bundle_id: int,
        device_id: str,
        item_id: int | None = None,
        confirmed: Any = False,
        actor: str = "",
    ) -> dict[str, Any]:
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "重试合集为显式操作，须二次确认（confirmed=true）")
        row = self._bundle_row(bundle_id)
        self._require_bundle_device(row, device_id)
        if str(row["state"]) == "canceled":
            raise ApiError(409, "TSB_BUNDLE_CANCELED", "已取消的合集不可重试，请重新创建")
        conn = self._connect()
        try:
            if item_id is not None:
                item = conn.execute(
                    "SELECT * FROM device_bundle_items WHERE id = ? AND bundle_id = ?",
                    (item_id, bundle_id),
                ).fetchone()
                if item is None:
                    raise ApiError(404, "TSB_BUNDLE_ITEM_NOT_FOUND", "合集计划项不存在")
                if str(item["state"]) != "failed":
                    raise ApiError(400, "TSB_INVALID_REQUEST", "仅失败状态的计划项可重试")
                self._requeue_item(conn, item, actor=actor)
            else:
                failed = conn.execute(
                    "SELECT * FROM device_bundle_items WHERE bundle_id = ? AND state = 'failed'",
                    (bundle_id,),
                ).fetchall()
                if not failed:
                    raise ApiError(400, "TSB_INVALID_REQUEST", "合集没有可重试的失败项")
                for item in failed:
                    self._requeue_item(conn, item, actor=actor)
            conn.execute(
                "UPDATE device_install_bundles SET state = 'installing', error = '', updated_at = ? WHERE id = ?",
                (_now(), bundle_id),
            )
            conn.commit()
        finally:
            conn.close()
        record_event(
            self.settings.db_path,
            action="device.bundle.retry",
            method="POST",
            path=f"/api/devices/{row['device_id']}/bundles/{bundle_id}/retry",
            target=str(item_id or bundle_id),
            actor_email=actor,
            actor_role="admin",
            detail=f"重试合集 #{bundle_id}" + (f" 计划项 #{item_id}" if item_id else " 全部失败项"),
        )
        return self.get_bundle(bundle_id)

    @staticmethod
    def _requeue_item(conn: sqlite3.Connection, item: sqlite3.Row, actor: str = "") -> None:
        conn.execute(
            "UPDATE device_bundle_items SET state = 'planned', result_code = 0, result_msg = '',"
            " skip_reason = '', device_download_job_id = NULL, device_task_id = NULL, updated_at = ? WHERE id = ?",
            (_now(), int(item["id"])),
        )

    # —— 待复核项人工放行 / 标记已装（D37） ——

    #: 人工复核决策：`approve` 放行进入计划安装；`mark_installed` 按已装跳过。
    REVIEW_DECISIONS = ("approve", "mark_installed")

    def review_item(
        self,
        bundle_id: int,
        device_id: str,
        item_id: int,
        decision: str,
        confirmed: Any,
        actor: str = "",
    ) -> dict[str, Any]:
        """对 `needs_review` 计划项做受控人工复核放行。

        - `approve`：解除复核，回到 `planned` 参与后续编排；
        - `mark_installed`：人工确认设备已装同版本，置 `skipped` 不参与安装；
        - 二次确认门禁（`confirmed=true`）+ 跨设备 IDOR 校验 + 审计留痕；不落任何凭据。
        """
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "人工复核放行须二次确认（confirmed=true）")
        if decision not in self.REVIEW_DECISIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"复核决策须为 { '/'.join(self.REVIEW_DECISIONS) }")
        row = self._bundle_row(bundle_id)
        self._require_bundle_device(row, device_id)
        conn = self._connect()
        try:
            item = conn.execute(
                "SELECT * FROM device_bundle_items WHERE id = ? AND bundle_id = ?",
                (item_id, bundle_id),
            ).fetchone()
            if item is None:
                raise ApiError(404, "TSB_BUNDLE_ITEM_NOT_FOUND", "合集计划项不存在")
            if str(item["state"]) != "needs_review":
                raise ApiError(400, "TSB_INVALID_REQUEST", "仅待复核（needs_review）状态的计划项可人工放行")
            now = _now()
            if decision == "approve":
                conn.execute(
                    "UPDATE device_bundle_items SET state = 'planned', skip_reason = '', updated_at = ? WHERE id = ?",
                    (now, int(item["id"])),
                )
                reason = "人工复核放行，进入安装计划"
            else:
                conn.execute(
                    "UPDATE device_bundle_items SET state = 'skipped', skip_reason = ?, updated_at = ? WHERE id = ?",
                    ("人工确认设备已装同版本，复核跳过", now, int(item["id"])),
                )
                reason = "人工确认已装，复核跳过"
            conn.commit()
        finally:
            conn.close()
        record_event(
            self.settings.db_path,
            action="device.bundle.review",
            method="POST",
            path=f"/api/devices/{device_id}/bundles/{bundle_id}/items/{item_id}/review",
            target=str(item_id),
            actor_email=actor,
            actor_role="admin",
            detail=f"合集 #{bundle_id} 计划项 #{item_id} 人工复核：{decision}（{reason}）",
        )
        return self.get_bundle(bundle_id)

    def _reconcile_review_items(self, conn: sqlite3.Connection, bundle: sqlite3.Row) -> None:
        """APP LIST 快照回传后，自动解除可判定的 `needs_review` 项。

        - 快照仍未同步（`None`）：保留待复核，不臆造已装状态；
        - 已有快照：同版本/更高版本 → `skipped`；否则回到 `planned`；
        - 缺少 TitleID 的条目无法自动判定，继续保留待复核。
        """
        snapshot = self._installed_snapshot(str(bundle["device_id"]))
        if snapshot is None:
            return
        now = _now()
        review_items = conn.execute(
            "SELECT * FROM device_bundle_items WHERE bundle_id = ? AND state = 'needs_review'",
            (int(bundle["id"]),),
        ).fetchall()
        for item in review_items:
            title_id = str(item["title_id"] or "")
            if not title_id:
                continue
            installed_entries = list(snapshot.get(title_id) or [])
            skip, skip_reason = _is_same_or_newer(
                installed_entries,
                ContentMeta(
                    file_path=Path(str(item["file_name"] or "")),
                    file_name=str(item["file_name"] or ""),
                    title_id=title_id,
                    version=int(item["version"]) if item["version"] is not None else None,
                    content_type=str(item["content_type"] or "unknown"),
                    contents=int(item["contents"]) if item["contents"] is not None else None,
                    source="cnmt",
                ),
            )
            new_state = "skipped" if skip else "planned"
            conn.execute(
                "UPDATE device_bundle_items SET state = ?, skip_reason = ?, updated_at = ? WHERE id = ?",
                (new_state, skip_reason, now, int(item["id"])),
            )

    # —— 后台编排：逐项串行推进下载/转换/安装 ——

    def sync_bundles(self) -> dict[str, int]:
        """推进合集流水线：为未启动项创建下载 job，按 job 终态回写项状态并聚合合集状态。"""
        stats = {"advanced": 0, "done": 0, "failed": 0, "skipped": 0}
        conn = self._connect()
        try:
            bundles = conn.execute(
                "SELECT * FROM device_install_bundles WHERE state IN ('queued','installing','failed') ORDER BY id ASC LIMIT 50"
            ).fetchall()
            for bundle in bundles:
                bundle_id = int(bundle["id"])
                try:
                    self._sync_bundle(conn, bundle, stats)
                except Exception:  # 单项编排异常不拖垮其他合集
                    _logger.exception("合集 #%s 编排推进失败", bundle_id)
                    self._mark_bundle_error(bundle_id, "合集编排异常，详见平台日志")
        finally:
            conn.close()
        return stats

    def _resolve_pending_plan(
        self,
        conn: sqlite3.Connection,
        bundle: sqlite3.Row,
    ) -> list[sqlite3.Row] | None:
        """合集计划项尚未落库时：按下载任务状态补解析计划。

        - 任务不存在 / 下载失败（state='error'）：合集标记 failed，给出明确原因；
        - 任务仍在下载、文件未出现：保持 queued，返回 `None` 等待下一轮；
        - 文件已出现：解析 ContentMeta 落库计划项，返回新条目列表。
        """
        bundle_id = int(bundle["id"])
        task_id = int(bundle["torrent_task_id"] or 0)
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        now = _now()
        if task is None:
            conn.execute(
                "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                ("关联下载任务不存在，未能生成安装计划", now, now, bundle_id),
            )
            return None
        if str(task["state"]) == "error":
            reason = str(task["error"] or "下载失败，未能生成安装计划")
            conn.execute(
                "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (reason, now, now, bundle_id),
            )
            return None
        files = self._files_for_task_row(task)
        if not files:
            # 源文件尚未落盘：继续等待下载，不提前创建空 item、不误标 done。
            # D34 口径：源任务卡在下载类状态超过 `timeout_cleanup_sec` 仍无文件，
            # 按下载超时回收合集并写明原因；沿用既有设备任务超时阈值，不新增配置项。
            active_download = {"queued", "fetching_metadata", "checking", "downloading"}
            if str(task["state"]) in active_download:
                cfg = self.notifier.config() if self.notifier is not None else {}
                timeout_sec = int(cfg.get("timeout_cleanup_sec", 0))
                last_active = int(task["updated_at"] or task["started_at"] or 0)
                if timeout_sec > 0 and last_active and now - last_active > timeout_sec:
                    conn.execute(
                        "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?,"
                        " finished_at = ? WHERE id = ?",
                        (
                            f"下载超时：超过 {timeout_sec} 秒无可用源文件，未生成安装计划",
                            now,
                            now,
                            bundle_id,
                        ),
                    )
                return None
            return None
        plan = self._build_plan_for_files(str(bundle["device_id"]), files)
        for item in plan.items:
            rel = next((rel for path, rel, _fmt in files if path == item.file_path), "")
            conn.execute(
                "INSERT INTO device_bundle_items"
                " (bundle_id, position, title_id, file_name, source_file_rel, content_type,"
                " version, contents, state, skip_reason, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle_id,
                    item.position,
                    item.title_id,
                    item.file_name,
                    rel,
                    item.content_type,
                    item.version,
                    item.contents,
                    item.status,
                    item.reason,
                    now,
                    now,
                ),
            )
        return conn.execute(
            "SELECT * FROM device_bundle_items WHERE bundle_id = ? ORDER BY position ASC, id ASC",
            (bundle_id,),
        ).fetchall()

    def _sync_bundle(self, conn: sqlite3.Connection, bundle: sqlite3.Row, stats: dict[str, int]) -> None:
        bundle_id = int(bundle["id"])
        items = conn.execute(
            "SELECT * FROM device_bundle_items WHERE bundle_id = ? ORDER BY position ASC, id ASC",
            (bundle_id,),
        ).fetchall()
        if not items:
            # 计划尚未落库：等待下载完成后补解析；任务失败则合集 failed。
            items = self._resolve_pending_plan(conn, bundle) or []
            if items:
                conn.execute(
                    "UPDATE device_install_bundles SET summary = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(self._plan_summary(items), ensure_ascii=False), _now(), bundle_id),
                )
            else:
                return

        # APP LIST 快照回传后自动解除可判定的待复核项（D37）。
        self._reconcile_review_items(conn, bundle)

        active_item = None
        for item in items:
            state = str(item["state"])
            if state in _ITEM_ACTIVE:
                active_item = item
                break

        if active_item is not None:
            self._sync_active_item(conn, bundle, active_item, stats)

        # 聚合合集终态（在途项保留；未启动/跳过/冲突/已完成项参与统计）。
        refreshed = conn.execute(
            "SELECT * FROM device_bundle_items WHERE bundle_id = ?", (bundle_id,)
        ).fetchall()
        states = [str(item["state"]) for item in refreshed]
        has_active = any(state in _ITEM_ACTIVE for state in states)
        failed_count = sum(state == "failed" for state in states)
        review_count = sum(state == "needs_review" for state in states)
        skipped_count = sum(state == "skipped" for state in states)
        stats["skipped"] += skipped_count

        now = _now()
        if failed_count:
            conn.execute(
                "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (f"{failed_count} 项安装失败", now, now, bundle_id),
            )
            stats["failed"] += 1
            self._notify_bundle(bundle, "failed", f"合集安装完成：{failed_count} 项失败")
            return
        if review_count:
            # 待人工复核项阻止自动安装：无其他可执行项时合集 failed，写明复核数量。
            conn.execute(
                "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (f"{review_count} 项待人工复核，已暂停自动安装", now, now, bundle_id),
            )
            stats["failed"] += 1
            self._notify_bundle(bundle, "failed", f"合集 {review_count} 项待人工复核")
            return
        if has_active:
            conn.execute(
                "UPDATE device_install_bundles SET state = 'installing', updated_at = ? WHERE id = ?",
                (now, bundle_id),
            )
            return
        conn.execute(
            "UPDATE device_install_bundles SET state = 'done', error = '', updated_at = ?, finished_at = ? WHERE id = ?",
            (now, now, bundle_id),
        )
        stats["done"] += 1
        self._notify_bundle(bundle, "done", "合集安装全部完成")

    @staticmethod
    def _plan_summary(items: list[sqlite3.Row]) -> dict[str, int]:
        states = [str(item["state"]) for item in items]
        return {
            "planned": sum(state == "planned" for state in states),
            "needs_review": sum(state == "needs_review" for state in states),
            "skipped": sum(state == "skipped" for state in states),
            "conflict": sum(state == "conflict" for state in states),
            "total": len(states),
        }

    def _sync_active_item(
        self,
        conn: sqlite3.Connection,
        bundle: sqlite3.Row,
        item: sqlite3.Row,
        stats: dict[str, int],
    ) -> None:
        state = str(item["state"])
        job_id = int(item["device_download_job_id"]) if item["device_download_job_id"] else None

        if state == "planned" and job_id is None:
            # 源文件尚未落盘时保留 planned，等待下载完成后再建 job；needs_review 不自动建 job。
            if not self._item_source_exists(int(bundle["torrent_task_id"] or 0), str(item["source_file_rel"] or "")):
                return
            job_id = self._create_item_job(conn, bundle, item)
            conn.execute(
                "UPDATE device_bundle_items SET state = 'installing', device_download_job_id = ?, updated_at = ? WHERE id = ?",
                (job_id, _now(), int(item["id"])),
            )
            stats["advanced"] += 1
            return

        if job_id is None:
            return

        job = conn.execute(
            "SELECT * FROM device_download_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if job is None:
            conn.execute(
                "UPDATE device_bundle_items SET state = 'failed', result_msg = ?, updated_at = ? WHERE id = ?",
                ("关联下载任务不存在", _now(), int(item["id"])),
            )
            return

        job_state = str(job["state"])
        source_hash = str(job["source_sha256"] or "") or self._hash_source_file(str(item["source_file_rel"] or ""))
        product_hash = str(job["product_sha256"] or "") or source_hash
        if job_state == "done":
            self._finish_item(
                conn,
                item,
                state="done",
                result_code=0,
                result_msg=str(job["error"] or ""),
                source_sha256=source_hash,
                product_sha256=product_hash,
                device_task_id=int(job["device_task_id"]) if job["device_task_id"] else None,
            )
            return
        if job_state == "failed":
            reason = str(job["error"] or job["convert_error"] or "下载/转换/安装失败")
            self._finish_item(
                conn,
                item,
                state="failed",
                result_code=1,
                result_msg=reason[:60000],
                source_sha256=source_hash,
                product_sha256=product_hash,
                device_task_id=int(job["device_task_id"]) if job["device_task_id"] else None,
            )
            return
        # 仍在 downloading/converting/dispatching/dispatched：保持 installing。

    def _hash_source_file(self, source_rel: str) -> str:
        """直通 NSP 未记录产物哈希时，对源文件计算 SHA-256 留痕；越界/缺失返回空串。"""
        if not source_rel:
            return ""
        root = self.settings.data_root.resolve()
        path = (root / source_rel).resolve()
        if root not in path.parents or not path.is_file():
            return ""
        return _sha256_file_path(path)

    def _item_source_exists(self, torrent_task_id: int, source_rel: str) -> bool:
        if not torrent_task_id:
            return False
        try:
            files = self._list_source_files(torrent_task_id)
        except ApiError:
            return False
        if not source_rel:
            return bool(files)
        return any(rel == source_rel for _path, rel, _fmt in files)

    def _create_item_job(self, conn: sqlite3.Connection, bundle: sqlite3.Row, item: sqlite3.Row) -> int:
        now = _now()
        title = str(bundle["name"] or item["file_name"])
        cur = conn.execute(
            "INSERT INTO device_download_jobs"
            " (device_id, torrent_task_id, title, title_id, state, file_name, source_file_rel,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'downloading', ?, ?, ?, ?)",
            (
                str(bundle["device_id"]),
                int(bundle["torrent_task_id"] or 0),
                title,
                str(item["title_id"] or ""),
                str(item["file_name"] or ""),
                str(item["source_file_rel"] or ""),
                now,
                now,
            ),
        )
        if cur.lastrowid is None:
            raise ApiError(500, "TSB_BUNDLE_ITEM_JOB_INSERT_FAILED", "下载任务写入未返回 lastrowid")
        return int(cur.lastrowid)

    def _finish_item(
        self,
        conn: sqlite3.Connection,
        item: sqlite3.Row,
        *,
        state: str,
        result_code: int,
        result_msg: str,
        source_sha256: str,
        product_sha256: str,
        device_task_id: int | None,
    ) -> None:
        conn.execute(
            "UPDATE device_bundle_items SET state = ?, result_code = ?, result_msg = ?,"
            " source_sha256 = ?, product_sha256 = ?, device_task_id = ?, updated_at = ? WHERE id = ?",
            (
                state,
                result_code,
                result_msg[:60000],
                source_sha256,
                product_sha256,
                device_task_id,
                _now(),
                int(item["id"]),
            ),
        )

    def _mark_bundle_error(self, bundle_id: int, error: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_install_bundles SET state = 'failed', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (error[:60000], _now(), _now(), bundle_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _notify_bundle(self, bundle: sqlite3.Row, status: str, message: str) -> None:
        if self.notifier is None:
            return
        event_type = "install_done" if status == "done" else "install_failed"
        level = "info" if status == "done" else "warning"
        self.notifier.notify(
            device_id=str(bundle["device_id"]),
            event_type=event_type,
            level=level,
            message=message,
            detail={"bundle_id": int(bundle["id"]), "state": status},
            dedup_key=f"bundle:{bundle['id']}:{status}",
        )
