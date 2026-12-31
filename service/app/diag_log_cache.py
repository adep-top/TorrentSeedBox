"""G1：诊断包设备日志后台抓取缓存（进程内，仅存脱敏结果与元数据）。

口径与约束：
- 异步刷新接口在后台线程跑只读 LS→GET 抓取；成功后把**已脱敏**的尾部日志与元数据
  （时间戳 / 来源 / 行数 / 字节 / 截断 / 耗时）存入进程内缓存，后续普通诊断包导出携带最近缓存。
- 缓存不保存未脱敏原文：入库前逐行走与诊断包同一脱敏流程（token / URL 查询串 / 票据 /
  密钥 / 密码 / Bearer）；平台库同样不留存日志原文（内部任务回包读取后即覆盖为脱敏占位）。
- 进程内缓存随进程重启清空，不落盘到临时文件；单设备一条，并发刷新以状态机去重。
- 本模块不直接接触设备，不包含任何写命令。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from .diagnostic_pack import redact_value

# 缓存存活期：超过后普通导出仍可展示，但标注 stale（供 UI / 审计区分新旧）。
DEFAULT_TTL_SEC = 30 * 60

_LOCK = threading.RLock()
_CACHE: dict[str, dict[str, Any]] = {}


def _public_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """对外快照：剥离内部字段，返回副本（避免调用方改动缓存本体）。"""
    return {
        "status": entry.get("status"),
        "available": bool(entry.get("available", False)),
        "fetched_at": entry.get("fetched_at"),
        "stale": entry.get("stale", False),
        "result": entry.get("result"),
    }


def store_success(device_id: str, result: dict[str, Any], *, fetched_at: int | None = None) -> dict[str, Any]:
    """保存一次成功抓取结果；``result`` 在入库前整体脱敏（含 ``tail_lines``）。"""
    clean = redact_value(result)
    entry: dict[str, Any] = {
        "status": "success",
        "available": True,
        "fetched_at": int(fetched_at if fetched_at is not None else time.time()),
        "stale": False,
        "result": clean,
    }
    with _LOCK:
        _CACHE[device_id] = entry
        return _public_entry(entry)


def store_failure(
    device_id: str,
    reason: str,
    message: str,
    *,
    fetched_at: int | None = None,
    elapsed_ms: int | None = None,
) -> dict[str, Any]:
    """记录一次抓取失败（仅原因 / 消息，不含日志原文）。"""
    entry: dict[str, Any] = {
        "status": "failed",
        "available": False,
        "fetched_at": int(fetched_at if fetched_at is not None else time.time()),
        "stale": False,
        "result": {
            "available": False,
            "reason": reason,
            "message": message,
            "elapsed_ms": elapsed_ms,
        },
    }
    with _LOCK:
        _CACHE[device_id] = entry
        return _public_entry(entry)


def mark_pending(device_id: str) -> None:
    with _LOCK:
        _CACHE[device_id] = {
            "status": "pending",
            "available": False,
            "fetched_at": int(time.time()),
            "stale": False,
            "result": None,
        }


def get(device_id: str, *, ttl_sec: int = DEFAULT_TTL_SEC) -> dict[str, Any] | None:
    """读取缓存快照；超过 TTL 的成功结果标注 ``stale``；无缓存返回 None。"""
    with _LOCK:
        entry = _CACHE.get(device_id)
        if entry is None:
            return None
        snapshot = _public_entry(entry)
        if snapshot["status"] == "success" and snapshot["fetched_at"] is not None:
            snapshot["stale"] = int(time.time()) - int(snapshot["fetched_at"]) > ttl_sec
        return snapshot


def status(device_id: str) -> dict[str, Any]:
    """刷新状态查询；无记录返回 idle 空态。"""
    with _LOCK:
        entry = _CACHE.get(device_id)
        if entry is None:
            return {"status": "idle", "available": False, "fetched_at": None, "stale": False, "result": None}
        return _public_entry(entry)


def is_pending(device_id: str) -> bool:
    with _LOCK:
        entry = _CACHE.get(device_id)
        return bool(entry and entry.get("status") == "pending")


def summary() -> dict[str, Any]:
    """I2 健康面板：进程内日志缓存只读汇总（不含日志原文）。

    缓存随进程重启清空、不落盘；无任何缓存条目时返回空计数 + ``reason``，
    不伪造字节 / 行数。成功条目透出 ``tail_bytes`` / ``tail_lines``（脱敏后体量），
    失败条目只带状态与原因。
    """
    with _LOCK:
        entries: list[dict[str, Any]] = []
        total_tail_bytes = 0
        total_tail_lines = 0
        available = 0
        failed = 0
        for device_id, entry in _CACHE.items():
            raw_result = entry.get("result")
            result = raw_result if isinstance(raw_result, dict) else {}
            tail_bytes = result.get("tail_bytes")
            tail_lines = result.get("tail_lines")
            entry_out: dict[str, Any] = {
                "device_id": str(device_id),
                "status": entry.get("status"),
                "available": bool(entry.get("available", False)),
                "fetched_at": entry.get("fetched_at"),
                "stale": entry.get("stale", False),
            }
            if isinstance(tail_bytes, int):
                entry_out["tail_bytes"] = tail_bytes
                total_tail_bytes += tail_bytes
            if isinstance(tail_lines, int):
                entry_out["tail_lines"] = tail_lines
                total_tail_lines += tail_lines
            if entry.get("status") == "success":
                available += 1
            elif entry.get("status") == "failed":
                failed += 1
                entry_out["reason"] = str(result.get("reason") or "")
            entries.append(entry_out)
        if not entries:
            return {
                "cached_devices": 0,
                "available": 0,
                "failed": 0,
                "total_tail_bytes": None,
                "total_tail_lines": None,
                "entries": [],
                "reason": "进程内日志缓存为空（最近没有设备刷新过日志；缓存重启后清空，不落盘）",
            }
        return {
            "cached_devices": len(entries),
            "available": available,
            "failed": failed,
            "total_tail_bytes": total_tail_bytes,
            "total_tail_lines": total_tail_lines,
            "entries": entries,
            "reason": None,
        }


def clear(device_id: str | None = None) -> None:
    """清空缓存（测试 / 进程重启兜底用）；不传设备则清空全部。"""
    with _LOCK:
        if device_id is None:
            _CACHE.clear()
        else:
            _CACHE.pop(device_id, None)
