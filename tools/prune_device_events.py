#!/usr/bin/env python3
"""D41 历史 ``device_crash`` deduped 行安全清理 / 归档工具。

背景：平台 r88+ 对冷却窗口内重复崩溃不再落 ``deduped`` 行；修复前累积的历史
``device_events`` 行仍保留在生产库。本工具只清理这批历史重复行，口径如下：

- 仅作用于 ``event_type='device_crash'`` 且 ``delivery='deduped'`` 的行；
- **永远保留** 所有 ``delivery='sent'`` 行，以及任何非 ``deduped`` 投递结果；
- 其他事件类型（``device_crash_parse_failed``、``install_done`` 等）完全不受影响；
- 按 ``dedup_key`` 分组，每组保留最近 N 条 deduped（``--keep-recent``，默认 5），
  其余候选删除；
- 默认 dry-run，只输出将删除 / 将保留的计数，不改库；加 ``--apply`` 才正式删除；
- ``--apply`` 前自动用 SQLite backup API 做整库备份（可经 ``--backup`` 指定路径，
  与主库同卷）；备份失败则中止，不做任何删除；
- 审计写入既有 ``audit_logs`` 表（``action='device.events_prune'``），只记录
  时间 / 执行人 / 筛选口径 / 删除数 / 备份路径，不落消息、摘要、URL、IP 等敏感内容。

用法（生产容器内）：
  python3 tools/prune_device_events.py \\
      --db /var/lib/torrentseedbox/config/app.db \\
      [--device sw-xxxx] [--keep-recent 5]            # dry-run 预览
  python3 tools/prune_device_events.py --db ... --apply [--backup /path/bak.db]

环境变量 ``TSB_DB`` 可作为 ``--db`` 的默认值。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

AUDIT_ACTION = "device.events_prune"
DEFAULT_DB = os.environ.get("TSB_DB", "/var/lib/torrentseedbox/config/app.db")


@dataclass
class PruneGroup:
    """单个 dedup_key 分组的保留 / 删除计划。"""

    dedup_key: str
    total: int
    keep_ids: list[int] = field(default_factory=list)
    delete_ids: list[int] = field(default_factory=list)


@dataclass
class PrunePlan:
    """全量清理计划；同时记录必须原样保留的行数，供复核。"""

    device: str | None
    keep_recent: int
    groups: list[PruneGroup]
    matched_deduped: int
    sent_rows: int
    other_crash_rows: int
    non_crash_rows: int

    @property
    def delete_ids(self) -> list[int]:
        return [row_id for group in self.groups for row_id in group.delete_ids]


def _query_protected_counts(conn: sqlite3.Connection, device: str | None) -> dict[str, int]:
    """统计必须原样保留的行：sent、其他投递结果的崩溃行、非崩溃事件。"""
    where = ["event_type = 'device_crash'"]
    params: list[Any] = []
    if device:
        where.append("device_id = ?")
        params.append(device)
    where_sql = " AND ".join(where)

    sent = conn.execute(
        f"SELECT COUNT(*) AS n FROM device_events WHERE {where_sql} AND delivery = 'sent'",
        params,
    ).fetchone()
    other = conn.execute(
        f"SELECT COUNT(*) AS n FROM device_events WHERE {where_sql} "
        "AND delivery NOT IN ('sent', 'deduped')",
        params,
    ).fetchone()

    non_crash_where = ["event_type != 'device_crash'"]
    non_crash_params: list[Any] = []
    if device:
        non_crash_where.append("device_id = ?")
        non_crash_params.append(device)
    non_crash = conn.execute(
        f"SELECT COUNT(*) AS n FROM device_events WHERE {' AND '.join(non_crash_where)}",
        non_crash_params,
    ).fetchone()
    return {
        "sent_rows": int(sent["n"]),
        "other_crash_rows": int(other["n"]),
        "non_crash_rows": int(non_crash["n"]),
    }


def build_plan(conn: sqlite3.Connection, *, keep_recent: int, device: str | None = None) -> PrunePlan:
    """按 dedup_key 分组计算保留 / 删除计划；只读，不改库。

    每组按 ``created_at DESC, id DESC`` 排序，保留最近 N 条；``keep_recent=0`` 表示
    该组 deduped 行全部纳入删除候选。
    """
    if keep_recent < 0:
        raise ValueError("--keep-recent 不能为负数")

    where = ["event_type = 'device_crash'", "delivery = 'deduped'"]
    params: list[Any] = []
    if device:
        where.append("device_id = ?")
        params.append(device)
    rows = conn.execute(
        "SELECT id, dedup_key, created_at FROM device_events "
        f"WHERE {' AND '.join(where)} ORDER BY dedup_key, created_at DESC, id DESC",
        params,
    ).fetchall()

    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(str(row["dedup_key"]), []).append(row)

    groups: list[PruneGroup] = []
    for dedup_key, group_rows in grouped.items():
        group = PruneGroup(dedup_key=dedup_key, total=len(group_rows))
        for index, row in enumerate(group_rows):
            if index < keep_recent:
                group.keep_ids.append(int(row["id"]))
            else:
                group.delete_ids.append(int(row["id"]))
        groups.append(group)

    protected = _query_protected_counts(conn, device)
    return PrunePlan(
        device=device,
        keep_recent=keep_recent,
        groups=groups,
        matched_deduped=len(rows),
        **protected,
    )


def backup_database(db_path: Path, backup_path: Path | None = None) -> Path:
    """用 SQLite backup API 整库备份；WAL 中已提交内容一并复制。

    备份文件默认与主库同卷，文件名带 UTC 时间戳；调用方应在任何删除前完成备份。
    """
    if not db_path.exists():
        raise FileNotFoundError(f"数据库不存在：{db_path}")
    if backup_path is None:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        backup_path = db_path.with_name(f"{db_path.name}.prune-{stamp}.bak")
    backup_path.parent.mkdir(parents=True, exist_ok=True)

    src = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        dst = sqlite3.connect(str(backup_path), timeout=5.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return backup_path


def write_audit(
    conn: sqlite3.Connection,
    *,
    actor: str,
    device: str | None,
    keep_recent: int,
    delete_count: int,
    backup_path: Path | None,
    dry_run: bool,
) -> int:
    """写一条审计记录；detail 只含口径与计数，不含事件消息 / 摘要。返回审计行 id。"""
    detail = json.dumps(
        {
            "scope": "device_crash/deduped",
            "device": device or "",
            "keep_recent": keep_recent,
            "delete_count": delete_count,
            "backup_path": str(backup_path) if backup_path else "",
            "dry_run": dry_run,
        },
        ensure_ascii=False,
    )
    cursor = conn.execute(
        "INSERT INTO audit_logs "
        "(created_at, actor_email, actor_user_id, actor_role, action, method, path, "
        " target, status_code, result, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(time.time()),
            "",
            actor or "cli",
            "admin",
            AUDIT_ACTION,
            "CLI",
            "tools/prune_device_events.py",
            device or "",
            200,
            "ok",
            detail,
        ),
    )
    if cursor.lastrowid is None:
        raise RuntimeError("audit insert did not return lastrowid")
    return int(cursor.lastrowid)


def apply_plan(
    conn: sqlite3.Connection,
    plan: PrunePlan,
    *,
    actor: str,
    backup_path: Path | None,
) -> dict[str, Any]:
    """在单事务内删除候选行并写审计；失败回滚，不留半删除状态。"""
    delete_ids = plan.delete_ids
    conn.execute("BEGIN")
    try:
        if delete_ids:
            conn.executemany(
                "DELETE FROM device_events WHERE id = ?",
                [(row_id,) for row_id in delete_ids],
            )
        audit_id = write_audit(
            conn,
            actor=actor,
            device=plan.device,
            keep_recent=plan.keep_recent,
            delete_count=len(delete_ids),
            backup_path=backup_path,
            dry_run=False,
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"deleted": len(delete_ids), "audit_id": audit_id}


def format_report(plan: PrunePlan, *, dry_run: bool) -> str:
    """生成人类可读的预览 / 结果摘要（不含敏感事件内容）。"""
    lines = [
        f"模式：{'DRY-RUN（未写库）' if dry_run else 'APPLY（已执行删除）'}",
        f"设备过滤：{plan.device or '全部设备'}；每组保留最近 {plan.keep_recent} 条 deduped",
        f"候选 device_crash/deduped：{plan.matched_deduped} 行；"
        f"将删除 {len(plan.delete_ids)} 行；将保留 {plan.matched_deduped - len(plan.delete_ids)} 行",
        f"必须原样保留：sent {plan.sent_rows} 行；其他投递结果崩溃 {plan.other_crash_rows} 行；"
        f"非崩溃事件 {plan.non_crash_rows} 行",
    ]
    if plan.groups:
        lines.append("按 dedup_key 分组：")
        for group in plan.groups:
            lines.append(
                f"  - {group.dedup_key or '(空)'}：共 {group.total}，"
                f"保留 {len(group.keep_ids)}，删除 {len(group.delete_ids)}"
            )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB, help="SQLite 数据库路径")
    parser.add_argument("--device", default=None, help="仅清理指定 device_id 的行")
    parser.add_argument("--keep-recent", type=int, default=5, help="每组保留最近 N 条 deduped（默认 5）")
    parser.add_argument("--apply", action="store_true", help="正式执行删除；默认 dry-run 只预览")
    parser.add_argument("--backup", default=None, help="备份文件路径（默认与主库同卷、带时间戳）")
    parser.add_argument("--actor", default=os.environ.get("USER", "cli"), help="审计执行人标识")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    db_path = Path(args.db)
    backup_path = Path(args.backup) if args.backup else None

    if not db_path.exists():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 2

    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        plan = build_plan(conn, keep_recent=args.keep_recent, device=args.device)
        print(format_report(plan, dry_run=not args.apply))

        if not args.apply:
            print("\nDRY-RUN：未改动数据库；确认无误后加 --apply 执行。")
            return 0

        backup_done = backup_database(db_path, backup_path)
        print(f"备份完成：{backup_done}")
        result = apply_plan(conn, plan, actor=args.actor, backup_path=backup_done)
        print(f"已删除 {result['deleted']} 行；审计记录 id={result['audit_id']}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
