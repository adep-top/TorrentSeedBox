"""设备一键诊断包（docs/17 §F F1、§G G1）。

只读汇总单台设备的平台侧心跳快照、最新 APP LIST 快照、最近任务 / 事件 / 告警 / 审计，
输出脱敏 ZIP（``manifest.json`` + 分类 JSON / 文本），或 ``?format=json`` 直接返回 JSON。

口径与约束：
- 只读：不向设备下发任何写命令、不写/删设备文件、不重启设备。G1 起在既有平台缓存缺失时，
  经既有只读任务协议（v47 `LS`/`GET`）实时抓取设备 ``/switch/agent/sys25.log`` 尾部；
  离线 / 超时 / 权限失败 / 文件不存在 / 回包异常一律降级为包内 ``warning``，不阻塞其它分区。
- 平台侧若缓存了既有日志尾部（``<log_dir>/<device_id>/sys25.log``），按字节 / 行数上限读取，
  作为实时抓取失败后的兜底。
- 脱敏：token、URL 查询串、下载票据、密钥 / 密码等敏感串在序列化前统一脱敏；
  设备 token 密文 / 哈希列不进入诊断包；实时抓取到的日志原文不落库（内部任务回包读取后即脱敏覆盖）。
- 限制：总包大小、单文件大小、日志尾部字节 / 行数、各类记录条数均有上限。
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import __version__
from .audit import list_audit_logs

# —— 大小 / 条数 / 超时上限（F1 诊断包口径） ——
LIMITS: dict[str, int] = {
    "max_pack_bytes": 4 * 1024 * 1024,  # 总包 4 MiB
    "max_section_bytes": 512 * 1024,  # 单文件 512 KiB
    "log_tail_bytes": 16 * 1024,  # sys25.log 尾部 16 KiB
    "log_tail_lines": 200,  # sys25.log 尾部 200 行
    "log_fetch_timeout_sec": 10,  # G1 实时抓取总超时 8–10s（默认快速路径）
    "log_fetch_await_timeout_sec": 90,  # G1/H3 收口：await_log / 后台刷新放宽总预算到 90s
    "log_fetch_await_ls_budget_sec": 45,  # 放宽预算下 LS 阶段预留 45s
    "read_timeout_sec": 3,  # 平台侧既有文件读取超时（本地文件，兜底用）
    "max_tasks": 30,
    "max_events": 30,
    "max_alerts": 30,
    "max_audit": 30,
    "max_app_items": 698,  # 真机全量口径（r92：698 条 / 26,841 B）
}

# —— 脱敏正则 ——
_TOKEN_RE = re.compile(r"\btsbd_[A-Za-z0-9]+\b")
_TICKET_URL_RE = re.compile(r"(/api/device-downloads/)[A-Za-z0-9_-]+")
_SECRET_QUERY_RE = re.compile(
    r"([?&])(token|access_token|secret|api_key|apikey|ticket|key|password|passwd|"
    r"access_key|private_key)=([^&#]*)",
    re.IGNORECASE,
)
_SECRET_ASSIGN_RE = re.compile(
    r"\b(password|passwd|secret|token|api_key|apikey|ticket|access_key|private_key|api_secret)"
    r"\s*[:=]\s*[^\s,;\"'&]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._-]+", re.IGNORECASE)

# 按字段名整体置空的敏感键（值不进入诊断包）
_SECRET_KEYS = {
    "token",
    "token_enc",
    "token_hash",
    "prev_token_enc",
    "prev_token_hash",
    "secret",
    "password",
    "passwd",
    "ticket",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "api_secret",
}

# 设备状态分区白名单列（不含 token 密文 / 哈希）
_DEVICE_FIELDS = (
    "device_id",
    "name",
    "hostname",
    "firmware",
    "capabilities",
    "status",
    "link_state",
    "machine_state",
    "foreground_title_id",
    "foreground_title",
    "battery",
    "charging",
    "storage_free",
    "sd_mounted",
    "sd_free",
    "sd_total",
    "uptime_s",
    "source",
    "created_at",
    "last_seen_at",
    "state_updated_at",
)


class LogReadError(Exception):
    """平台侧既有日志尾部读取失败（缺失 / IO 错误 / 超时）。"""


def redact_str(text: str) -> str:
    """脱敏单个字符串：token / 票据 URL / URL 查询串 / 赋值密钥 / Bearer 令牌。"""
    if not isinstance(text, str):
        return text
    text = _TOKEN_RE.sub("tsbd_<redacted>", text)
    text = _TICKET_URL_RE.sub(r"\1<redacted>", text)
    text = _SECRET_QUERY_RE.sub(r"\1\2=<redacted>", text)
    text = _BEARER_RE.sub("Bearer <redacted>", text)
    text = _SECRET_ASSIGN_RE.sub(lambda match: f"{match.group(1)}=<redacted>", text)
    return text


def redact_value(obj: Any) -> Any:
    """递归脱敏 dict / list / str；标量原样返回。"""
    if isinstance(obj, Mapping):
        return {
            str(key): ("<redacted>" if str(key).lower() in _SECRET_KEYS else redact_value(value))
            for key, value in obj.items()
        }
    if isinstance(obj, list):
        return [redact_value(item) for item in obj]
    if isinstance(obj, str):
        return redact_str(obj)
    return obj


def _read_log_tail(path: Path, max_bytes: int, max_lines: int) -> dict[str, Any]:
    """读取既有文件尾部；仅读不写。缺失 / IO 错误抛 :class:`LogReadError`。"""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - max_bytes))
            raw = handle.read(max_bytes)
    except FileNotFoundError as exc:
        raise LogReadError("file_not_found") from exc
    except OSError as exc:
        raise LogReadError(f"io_error: {exc}") from exc
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()[-max_lines:]
    return {
        "available": True,
        "path": str(path),
        "tail_bytes": min(size, max_bytes),
        "file_bytes": size,
        "truncated": size > max_bytes,
        "tail_lines": lines,
    }


def _device_section(row: Mapping[str, Any], now: int) -> dict[str, Any]:
    caps = [c for c in str(row["capabilities"] or "").split(",") if c]
    last_seen = row["last_seen_at"]
    if last_seen is None or int(last_seen) == 0:
        link_state = "pending"
    elif now - int(last_seen) <= 45:
        link_state = "online"
    else:
        link_state = "offline"
    section: dict[str, Any] = {
        "device_id": str(row["device_id"]),
        "name": str(row["name"] or ""),
        "hostname": str(row["hostname"] or ""),
        "firmware": str(row["firmware"] or ""),
        "capabilities": caps,
        "status": "online" if link_state == "online" else "offline",
        "link_state": link_state,
        "machine_state": str(row["machine_state"] or "unknown"),
        "foreground_title_id": str(row["foreground_title_id"] or ""),
        "foreground_title": str(row["foreground_title"] or ""),
        "battery": row["battery"],
        "charging": None if row["charging"] is None else bool(row["charging"]),
        "storage_free": row["storage_free"],
        "sd_mounted": None if row["sd_mounted"] is None else int(row["sd_mounted"]),
        "sd_free": row["sd_free"],
        "sd_total": row["sd_total"],
        "uptime_s": row["uptime_s"],
        "source": str(row["source"] or "self"),
        "created_at": row["created_at"],
        "last_seen_at": last_seen,
        "state_updated_at": row["state_updated_at"],
    }
    return {key: section[key] for key in _DEVICE_FIELDS}


def _apps_section(devices: Any, device_id: str) -> dict[str, Any]:
    apps = devices.device_apps(device_id)
    items = list(apps.get("items") or [])
    truncated = False
    if len(items) > LIMITS["max_app_items"]:
        items = items[: LIMITS["max_app_items"]]
        truncated = True
    return {
        "device_id": device_id,
        "updated_at": apps.get("updated_at"),
        "total": len(apps.get("items") or []),
        "truncated": truncated,
        "items": items,
    }


def _tasks_section(devices: Any, device_id: str) -> dict[str, Any]:
    tasks = devices.device_tasks(device_id)
    return {"total": len(tasks), "items": tasks[: LIMITS["max_tasks"]]}


def _events_section(devices: Any, device_id: str) -> dict[str, Any]:
    activity = devices.device_activity(device_id, limit=LIMITS["max_events"])
    events = list(activity.get("events") or [])
    return {"total": len(events), "items": events[: LIMITS["max_events"]]}


def _alerts_section(observability: Any, device_id: str) -> dict[str, Any]:
    status = observability.alerts_status()
    events = [
        event
        for event in (status.get("events") or [])
        if str(event.get("device_id")) == device_id
    ]
    return {
        "enabled": status.get("enabled"),
        "active_count": status.get("active_count"),
        "total": len(events),
        "items": events[: LIMITS["max_alerts"]],
    }


def _audit_section(resolved: Any, device_id: str) -> dict[str, Any]:
    logs = list_audit_logs(resolved.db_path, limit=200)
    items = [
        item
        for item in (logs.get("items") or [])
        if str(item.get("target")) == device_id or device_id in str(item.get("path") or "")
    ]
    return {"total": len(items), "items": items[: LIMITS["max_audit"]]}


def _syslog_section(
    log_dir: Path | None,
    device_id: str,
    *,
    fetcher: Any = None,
    await_log: bool = False,
    log_cache: dict[str, Any] | None = None,
    log_warmer: Any = None,
) -> dict[str, Any]:
    # G1/H3：仅 await_log 才在请求内做实时抓取（放宽 90s 预算）；默认快速 export 不阻塞在
    # 设备异步任务链路上，直接回落后台刷新脱敏缓存 → 平台既有本地日志缓存 → 降级 warning。
    fetched: dict[str, Any] | None = None
    if fetcher is not None and await_log:
        kwargs: dict[str, Any] = {
            "max_bytes": LIMITS["log_tail_bytes"],
            "max_lines": LIMITS["log_tail_lines"],
            "timeout_sec": LIMITS["log_fetch_await_timeout_sec"],
            "ls_budget_sec": LIMITS["log_fetch_await_ls_budget_sec"],
        }
        try:
            fetched = fetcher(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 分区失败不得拖垮整包
            fetched = {"available": False, "reason": "fetch_error", "message": f"{type(exc).__name__}: {exc}"}
    if fetched is not None and fetched.get("available"):
        return fetched

    cached_result: dict[str, Any] | None = None
    cached_fetched_at: Any = None
    cached_stale = False
    if log_cache is not None and log_cache.get("status") == "success":
        cached_result = log_cache.get("result")
        cached_fetched_at = log_cache.get("fetched_at")
        cached_stale = bool(log_cache.get("stale", False))
    if cached_result:
        result = dict(cached_result)
        result["cached"] = True
        result["fetched_at"] = cached_fetched_at
        if await_log and fetched is not None:
            # 实时抓取失败回落缓存：不等 TTL 直接标 stale，附本次失败原因；后台预热一次
            # （预热走后台刷新链路、不在本分区内递归触发；预热失败不影响本次响应）。
            result["stale"] = True
            result["fallback_reason"] = str(fetched.get("reason") or fetched.get("message") or "realtime_fetch_failed")
            if log_warmer is not None:
                try:
                    log_warmer(device_id)
                except Exception:  # noqa: BLE001 - 预热失败不得拖垮本次诊断包
                    pass
        else:
            result["stale"] = cached_stale
        return result

    local_path = Path(log_dir) / device_id / "sys25.log" if log_dir is not None else None
    if local_path is not None and local_path.exists():
        return _read_log_tail(local_path, LIMITS["log_tail_bytes"], LIMITS["log_tail_lines"])
    if fetched is not None:
        return fetched
    if log_cache is not None and log_cache.get("status") == "failed":
        cached_fail = log_cache.get("result") or {}
        return {
            "available": False,
            "reason": cached_fail.get("reason") or "unavailable",
            "message": cached_fail.get("message") or "后台日志刷新失败。",
        }
    if local_path is None:
        return {
            "available": False,
            "reason": "no_cached_log_dir",
            "message": "平台未配置日志缓存目录，未向设备发起读取。",
        }
    return {
        "available": False,
        "reason": "file_not_found",
        "path": str(local_path),
        "message": "平台无该设备既有日志缓存文件；设备实时抓取失败。",
    }


def _run_section(name: str, builder: Any, warnings: list[str], **kwargs: Any) -> dict[str, Any]:
    try:
        return builder(**kwargs)
    except Exception as exc:  # noqa: BLE001 - 诊断包分区失败不得拖垮整包
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}


def build_pack(
    *,
    devices: Any,
    observability: Any,
    resolved: Any,
    device_id: str,
    now: int,
    log_dir: Path | None = None,
    log_fetcher: Any = None,
    await_log: bool = False,
    log_cache: dict[str, Any] | None = None,
    log_warmer: Any = None,
) -> dict[str, Any]:
    """汇总单台设备诊断包；各分区独立降级，失败记入 ``manifest.warnings``。

    ``await_log=True`` 时实时抓取放宽到 90s 预算；``log_cache`` 为后台刷新接口沉淀的
    脱敏缓存快照（无缓存时传 None）；``log_warmer`` 为实时抓取失败回落缓存时的后台预热回调。
    """
    row = devices.get_device(device_id)  # 不存在 → 404（ApiError 由路由层抛出）
    warnings: list[str] = []

    sections: dict[str, Any] = {
        "device": _run_section("device", lambda: _device_section(row, now), warnings),
        "apps_list": _run_section("apps_list", _apps_section, warnings, devices=devices, device_id=device_id),
        "tasks": _run_section("tasks", _tasks_section, warnings, devices=devices, device_id=device_id),
        "events": _run_section("events", _events_section, warnings, devices=devices, device_id=device_id),
        "alerts": _run_section("alerts", _alerts_section, warnings, observability=observability, device_id=device_id),
        "audit": _run_section("audit", _audit_section, warnings, resolved=resolved, device_id=device_id),
        "sys25_log": _run_section(
            "sys25_log",
            _syslog_section,
            warnings,
            log_dir=log_dir,
            device_id=device_id,
            fetcher=log_fetcher,
            await_log=await_log,
            log_cache=log_cache,
            log_warmer=log_warmer,
        ),
    }

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": now,
        "service_version": __version__,
        "device_id": str(row["device_id"]),
        "sections": list(sections.keys()),
        "await_log": await_log,
        "limits": dict(LIMITS),
        "redaction": "token / URL 查询串 / 下载票据 / 密钥 / 密码已脱敏；设备 token 密文与哈希未纳入。",
        "warnings": warnings,
    }
    for name, section in sections.items():
        if not section.get("available", True):
            reason = section.get("reason") or section.get("error") or "unavailable"
            warnings.append(f"{name}: 分区不可用降级 warning（{reason}）")
    return {"manifest": manifest, "sections": redact_value(sections)}


def _serialize_section(payload: Any, name: str) -> bytes:
    cap = LIMITS["max_section_bytes"]
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if len(data) <= cap:
        return data
    # 单文件超限：按条目二分截断并标注截断（JSON 仍保持可解析）
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        trimmed = dict(payload)
        items = list(trimmed["items"])
        while len(items) > 1:
            trimmed["items"] = items
            candidate = json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")
            if len(candidate) <= cap:
                break
            items = items[: len(items) // 2]
        trimmed["items"] = items
        trimmed["truncated"] = True
        data = json.dumps(trimmed, ensure_ascii=False, indent=2).encode("utf-8")
    if len(data) > cap:
        data = json.dumps(
            {"available": False, "truncated": True, "error": f"section {name} 超过单文件上限已截断"},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
    return data


def build_zip(pack: dict[str, Any]) -> bytes:
    """把诊断包序列化为脱敏 ZIP（manifest.json + 各分区 JSON）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in pack["sections"].items():
            archive.writestr(f"{name}.json", _serialize_section(payload, name))
        archive.writestr("manifest.json", json.dumps(pack["manifest"], ensure_ascii=False, indent=2))
    body = buf.getvalue()
    if len(body) > LIMITS["max_pack_bytes"]:
        raise LogReadError("pack_exceeds_max_size")
    return body
