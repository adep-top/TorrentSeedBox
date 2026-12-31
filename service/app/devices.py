"""设备接入与远程下发队列（B6 阶段 1/1.5，平台侧）。

- 预配模式：平台先生成 device_id + 高熵 token（存 SHA-256 哈希用于鉴权；另存 HMAC-CTR 密文供 admin
  再次复制/下载 `remote.conf`），设备拿配置出站心跳后自动上线；同时保留设备自注册链路。
- 下发任务：admin 分发（install/note），设备出站轮询领取、逐步回写状态与结果。
- 设备身份与用户会话/网关签名隔离；本模块只做数据与业务校验，HTTP 鉴权接入见 main.py。
- 设计、状态模型与协议边界见 `docs/15-switch-remote-control-design.md` §12/§13；
  未真机验证前不新增设备端命令。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import shutil
import sqlite3
import threading
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import app_library, diag_log_cache
from .audit import record_event
from .config import Settings
from .crash_reports import CrashReportService
from .db import connect
from .errors import ApiError
from .memory_sampler import MemorySampler
from .nsz_convert import (
    ConvertError,
    SourceProvider,
    convert_nsz_to_nsp,
    convert_nsz_to_nsp_streaming,
    detect_format,
)
from .retry_policy import (
    DANGER_RETRY_BLOCKED_ACTIONS,
    DEFAULT_RETRYABLE_ACTIONS,
    classify_failure,
)

_logger = logging.getLogger("tsb.devices")
# 设备超过该秒数无心跳视为离线（与通知服务同口径）。
_OFFLINE_AFTER_SEC = 90

# G1：诊断包实时抓取设备 sys25.log 尾部（只读；复用 v47 既有 LS/GET 协议，不新增设备端命令/二进制）。
_DIAG_LOG_PATH = "/switch/agent/sys25.log"
_DIAG_LOG_DIR = "/switch/agent"
_LOG_FETCH_TIMEOUT_SEC = 10  # 默认快速导出总超时 8–10s（可配常量，默认遵守）
_LOG_FETCH_POLL_SEC = 0.5
_LOG_FETCH_LS_BUDGET_SEC = 3.5
# G1/H3 收口：异步任务链路在空闲退避下拾取/回包需 13–32s，await_log / 后台刷新放宽预算到 90s，
# LS 阶段预留 45s，GET 阶段用剩余预算；普通快速导出仍走 10s 预算，不拖慢整包。
_LOG_FETCH_AWAIT_TIMEOUT_SEC = 90
_LOG_FETCH_AWAIT_LS_BUDGET_SEC = 45
_LOG_FETCH_MAX_BYTES = 16 * 1024  # 与诊断包 log_tail_bytes 对齐
_LOG_FETCH_MAX_LINES = 200
# H3 冷启动消缺：首轮 LS/GET 未在预算内到终态后，在**总预算内**自动补跑一轮（不放大总预算）。
# 离线 / 设备不可用属于前置判定，不重试；超时 / 回包拒绝 / 设备错误 / 未上报条目视为可重试瞬态。
_LOG_FETCH_MAX_RETRIES = 1
_LOG_FETCH_RETRYABLE_REASONS = frozenset({"timeout", "device_error", "response_rejected", "file_not_found"})
# 存储原始心跳快照保留期：超过后按天聚合进 device_storage_daily 并清理原始点（D45 归档口径）。
_STORAGE_SNAPSHOT_RETENTION_SEC = 30 * 24 * 3600

# I1 任务时间线：五阶段（docs/17 §I I1）。事件落 device_job_stage_events（迁移 032）；
# 缺事件的历史任务由 timeline 视图用既有时间锚点派生兜底，响应标 derived，不编造时间。
_JOB_TIMELINE_STAGES = ("download", "convert", "dispatch", "install", "cleanup")
_JOB_STAGE_LABELS = {
    "download": "下载",
    "convert": "转换",
    "dispatch": "派发",
    "install": "安装",
    "cleanup": "清理",
}
_JOB_TERMINAL_STATES = ("dispatching", "dispatched", "done", "failed")

_DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TITLE_ID_PATTERN = re.compile(r"^[0-9a-f]{16}$")
_ACTIONS = (
    "install", "note", "reboot", "shutdown", "power_info",
    "app_list", "app_uninstall", "app_exit", "fs_list", "fs_tree", "fs_delete",
    "fs_mkdir", "fs_move", "album_list", "screenshot", "fs_read",
)
# 仅平台内部诊断包抓取使用的只读动作；不向公开 dispatch 路由暴露。
_INTERNAL_ACTIONS = frozenset({"fs_read"})
# 内部任务 detail 标记：终态链路据此跳过通知/重试/自动清理。
_INTERNAL_TASK_DETAIL = {"internal": "diag_log_fetch"}
_CONFIRM_ACTIONS = ("reboot", "shutdown", "app_uninstall", "app_exit", "fs_delete", "fs_move")
# v47：任务回包上限由 12000 提到 64 KiB。真机全量 APP LIST 698 条 ≈ 26.8 KiB，
# 旧 12000 字符会在设备缓冲扩容后继续截断平台落库快照；SQLite TEXT 无定长上限，
# 64 KiB 与设备侧 g_task_resp/DISP_SINK_CAP 对齐，留约 2.4× 余量。
_MAX_RESULT_MSG = 65536
_MAX_DETAIL_TEXT = 60000
# 下载票据（Switch PULL NSP）有效期 1 h；上传/下载传输票据有效期 2 h。
# 票据只对绑定的 device_id + device_task_id 有效，终态立即撤销（见 018 迁移）。
_DOWNLOAD_TICKET_TTL_SEC = 3600
_TRANSFER_TTL_SEC = 2 * 3600
_TICKET_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_STATES = ("dispatched", "downloading", "installing", "done", "failed")
_TERMINAL_STATES = ("done", "failed")
_MACHINE_STATES = ("idle", "in_game", "installing", "sleeping", "unknown")
_MAX_TEXT = 256
_SHOT_RC_PATTERN = re.compile(r"(?:applet_rc|capssu_rc)=0x([0-9a-fA-F]+)")
# D31 平台侧防御：v41 sysmodule 在任务执行期间会把并发 8099 查询（如 PING）的回包
# 混入任务响应缓冲，导致「实际失败但上报 done」。平台对 done 回包做结构校验：
# 安装必须是一行完整的 `PUSH dl=... install rc=0 ...`；任何 ERR 行 / PONG 污染 /
# 多行日志 / 非 0 install rc 都按 failed 收口，禁止误记 done 或触发自动清理/关机。
_ERR_RESPONSE_RE = re.compile(r"(?m)^ERR(?:\s|$)")
_PONG_RESPONSE_RE = re.compile(r"(?m)^PONG(?:\s|$)")
_INSTALL_RC_RE = re.compile(r"(?:^|\s)install rc=(-?\d+)(?=\s|$)")
# D30：每次安装使用独立的设备侧临时路径，避免固定 /switch/agent/push.nsp 的跨产物前缀污染；
# 任务完成后平台自动下发 fs_delete 清理（仅清理由平台生成的 tsb_push_* 路径）。
_PUSH_PATH_PREFIX = "/switch/agent/tsb_push_"
_PUSH_PATH_PATTERN = re.compile(r"^/switch/agent/tsb_push_[A-Za-z0-9_-]{1,80}\.nsp$")


def _new_push_path() -> str:
    """手动下发 install 未指定 path 时生成唯一临时路径。"""
    return f"{_PUSH_PATH_PREFIX}{secrets.token_hex(8)}.nsp"


def _job_push_path(job_id: int) -> str:
    """下载 job 的唯一安装路径（重试同一任务时保持不变，便于同任务断点续传）。"""
    return f"{_PUSH_PATH_PREFIX}job_{int(job_id)}.nsp"


def _screenshot_saved(result_msg: str) -> bool:
    """截图回传至少一条路径返回 0 才算保存成功；两条都非 0 视为失败。"""
    codes = [int(value, 16) for value in _SHOT_RC_PATTERN.findall(result_msg)]
    if not codes:
        return True
    return any(code == 0 for code in codes)


def _coerce_epoch(value: Any) -> int | None:
    """把设备上报的时间戳收敛成正整数 epoch 秒；布尔/非整数/<=0 一律视为未知。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if value != value:  # NaN
            return None
        return int(value) if value > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        return int(text) or None
    return None


def _sanitize_task_anchors(
    picked_at: Any,
    poll_gap: Any,
    created_at: Any,
    now: int,
    device_now: Any = None,
) -> tuple[int | None, int | None, float | None]:
    """收敛设备回包里的真实拾取锚点（L1，迁移 035），返回 `(picked_at, poll_gap_sec, clock_offset_sec)`。

    只做可信度收敛，不回填、不猜测：设备 v49+ 在真正取走任务时记录 epoch 秒并随回包带上；
    旧固件（v48 及更早）不带该字段 → 返回 None，聚合侧回退 updated_at 代理锚点。

    时钟时基：Switch 的 RTC 与服务器并不同源（真机实测偏差十几秒），直接比较设备 epoch 与
    `created_at`/`reported_at` 会把锚点算成「晚于回包」。设备在回包里额外带 `device_now`
    （回包发出时的设备 epoch），平台按 `offset = now − device_now` 把 picked_at 折算到
    平台时基后落库；偏差超过 ±1 h 视为设备时钟不可信，锚点整体丢弃（回退代理）。
    - 折算后 picked_at 必须落在 `[created_at−1, now+60]`，否则丢弃，避免污染窗口；
    - poll_gap 是设备端「上次回包 → 本次取任务」的秒数（设备内差值，不受时基影响），
      仅用于验证空闲退避，合法区间 `[0, 86400]`，越界丢弃。

    N1（迁移 036）：返回值第三项是 `clock_offset_sec = server now − device_now`（带符号秒），
    偏差 ≤ ±1h 才留档（超阈值与锚点一起整条丢弃）；设备未带 device_now（v48 及更早）→ None。
    """
    picked = _coerce_epoch(picked_at)
    clock_offset: float | None = None
    dev_now = _coerce_epoch(device_now)
    if dev_now is not None:
        offset = int(now) - dev_now
        if abs(offset) <= 3600:
            clock_offset = float(offset)
    if picked is not None:
        if dev_now is not None and clock_offset is None:
            picked = None  # 偏差超 ±1h：设备时钟不可信，锚点整体丢弃
        elif dev_now is not None and clock_offset is not None:
            picked = picked + int(clock_offset)
        if picked is not None:
            lower = int(created_at) - 1 if created_at is not None else 0
            if picked < lower or picked > now + 60:
                picked = None
    gap = _coerce_nonneg_seconds(poll_gap)
    if gap is not None and gap > 86400:
        gap = None
    if picked is None:
        # 锚点不可信时，间隔样本也失去参照，一并丢弃（不写半真数据）；
        # 但时钟偏差本身来自 device_now（与 picked_at 无关），可独立留档（偏差超 ±1h 已在上面置 None）。
        return None, None, clock_offset
    return picked, gap, clock_offset


def _coerce_nonneg_seconds(value: Any) -> int | None:
    """收敛设备上报的非负秒数（poll_gap 允许 0：忙时回包后立即连拉）。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if value != value:
            return None
        return int(value) if value >= 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            return None
        return int(text)
    return None


def _prefix_files(info: dict[str, object]) -> list[dict[str, object]]:
    """按生产者（engine.prefix_info）声明的形状校验 files：`{path, offset, size}` 映射列表。

    生产者返回 `dict[str, object]`，字段未静态承诺；files 非列表或条目非 dict 时
    按空列表处理（调用方据此回退本地文件大小），不抛异常。
    """
    raw = info.get("files")
    if not isinstance(raw, (list, tuple)):
        return []
    return [entry for entry in raw if isinstance(entry, dict)]


def _prefix_int(value: object, default: int = 0) -> int:
    """按生产者声明的形状把 prefix_info 数值字段（contiguous_bytes/offset/size）收敛为 int。

    与原 `int(x or 0)` 行为一致：int/float/数字串按 int() 解析，None/其他类型取 default。
    """
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _validate_done_report(action: str, result_msg: str) -> tuple[bool, str]:
    """校验设备上报 `done` 的回包结构；返回 `(是否有效, 原因)`。

    - 所有动作：`ERR ...` 开头行、`PONG ...` 污染行都判无效；
    - `install`：必须单行、`PUSH dl=` 开头、且恰好一个 `install rc=0`
      （`rc=-1`、`install rc=5`、空回包、日志/boot 输出、多段 PONG 均无效）。
    """
    msg = str(result_msg or "").strip()
    if _ERR_RESPONSE_RE.search(msg):
        return False, "err_response"
    if _PONG_RESPONSE_RE.search(msg):
        return False, "polluted_pong"
    if action != "install":
        return True, ""
    if not msg:
        return False, "empty_result"
    if "\n" in msg or "\r" in msg:
        return False, "multiline_response"
    if not msg.startswith("PUSH dl="):
        return False, "missing_push_prefix"
    rcs = _INSTALL_RC_RE.findall(msg)
    if not rcs:
        return False, "missing_install_rc"
    if len(rcs) != 1:
        return False, "multiple_install_rc"
    if int(rcs[0]) != 0:
        return False, f"install_rc_{rcs[0]}"
    return True, ""


_APP_LIST_RE = re.compile(r"^A ([0-9a-fA-F]{16})\s+v=(\d+)\s+st=(sd|nand)\s+type=([0-9a-fA-F]+)")
_APP_TYPE_LABELS = {"128": "本体应用", "129": "更新补丁", "130": "追加内容 / DLC"}


def _parse_app_list(result_msg: str) -> list[dict[str, Any]]:
    """解析 sysmodule `APP LIST` 回传条目：`A <tid> v=<版本> st=<sd|nand> type=<hex>`。"""
    items: list[dict[str, Any]] = []
    for raw_line in str(result_msg or "").split("\n"):
        match = _APP_LIST_RE.match(raw_line.strip())
        if not match:
            continue
        type_key = str(int(match[4], 16))
        items.append(
            {
                "title_id": match[1].lower(),
                "version": int(match[2]),
                "storage": match[3],
                "type": type_key,
                "type_label": _APP_TYPE_LABELS.get(type_key, f"类型 0x{match[4]}"),
            }
        )
    items.sort(key=lambda item: item["title_id"])
    return items


def _parse_ls_entry_size(result_msg: str, name: str) -> int | None:
    """解析 sysmodule `LS` 目录条目：`F <name> <size>`；未命中返回 None。"""
    for raw_line in str(result_msg or "").splitlines():
        parts = raw_line.strip().split(" ")
        if len(parts) >= 3 and parts[0] == "F" and parts[1] == name:
            try:
                return int(parts[2])
            except ValueError:
                return None
    return None


def _parse_get_result(result_msg: str, *, max_bytes: int, max_lines: int) -> dict[str, Any] | None:
    """解析 sysmodule `GET` 回包：首行 `OK <off> <want>`，其后为原始文件尾部字节。

    按尾部 max_lines 行 / max_bytes 截断；非 UTF-8 字节按 replace 兜底。回包不符合
    协议返回 None（由调用方降级 warning）。
    """
    raw = str(result_msg or "")
    if not raw:
        return None
    nl = raw.find("\n")
    header = raw[:nl] if nl >= 0 else raw
    if not header.startswith("OK"):
        return None
    body = raw[nl + 1:] if nl >= 0 else ""
    lines = body.splitlines()[-max_lines:]
    text = "\n".join(lines)
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        encoded = encoded[-max_bytes:]
        text = encoded.decode("utf-8", errors="replace")
        lines = text.splitlines()
    return {"available": True, "tail_lines": lines, "tail_bytes": len(encoded)}


def _best_catalog_match(rows: list[Any]) -> Any:
    """同一 TitleID 命中多条目录时，优先有封面、其次有大小的条目；不做名称猜测。"""
    if not rows:
        return None
    with_cover = [row for row in rows if str(row["cover"] or "").strip()]
    pool = with_cover or rows
    with_size = [row for row in pool if row["size_bytes"] is not None]
    return (with_size or pool)[0]


def _catalog_fields(conn: sqlite3.Connection, title_id: str) -> dict[str, Any]:
    """目录关联字段：命中回填名称/封面/目录版本/大小；未命中保留空值，不造假。"""
    catalog_rows = conn.execute(
        "SELECT title_clean, title, cover, size_bytes, raw_json FROM games"
        " WHERE LOWER(title_id) = LOWER(?)",
        (title_id,),
    ).fetchall()
    match = _best_catalog_match(list(catalog_rows))
    if match is None:
        return {
            "matched": False,
            "name": "",
            "cover": "",
            "catalog_version": "",
            "size_bytes": None,
        }
    try:
        raw = json.loads(match["raw_json"] or "{}")
    except (ValueError, TypeError):
        raw = {}
    name = str(match["title_clean"] or match["title"] or "").strip()
    return {
        "matched": True,
        "name": name,
        "cover": str(match["cover"] or ""),
        "catalog_version": str(raw.get("version") or raw.get("update_version") or ""),
        "size_bytes": int(match["size_bytes"]) if match["size_bytes"] is not None else None,
    }


def _task_source_index(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """平台安装任务索引：TitleID → 最近一条非空 TitleID 的任务（id/action/state/title）。"""
    index: dict[str, dict[str, str]] = {}
    rows = conn.execute(
        "SELECT id, action, state, title, title_id FROM device_tasks"
        " WHERE title_id != '' ORDER BY id DESC"
    ).fetchall()
    for row in rows:
        tid = str(row["title_id"] or "").lower()
        if tid and tid not in index:
            index[tid] = {
                "id": str(row["id"]),
                "action": str(row["action"] or ""),
                "state": str(row["state"] or ""),
                "title": str(row["title"] or ""),
            }
    return index


def _bundle_source_index(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """合集安装项索引：TitleID → 最近一条合集项（id/state/file_name/合集名）。"""
    index: dict[str, dict[str, str]] = {}
    rows = conn.execute(
        "SELECT bi.id, bi.state, bi.file_name, bi.title_id, ib.name AS bundle_name"
        " FROM device_bundle_items bi"
        " LEFT JOIN device_install_bundles ib ON ib.id = bi.bundle_id"
        " WHERE bi.title_id != '' ORDER BY bi.id DESC"
    ).fetchall()
    for row in rows:
        tid = str(row["title_id"] or "").lower()
        if tid and tid not in index:
            index[tid] = {
                "id": str(row["id"]),
                "state": str(row["state"] or ""),
                "file_name": str(row["file_name"] or ""),
                "bundle_name": str(row["bundle_name"] or ""),
            }
    return index
_MAX_URL = 2048
_MAX_CAP_LEN = 4096
_MAX_NAME = 64
_TOKEN_PREFIX = "tsbd_"
_DEVICE_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
# 设备心跳周期 15 s；3 个周期（45 s）没有心跳判定离线（设计见 docs/15 §13.2）
DEVICE_ONLINE_TTL_SEC = 45
DEVICE_POLL_INTERVAL_SEC = 15
_ENC_INFO = "tsb-device-token-v1"

# —— D1 文件传输票据（docs/17 §D1） ——
_TRANSFER_MAX_SIZE = 512 * 1024 * 1024
_TRANSFER_CHUNK_MAX = 16 * 1024 * 1024
_TRANSFER_DIRECTIONS = ("upload", "download")
_TRANSFER_STATES = ("queued", "downloading", "uploading", "done", "failed", "canceled")
_TRANSFER_TERMINAL = ("done", "failed", "canceled")
_TRANSFER_NAME_PATTERN = re.compile(r"^[^/\\\x00-\x1f]+$")
# 受保护路径：密钥、配置、内核/boot、sysmodule 自身；触碰须二次确认（confirmed=true）并写审计。
_PROTECTED_PATH_PREFIXES = (
    "/switch/prod.keys",
    "/switch/title.keys",
    "/switch/dev.keys",
    "/switch/agent/remote.conf",
    "/atmosphere/contents/010000000000bda2/exefs.nsp",
    "/bootloader/",
    "/Nintendo/Contents/registered/",
)

# sysmodule 在 SD 卡上的 TitleID 目录名（部署包按此结构生成卡上的最终目录）
_SD_SYS_ID = "010000000000bda2"

# H1（docs/17 §H）：任务通道长轮询挂起上限（秒）。客户端 wait 超此值被夹紧；
# wait 缺省/空/0 保持旧语义立即返回，不挂起。
MAX_TASK_WAIT_SEC = 25.0


def _clamp_task_wait(raw: Any) -> float:
    """把客户端 wait 参数解析并夹紧到 [0, MAX_TASK_WAIT_SEC]；非法值抛 ApiError 400。"""
    if raw is None or raw == "":
        return 0.0
    try:
        wait = float(raw)
    except (TypeError, ValueError) as cause:
        raise ApiError(400, "TSB_INVALID_REQUEST", "wait 须为秒数") from cause
    if wait < 0:
        wait = 0.0
    return min(wait, MAX_TASK_WAIT_SEC)

# 平台侧可下载的设备端文件白名单：文件名 → (展示名, MIME)
ASSET_SPECS: tuple[tuple[str, str, str], ...] = (
    ("tseed-sysmodule.nsp", "后台 sysmodule（部署为卡上 exefs.nsp）", "application/octet-stream"),
    ("tseed-bridge.nro", "伴生程序 tseed-bridge（远程启动游戏用）", "application/octet-stream"),
    ("install_sdcard.py", "SD 卡一键安装脚本", "text/x-python; charset=utf-8"),
    ("SHA256SUMS.txt", "SHA256 校验和", "text/plain; charset=utf-8"),
)
_ASSET_BY_NAME = {name: (label, mime) for name, label, mime in ASSET_SPECS}


def _now() -> int:
    return int(time.time())


# ETA 估算上限（24 小时）：进度停滞/异常速率时不放出失真的超大剩余时间。
_ETA_MAX_SEC = 86_400


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _sha256_file_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1 << 16)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


_DOWNLOAD_TICKET_URL_RE = re.compile(r"(/api/device-downloads/)[A-Za-z0-9_-]+")


def _redact_download_tokens(text: str) -> str:
    """把明文下载票据 URL 脱敏为 <redacted>；用于终态任务与过期票据清理。"""
    return _DOWNLOAD_TICKET_URL_RE.sub(r"\1<redacted>", text)


def _redact_terminal_fields(nsp_url: str, command: str) -> tuple[str, str]:
    """终态任务遗留明文回刷口径。

    先按票据 URL 正则脱敏段；剩余仍为 HTTP(S) 直链的整列置 `<redacted>`
    （标题 / TitleID 已在 `title` / `title_id` 列保留）。`PUSH http...` 形式的
    安装命令同样整体脱敏；非 HTTP 文本（`APP EXIT` / `ALBUM LIST` / `SHUTTING DOWN` 等）
    保持原样。
    """
    nsp_url = _redact_download_tokens(nsp_url)
    command = _redact_download_tokens(command)
    if nsp_url.lower().startswith(("http://", "https://")):
        nsp_url = "<redacted>"
    if command.lower().startswith(("push http://", "push https://")):
        command = "<redacted>"
    return nsp_url, command


def _hkdf_sha256(secret: bytes, info: bytes, length: int = 32) -> bytes:
    """最小 HKDF-SHA256（RFC 5869）：盐固定为协议版本串，避免引入第三方加密依赖。"""
    prk = hmac.new(_ENC_INFO.encode("utf-8"), secret, hashlib.sha256).digest()
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    output = bytearray()
    counter = 0
    while len(output) < length:
        output += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(output[:length])


def encrypt_device_token(secret: str, token: str) -> str:
    """token 明文 → hex(nonce(16B) + ciphertext + tag(32B))；stdlib HMAC-CTR + encrypt-then-MAC。"""
    if not secret:
        raise RuntimeError("缺少设备 token 加密密钥（app_secret 为空）")
    raw = token.encode("utf-8")
    enc_key = _hkdf_sha256(secret.encode("utf-8"), b"enc")
    mac_key = _hkdf_sha256(secret.encode("utf-8"), b"mac")
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(raw))
    cipher = bytes(left ^ right for left, right in zip(raw, stream, strict=True))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return (nonce + cipher + tag).hex()


def decrypt_device_token(secret: str, blob: str) -> str:
    if not secret:
        raise RuntimeError("缺少设备 token 加密密钥（app_secret 为空）")
    try:
        data = bytes.fromhex(blob)
    except ValueError as cause:
        raise ApiError(500, "TSB_DEVICE_TOKEN_CORRUPT", "设备 token 密文损坏") from cause
    if len(data) < 16 + 32:
        raise ApiError(500, "TSB_DEVICE_TOKEN_CORRUPT", "设备 token 密文损坏")
    nonce, cipher, tag = data[:16], data[16:-32], data[-32:]
    enc_key = _hkdf_sha256(secret.encode("utf-8"), b"enc")
    mac_key = _hkdf_sha256(secret.encode("utf-8"), b"mac")
    expect = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise ApiError(500, "TSB_DEVICE_TOKEN_CORRUPT", "设备 token 密文校验失败")
    stream = _keystream(enc_key, nonce, len(cipher))
    return bytes(left ^ right for left, right in zip(cipher, stream, strict=True)).decode("utf-8")


def _token_hint(token: str) -> str:
    if len(token) <= 14:
        return token[:3] + "…"
    return f"{token[:9]}…{token[-4:]}"


def _clean_text(value: Any, limit: int, field: str) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > limit:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 长度须不超过 {limit}")
    return text


def _clean_name(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if any(ch in text for ch in ("\r", "\n", "\t")):
        raise ApiError(400, "TSB_INVALID_REQUEST", "设备名称不能包含换行或制表符")
    if len(text) > _MAX_NAME:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"设备名称长度须不超过 {_MAX_NAME}")
    return text


def _optional_int(value: Any, lo: int, hi: int, field: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 须为整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as cause:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 须为整数") from cause
    if number < lo or number > hi:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 超出范围（{lo}~{hi}）")
    return number


def _safe_device_path(value: Any, field: str, *, default: str = "") -> str:
    text = str(value if value not in (None, "") else default).strip()
    if not text:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 不能为空")
    if len(text) > 200 or any(ch in text for ch in (" ", "\t", "\r", "\n", '"')) or ".." in text.split("/"):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 非法（不允许空格/引号/..）")
    if not text.startswith("/"):
        text = "/" + text
    return text


def _safe_transfer_name(value: Any) -> str:
    text = str(value if value not in (None, "") else "").strip()
    if not text:
        raise ApiError(400, "TSB_INVALID_REQUEST", "文件名不能为空")
    if len(text) > 128 or not _TRANSFER_NAME_PATTERN.fullmatch(text):
        raise ApiError(400, "TSB_INVALID_REQUEST", "文件名非法（不允许路径分隔符/控制字符）")
    if text in (".", "..") or ".." in text.split("/"):
        raise ApiError(400, "TSB_INVALID_REQUEST", "文件名不允许包含 ..")
    return text


def _is_protected_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix) for prefix in _PROTECTED_PATH_PREFIXES)


def _protected_target(norm_params: Mapping[str, Any]) -> str:
    """返回被保护的任务路径参数名（path/source/target）；未命中返回空串。"""
    for key in ("path", "source", "target"):
        candidate = str(norm_params.get(key) or "")
        if _is_protected_path(candidate):
            return key
    return ""


def _build_device_command(
    action: str,
    title_id: str,
    nsp_url: str,
    params: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    """把平台动作翻译成 sysmodule 8099 文本命令；返回 (command, normalized_params)。"""
    if action == "install":
        if not nsp_url:
            raise ApiError(400, "TSB_INVALID_REQUEST", "install 任务须提供 nsp_url")
        if not (nsp_url.startswith("http://") or nsp_url.startswith("https://")):
            raise ApiError(400, "TSB_INVALID_REQUEST", "nsp_url 须为 http/https 直链")
        if any(ch in nsp_url for ch in (" ", "\t", "\r", "\n", '"')):
            raise ApiError(400, "TSB_INVALID_REQUEST", "nsp_url 不能包含空白或引号")
        target = _safe_device_path(params.get("path"), "path", default="/switch/agent/push.nsp")
        return f"PUSH {nsp_url} {target}", {"path": target}
    if action == "note":
        return "", {}
    if action == "reboot":
        return "REBOOT", {}
    if action == "shutdown":
        return "PWR OFF", {}
    if action == "power_info":
        return "PWR", {}
    if action == "app_list":
        return "APP LIST", {}
    if action == "app_exit":
        return "APP EXIT", {}
    if action == "app_uninstall":
        if not _TITLE_ID_PATTERN.fullmatch(title_id):
            raise ApiError(400, "TSB_INVALID_REQUEST", "app_uninstall 须提供 16 位十六进制 TitleID")
        return f"APP DEL {title_id}", {}
    if action in ("fs_list", "album_list"):
        default = "/Nintendo/Album" if action == "album_list" else "/switch"
        path = _safe_device_path(params.get("path"), "path", default=default)
        return f"LS {path}", {"path": path}
    if action == "fs_tree":
        path = _safe_device_path(params.get("path"), "path", default="/switch")
        try:
            depth = int(params.get("depth") or 2)
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "depth 须为整数") from cause
        depth = max(1, min(depth, 4))
        return f"TREE {path} {depth}", {"path": path, "depth": depth}
    if action == "fs_delete":
        path = _safe_device_path(params.get("path"), "path")
        return f"DEL {path}", {"path": path}
    if action == "fs_mkdir":
        path = _safe_device_path(params.get("path"), "path")
        return f"MKDIR {path}", {"path": path}
    if action == "fs_move":
        src = _safe_device_path(params.get("source"), "source")
        dst = _safe_device_path(params.get("target"), "target")
        return f"MV {src} {dst}", {"source": src, "target": dst}
    if action == "screenshot":
        return "SHOT", {}
    if action == "fs_read":
        # G1 内部只读：只允许读取诊断日志本身，offset/want 由平台内部计算，不接受任意文件读。
        path = _safe_device_path(params.get("path"), "path")
        if path != _DIAG_LOG_PATH:
            raise ApiError(400, "TSB_INVALID_REQUEST", "fs_read 仅允许读取诊断日志路径")
        try:
            offset = int(params.get("offset") or 0)
            want = int(params.get("want") or 0)
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset/want 须为整数") from cause
        if offset < 0 or want <= 0 or want > _LOG_FETCH_MAX_BYTES:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset/want 非法")
        return f"GET {path} {offset} {want}", {"path": path, "offset": offset, "want": want}
    raise ApiError(400, "TSB_INVALID_REQUEST", f"action 须为 { '/'.join(_ACTIONS) }")


class DeviceService:
    def __init__(
        self,
        settings: Settings,
        tasks: Any | None = None,
        notifier: Any | None = None,
    ) -> None:
        self.settings = settings
        self.tasks = tasks
        self.notifier = notifier
        self.crash = CrashReportService(notifier)
        # 阶段 B 流式转换后台线程注册表（job_id -> thread/取消事件/结果）。
        self._stream_lock = threading.RLock()
        self._stream_threads: dict[int, threading.Thread] = {}
        self._stream_cancel: dict[int, threading.Event] = {}
        self._stream_result: dict[int, dict[str, Any]] = {}
        # H1 长轮询注册表（docs/17 §H H1）：device_id -> 在途等待事件集合。
        # 事件挂在 asyncio 事件循环上，派发/回写经 notify_tasks 唤醒；注册与清理受
        # 锁保护，跨线程唤醒走 loop.call_soon_threadsafe。不忙等轮询 DB。
        self._wait_lock = threading.Lock()
        self._waiters: dict[str, set[asyncio.Event]] = {}
        self._wait_loop: asyncio.AbstractEventLoop | None = None

    def _connect(self):
        return connect(self.settings.db_path)

    # —— 预配设备（B6 阶段 1.5） ——

    def _new_device_id(self, conn) -> str:
        for _ in range(20):
            candidate = "sw-" + "".join(secrets.choice(_DEVICE_ID_ALPHABET) for _ in range(10))
            if conn.execute("SELECT 1 FROM devices WHERE device_id = ?", (candidate,)).fetchone() is None:
                return candidate
        raise ApiError(500, "TSB_DEVICE_ID_EXHAUSTED", "生成设备 ID 失败，请重试")

    def _new_token(self) -> str:
        return _TOKEN_PREFIX + secrets.token_urlsafe(32)

    def _get_row(self, conn, device_id: str):
        row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        if row is None:
            raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在")
        return row

    def create_device(self, name: Any, created_by: str = "") -> dict[str, Any]:
        clean_name = _clean_name(name)
        if not clean_name:
            raise ApiError(400, "TSB_INVALID_REQUEST", "请填写 Switch 设备名称")
        conn = self._connect()
        try:
            device_id = self._new_device_id(conn)
            token = self._new_token()
            now = _now()
            conn.execute(
                "INSERT INTO devices (device_id, token_hash, token_enc, token_hint, name, source,"
                " hostname, firmware, capabilities, created_at, last_seen_at, status, created_by)"
                " VALUES (?, ?, ?, ?, ?, 'provisioned', '', '', '', ?, NULL, 'offline', ?)",
                (
                    device_id,
                    _hash_token(token),
                    encrypt_device_token(self.settings.app_secret, token),
                    _token_hint(token),
                    clean_name,
                    now,
                    created_by,
                ),
            )
            conn.commit()
            row = self._get_row(conn, device_id)
            return {
                "device": self._device_view(row, now=now),
                "token": token,
                "config": self._build_config(row, token),
            }
        finally:
            conn.close()

    def rename_device(self, device_id: str, name: Any) -> dict[str, Any]:
        clean_name = _clean_name(name)
        if not clean_name:
            raise ApiError(400, "TSB_INVALID_REQUEST", "设备名称不能为空")
        conn = self._connect()
        try:
            self._get_row(conn, device_id)
            conn.execute("UPDATE devices SET name = ? WHERE device_id = ?", (clean_name, device_id))
            conn.commit()
            row = self._get_row(conn, device_id)
            return {"device": self._device_view(row)}
        finally:
            conn.close()

    def get_device(self, device_id: str) -> Mapping[str, Any]:
        conn = self._connect()
        try:
            return self._get_row(conn, device_id)
        finally:
            conn.close()

    def token_for_device(self, device_id: str) -> str:
        conn = self._connect()
        try:
            row = self._get_row(conn, device_id)
            return self._token_from_row(row)
        finally:
            conn.close()

    def _token_from_row(self, row: Mapping[str, Any]) -> str:
        blob = str(row["token_enc"] or "")
        if not blob:
            raise ApiError(
                409,
                "TSB_DEVICE_CONFIG_UNAVAILABLE",
                "该设备为自注册设备，平台未保存 token；请先重置 Token 后再生成配置",
            )
        return decrypt_device_token(self.settings.app_secret, blob)

    def build_config(self, device_id: str) -> str:
        conn = self._connect()
        try:
            row = self._get_row(conn, device_id)
            return self._build_config(row, self._token_from_row(row))
        finally:
            conn.close()

    def _build_config(self, row: Mapping[str, Any], token: str) -> str:
        display = str(row["name"] or row["hostname"] or row["device_id"])
        lines = [
            "# TorrentSeedBox Switch 远程接入配置（由平台生成，请勿外传）",
            f"platform_url={self.settings.public_base_url}",
            f"device_id={row['device_id']}",
            f"token={token}",
            f"device_name={display}",
            f"poll_interval_s={DEVICE_POLL_INTERVAL_SEC}",
        ]
        return "\n".join(lines) + "\n"

    def rotate_token(self, device_id: str, confirmed: Any = False) -> dict[str, Any]:
        if not bool(confirmed):
            raise ApiError(
                400, "TSB_CONFIRM_REQUIRED", "重置 Token 为危险操作，须二次确认（confirmed=true）"
            )
        conn = self._connect()
        try:
            old = self._get_row(conn, device_id)
            token = self._new_token()
            now = _now()
            # 上一版 token 哈希/密文/提示串保留到 prev_*，供闭环确认前回滚（仅保留最近一版）。
            conn.execute(
                "UPDATE devices SET"
                " prev_token_enc = ?, prev_token_hash = ?, prev_token_hint = ?, prev_token_rotated_at = ?,"
                " token_hash = ?, token_enc = ?, token_hint = ?, token_rotated_at = ?,"
                " last_seen_at = NULL, status = 'offline', machine_state = 'unknown',"
                " foreground_title_id = '', foreground_title = '', state_updated_at = NULL"
                " WHERE device_id = ?",
                (
                    str(old["token_enc"] or ""),
                    str(old["token_hash"] or ""),
                    str(old["token_hint"] or ""),
                    old["token_rotated_at"],
                    _hash_token(token),
                    encrypt_device_token(self.settings.app_secret, token),
                    _token_hint(token),
                    now,
                    device_id,
                ),
            )
            conn.commit()
            row = self._get_row(conn, device_id)
            return {
                "device": self._device_view(row, now=now),
                "token": token,
                "config": self._build_config(row, token),
            }
        finally:
            conn.close()

    def revert_token(self, device_id: str, confirmed: Any = False) -> dict[str, Any]:
        """回滚到上一版 token（D49 安全网）：仅保留最近一版，revert 后 prev 槽清空。"""
        if not bool(confirmed):
            raise ApiError(
                400, "TSB_CONFIRM_REQUIRED", "回滚 Token 为危险操作，须二次确认（confirmed=true）"
            )
        conn = self._connect()
        try:
            row = self._get_row(conn, device_id)
            prev_enc = str(row["prev_token_enc"] or "")
            if not prev_enc:
                raise ApiError(
                    409,
                    "TSB_NO_PREV_TOKEN",
                    "无可回滚的上一版 Token；请在设备侧重新下发当前配置",
                )
            restored = decrypt_device_token(self.settings.app_secret, prev_enc)
            conn.execute(
                "UPDATE devices SET"
                " token_hash = ?, token_enc = ?, token_hint = ?, token_rotated_at = ?,"
                " prev_token_enc = '', prev_token_hash = '', prev_token_hint = '', prev_token_rotated_at = NULL,"
                " last_seen_at = NULL, status = 'offline', machine_state = 'unknown',"
                " foreground_title_id = '', foreground_title = '', state_updated_at = NULL"
                " WHERE device_id = ?",
                (
                    str(row["prev_token_hash"] or ""),
                    prev_enc,
                    str(row["prev_token_hint"] or ""),
                    row["prev_token_rotated_at"],
                    device_id,
                ),
            )
            conn.commit()
            new_row = self._get_row(conn, device_id)
            return {
                "device": self._device_view(new_row),
                "token": restored,
                "config": self._build_config(new_row, restored),
            }
        finally:
            conn.close()

    def delete_device(self, device_id: str, confirm: Any) -> dict[str, Any]:
        if str(confirm or "").strip() != device_id:
            raise ApiError(400, "TSB_INVALID_REQUEST", "确认信息不匹配：请输入完整 device_id 以确认删除")
        conn = self._connect()
        try:
            self._get_row(conn, device_id)
            conn.execute("DELETE FROM device_tasks WHERE device_id = ?", (device_id,))
            conn.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))
            conn.commit()
            return {"deleted": device_id}
        finally:
            conn.close()

    # —— 心跳与机器状态 ——

    def heartbeat(self, device_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        machine_state = str(payload.get("machine_state") or "unknown").strip()
        if machine_state not in _MACHINE_STATES:
            raise ApiError(
                400, "TSB_INVALID_REQUEST", f"machine_state 须为 {'/'.join(_MACHINE_STATES)}"
            )
        title_id = _clean_text(payload.get("foreground_title_id"), 32, "foreground_title_id").lower()
        if title_id and not _TITLE_ID_PATTERN.fullmatch(title_id):
            raise ApiError(400, "TSB_INVALID_REQUEST", "foreground_title_id 须为 16 位十六进制 TitleID")
        title = _clean_text(payload.get("foreground_title"), _MAX_TEXT, "foreground_title")
        if machine_state != "in_game":
            title_id = ""
            title = ""
        battery = _optional_int(payload.get("battery"), 0, 100, "battery")
        charging_raw = payload.get("charging")
        if charging_raw is None or charging_raw == "":
            charging: int | None = None
        elif isinstance(charging_raw, bool):
            charging = 1 if charging_raw else 0
        elif charging_raw in (0, 1, "0", "1"):
            charging = int(charging_raw)
        else:
            raise ApiError(400, "TSB_INVALID_REQUEST", "charging 须为布尔或 0/1")
        storage_free = _optional_int(payload.get("storage_free"), 0, 1 << 50, "storage_free")
        uptime_s = _optional_int(payload.get("uptime_s"), 0, 1 << 40, "uptime_s")
        sd_raw = payload.get("sd")
        sd_mounted: int | None = None
        if sd_raw is not None and sd_raw != "":
            if isinstance(sd_raw, bool):
                sd_mounted = 1 if sd_raw else 0
            elif sd_raw in (0, 1, "0", "1"):
                sd_mounted = int(sd_raw)
            else:
                raise ApiError(400, "TSB_INVALID_REQUEST", "sd 须为布尔或 0/1")
        sd_free = _optional_int(payload.get("sd_free"), 0, 1 << 50, "sd_free")
        sd_total = _optional_int(payload.get("sd_total"), 0, 1 << 50, "sd_total")
        firmware = _clean_text(payload.get("firmware"), _MAX_TEXT, "firmware")
        capabilities_raw = payload.get("capabilities")
        cap_text: str | None = None
        if capabilities_raw is not None:
            if not isinstance(capabilities_raw, list) or not all(
                isinstance(item, str) for item in capabilities_raw
            ):
                raise ApiError(400, "TSB_INVALID_REQUEST", "capabilities 须为字符串数组")
            cap_text = ",".join(capabilities_raw)
            if len(cap_text) > _MAX_CAP_LEN:
                raise ApiError(400, "TSB_INVALID_REQUEST", "capabilities 过长")
        # 可选崩溃现场：心跳附带一次未恢复的崩溃报告（字符串或 {source, text}）。
        crash_payload = payload.get("crash")
        crash_text = ""
        crash_source = "crash_report"
        if isinstance(crash_payload, str):
            crash_text = crash_payload.strip()
        elif isinstance(crash_payload, Mapping):
            crash_text = str(crash_payload.get("text") or "").strip()
            crash_source = str(crash_payload.get("source") or "crash_report")

        now = _now()
        conn = self._connect()
        try:
            old_row = self._get_row(conn, device_id)
            old_status = str(old_row["status"] or "offline")
            if cap_text is not None and firmware:
                conn.execute(
                    "UPDATE devices SET last_seen_at = ?, status = 'online', machine_state = ?,"
                    " foreground_title_id = ?, foreground_title = ?, battery = ?, charging = ?,"
                    " storage_free = ?, uptime_s = ?, state_updated_at = ?, firmware = ?,"
                    " capabilities = ? WHERE device_id = ?",
                    (
                        now,
                        machine_state,
                        title_id,
                        title,
                        battery,
                        charging,
                        storage_free,
                        uptime_s,
                        now,
                        firmware,
                        cap_text,
                        device_id,
                    ),
                )
            elif firmware:
                conn.execute(
                    "UPDATE devices SET last_seen_at = ?, status = 'online', machine_state = ?,"
                    " foreground_title_id = ?, foreground_title = ?, battery = ?, charging = ?,"
                    " storage_free = ?, uptime_s = ?, state_updated_at = ?, firmware = ?"
                    " WHERE device_id = ?",
                    (
                        now,
                        machine_state,
                        title_id,
                        title,
                        battery,
                        charging,
                        storage_free,
                        uptime_s,
                        now,
                        firmware,
                        device_id,
                    ),
                )
            elif cap_text is not None:
                conn.execute(
                    "UPDATE devices SET last_seen_at = ?, status = 'online', machine_state = ?,"
                    " foreground_title_id = ?, foreground_title = ?, battery = ?, charging = ?,"
                    " storage_free = ?, uptime_s = ?, state_updated_at = ?, capabilities = ?"
                    " WHERE device_id = ?",
                    (
                        now,
                        machine_state,
                        title_id,
                        title,
                        battery,
                        charging,
                        storage_free,
                        uptime_s,
                        now,
                        cap_text,
                        device_id,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE devices SET last_seen_at = ?, status = 'online', machine_state = ?,"
                    " foreground_title_id = ?, foreground_title = ?, battery = ?, charging = ?,"
                    " storage_free = ?, uptime_s = ?, state_updated_at = ? WHERE device_id = ?",
                    (
                        now,
                        machine_state,
                        title_id,
                        title,
                        battery,
                        charging,
                        storage_free,
                        uptime_s,
                        now,
                        device_id,
                    ),
                )
            sd_fields: list[str] = []
            sd_params: list[Any] = []
            if sd_mounted is not None:
                sd_fields.append("sd_mounted = ?")
                sd_params.append(sd_mounted)
            if sd_free is not None:
                sd_fields.append("sd_free = ?")
                sd_params.append(sd_free)
            if sd_total is not None:
                sd_fields.append("sd_total = ?")
                sd_params.append(sd_total)
            if sd_fields:
                sd_params.append(device_id)
                conn.execute(
                    f"UPDATE devices SET {', '.join(sd_fields)} WHERE device_id = ?",
                    tuple(sd_params),
                )
            # E4：落一条 SD 存储快照供趋势聚合；值与最近快照一致且未超过 10 分钟则跳过，避免灌水。
            if sd_free is not None or sd_total is not None:
                last_snap = conn.execute(
                    "SELECT sd_free, sd_total, sd_mounted, captured_at FROM device_storage_snapshots"
                    " WHERE device_id = ? ORDER BY captured_at DESC LIMIT 1",
                    (device_id,),
                ).fetchone()
                same = (
                    last_snap is not None
                    and int(last_snap["sd_free"] or 0) == int(sd_free or 0)
                    and int(last_snap["sd_total"] or 0) == int(sd_total or 0)
                    and int(last_snap["sd_mounted"] or -1) == int(sd_mounted if sd_mounted is not None else -1)
                    and now - int(last_snap["captured_at"] or 0) < 600
                )
                if not same:
                    conn.execute(
                        "INSERT INTO device_storage_snapshots"
                        " (device_id, captured_at, sd_free, sd_total, sd_mounted, source)"
                        " VALUES (?, ?, ?, ?, ?, 'heartbeat')",
                        (device_id, now, sd_free, sd_total, sd_mounted),
                    )
            conn.commit()
        finally:
            conn.close()
        if crash_text:
            try:
                self.crash.ingest(
                    device_id, crash_text, source=crash_source, firmware=firmware
                )
            except Exception as exc:  # 崩溃上报失败不得影响心跳主流程
                _logger.warning("崩溃上报隔离：%s", type(exc).__name__)
        if old_status != "online" and self.notifier is not None:
            self.notifier.notify(
                device_id=device_id,
                event_type="device_online",
                level="info",
                message=f"设备上线（心跳 {machine_state}）",
                detail={"machine_state": machine_state, "firmware": firmware},
                dedup_key=f"device_online:{device_id}",
            )
        return {"ok": True, "server_time": now}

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
            row = conn.execute(
                "SELECT id, token_hash, token_enc, status FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            now = _now()
            online_event = row is None or str(row["status"] or "offline") != "online"
            if row is None:
                token = self._new_token()
                conn.execute(
                    "INSERT INTO devices (device_id, token_hash, token_hint, name, source, hostname,"
                    " firmware, capabilities, created_at, last_seen_at, status)"
                    " VALUES (?, ?, ?, '', 'self', ?, ?, ?, ?, ?, 'online')",
                    (
                        device_id,
                        _hash_token(token),
                        _token_hint(token),
                        hostname,
                        firmware,
                        cap_text,
                        now,
                        now,
                    ),
                )
                conn.commit()
                result = {"device_id": device_id, "token": token, "registered": True}
            else:
                # 已存在：保留原 token，仅刷新展示信息与心跳
                conn.execute(
                    "UPDATE devices SET hostname = ?, firmware = ?, capabilities = ?, last_seen_at = ?, status = 'online'"
                    " WHERE device_id = ?",
                    (hostname, firmware, cap_text, now, device_id),
                )
                conn.commit()
                result = {"device_id": device_id, "token": None, "registered": False}
        finally:
            conn.close()
        if online_event and self.notifier is not None:
            self.notifier.notify(
                device_id=device_id,
                event_type="device_online",
                level="info",
                message=f"设备接入上线（{hostname or firmware or device_id}）",
                detail={"hostname": hostname, "firmware": firmware},
                dedup_key=f"device_online:{device_id}",
            )
        return result

    def authenticate(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        token = token.strip()
        if not token:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM devices WHERE token_hash = ?",
                (_hash_token(token),),
            ).fetchone()
            if row is None:
                return None
            now = _now()
            conn.execute(
                "UPDATE devices SET last_seen_at = ?, status = 'online' WHERE device_id = ?",
                (now, row["device_id"]),
            )
            conn.commit()
            return self._device_view(row, now=now)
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
        params: Any = None,
        confirmed: Any = False,
    ) -> dict[str, Any]:
        device_id = _clean_text(device_id, 64, "device_id")
        action = str(action or "install").strip()
        if action not in _ACTIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"action 须为 { '/'.join(_ACTIONS) }")
        if action in _CONFIRM_ACTIONS and not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", f"{action} 为危险操作，须二次确认（confirmed=true）")
        if params is None:
            params = {}
        if not isinstance(params, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "params 须为对象")
        title_id = _clean_text(title_id, 32, "title_id").lower()
        title = _clean_text(title, _MAX_TEXT, "title")
        nsp_url = _clean_text(nsp_url, _MAX_URL, "nsp_url")
        if title_id and not _TITLE_ID_PATTERN.fullmatch(title_id):
            raise ApiError(400, "TSB_INVALID_REQUEST", "title_id 须为 16 位十六进制 TitleID")
        if action == "install" and not str(params.get("path") or "").strip():
            # D30：未显式指定路径时也使用唯一路径，杜绝多个产物复用固定 push.nsp 前缀。
            params = {**dict(params), "path": _new_push_path()}
        command, norm_params = _build_device_command(action, title_id, nsp_url, params)
        protected_key = _protected_target(norm_params)
        if protected_key and not bool(confirmed):
            raise ApiError(
                400,
                "TSB_CONFIRM_REQUIRED",
                f"目标路径受保护（{protected_key}={norm_params[protected_key]}），须二次确认（confirmed=true）",
            )
        params_text = json.dumps(norm_params, ensure_ascii=False)
        conn = self._connect()
        try:
            dev_row = conn.execute(
                "SELECT firmware FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if dev_row is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备未注册")
            device_firmware = str(dev_row["firmware"] or "")
            now = _now()
            if action == "note":
                cur = conn.execute(
                    "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, command,"
                    " state, result_msg, created_at, updated_at, reported_at, device_firmware)"
                    " VALUES (?, ?, ?, ?, ?, ?, '', 'done', ?, ?, ?, ?, ?)",
                    (device_id, action, title_id, title, nsp_url, params_text, nsp_url or title, now, now, now, device_firmware),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, command,"
                    " state, created_at, updated_at, device_firmware) VALUES (?, ?, ?, ?, ?, ?, ?, 'dispatched', ?, ?, ?)",
                    (device_id, action, title_id, title, nsp_url, params_text, command, now, now, device_firmware),
                )
            conn.commit()
            # H1：新派发任务唤醒挂在该设备任务通道上的在途长轮询（无等待者时空操作）。
            self.notify_tasks(device_id)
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

    # —— H1 任务通道长轮询（docs/17 §H H1）——

    def notify_tasks(self, device_id: str) -> None:
        """任务派发后唤醒挂在该设备任务通道上的在途长轮询。线程安全；无等待者时空操作。"""
        with self._wait_lock:
            events = list(self._waiters.get(device_id, ()))
            loop = self._wait_loop
        for event in events:
            if loop is not None:
                loop.call_soon_threadsafe(event.set)
            else:
                event.set()

    async def wait_for_tasks(self, device_id: str, wait: Any) -> list[dict[str, Any]]:
        """长轮询领取待派发任务。

        - 先查一轮：有任务立即返回；旧客户端不带 wait（wait=0）不挂起，保持立即返回兼容；
        - 无任务且 wait>0：注册等待事件后挂起到「派发唤醒」或「wait 超时」，再查一轮返回；
        - 等待者按 device_id 隔离，并发多设备/多请求互不串任务；任务是否派发由 DB 状态机保证，
          不会重复派发；客户端断开（协程被取消）在 finally 中清理注册表，不堆积在途事件。
        """
        clamped = _clamp_task_wait(wait)
        items = self.pending_tasks(device_id)
        if items or clamped <= 0:
            return items
        loop = asyncio.get_running_loop()
        self._wait_loop = loop
        event = asyncio.Event()
        with self._wait_lock:
            self._waiters.setdefault(device_id, set()).add(event)
        try:
            # 注册后再查一轮，闭合「首轮查空 → 派发 → 注册」之间的漏唤醒窗口；
            # 此时事件已在注册表内，派发会经 notify_tasks 唤醒在途协程。
            items = self.pending_tasks(device_id)
            if items:
                return items
            try:
                await asyncio.wait_for(event.wait(), timeout=clamped)
            except TimeoutError:
                pass
            return self.pending_tasks(device_id)
        finally:
            with self._wait_lock:
                waiters = self._waiters.get(device_id)
                if waiters is not None:
                    waiters.discard(event)
                    if not waiters:
                        self._waiters.pop(device_id, None)

    def waiter_count(self, device_id: str) -> int:
        """测试/观测用：当前挂在该设备任务通道上的在途长轮询数量。"""
        with self._wait_lock:
            return len(self._waiters.get(device_id, ()))

    def report_task(
        self,
        device_id: str,
        task_pk: int,
        state: str,
        result_code: int = 0,
        result_msg: str = "",
        detail: Any = None,
        picked_at: Any = None,
        poll_gap: Any = None,
        device_now: Any = None,
    ) -> dict[str, Any]:
        state = str(state or "").strip()
        if state not in _STATES:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"state 须为 { '/'.join(_STATES) }")
        if not isinstance(result_code, int):
            raise ApiError(400, "TSB_INVALID_REQUEST", "result_code 须为整数")
        result_msg = str(result_msg or "").strip()
        if len(result_msg) > _MAX_RESULT_MSG:
            result_msg = result_msg[:_MAX_RESULT_MSG]
        detail_text = ""
        if detail is not None:
            detail_text = json.dumps(detail, ensure_ascii=False)
            if len(detail_text) > _MAX_DETAIL_TEXT:
                detail_text = detail_text[:_MAX_DETAIL_TEXT]
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM device_tasks WHERE id = ? AND device_id = ?", (task_pk, device_id)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_TASK_NOT_FOUND", "任务不存在或不属于该设备")
            picked_epoch, gap_sec, clock_offset_sec = _sanitize_task_anchors(
                picked_at, poll_gap, row["created_at"], int(_now()), device_now
            )
            if state == "done":
                report_ok, invalid_reason = _validate_done_report(str(row["action"]), result_msg)
                if not report_ok:
                    state = "failed"
                    if result_code == 0:
                        result_code = 1
                    prefix = f"[platform] invalid {str(row['action'])} report ({invalid_reason})"
                    result_msg = (prefix + (": " + result_msg if result_msg else ""))[:_MAX_RESULT_MSG]
                elif row["action"] == "screenshot" and not _screenshot_saved(result_msg):
                    state = "failed"
                    if result_code == 0:
                        result_code = 1
            now = _now()
            reported = now if state in _TERMINAL_STATES else None
            conn.execute(
                "UPDATE device_tasks SET state = ?, result_code = ?, result_msg = ?, detail = ?,"
                " updated_at = ?, reported_at = COALESCE(?, reported_at),"
                " picked_at = COALESCE(?, picked_at), poll_gap_sec = COALESCE(?, poll_gap_sec),"
                " clock_offset_sec = COALESCE(?, clock_offset_sec)"
                " WHERE id = ?",
                (
                    state, result_code, result_msg, detail_text, now, reported,
                    picked_epoch, gap_sec, clock_offset_sec, task_pk,
                ),
            )
            conn.execute(
                "UPDATE devices SET last_seen_at = ?, status = 'online' WHERE device_id = ?",
                (now, device_id),
            )
            if state in _TERMINAL_STATES:
                job_state = "done" if state == "done" else "failed"
                job_row = conn.execute(
                    "SELECT id FROM device_download_jobs WHERE device_task_id = ?", (task_pk,)
                ).fetchone()
                if job_row is not None:
                    job_id = int(job_row["id"])
                    self._record_job_stage_event(
                        job_id, "dispatch", "finish", conn=conn, meta={"task_state": state}
                    )
                    self._record_job_stage_event(
                        job_id, "install", "finish" if state == "done" else "fail",
                        conn=conn,
                        meta={"result_code": result_code, "retries": int(row["retries"] or 0)},
                    )
                conn.execute(
                    "UPDATE device_download_jobs SET state = ?, error = CASE WHEN ? = 'failed' THEN ? ELSE error END, updated_at = ?"
                    " WHERE device_task_id = ?",
                    (job_state, job_state, result_msg[:_MAX_TEXT], now, task_pk),
                )
                # 任一终态（done/failed）立即撤销下载票据哈希，并脱敏任务行里的明文 URL/命令。
                # 失败/超时任务重试时由 sync_download_jobs 重新签发新票据并回填任务 nsp_url。
                self._revoke_task_ticket(conn, task_pk)
            conn.commit()
            terminal_row = dict(row)
            view = self._task_view(conn.execute("SELECT * FROM device_tasks WHERE id = ?", (task_pk,)).fetchone())
        finally:
            conn.close()
        if state in _TERMINAL_STATES:
            self._on_task_terminal(terminal_row, state, result_code, result_msg, detail)
        return view

    def _on_task_terminal(
        self,
        row: Mapping[str, Any],
        state: str,
        result_code: int,
        result_msg: str,
        detail: Any,
    ) -> None:
        """终态事件落库 + 自动化规则（失败重试 / 安装完成自动关机）；不影响设备回写主流程。"""
        task_id = int(row["id"])
        device_id = str(row["device_id"])
        action = str(row["action"])
        # G1 内部只读抓取任务不产生通知事件、不重试、不触发自动清理/关机，避免噪音与副作用。
        try:
            detail_obj = json.loads(str(row["detail"] or "{}"))
        except (json.JSONDecodeError, TypeError):
            detail_obj = {}
        if detail_obj.get("internal"):
            return
        title = str(row["title"] or "")
        if state == "failed":
            event_type = "screenshot_failed" if action == "screenshot" else "install_failed"
            level = "warning"
            message = f"任务失败：{title or action}（#{task_id}）"
            if result_msg:
                message += f"：{result_msg[:200]}"
        else:
            event_type = "install_done"
            level = "info"
            message = f"任务完成：{title or action}（#{task_id}）"
        event_detail: dict[str, Any] = {
            "task_id": task_id,
            "action": action,
            "title_id": str(row["title_id"] or ""),
            "title": title,
            "result_code": result_code,
            "result_msg": result_msg[:500],
            "retries": int(row["retries"] or 0),
        }
        if isinstance(detail, dict):
            event_detail["detail"] = detail
        if self.notifier is not None:
            self.notifier.notify(
                device_id=device_id,
                event_type=event_type,
                level=level,
                message=message,
                detail=event_detail,
                dedup_key=f"{event_type}:{task_id}",
            )
            cfg = self.notifier.config()
        else:
            cfg = {}

        # 失败任务自动重试：仅在动作/设备/时间窗/错误码范围均放行后重派（note 不重试）
        if state == "failed" and cfg.get("retry_failed"):
            eligible, reason = self._retry_eligible(
                row, cfg, _now(), result_code=result_code, result_msg=result_msg
            )
            if eligible:
                conn = self._connect()
                try:
                    self._requeue_task(conn, row, _now(), reason=reason, manual=False)
                    conn.commit()
                finally:
                    conn.close()

        # 安装完成后的自动化：先清理本任务唯一的临时推送文件，再按配置决定是否关机
        if state == "done" and action == "install":
            self._dispatch_auto_cleanup(row)
        if state == "done" and action == "install" and cfg.get("on_install_done_action") == "shutdown":
            self._dispatch_auto_shutdown(row)

    def _dispatch_auto_cleanup(self, row: Mapping[str, Any]) -> None:
        """D30：安装成功后自动下发 fs_delete 清理平台生成的唯一临时推送文件。

        仅匹配平台 `tsb_push_*.nsp` 路径，不触碰旧任务或管理员显式指定的其它路径；
        清理失败不影响安装终态（设备下次轮询仍可人工重发 fs_delete）。
        """
        task_id = int(row["id"])
        device_id = str(row["device_id"])
        try:
            raw_params = row.get("params") or "{}"
            params = json.loads(raw_params) if raw_params else {}
            if not isinstance(params, Mapping):
                return
            path = str(params.get("path") or "")
            if not _PUSH_PATH_PATTERN.fullmatch(path):
                return
            cleanup = self.dispatch(
                device_id=device_id,
                action="fs_delete",
                title=f"清理临时推送文件（源任务 #{task_id}）",
                params={"path": path},
                confirmed=True,
            )
            cleanup_id = int(cleanup["id"])
            try:
                record_event(
                    self.settings.db_path,
                    action="device.auto_cleanup",
                    method="POST",
                    path=f"/api/devices/{device_id}/dispatch",
                    target=str(cleanup_id),
                    status_code=200,
                    actor_role="guest",
                    detail=f"安装完成自动清理临时推送文件：源任务 #{task_id}，自动任务 #{cleanup_id}，path={path}",
                )
            except Exception:  # 审计失败不影响清理任务已入队
                _logger.warning("自动清理审计记录失败（源任务 #%s）", task_id)
        except Exception:  # 自动化失败不影响安装主流程
            _logger.warning("自动清理任务下发失败（任务 #%s）", task_id)

    def _dispatch_auto_shutdown(self, row: Mapping[str, Any]) -> None:
        """自动化规则下发关机任务；写审计事件并通知活动流。失败不抛异常。"""
        task_id = int(row["id"])
        device_id = str(row["device_id"])
        try:
            command, norm_params = _build_device_command("shutdown", "", "", {})
            params_text = json.dumps(norm_params, ensure_ascii=False)
            now = _now()
            conn = self._connect()
            try:
                fw_row = conn.execute(
                    "SELECT firmware FROM devices WHERE device_id = ?", (device_id,)
                ).fetchone()
                device_firmware = str(fw_row["firmware"] or "") if fw_row is not None else ""
                cur = conn.execute(
                    "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, command,"
                    " state, created_at, updated_at, device_firmware)"
                    " VALUES (?, 'shutdown', '', '', '', ?, ?, 'dispatched', ?, ?, ?)",
                    (device_id, params_text, command, now, now, device_firmware),
                )
                conn.commit()
                auto_id = int(cur.lastrowid)
            finally:
                conn.close()
            record_event(
                self.settings.db_path,
                action="device.auto_shutdown",
                method="POST",
                path=f"/api/devices/{device_id}/dispatch",
                target=str(auto_id),
                status_code=200,
                actor_role="guest",
                detail=f"安装完成自动关机：源任务 #{task_id}，自动任务 #{auto_id}",
            )
            if self.notifier is not None:
                self.notifier.notify(
                    device_id=device_id,
                    event_type="auto_action",
                    level="info",
                    message=f"安装完成，已自动下发关机指令（自动任务 #{auto_id}）",
                    detail={"source_task_id": task_id, "auto_task_id": auto_id},
                    dedup_key=f"auto_action:{auto_id}",
                )
        except Exception:  # 自动化失败不影响主流程
            _logger.warning("自动关机任务下发失败（任务 #%s）", task_id)

    # —— 失败任务重试（D4 收口：范围 / 并发 / 次数 / 错误码分类） ——

    def _retry_eligible(
        self,
        row: Mapping[str, Any],
        cfg: Mapping[str, Any],
        now: int,
        *,
        result_code: int | None = None,
        result_msg: str | None = None,
        batch: bool = False,
    ) -> tuple[bool, str]:
        """判定失败任务是否符合自动重试范围；返回 `(是否放行, 原因)`。fail-closed。

        `batch=True` 用于后台巡检批量回放：未记录策略生效快照（旧版配置）时
        不放行历史 failed，避免升级后一开开关就全量重放。
        """
        action = str(row["action"])
        device_id = str(row["device_id"])
        if action == "note":
            return False, "note"
        allowed_actions = list(cfg.get("retry_actions") or DEFAULT_RETRYABLE_ACTIONS)
        if action not in allowed_actions:
            return False, "action_out_of_scope"
        devices_scope = list(cfg.get("retry_devices") or [])
        if devices_scope and device_id not in devices_scope:
            return False, "device_out_of_scope"
        retries = int(row["retries"] or 0)
        max_retries = int(cfg.get("max_retries", 1))
        if retries >= max_retries:
            return False, "max_retries"
        failed_at = int(row["reported_at"] or row["updated_at"] or 0)
        window_sec = int(cfg.get("retry_window_sec") or 0)
        if window_sec > 0:
            if now - failed_at > window_sec:
                return False, "outside_window"
        else:
            # 未配置滚动窗口时，只重试策略生效快照之后新失败的任务，不回放历史
            snapshot = int(cfg.get("retry_snapshot_at") or 0)
            if batch and snapshot == 0:
                return False, "before_snapshot"
            if snapshot and failed_at < snapshot:
                return False, "before_snapshot"
        effective_code = int(row["result_code"] if result_code is None else result_code or 0)
        effective_msg = str(row["result_msg"] if result_msg is None else result_msg or "")
        ok, reason = classify_failure(effective_code, effective_msg)
        if not ok:
            return False, reason
        return True, ""

    def _requeue_task(
        self,
        conn: Any,
        row: Mapping[str, Any],
        now: int,
        *,
        reason: str,
        manual: bool,
        actor: str = "",
    ) -> None:
        """重置失败任务为 `dispatched` 并重试计数 +1；写审计事件。调用方负责提交事务。"""
        task_id = int(row["id"])
        device_id = str(row["device_id"])
        retries = int(row["retries"] or 0)
        conn.execute(
            "UPDATE device_tasks SET state = 'dispatched', result_code = 0, result_msg = '',"
            " reported_at = NULL, retries = ?, updated_at = ? WHERE id = ?",
            (retries + 1, now, task_id),
        )
        if str(row["action"]) == "install":
            # 终态任务已撤销票据并脱敏 nsp_url/command；重试前必须重签票据并重建
            # PUSH 命令，否则设备会收到 `<redacted>` 并回 ERR cmd。
            job = conn.execute(
                "SELECT * FROM device_download_jobs WHERE device_task_id = ?", (task_id,)
            ).fetchone()
            if job is not None and not self._reissue_download_ticket(conn, job, row, now):
                raise ApiError(
                    409,
                    "TSB_DOWNLOAD_TICKET_REISSUE_FAILED",
                    "重试失败：平台上的产物/源文件不存在，无法重新签发下载票据",
                )
        record_event(
            self.settings.db_path,
            action="device.task_retry",
            method="POST",
            path=f"/api/devices/{device_id}/tasks/{task_id}/retry",
            target=str(task_id),
            actor_email=actor,
            actor_role="admin" if manual else "guest",
            detail=(
                f"{'手动' if manual else '自动化'}重试任务 #{task_id}（动作 {row['action']}，"
                f"原因 {reason}，第 {retries + 1} 次）"
            ),
        )

    def retry_task(
        self,
        device_id: str,
        task_pk: int,
        confirmed: Any = False,
        actor: str = "",
    ) -> dict[str, Any]:
        """管理员手动重试单个失败任务：须二次确认；拒绝确定性失败与次数上限。

        与自动重试不同，手动重试不强制动作白名单（管理员显式决策），但仍拒绝
        票据失效 / nomem / 权限 / 参数等确定性失败，并遵守 `max_retries` 上限。
        """
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "手动重试为显式操作，须二次确认（confirmed=true）")
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM device_tasks WHERE id = ? AND device_id = ?", (task_pk, device_id)
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_TASK_NOT_FOUND", "任务不存在或不属于该设备")
            if str(row["state"]) != "failed":
                raise ApiError(400, "TSB_INVALID_REQUEST", "仅失败状态的任务可手动重试")
            if str(row["action"]) in DANGER_RETRY_BLOCKED_ACTIONS:
                raise ApiError(400, "TSB_ACTION_NOT_RETRYABLE", "危险动作不可一键重试")
            cfg = self.notifier.config() if self.notifier is not None else {}
            retries = int(row["retries"] or 0)
            max_retries = int(cfg.get("max_retries", 1))
            if retries >= max_retries:
                raise ApiError(400, "TSB_RETRY_LIMIT_REACHED", f"已达最大重试次数 {max_retries}")
            ok, reason = classify_failure(int(row["result_code"] or 0), str(row["result_msg"] or ""))
            if not ok:
                raise ApiError(400, "TSB_TASK_NOT_RETRYABLE", f"该任务失败原因不可重试：{reason}")
            now = _now()
            self._requeue_task(conn, row, now, reason="manual", manual=True, actor=str(actor or ""))
            conn.commit()
            return self._task_view(
                conn.execute("SELECT * FROM device_tasks WHERE id = ?", (task_pk,)).fetchone()
            )
        finally:
            conn.close()

    def automation_maintenance(self) -> dict[str, int]:
        """后台巡检：离线对账、超时任务清理、失败重试。由设备任务循环周期调用。"""
        stats = {"offline": 0, "timed_out": 0, "retried": 0}
        cfg = self.notifier.config() if self.notifier is not None else {}
        now = _now()
        conn = self._connect()
        try:
            # 离线对账：超过阈值无心跳的在线设备置离线并记事件。
            # 阈值与可观测性告警共用 `alert.device_offline_after_sec`（默认 90s，范围 30–3600s），
            # 心跳短暂抖动时可调大阈值避免频繁判离线。
            offline_after_sec = _OFFLINE_AFTER_SEC
            try:
                threshold_row = conn.execute(
                    "SELECT value FROM settings WHERE key = 'alert.device_offline_after_sec'"
                ).fetchone()
                if threshold_row is not None and threshold_row["value"] is not None:
                    offline_after_sec = max(30, min(3600, int(threshold_row["value"])))
            except (TypeError, ValueError, sqlite3.Error):
                offline_after_sec = _OFFLINE_AFTER_SEC
            offline_rows = conn.execute(
                "SELECT device_id, status, last_seen_at, machine_state FROM devices"
            ).fetchall()
            for dev in offline_rows:
                last_seen = int(dev["last_seen_at"] or 0)
                if str(dev["status"]) == "online" and last_seen and now - last_seen > offline_after_sec:
                    conn.execute(
                        "UPDATE devices SET status = 'offline' WHERE device_id = ?",
                        (str(dev["device_id"]),),
                    )
                    stats["offline"] += 1
                    if self.notifier is not None:
                        self.notifier.notify(
                            device_id=str(dev["device_id"]),
                            event_type="device_offline",
                            level="warning",
                            message="设备离线（心跳超时）",
                            detail={"machine_state": str(dev["machine_state"] or "unknown")},
                            dedup_key=f"offline:{dev['device_id']}",
                        )
            # 存储快照日聚合：超过保留期的原始点按天归档后清理（D45），近期原始点保留。
            self._rollup_storage_snapshots(conn, now)
            # 超时任务清理：非终态且超过阈值仍未完成，标记失败。
            # D27 口径：设备在线且心跳上报 `installing`（设备侧 g_task_busy）时，
            # 说明任务仍在真机执行（大文件 PUSH 期间任务行 updated_at 不会随进度刷新），
            # 不误清理；设备离线/空闲的滞留任务才按超时回收。真卡死的 installing 任务
            # 待设备掉线后由本巡检回收，避免长传输被阈值误杀。
            timeout_sec = int(cfg.get("timeout_cleanup_sec", 0))
            if timeout_sec > 0:
                deadline = now - timeout_sec
                stuck = conn.execute(
                    "SELECT t.* FROM device_tasks t"
                    " LEFT JOIN devices d ON d.device_id = t.device_id"
                    " WHERE t.state IN ('dispatched', 'downloading', 'installing')"
                    " AND t.updated_at < ?"
                    " AND NOT (d.status = 'online' AND d.machine_state = 'installing')",
                    (deadline,),
                ).fetchall()
                for stuck_task in stuck:
                    stuck_id = int(stuck_task["id"])
                    conn.execute(
                        "UPDATE device_tasks SET state = 'failed', result_code = 1,"
                        " result_msg = '超时未完成，平台自动清理', updated_at = ?, reported_at = ? WHERE id = ?",
                        (now, now, stuck_id),
                    )
                    # 超时清理同样撤销票据并脱敏关联任务行的明文 URL/命令
                    self._revoke_task_ticket(conn, stuck_id)
                    stats["timed_out"] += 1
                    if self.notifier is not None:
                        self.notifier.notify(
                            device_id=str(stuck_task["device_id"]),
                            event_type="install_failed",
                            level="warning",
                            message=f"任务超时已清理：{str(stuck_task['title'] or stuck_task['action'])}（#{stuck_task['id']}）",
                            detail={"task_id": int(stuck_task["id"]), "action": str(stuck_task["action"])},
                            dedup_key=f"install_failed:{stuck_task['id']}",
                        )
            # 过期下载票据清理：删除哈希行，并把关联任务里的明文下载 URL 脱敏
            expired = conn.execute(
                "SELECT ticket_hash FROM device_download_tickets WHERE expires_at < ?", (now,)
            ).fetchall()
            for item in expired:
                conn.execute("DELETE FROM device_download_tickets WHERE ticket_hash = ?", (item["ticket_hash"],))
                linked = conn.execute(
                    "SELECT device_task_id FROM device_download_jobs WHERE ticket_hash = ?", (item["ticket_hash"],)
                ).fetchall()
                for job_row in linked:
                    if job_row["device_task_id"]:
                        self._redact_task_download_tokens(conn, int(job_row["device_task_id"]))
            # 失败重试：仅重派动作/设备/时间窗/错误码放行的任务，受并发与次数上限约束
            if cfg.get("retry_failed"):
                failed = conn.execute(
                    "SELECT * FROM device_tasks WHERE state = 'failed' AND action != 'note'"
                ).fetchall()
                in_flight = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM device_tasks"
                        " WHERE state IN ('dispatched', 'downloading', 'installing') AND retries > 0"
                    ).fetchone()["c"]
                )
                budget = max(0, int(cfg.get("retry_max_concurrent", 2)) - in_flight)
                for task in failed:
                    if budget <= 0:
                        break
                    eligible, reason = self._retry_eligible(task, cfg, now, batch=True)
                    if not eligible:
                        continue
                    self._requeue_task(conn, task, now, reason=reason, manual=False)
                    stats["retried"] += 1
                    budget -= 1
            conn.commit()
        finally:
            conn.close()
        return stats

    # —— 磁力链 -> 平台下载 -> 推送 Switch 安装 ——

    def queue_magnet_job(self, device_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        device_id = _clean_text(device_id, 64, "device_id")
        if self.tasks is None:
            raise ApiError(500, "TSB_DEVICE_PIPELINE_UNAVAILABLE", "平台任务服务不可用")
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备未注册")
        finally:
            conn.close()
        title = _clean_text(payload.get("title"), _MAX_TEXT, "title")
        title_id = _clean_text(payload.get("title_id"), 32, "title_id").lower()
        if title_id and not _TITLE_ID_PATTERN.fullmatch(title_id):
            raise ApiError(400, "TSB_INVALID_REQUEST", "title_id 须为 16 位十六进制 TitleID")
        task_payload: dict[str, Any] = {}
        if payload.get("game_id") not in (None, ""):
            raw_game_id = payload.get("game_id")
            task_payload["game_id"] = int(raw_game_id) if isinstance(raw_game_id, str) and raw_game_id.isdigit() else raw_game_id
            if payload.get("variant_id") not in (None, ""):
                task_payload["variant_id"] = payload.get("variant_id")
        else:
            magnet = _clean_text(payload.get("magnet"), _MAX_URL, "magnet")
            if not magnet.lower().startswith("magnet:?"):
                raise ApiError(400, "TSB_INVALID_REQUEST", "须提供 magnet 磁力链接或 game_id")
            task_payload["magnet"] = magnet
            if title:
                task_payload["title"] = title
        torrent_task, duplicate = self.tasks.create_task(task_payload)
        job_title = title or str(torrent_task.get("title") or torrent_task.get("btih") or "")
        now = _now()
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO device_download_jobs (device_id, torrent_task_id, title, title_id, state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'downloading', ?, ?)",
                (device_id, int(torrent_task["id"]), job_title, title_id, now, now),
            )
            conn.commit()
            job_id = int(cur.lastrowid)
        finally:
            conn.close()
        self._record_job_stage_event(job_id, "download", "enter", meta={"state": "queued"})
        return {
            "job": self._download_job_view(job_id),
            "torrent_task": torrent_task,
            "duplicate": duplicate,
        }

    def _download_job_row(self, job_id: int) -> Any:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT j.*, t.state AS torrent_state,"
                " t.downloaded_bytes AS torrent_downloaded, t.total_size AS torrent_total,"
                " t.error AS torrent_error, t.save_path AS torrent_save_path"
                " FROM device_download_jobs j LEFT JOIN tasks t ON t.id = j.torrent_task_id WHERE j.id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DOWNLOAD_JOB_NOT_FOUND", "下载任务不存在")
            return row
        finally:
            conn.close()

    def _download_job_view(self, job_id: int) -> dict[str, Any]:
        row = self._download_job_row(job_id)
        torrent_state = str(row["torrent_state"] or "")
        downloaded = int(row["torrent_downloaded"] or 0)
        total = int(row["torrent_total"] or 0)
        if torrent_state == "seeding":
            progress = 1.0
        elif total > 0:
            progress = min(1.0, downloaded / total)
        elif torrent_state in ("downloading", "fetching_metadata", "queued") and row["state"] == "downloading":
            progress = 0.0
        else:
            progress = 1.0 if row["state"] in ("dispatching", "dispatched", "done") else 0.0
        convert_progress = float(row["convert_progress"] or 0.0)
        started_at = row["convert_started_at"]
        # 仅在 converting 且进度 > 0 时按 elapsed/progress 估算 ETA；终态/失败/回退/重置不带剩余时间。
        convert_eta_sec: int | None = None
        if (
            str(row["convert_state"] or "none") == "converting"
            and started_at is not None
            and 0.0 < convert_progress < 1.0
        ):
            elapsed = _now() - int(started_at)
            if elapsed > 0:
                eta = int(elapsed * (1.0 - convert_progress) / convert_progress)
                convert_eta_sec = min(max(eta, 0), _ETA_MAX_SEC)
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "torrent_task_id": row["torrent_task_id"],
            "title": row["title"],
            "title_id": row["title_id"],
            "state": row["state"],
            "torrent_state": torrent_state,
            "progress": progress,
            "downloaded_bytes": downloaded,
            "total_size": total,
            "dl_rate": 0,
            "device_task_id": row["device_task_id"],
            "file_name": row["file_name"],
            "source_file_rel": str(row["source_file_rel"] or ""),
            "source_format": str(row["source_format"] or "unknown"),
            "converted_format": str(row["converted_format"] or ""),
            "convert_state": str(row["convert_state"] or "none"),
            "convert_error": str(row["convert_error"] or ""),
            "convert_mode": str(row["convert_mode"] or "after_download"),
            "convert_progress": convert_progress,
            "convert_bytes": int(row["convert_bytes"] or 0),
            "convert_total": int(row["convert_total"] or 0),
            "convert_started_at": int(started_at) if started_at is not None else None,
            "convert_eta_sec": convert_eta_sec,
            "source_sha256": str(row["source_sha256"] or ""),
            "product_sha256": str(row["product_sha256"] or ""),
            "error": row["error"] or row["torrent_error"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_download_jobs(self, device_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if device_id:
                rows = conn.execute(
                    "SELECT id FROM device_download_jobs WHERE device_id = ? ORDER BY id DESC LIMIT 100",
                    (device_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT id FROM device_download_jobs ORDER BY id DESC LIMIT 100").fetchall()
        finally:
            conn.close()
        return [self._download_job_view(int(r["id"])) for r in rows]

    # —— I1 任务阶段时间线（只读；docs/17 §I I1）——

    def _record_job_stage_event(
        self,
        job_id: Any,
        stage: str,
        event: str,
        at: Any = None,
        meta: Mapping[str, Any] | None = None,
        conn: Any = None,
    ) -> None:
        """落一条阶段事件；可复用既有连接（同事务），缺省自开连接并提交。

        meta 仅存非敏感上下文（result_code/bytes/convert_mode 等），不存票据/URL/密钥明文。
        """
        if job_id is None:
            return
        payload = json.dumps(meta or {}, ensure_ascii=False)
        stamp = int(at) if at is not None else _now()
        sql = (
            "INSERT INTO device_job_stage_events (job_id, stage, event, at, meta_json)"
            " VALUES (?, ?, ?, ?, ?)"
        )
        if conn is not None:
            conn.execute(sql, (int(job_id), stage, event, stamp, payload))
            return
        own = self._connect()
        try:
            own.execute(sql, (int(job_id), stage, event, stamp, payload))
            own.commit()
        finally:
            own.close()

    def _job_stage_events(self, job_id: int) -> dict[str, list[dict[str, Any]]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT stage, event, at, meta_json FROM device_job_stage_events"
                " WHERE job_id = ? ORDER BY id ASC",
                (job_id,),
            ).fetchall()
        finally:
            conn.close()
        grouped: dict[str, list[dict[str, Any]]] = {stage: [] for stage in _JOB_TIMELINE_STAGES}
        for row in rows:
            try:
                meta = json.loads(row["meta_json"] or "{}")
            except (ValueError, TypeError):
                meta = {}
            grouped[str(row["stage"])].append(
                {"event": str(row["event"]), "at": int(row["at"]), "meta": meta}
            )
        return grouped

    @staticmethod
    def _stage_duration_ms(started_at: Any, finished_at: Any) -> int | None:
        if started_at is None or finished_at is None:
            return None
        if int(finished_at) < int(started_at):
            return None
        return (int(finished_at) - int(started_at)) * 1000

    @staticmethod
    def _stage_rate_bps(bytes_: Any, duration_ms: int | None) -> int | None:
        if not bytes_ or not duration_ms or duration_ms <= 0:
            return None
        return int(int(bytes_) * 1000 / duration_ms)

    def _timeline_stage(
        self,
        stage: str,
        started_at: Any,
        finished_at: Any,
        status: str,
        *,
        bytes_: Any = None,
        retries: Any = None,
        reason: str | None = None,
        note: str | None = None,
        derived: bool = False,
    ) -> dict[str, Any]:
        duration_ms = self._stage_duration_ms(started_at, finished_at)
        return {
            "stage": stage,
            "label": _JOB_STAGE_LABELS[stage],
            "started_at": int(started_at) if started_at is not None else None,
            "finished_at": int(finished_at) if finished_at is not None else None,
            "duration_ms": duration_ms,
            "status": status,
            "bytes": int(bytes_) if bytes_ is not None else None,
            "rate_bps": self._stage_rate_bps(bytes_, duration_ms),
            "retries": int(retries) if retries is not None else None,
            "reason": reason,
            "note": note,
            "derived": bool(derived),
        }

    @staticmethod
    def _install_failure_reason(result_code: Any, result_msg: str) -> str:
        msg = (result_msg or "").lower()
        code = int(result_code or 0)
        if code == 0:
            return ""
        if "timeout" in msg:
            return "timeout"
        return "install_failed"

    @staticmethod
    def _latest_stage_event(events: list[dict[str, Any]], event: str) -> dict[str, Any] | None:
        return next((e for e in reversed(events) if e["event"] == event), None)

    def _build_timeline_stages(
        self,
        row: Any,
        task: Any,
        events: dict[str, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        stages: list[dict[str, Any]] = []
        job_state = str(row["state"] or "")
        convert_state = str(row["convert_state"] or "none")
        source_format = str(row["source_format"] or "unknown")
        terminal = job_state in _JOB_TERMINAL_STATES

        # —— download（平台下载）——
        dl_events = events["download"]
        dl_enter = self._latest_stage_event(dl_events, "enter")
        dl_finish = self._latest_stage_event(dl_events, "finish")
        dl_fail = self._latest_stage_event(dl_events, "fail")
        dl_start = dl_enter["at"] if dl_enter else (int(row["created_at"]) if row["created_at"] is not None else None)
        dl_end: int | None
        if dl_finish:
            dl_end = dl_finish["at"]
        elif row["convert_started_at"] is not None:
            dl_end = int(row["convert_started_at"])
        elif task is not None:
            dl_end = int(task["created_at"])
        elif terminal:
            dl_end = int(row["updated_at"])
        else:
            dl_end = None
        if dl_fail:
            dl_status = "failed"
        elif dl_finish or job_state in ("dispatching", "dispatched", "done", "converting"):
            dl_status = "ok"
        elif job_state == "failed":
            dl_status = "failed" if task is None and convert_state != "convert_failed" else "ok"
        else:
            dl_status = "running"
        dl_derived = not (dl_enter and dl_finish)
        dl_note = "下载结束时间由转换开始/派单/终态锚点派生" if dl_derived and dl_end is not None else None
        stages.append(
            self._timeline_stage(
                "download", dl_start, dl_end, dl_status,
                bytes_=row["torrent_downloaded"],
                reason="download_failed" if dl_status == "failed" else None,
                note=dl_note, derived=dl_derived,
            )
        )

        # —— convert（NSZ→NSP 转换）——
        cv_events = events["convert"]
        cv_enter = self._latest_stage_event(cv_events, "enter")
        cv_finish = self._latest_stage_event(cv_events, "finish")
        cv_fail = self._latest_stage_event(cv_events, "fail")
        cv_retry_count = sum(1 for e in cv_events if e["event"] == "retry")
        direct_nsp = source_format == "nsp" and convert_state in ("none", "")
        cv_start: int | None = None
        cv_end: int | None = None
        cv_note: str | None = None
        cv_derived = False
        if direct_nsp:
            cv_status = "skipped"
        else:
            cv_start = cv_enter["at"] if cv_enter else (
                int(row["convert_started_at"]) if row["convert_started_at"] is not None else None
            )
            cv_end = cv_finish["at"] if cv_finish else (
                int(row["updated_at"]) if convert_state == "done" else None
            )
            if cv_fail or convert_state == "convert_failed":
                cv_status = "failed"
            elif cv_finish or convert_state == "done":
                cv_status = "ok"
            elif convert_state in ("pending", "converting"):
                cv_status = "running"
            else:
                cv_status = "skipped"
            cv_derived = not (cv_enter and cv_finish) and cv_status != "skipped"
            if cv_derived:
                cv_note = "转换起止时间由转换开始/终态锚点派生"
        stages.append(
            self._timeline_stage(
                "convert", cv_start, cv_end, cv_status,
                bytes_=None if cv_status == "skipped" else row["convert_bytes"],
                retries=cv_retry_count if cv_retry_count else None,
                reason="convert_failed" if cv_status == "failed" else None,
                note=cv_note, derived=cv_derived,
            )
        )

        # —— dispatch（票据派发到设备任务）——
        dp_events = events["dispatch"]
        dp_enter = self._latest_stage_event(dp_events, "enter")
        dp_finish = self._latest_stage_event(dp_events, "finish")
        if task is None:
            stages.append(
                self._timeline_stage("dispatch", None, None, "skipped", note="未派发安装任务")
            )
        else:
            dp_start = dp_enter["at"] if dp_enter else int(task["created_at"])
            dp_end = dp_finish["at"] if dp_finish else int(task["reported_at"] or task["updated_at"])
            dp_failed = any(e["event"] == "fail" for e in dp_events)
            if dp_finish or not dp_failed:
                dp_status = {"done": "ok", "failed": "failed"}.get(str(task["state"]), "running")
            else:
                dp_status = "failed"
            dp_derived = not (dp_enter and dp_finish)
            dp_note = "派发起止时间由设备任务创建/终态锚点派生" if dp_derived else None
            stages.append(
                self._timeline_stage(
                    "dispatch", dp_start, dp_end, dp_status, note=dp_note, derived=dp_derived,
                )
            )

        # —— install（设备安装）——
        if task is None:
            stages.append(
                self._timeline_stage("install", None, None, "skipped", note="未派发安装任务")
            )
        else:
            ins_end = int(task["reported_at"] or task["updated_at"])
            ins_status = {"done": "ok", "failed": "failed"}.get(str(task["state"]), "running")
            ins_reason: str | None = None
            if ins_status == "failed":
                code = int(task["result_code"] or 0)
                ins_reason = self._install_failure_reason(code, str(task["result_msg"] or ""))
                ins_note = f"result_code={code}: {task['result_msg']}"[:_MAX_TEXT]
            else:
                ins_note = "安装开始时间无独立锚点（设备轮询领取时间未上报）"
            stages.append(
                self._timeline_stage(
                    "install", None, ins_end, ins_status,
                    retries=int(task["retries"] or 0), reason=ins_reason, note=ins_note, derived=True,
                )
            )

        # —— cleanup（产物清理）——
        stages.append(
            self._timeline_stage(
                "cleanup", None, None, "skipped",
                note="产物由维护任务按保留期统一清理，本任务未单独记录清理时间",
            )
        )
        return stages

    def _build_timeline_totals(
        self,
        row: Any,
        task: Any,
        stages: list[dict[str, Any]],
        events: dict[str, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        by_stage = {s["stage"]: s for s in stages}
        dl = by_stage["download"]
        cv = by_stage["convert"]
        terminal_anchor = None
        if task is not None:
            terminal_anchor = task["reported_at"] or task["updated_at"]
        if terminal_anchor is None:
            terminal_anchor = row["updated_at"]
        total_ms = self._stage_duration_ms(row["created_at"], terminal_anchor)
        job_retries = sum(1 for evs in events.values() for e in evs if e["event"] == "retry")
        task_retries = int(task["retries"] or 0) if task is not None else 0
        return {
            "total_duration_ms": total_ms,
            "download_bytes": dl["bytes"],
            "download_rate_bps": dl["rate_bps"],
            "convert_duration_ms": cv["duration_ms"],
            "convert_mode": None if cv["status"] == "skipped" else (str(row["convert_mode"] or "") or None),
            "install_rc": int(task["result_code"]) if task is not None else None,
            "task_retries": task_retries,
            "job_retries": job_retries,
            "retries_total": task_retries + job_retries,
        }

    def download_job_timeline(self, job_id: int) -> dict[str, Any]:
        """只读任务时间线：五阶段起止/耗时/字节/速率/失败原因/重试；缺事件派生兜底。"""
        row = self._download_job_row(job_id)
        task = None
        if row["device_task_id"]:
            conn = self._connect()
            try:
                task = conn.execute(
                    "SELECT * FROM device_tasks WHERE id = ?", (row["device_task_id"],)
                ).fetchone()
            finally:
                conn.close()
        events = self._job_stage_events(job_id)
        stages = self._build_timeline_stages(row, task, events)
        totals = self._build_timeline_totals(row, task, stages, events)
        return {
            "job": {
                "id": int(row["id"]),
                "title": row["title"],
                "state": row["state"],
                "error": row["error"] or row["torrent_error"] or "",
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            },
            "stages": stages,
            "totals": totals,
        }

    def _find_source_file(
        self, torrent_task_id: int, source_file_rel: str = ""
    ) -> tuple[Path, str, str]:
        """在 torrent 任务保存目录定位可安装源文件（`.nsp`/`.nsz`）。

        返回 `(绝对路径, 相对数据根路径, 格式)`。XCI/XCZ/未知扩展名显式报
        `TSB_CONVERT_FORMAT_UNSUPPORTED`，不静默当作 NSP。
        `source_file_rel` 为合集计划项绑定的具体源文件（相对数据根），优先于最大文件回退。
        """
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (torrent_task_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(404, "TSB_TASK_NOT_FOUND", "下载任务不存在")
        root = self.settings.data_root.resolve()
        save_rel = str(row["save_path"] or f"data/{row['btih']}").strip()
        save_dir = (root / save_rel).resolve()
        if root not in save_dir.parents and save_dir != root:
            raise ApiError(500, "TSB_TASK_PATH_INVALID", "任务保存路径越界")

        def _accept(path: Path) -> str | None:
            fmt = detect_format(path.name)
            return fmt if fmt in ("nsp", "nsz") else None

        if source_file_rel:
            candidate = (root / source_file_rel).resolve()
            if root in candidate.parents and candidate.is_file():
                fmt = _accept(candidate)
                if fmt:
                    return candidate, candidate.relative_to(root).as_posix(), fmt
        selected = str(row["selected_file"] or "").strip()
        if selected:
            candidate = (save_dir / selected).resolve()
            if root in candidate.parents and candidate.is_file():
                fmt = _accept(candidate)
                if fmt:
                    return candidate, candidate.relative_to(root).as_posix(), fmt
        if save_dir.is_file():
            fmt = _accept(save_dir)
            if fmt:
                return save_dir, save_dir.relative_to(root).as_posix(), fmt
        candidates: list[Path] = []
        if save_dir.is_dir():
            for path in save_dir.rglob("*"):
                try:
                    if path.is_file() and _accept(path):
                        resolved = path.resolve()
                        if root in resolved.parents:
                            candidates.append(resolved)
                except OSError:
                    continue
        if not candidates:
            raise ApiError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "暂不支持该容器格式（XCI/XCZ 或未知安装包）")
        best = max(candidates, key=lambda item: item.stat().st_size)
        return best, best.relative_to(root).as_posix(), detect_format(best.name)

    def _product_dir(self, job_id: int) -> Path:
        return self.settings.data_root / "data" / "convert" / f"{job_id:010d}"

    def _stage_ticket_for_product(
        self, job: Mapping[str, Any], rel_path: str, file_name: str, size: int, now: int
    ) -> str:
        """为转换产物/直通 NSP 签发下载票据并回填 job；返回票据明文（仅内存存活）。"""
        ticket_plain = secrets.token_urlsafe(24)
        ticket_hash = _hash_token(ticket_plain)
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO device_download_tickets"
                " (ticket_hash, device_id, device_task_id, file_path, file_name, size, expires_at, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ticket_hash,
                    str(job["device_id"]),
                    None,
                    rel_path,
                    file_name,
                    size,
                    now + _DOWNLOAD_TICKET_TTL_SEC,
                    now,
                ),
            )
            conn.execute(
                "UPDATE device_download_jobs SET ticket_hash = ?, file_name = ?, updated_at = ? WHERE id = ?",
                (ticket_hash, file_name, now, int(job["id"])),
            )
            conn.commit()
        finally:
            conn.close()
        return ticket_plain

    # —— 阶段 B：流式（边下边转）后台集成 ——

    class _EnginePrefixProvider(SourceProvider):
        """绑定真实引擎句柄的源前缀提供器：按种子连续前缀折算源文件可读字节。"""

        def __init__(self, engine: Any, btih: str, src_abs: Path, src_name: str) -> None:
            self._engine = engine
            self._btih = btih
            self._src_abs = src_abs
            self._src_name = src_name

        def _info(self) -> dict[str, object] | None:
            method = getattr(self._engine, "prefix_info", None)
            if not callable(method):
                return None
            try:
                return method(self._btih)
            except Exception:
                return None

        def _match_file(self, info: dict[str, object]) -> dict[str, object] | None:
            for entry in _prefix_files(info):
                path = str(entry.get("path") or "")
                if Path(path).name == self._src_name or path.endswith("/" + self._src_name):
                    return entry
            return None

        def available_bytes(self) -> int:
            info = self._info()
            if info is None:
                return 0
            contiguous = _prefix_int(info.get("contiguous_bytes"))
            entry = self._match_file(info)
            if entry is None:
                local_size = self._src_abs.stat().st_size if self._src_abs.exists() else 0
                return max(0, min(contiguous, local_size))
            start = _prefix_int(entry.get("offset"))
            size = _prefix_int(entry.get("size"))
            return max(0, min(contiguous - start, size))

        def read_at(self, offset: int, size: int) -> bytes:
            with self._src_abs.open("rb") as handle:
                handle.seek(offset)
                return handle.read(size)

        def is_complete(self) -> bool:
            info = self._info()
            return bool(info and info.get("complete"))

    def _streaming_engine(self) -> Any | None:
        """返回支持顺序下载/前缀口径的真实引擎；测试/Fake/不可用引擎返回 None（不启用流式）。"""
        engine = getattr(self.tasks, "engine", None) if self.tasks is not None else None
        if engine is not None and getattr(engine, "supports_streaming", False):
            return engine
        return None

    def _ensure_streaming_thread(
        self, job_id: int, btih: str, src_abs: Path, src_rel: str
    ) -> None:
        engine = self._streaming_engine()
        # 下载尚未完成但流式产物已经就绪（或已有线程在跑）时不要重复启动线程/覆盖暂存结果。
        conn = self._connect()
        try:
            existing_row = conn.execute(
                "SELECT convert_mode, convert_state, product_path FROM device_download_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        finally:
            conn.close()
        if (
            existing_row is not None
            and existing_row["convert_mode"] == "streaming"
            and existing_row["convert_state"] == "done"
            and str(existing_row["product_path"] or "")
        ):
            staged_product = (self.settings.data_root / str(existing_row["product_path"])).resolve()
            if self.settings.data_root.resolve() in staged_product.parents and staged_product.is_file():
                return
        with self._stream_lock:
            existing = self._stream_threads.get(job_id)
            if existing is not None and existing.is_alive():
                return
            cancel = threading.Event()
            self._stream_cancel[job_id] = cancel
            self._stream_result.pop(job_id, None)
            thread = threading.Thread(
                target=self._streaming_worker,
                args=(job_id, btih, src_abs, src_rel, cancel),
                name=f"tsb-nsz-stream-{job_id}",
                daemon=True,
            )
            self._stream_threads[job_id] = thread
        if engine is not None:
            engine.set_sequential_download(btih, True)
        thread.start()

    def _update_stream_progress(self, job_id: int, written: int, total: int) -> None:
        progress = (written / total) if total > 0 else 0.0
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET convert_state = 'converting', convert_bytes = ?,"
                " convert_total = ?, convert_progress = ?, convert_started_at = COALESCE(convert_started_at, ?),"
                " updated_at = ? WHERE id = ?",
                (written, total, min(1.0, progress), _now(), _now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _streaming_worker(
        self, job_id: int, btih: str, src_abs: Path, src_rel: str, cancel: threading.Event
    ) -> None:
        engine = self._streaming_engine()
        product_dir = self._product_dir(job_id)
        progress_state = {"bytes": 0, "total": 0, "last": 0.0}
        sampler = MemorySampler()
        sampler.start()

        def progress_cb(written: int, total: int) -> None:
            progress_state["bytes"] = written
            progress_state["total"] = total
            sampler.sample()
            now = time.monotonic()
            if now - progress_state["last"] >= 0.25:
                progress_state["last"] = now
                self._update_stream_progress(job_id, written, total)

        # 线程启动即标明当前处于阶段 B 流式转换，前端/水位查询在下载未完成时也能看到
        # convert_mode=streaming 与实时 convert_progress；回退/失败由 _streaming_fallback 改回 after_download。
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET convert_mode = 'streaming', convert_state = 'converting',"
                " convert_error = '', convert_started_at = COALESCE(convert_started_at, ?),"
                " updated_at = ? WHERE id = ?",
                (_now(), _now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()
        self._record_job_stage_event(job_id, "convert", "enter", meta={"convert_mode": "streaming"})

        provider = self._EnginePrefixProvider(engine, btih, src_abs, src_abs.name)
        try:
            try:
                result = convert_nsz_to_nsp_streaming(
                    provider,
                    product_dir,
                    self.settings.data_root,
                    job_id=job_id,
                    product_stem=src_abs.stem,
                    progress_cb=progress_cb,
                    cancel_event=cancel,
                )
            except ConvertError as exc:
                self._streaming_fallback(job_id, exc)
                return
            except Exception as exc:  # 防御性：流式路径任何异常都回退整包转换
                self._streaming_fallback(
                    job_id, ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", f"流式转换异常：{exc}")
                )
                return

            source_sha256 = result.source_sha256
            if not source_sha256 and src_abs.exists():
                source_sha256 = _sha256_file_path(src_abs)
            peak_rss = sampler.sample()
            now = _now()
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE device_download_jobs SET source_format = 'nsz', convert_mode = 'streaming',"
                    " convert_state = 'done', converted_format = 'nsp', product_path = ?, product_sha256 = ?,"
                    " source_sha256 = ?, file_name = ?, convert_progress = 1.0, convert_bytes = ?,"
                    " convert_total = ?, convert_finished_at = ?, convert_error = '', error = '',"
                    " peak_memory_rss = ?, memory_sampled_at = ?, updated_at = ? WHERE id = ?",
                    (
                        result.product_rel,
                        result.product_sha256,
                        source_sha256,
                        result.product_path.name,
                        result.product_size,
                        result.product_size,
                        now,
                        peak_rss,
                        now,
                        now,
                        job_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            self._record_job_stage_event(
                job_id, "convert", "finish",
                meta={"convert_mode": "streaming", "bytes": result.product_size},
            )
            with self._stream_lock:
                self._stream_result[job_id] = {
                    "rel": result.product_rel,
                    "name": result.product_path.name,
                    "size": result.product_size,
                    "product_sha256": result.product_sha256,
                    "source_sha256": source_sha256,
                }
        finally:
            if engine is not None:
                engine.set_sequential_download(btih, False)
            with self._stream_lock:
                self._stream_threads.pop(job_id, None)
                self._stream_cancel.pop(job_id, None)

    def _streaming_fallback(self, job_id: int, exc: ConvertError) -> None:
        """流式不可用/失败：回退下载完成后的阶段 A 整包转换，job 置 pending 待转换。"""
        summary = f"{exc.code}: {exc.message}"[:_MAX_TEXT]
        with self._stream_lock:
            self._stream_result[job_id] = {"fallback": True, "error": summary}
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET convert_mode = 'after_download', convert_state = 'pending',"
                " convert_error = ?, convert_progress = 0.0, convert_bytes = 0, convert_total = 0,"
                " convert_started_at = NULL, convert_finished_at = NULL, updated_at = ? WHERE id = ?",
                (summary, _now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _staged_stream_product(self, job_id: int) -> dict[str, Any] | None:
        """流式产物已就绪时返回票据口径；否则 None（走阶段 A 转换）。"""
        with self._stream_lock:
            cached = self._stream_result.get(job_id)
            if cached and not cached.get("fallback") and cached.get("rel"):
                return cached
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT product_path, product_sha256, source_sha256, file_name FROM device_download_jobs"
                " WHERE id = ? AND convert_mode = 'streaming' AND convert_state = 'done' AND product_path != ''",
                (job_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        product_abs = (self.settings.data_root / str(row["product_path"])).resolve()
        root = self.settings.data_root.resolve()
        if root not in product_abs.parents or not product_abs.is_file():
            return None
        return {
            "rel": str(row["product_path"]),
            "name": str(row["file_name"] or product_abs.name),
            "size": product_abs.stat().st_size,
            "product_sha256": str(row["product_sha256"] or ""),
            "source_sha256": str(row["source_sha256"] or ""),
        }

    def _run_conversion(self, job: Mapping[str, Any], now: int) -> str:
        """执行 NSZ→NSP 转换并签票据；返回票据明文。失败抛 `ConvertError`/`ApiError`。"""
        job_id = int(job["id"])
        src_abs, src_rel, fmt = self._find_source_file(
            int(job["torrent_task_id"]), str(job["source_file_rel"] or "")
        )
        if fmt != "nsz":
            # 直通 NSP：不应进入 converting，按直签票据处理（保持原链路行为）。
            size = (self.settings.data_root / src_rel).stat().st_size
            return self._stage_ticket_for_product(job, src_rel, Path(src_rel).name, size, now)

        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET convert_state = 'converting',"
                " convert_started_at = COALESCE(convert_started_at, ?), updated_at = ? WHERE id = ?",
                (now, now, job_id),
            )
            conn.commit()
        finally:
            conn.close()
        sampler = MemorySampler()
        sampler.start()
        result = convert_nsz_to_nsp(src_abs, self._product_dir(job_id), self.settings.data_root, job_id=job_id)
        peak_rss = sampler.sample()
        finished_at = _now()
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET state = 'dispatching', convert_state = 'done',"
                " convert_mode = 'after_download', converted_format = 'nsp', product_path = ?,"
                " product_sha256 = ?, source_sha256 = ?, file_name = ?, convert_progress = 1.0,"
                " convert_bytes = ?, convert_total = ?, convert_finished_at = ?, error = '',"
                " peak_memory_rss = ?, memory_sampled_at = ?, updated_at = ? WHERE id = ?",
                (
                    result.product_rel,
                    result.product_sha256,
                    result.source_sha256,
                    result.product_path.name,
                    result.product_size,
                    result.product_size,
                    finished_at,
                    peak_rss,
                    finished_at,
                    finished_at,
                    job_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self._record_job_stage_event(
            job_id, "convert", "finish",
            meta={"convert_mode": "after_download", "bytes": result.product_size},
        )
        return self._stage_ticket_for_product(
            job, result.product_rel, result.product_path.name, result.product_size, now
        )

    def _mark_convert_failed(self, job_id: int, exc: ConvertError) -> None:
        """转换失败回退：保留源 NSZ，job 置 failed/convert_failed，错误码+脱敏摘要入库。"""
        summary = f"{exc.code}: {exc.message}"[:_MAX_TEXT]
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE device_download_jobs SET state = 'failed', convert_state = 'convert_failed',"
                " convert_error = ?, error = ?, convert_started_at = NULL, convert_finished_at = NULL, updated_at = ? WHERE id = ?",
                (summary, exc.message[:_MAX_TEXT], _now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()
        self._record_job_stage_event(job_id, "convert", "fail", meta={"error": summary})

    def download_job_device_id(self, job_id: int) -> str:
        """返回下载 Job 绑定的 device_id；不存在 404。供路由端按设备做 ACL 校验。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT device_id FROM device_download_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DOWNLOAD_JOB_NOT_FOUND", "下载任务不存在")
            return str(row["device_id"])
        finally:
            conn.close()

    def retry_convert_job(self, job_id: int) -> dict[str, Any]:
        """重试转换失败的 job：清陈旧产物，回到 converting/pending，等待下一轮转换。"""
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM device_download_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DOWNLOAD_JOB_NOT_FOUND", "下载任务不存在")
            if str(row["state"]) != "failed" or str(row["convert_state"]) != "convert_failed":
                raise ApiError(409, "TSB_CONVERT_RETRY_NOT_ALLOWED", "仅转换失败的任务可重试")
            product_path = str(row["product_path"] or "")
            if product_path:
                stale = (self.settings.data_root / product_path).resolve()
                root = self.settings.data_root.resolve()
                if root in stale.parents and stale.is_file():
                    stale.unlink()
            with self._stream_lock:
                cancel = self._stream_cancel.pop(job_id, None)
                self._stream_result.pop(job_id, None)
                self._stream_threads.pop(job_id, None)
            if cancel is not None:
                cancel.set()
            conn.execute(
                "UPDATE device_download_jobs SET state = 'converting', convert_state = 'pending',"
                " convert_mode = 'after_download', convert_error = '', error = '', product_path = '',"
                " product_sha256 = '', convert_progress = 0.0, convert_bytes = 0, convert_total = 0,"
                " convert_started_at = NULL, convert_finished_at = NULL, updated_at = ? WHERE id = ?",
                (_now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()
        self._record_job_stage_event(job_id, "convert", "retry")
        return self._download_job_view(job_id)

    def sync_download_jobs(self) -> dict[str, int]:
        """后台推进磁力流水线：下载完成 ->（NSZ 转换）-> 生成下载票据 -> 下发 install 任务；同步设备任务终态。"""
        if self.tasks is None:
            return {"dispatched": 0, "done": 0, "failed": 0, "converted": 0}
        conn = self._connect()
        try:
            jobs = conn.execute(
                "SELECT * FROM device_download_jobs"
                " WHERE state IN ('downloading','converting','dispatching','dispatched')"
                " ORDER BY id ASC LIMIT 50"
            ).fetchall()
        finally:
            conn.close()
        stats = {"dispatched": 0, "done": 0, "failed": 0, "converted": 0}
        for job in jobs:
            job_id = int(job["id"])
            device_id = str(job["device_id"])
            state = str(job["state"])
            now = _now()
            ticket_plain = ""
            if state == "dispatched":
                conn = self._connect()
                try:
                    task_row = conn.execute(
                        "SELECT state, nsp_url, result_msg FROM device_tasks WHERE id = ?", (job["device_task_id"],)
                    ).fetchone()
                finally:
                    conn.close()
                if task_row is None:
                    self._set_job_failed(job_id, "设备安装任务不存在")
                    stats["failed"] += 1
                elif task_row["state"] == "done":
                    self._record_install_terminal_event(job_id, "done", task_row)
                    conn = self._connect()
                    try:
                        conn.execute("UPDATE device_download_jobs SET state = 'done', updated_at = ? WHERE id = ?", (now, job_id))
                        conn.commit()
                    finally:
                        conn.close()
                    stats["done"] += 1
                elif task_row["state"] == "failed":
                    self._record_install_terminal_event(job_id, "failed", task_row)
                    self._set_job_failed(job_id, str(task_row["result_msg"] or "设备安装失败"))
                    stats["failed"] += 1
                elif task_row["state"] == "dispatched" and "<redacted>" in str(task_row["nsp_url"] or ""):
                    # 失败/超时任务重试回到 dispatched：旧票据已撤销、任务 URL 已脱敏，
                    # 用仍在平台上的产物/NSP 重新签发新票据并回填任务 nsp_url/command。
                    conn = self._connect()
                    try:
                        if not self._reissue_download_ticket(conn, job, task_row, now):
                            self._set_job_failed(job_id, "重签票据失败：平台上的产物/源文件不存在")
                            stats["failed"] += 1
                        else:
                            conn.commit()
                    finally:
                        conn.close()
                continue
            if state == "downloading":
                try:
                    torrent = self.tasks.get_task(int(job["torrent_task_id"]))
                except ApiError:
                    self._set_job_failed(job_id, "下载任务已被删除")
                    stats["failed"] += 1
                    continue
                torrent_state = str(torrent.get("state") or "")
                if torrent_state == "error":
                    self._set_job_failed(job_id, str(torrent.get("error") or "平台下载失败"))
                    stats["failed"] += 1
                    continue
                ready = (
                    torrent_state == "seeding"
                    or float(torrent.get("progress") or 0.0) >= 1.0
                    or torrent.get("completed_at") is not None
                )
                src_abs: Path | None = None
                src_rel: str | None = None
                fmt: str | None = None
                try:
                    src_abs, src_rel, fmt = self._find_source_file(
                        int(job["torrent_task_id"]), str(job["source_file_rel"] or "")
                    )
                except ApiError:
                    src_abs = src_rel = fmt = None
                if not ready:
                    # 阶段 B：NSZ 且引擎支持前缀口径时，后台线程边下边转；不阻塞本批轮询。
                    if fmt == "nsz" and src_abs is not None and self._streaming_engine() is not None:
                        self._ensure_streaming_thread(
                            job_id, str(torrent.get("btih") or ""), src_abs, str(src_rel or "")
                        )
                    continue
                if fmt is None:
                    try:
                        _abs_path, rel_path, fmt = self._find_source_file(
                            int(job["torrent_task_id"]), str(job["source_file_rel"] or "")
                        )
                    except ApiError as exc:
                        self._set_job_failed(job_id, exc.message)
                        stats["failed"] += 1
                        continue
                else:
                    rel_path = str(src_rel or "")
                if fmt == "nsz":
                    staged = self._staged_stream_product(job_id)
                    if staged is not None:
                        # 流式产物已就绪：直接为产物签票据，跳过阶段 A 整包转换。
                        ticket_plain = self._stage_ticket_for_product(
                            job, staged["rel"], staged["name"], staged["size"], now
                        )
                        state = "dispatching"
                    else:
                        # 进入转换子状态；转换在下一轮 converting 分支执行（避免长转换阻塞本批轮询）。
                        conn = self._connect()
                        try:
                            conn.execute(
                                "UPDATE device_download_jobs SET state = 'converting', source_format = 'nsz',"
                                " convert_state = 'pending', convert_mode = 'after_download',"
                                " updated_at = ? WHERE id = ?",
                                (now, job_id),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        self._record_job_stage_event(
                            job_id, "convert", "enter", meta={"convert_mode": "after_download"}
                        )
                        continue
                else:
                    size = (self.settings.data_root / rel_path).stat().st_size
                    ticket_plain = self._stage_ticket_for_product(job, rel_path, Path(rel_path).name, size, now)
                    state = "dispatching"
            if state == "converting":
                try:
                    ticket_plain = self._run_conversion(job, now)
                    stats["converted"] += 1
                    state = "dispatching"
                except ConvertError as exc:
                    self._mark_convert_failed(job_id, exc)
                    stats["failed"] += 1
                    continue
                except ApiError as exc:
                    self._set_job_failed(job_id, exc.message)
                    stats["failed"] += 1
                    continue
            if state == "dispatching":
                conn = self._connect()
                try:
                    fresh = conn.execute("SELECT * FROM device_download_jobs WHERE id = ?", (job_id,)).fetchone()
                finally:
                    conn.close()
                try:
                    # 票据明文只在内存中存活；库内只保留 ticket_hash
                    ticket_value = ticket_plain
                    if not ticket_value:
                        raise ApiError(409, "TSB_DOWNLOAD_TICKET_MISSING", "下载票据已失效，请重新发起下载")
                    nsp_url = f"{self.settings.public_base_url.rstrip('/')}/api/device-downloads/{ticket_value}"
                    task = self.dispatch(
                        device_id=device_id,
                        action="install",
                        title_id=str(fresh["title_id"] or ""),
                        title=str(fresh["title"] or ""),
                        nsp_url=nsp_url,
                        params={"path": _job_push_path(int(job_id))},
                    )
                except ApiError as exc:
                    if ticket_plain:
                        conn = self._connect()
                        try:
                            conn.execute(
                                "DELETE FROM device_download_tickets WHERE ticket_hash = ?",
                                (_hash_token(ticket_plain),),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                    self._set_job_failed(job_id, exc.message)
                    stats["failed"] += 1
                    continue
                conn = self._connect()
                try:
                    conn.execute(
                        "UPDATE device_download_jobs SET state = 'dispatched', device_task_id = ?, updated_at = ? WHERE id = ?",
                        (int(task["id"]), _now(), job_id),
                    )
                    # 票据绑定到具体设备任务：回填 ticket.device_task_id，供跨任务/跨设备校验
                    conn.execute(
                        "UPDATE device_download_tickets SET device_task_id = ? WHERE ticket_hash = ?",
                        (int(task["id"]), str(fresh["ticket_hash"] or "")),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self._record_job_stage_event(
                    job_id, "dispatch", "enter", meta={"task_id": int(task["id"])}
                )
                stats["dispatched"] += 1
        return stats

    def redact_legacy_terminal_tasks(self) -> int:
        """一次性回刷：把已终态任务行里遗留的明文下载票据 URL / 命令脱敏。

        只扫 `state ∈ done/failed`；在途任务明文按生命周期由主链路撤销脱敏。
        幂等：已脱敏行不再变化。返回被改动的任务行数。
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, nsp_url, command FROM device_tasks WHERE state IN ('done', 'failed')"
            ).fetchall()
            changed = 0
            for row in rows:
                old_nsp = str(row["nsp_url"] or "")
                old_cmd = str(row["command"] or "")
                new_nsp, new_cmd = _redact_terminal_fields(old_nsp, old_cmd)
                if new_nsp != old_nsp or new_cmd != old_cmd:
                    conn.execute(
                        "UPDATE device_tasks SET nsp_url = ?, command = ? WHERE id = ?",
                        (new_nsp, new_cmd, int(row["id"])),
                    )
                    changed += 1
            conn.commit()
            return changed
        finally:
            conn.close()

    def _redact_task_download_tokens(self, conn, task_pk: int) -> None:
        row = conn.execute("SELECT nsp_url, command FROM device_tasks WHERE id = ?", (task_pk,)).fetchone()
        if row is None:
            return
        nsp_url = _redact_download_tokens(str(row["nsp_url"] or ""))
        command = _redact_download_tokens(str(row["command"] or ""))
        if nsp_url != str(row["nsp_url"] or "") or command != str(row["command"] or ""):
            conn.execute(
                "UPDATE device_tasks SET nsp_url = ?, command = ? WHERE id = ?", (nsp_url, command, task_pk)
            )

    def _reissue_download_ticket(
        self, conn, job: Mapping[str, Any], task_row: Mapping[str, Any], now: int
    ) -> bool:
        """为重试回到 dispatched 的安装任务重新签发下载票据，并回填任务 nsp_url + command。

        旧票据已在终态撤销、任务行 URL/命令已脱敏；平台上的产物/NSP 文件仍在，按原文件重签。
        调用方负责提交事务；返回是否成功（失败时由调用方处置 job 状态）。
        """
        product_path = str(job["product_path"] or "")
        root = self.settings.data_root.resolve()
        rel_path = ""
        if product_path:
            candidate = (root / product_path).resolve()
            if root in candidate.parents and candidate.is_file():
                rel_path = candidate.relative_to(root).as_posix()
        if not rel_path:
            try:
                _abs_path, rel_path, _fmt = self._find_source_file(int(job["torrent_task_id"]))
            except ApiError:
                return False
        ticket_plain = secrets.token_urlsafe(24)
        ticket_hash = _hash_token(ticket_plain)
        size = (self.settings.data_root / rel_path).stat().st_size
        file_name = Path(rel_path).name
        conn.execute(
            "INSERT INTO device_download_tickets"
            " (ticket_hash, device_id, device_task_id, file_path, file_name, size, expires_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ticket_hash, str(job["device_id"]), int(job["device_task_id"]), rel_path, file_name, size,
             now + _DOWNLOAD_TICKET_TTL_SEC, now),
        )
        conn.execute(
            "UPDATE device_download_jobs SET state = 'dispatched', error = '', ticket_hash = ?,"
            " file_name = ?, updated_at = ? WHERE id = ?",
            (ticket_hash, file_name, now, int(job["id"])),
        )
        nsp_url = f"{self.settings.public_base_url.rstrip('/')}/api/device-downloads/{ticket_plain}"
        try:
            raw_params = task_row["params"]
        except (KeyError, IndexError):
            raw_params = "{}"
        try:
            params = json.loads(raw_params) if raw_params else {}
            if not isinstance(params, Mapping):
                params = {}
        except (ValueError, TypeError):
            params = {}
        command, _norm = _build_device_command(
            "install", str(task_row["title_id"] or ""), nsp_url, params
        )
        conn.execute(
            "UPDATE device_tasks SET nsp_url = ?, command = ? WHERE id = ?",
            (nsp_url, command, int(job["device_task_id"])),
        )
        return True

    def _revoke_task_ticket(self, conn, task_pk: int) -> None:
        """终态撤销：删除关联下载票据哈希、清空 job 内哈希引用，并脱敏任务行明文 URL/命令。

        调用方负责提交事务。幂等：票据已撤销时只做脱敏。
        """
        job_row = conn.execute(
            "SELECT ticket_hash FROM device_download_jobs WHERE device_task_id = ?", (task_pk,)
        ).fetchone()
        if job_row is not None and str(job_row["ticket_hash"] or ""):
            ticket_hash = str(job_row["ticket_hash"])
            conn.execute(
                "DELETE FROM device_download_tickets WHERE ticket_hash = ?", (ticket_hash,)
            )
            conn.execute(
                "UPDATE device_download_jobs SET ticket_hash = '' WHERE device_task_id = ?", (task_pk,)
            )
        self._redact_task_download_tokens(conn, task_pk)

    def _record_install_terminal_event(self, job_id: int, task_state: str, task_row: Any) -> None:
        """回填派发/安装终态事件（sync 兜底轮询路径；report_task 已写过时去重）。"""
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT COUNT(*) AS c FROM device_job_stage_events"
                " WHERE job_id = ? AND stage = 'install' AND event IN ('finish', 'fail')",
                (job_id,),
            ).fetchone()["c"]
            if existing:
                return
            self._record_job_stage_event(
                job_id, "dispatch", "finish", conn=conn, meta={"task_state": task_state}
            )
            self._record_job_stage_event(
                job_id, "install", "finish" if task_state == "done" else "fail",
                conn=conn,
                meta={
                    "result_code": int(task_row["result_code"] or 0),
                    "retries": int(task_row["retries"] or 0),
                },
            )
            conn.commit()
        finally:
            conn.close()

    def _set_job_failed(self, job_id: int, error: str) -> None:
        conn = self._connect()
        try:
            prior = conn.execute(
                "SELECT state, convert_state, device_task_id FROM device_download_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            conn.execute(
                "UPDATE device_download_jobs SET state = 'failed', error = ?, convert_started_at = NULL,"
                " updated_at = ? WHERE id = ?",
                (error[:_MAX_TEXT], _now(), job_id),
            )
            conn.commit()
        finally:
            conn.close()
        # 按失败前所在阶段落 fail 事件；无法定位阶段时记 download（兜底，不编造细分阶段）。
        stage = "download"
        if prior is not None:
            prior_state = str(prior["state"] or "")
            if prior_state == "converting" or str(prior["convert_state"] or "") == "convert_failed":
                stage = "convert"
            elif prior_state == "dispatching":
                stage = "dispatch"
            elif prior_state == "dispatched" or prior["device_task_id"]:
                stage = "install"
        self._record_job_stage_event(job_id, stage, "fail", meta={"error": error[:_MAX_TEXT]})

    def ticket_file(self, ticket: str) -> tuple[Path, str, int]:
        if not _TICKET_PATTERN.fullmatch(ticket or ""):
            raise ApiError(404, "TSB_DOWNLOAD_TICKET_NOT_FOUND", "下载链接无效")
        ticket_hash = _hash_token(ticket)
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM device_download_tickets WHERE ticket_hash = ?", (ticket_hash,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DOWNLOAD_TICKET_NOT_FOUND", "下载链接无效")
            if int(row["expires_at"]) < _now():
                conn.execute("DELETE FROM device_download_tickets WHERE ticket_hash = ?", (ticket_hash,))
                conn.commit()
                raise ApiError(410, "TSB_DOWNLOAD_TICKET_EXPIRED", "下载链接已过期")
            # 绑定校验：票据只对对应设备 + 对应任务有效；跨设备/跨任务一律拒绝。
            bound_task = row["device_task_id"]
            if bound_task:
                task_row = conn.execute(
                    "SELECT device_id, state FROM device_tasks WHERE id = ?", (bound_task,)
                ).fetchone()
                if task_row is None or str(task_row["device_id"]) != str(row["device_id"]):
                    raise ApiError(403, "TSB_DOWNLOAD_TICKET_FORBIDDEN", "下载链接与设备/任务不匹配")
                if str(task_row["state"]) in ("done", "failed"):
                    conn.execute("DELETE FROM device_download_tickets WHERE ticket_hash = ?", (ticket_hash,))
                    conn.commit()
                    raise ApiError(410, "TSB_DOWNLOAD_TICKET_EXPIRED", "下载链接已过期或已撤销")
            root = self.settings.data_root.resolve()
            path = (root / str(row["file_path"])).resolve()
            if root not in path.parents or not path.is_file():
                raise ApiError(404, "TSB_DOWNLOAD_TICKET_NOT_FOUND", "文件不存在")
            return path, str(row["file_name"] or path.name), int(row["size"] or path.stat().st_size)
        finally:
            conn.close()

    # —— D1 文件传输票据 ——

    def _transfer_dir(self, transfer_id: int) -> Path:
        return self.settings.state_dir / "transfers" / f"{transfer_id:010d}"

    def _transfer_temp(self, transfer_id: int, file_name: str) -> Path:
        return self._transfer_dir(transfer_id) / f"{file_name}.tsbtmp"

    def _transfer_final(self, transfer_id: int, file_name: str) -> Path:
        return self._transfer_dir(transfer_id) / file_name

    def _transfer_row(self, conn, transfer_id: int, device_id: str | None = None) -> Any:
        if device_id is None:
            row = conn.execute("SELECT * FROM device_transfers WHERE id = ?", (transfer_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM device_transfers WHERE id = ? AND device_id = ?",
                (transfer_id, device_id),
            ).fetchone()
        if row is None:
            raise ApiError(404, "TSB_TRANSFER_NOT_FOUND", "传输任务不存在或不属于该设备")
        return row

    def _transfer_view(self, row: Mapping[str, Any], ticket_plain: str = "") -> dict[str, Any]:
        expired = int(row["expires_at"]) < _now()
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "direction": row["direction"],
            "device_path": row["device_path"],
            "file_name": row["file_name"],
            "size": int(row["size"] or 0),
            "progress": int(row["progress"] or 0),
            "sha256": str(row["sha256"] or ""),
            "state": row["state"],
            "error": str(row["error"] or ""),
            "expired": expired,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
            "ticket": ticket_plain,
        }

    def create_transfer(
        self,
        device_id: str,
        direction: str,
        device_path: str,
        file_name: str = "",
        confirmed: Any = False,
        created_by: str = "",
    ) -> dict[str, Any]:
        device_id = _clean_text(device_id, 64, "device_id")
        direction = str(direction or "").strip()
        if direction not in _TRANSFER_DIRECTIONS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"direction 须为 {'/'.join(_TRANSFER_DIRECTIONS)}")
        path = _safe_device_path(device_path, "device_path")
        if _is_protected_path(path) and not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "目标路径受保护，须二次确认（confirmed=true）")
        if not file_name:
            file_name = path.rstrip("/").split("/")[-1]
        file_name = _safe_transfer_name(file_name)
        conn = self._connect()
        try:
            row = self._get_row(conn, device_id)
            if row["sd_mounted"] == 0:
                raise ApiError(
                    409,
                    "TSB_DEVICE_SD_UNAVAILABLE",
                    "该设备 SD 卡未挂载（sd=0），无法发起上传/下载传输",
                )
            ticket = "tsbt_" + secrets.token_urlsafe(32)
            now = _now()
            cur = conn.execute(
                "INSERT INTO device_transfers"
                " (device_id, direction, ticket_hash, device_path, file_name, size, progress,"
                " sha256, state, error, created_by, staged_path, created_at, updated_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, 0, 0, '', 'queued', '', ?, ?, ?, ?, ?)",
                (
                    device_id,
                    direction,
                    _hash_token(ticket),
                    path,
                    file_name,
                    created_by,
                    "",
                    now,
                    now,
                    now + _TRANSFER_TTL_SEC,
                ),
            )
            conn.commit()
            row = self._transfer_row(conn, int(cur.lastrowid), device_id)
            return {"transfer": self._transfer_view(row, ticket_plain=ticket)}
        finally:
            conn.close()

    def list_transfers(self, device_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if device_id:
                rows = conn.execute(
                    "SELECT * FROM device_transfers WHERE device_id = ? ORDER BY id DESC LIMIT 100",
                    (device_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM device_transfers ORDER BY id DESC LIMIT 100"
                ).fetchall()
        finally:
            conn.close()
        return [self._transfer_view(r) for r in rows]

    def cancel_transfer(self, transfer_id: int, device_id: str, confirmed: Any = False) -> dict[str, Any]:
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "取消传输须二次确认（confirmed=true）")
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["state"] in _TRANSFER_TERMINAL:
                return {"transfer": self._transfer_view(row)}
            temp = self._transfer_temp(transfer_id, str(row["file_name"] or ""))
            final = self._transfer_final(transfer_id, str(row["file_name"] or ""))
            for stale in (temp, final):
                try:
                    if stale.is_file():
                        stale.unlink()
                except OSError:
                    pass
            now = _now()
            conn.execute(
                "UPDATE device_transfers SET state = 'canceled', ticket_hash = '', error = '已取消', updated_at = ? WHERE id = ?",
                (now, transfer_id),
            )
            conn.commit()
            row = self._transfer_row(conn, transfer_id, device_id)
            return {"transfer": self._transfer_view(row)}
        finally:
            conn.close()

    def clear_finished_transfers(self, device_id: str, confirmed: Any = False) -> dict[str, Any]:
        """清空该设备已结束（done/failed/canceled）的传输记录及暂存文件；进行中的任务保留。"""
        if not bool(confirmed):
            raise ApiError(400, "TSB_CONFIRM_REQUIRED", "清空已结束传输须二次确认（confirmed=true）")
        device_id = _clean_text(device_id, 64, "device_id")
        conn = self._connect()
        try:
            self._get_row(conn, device_id)
            rows = conn.execute(
                "SELECT id FROM device_transfers"
                " WHERE device_id = ? AND state IN ('done', 'failed', 'canceled')",
                (device_id,),
            ).fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"DELETE FROM device_transfers WHERE device_id = ? AND id IN ({placeholders})",
                    (device_id, *ids),
                )
                conn.commit()
        finally:
            conn.close()
        removed_dirs = 0
        for transfer_id in ids:
            target = self._transfer_dir(transfer_id)
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                removed_dirs += 1
        return {"cleared": len(ids), "removed_dirs": removed_dirs}

    def device_pending_transfers(self, device_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM device_transfers"
                " WHERE device_id = ? AND state NOT IN ('done', 'failed', 'canceled')"
                " ORDER BY id ASC",
                (device_id,),
            ).fetchall()
        finally:
            conn.close()
        now = _now()
        out: list[dict[str, Any]] = []
        for row in rows:
            if int(row["expires_at"]) < now:
                continue
            # 平台→设备：暂存文件尚未就绪前不下发设备；设备→平台：等待设备读取上传。
            if row["direction"] == "download" and not str(row["staged_path"]):
                continue
            out.append(self._transfer_view(row))
        return out

    # 传输秒级轻量快照最小间隔（秒）：同一条传输 2s 内的进度更新只落一个点，避免分片洪泛。
    _TRANSFER_SAMPLE_MIN_SEC = 2

    def _record_transfer_sample(
        self, conn: sqlite3.Connection, transfer_id: int, bytes_done: int
    ) -> None:
        """落一条传输进度快照点；间隔内重复调用跳过。调用方负责提交事务。"""
        now = _now()
        last = conn.execute(
            "SELECT captured_at FROM device_transfer_samples WHERE transfer_id = ?"
            " ORDER BY captured_at DESC LIMIT 1",
            (transfer_id,),
        ).fetchone()
        if last is not None and now - int(last["captured_at"]) < self._TRANSFER_SAMPLE_MIN_SEC:
            return
        conn.execute(
            "INSERT INTO device_transfer_samples (transfer_id, captured_at, bytes) VALUES (?, ?, ?)",
            (transfer_id, now, int(bytes_done)),
        )

    def _rollup_storage_snapshots(self, conn: sqlite3.Connection, now: int) -> int:
        """把超过保留期的原始存储快照按天聚合进 device_storage_daily，随后清理原始点。

        口径：日聚合保留 min/avg/max 剩余空间；多次巡检叠加时极值取并集、均值按样本量加权；
        缺采样点不插值。返回本轮被聚合的原始点数。
        """
        cutoff = now - _STORAGE_SNAPSHOT_RETENTION_SEC
        old = conn.execute(
            "SELECT device_id, captured_at, sd_free, sd_total FROM device_storage_snapshots"
            " WHERE captured_at < ?",
            (cutoff,),
        ).fetchall()
        if not old:
            return 0
        groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
        for row in old:
            day = time.strftime("%Y-%m-%d", time.gmtime(int(row["captured_at"])))
            groups.setdefault((str(row["device_id"]), day), []).append(row)
        for (device_id, day), rows in groups.items():
            frees = [int(r["sd_free"]) for r in rows if r["sd_free"] is not None]
            totals = [int(r["sd_total"]) for r in rows if r["sd_total"] is not None]
            free_min = min(frees) if frees else None
            free_max = max(frees) if frees else None
            free_avg = round(sum(frees) / len(frees)) if frees else None
            sd_total = totals[-1] if totals else None
            existing = conn.execute(
                "SELECT free_min, free_avg, free_max, sd_total, point_count FROM device_storage_daily"
                " WHERE device_id = ? AND day = ?",
                (device_id, day),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO device_storage_daily"
                    " (device_id, day, free_min, free_avg, free_max, sd_total, point_count, aggregated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (device_id, day, free_min, free_avg, free_max, sd_total, len(rows), now),
                )
            else:
                prev_n = int(existing["point_count"] or 0)
                cur_n = len(rows)
                merged_avg: int | None
                if prev_n and free_avg is not None:
                    merged_avg = round(
                        (int(existing["free_avg"]) * prev_n + free_avg * cur_n) / (prev_n + cur_n)
                    )
                else:
                    merged_avg = free_avg
                mins = [x for x in (existing["free_min"], free_min) if x is not None]
                maxs = [x for x in (existing["free_max"], free_max) if x is not None]
                conn.execute(
                    "UPDATE device_storage_daily SET free_min = ?, free_avg = ?, free_max = ?,"
                    " sd_total = ?, point_count = ?, aggregated_at = ? WHERE device_id = ? AND day = ?",
                    (
                        min(mins) if mins else None,
                        merged_avg,
                        max(maxs) if maxs else None,
                        sd_total if sd_total is not None else existing["sd_total"],
                        prev_n + cur_n,
                        now,
                        device_id,
                        day,
                    ),
                )
        conn.execute("DELETE FROM device_storage_snapshots WHERE captured_at < ?", (cutoff,))
        return len(old)

    def append_transfer_chunk(self, transfer_id: int, device_id: str, offset: int, body: bytes) -> dict[str, Any]:
        if offset < 0:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数")
        if len(body) > _TRANSFER_CHUNK_MAX:
            raise ApiError(413, "TSB_TRANSFER_CHUNK_TOO_LARGE", "单个分片不能超过 16 MiB")
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["state"] in _TRANSFER_TERMINAL:
                raise ApiError(409, "TSB_TRANSFER_NOT_ACTIVE", "传输已结束，不能再写入分片")
            if row["direction"] != "upload":
                raise ApiError(400, "TSB_INVALID_REQUEST", "该方向不接受分片上传")
            if int(row["expires_at"]) < _now():
                raise ApiError(410, "TSB_TRANSFER_EXPIRED", "传输票据已过期")
            name = str(row["file_name"] or "")
            temp = self._transfer_temp(transfer_id, name)
            temp.parent.mkdir(parents=True, exist_ok=True)
            current = temp.stat().st_size if temp.is_file() else 0
            if offset != current:
                raise ApiError(
                    409,
                    "TSB_TRANSFER_OFFSET",
                    f"分片偏移不连续（期望 {current}，收到 {offset}）",
                    extra={"progress": current},
                )
            if current + len(body) > _TRANSFER_MAX_SIZE:
                raise ApiError(413, "TSB_TRANSFER_TOO_LARGE", "传输文件超过 512 MiB 上限")
            with temp.open("ab") as handle:
                handle.write(body)
            progress = current + len(body)
            state = "uploading"
            conn.execute(
                "UPDATE device_transfers SET progress = ?, state = ?, updated_at = ? WHERE id = ?",
                (progress, state, _now(), transfer_id),
            )
            self._record_transfer_sample(conn, transfer_id, progress)
            conn.commit()
            row = self._transfer_row(conn, transfer_id, device_id)
            return {"transfer": self._transfer_view(row)}
        finally:
            conn.close()

    def report_transfer(
        self,
        transfer_id: int,
        device_id: str,
        state: str,
        progress: int = 0,
        size: int = 0,
        sha256: str = "",
        result_msg: str = "",
    ) -> dict[str, Any]:
        state = str(state or "").strip()
        if state not in _TRANSFER_STATES:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"state 须为 {'/'.join(_TRANSFER_STATES)}")
        if not isinstance(progress, int) or progress < 0:
            raise ApiError(400, "TSB_INVALID_REQUEST", "progress 须为非负整数")
        if not isinstance(size, int) or size < 0:
            raise ApiError(400, "TSB_INVALID_REQUEST", "size 须为非负整数")
        sha256 = str(sha256 or "").strip()
        if sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise ApiError(400, "TSB_INVALID_REQUEST", "sha256 须为 64 位十六进制")
        result_msg = str(result_msg or "").strip()[:_MAX_RESULT_MSG]
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["state"] in _TRANSFER_TERMINAL:
                return {"transfer": self._transfer_view(row)}
            if int(row["expires_at"]) < _now():
                raise ApiError(410, "TSB_TRANSFER_EXPIRED", "传输票据已过期")
            name = str(row["file_name"] or "")
            error = ""
            final_state = state
            if state == "done":
                if row["direction"] == "upload":
                    temp = self._transfer_temp(transfer_id, name)
                    final = self._transfer_final(transfer_id, name)
                    if not temp.is_file():
                        final_state = "failed"
                        error = "上传分片缺失"
                    else:
                        digest = hashlib.sha256(temp.read_bytes()).hexdigest()
                        actual_size = temp.stat().st_size
                        expected_size = size or actual_size
                        if actual_size != expected_size:
                            final_state = "failed"
                            error = f"大小不一致（平台 {actual_size}，设备上报 {expected_size}）"
                        elif sha256 and not hmac.compare_digest(digest, sha256.lower()):
                            final_state = "failed"
                            error = "SHA-256 校验不一致"
                        else:
                            temp.replace(final)
                            sha256 = digest
                            size = actual_size
                            conn.execute(
                                "UPDATE device_transfers SET staged_path = ?, progress = ?, size = ?,"
                                " sha256 = ? WHERE id = ?",
                                (str(final.relative_to(self.settings.state_dir)), progress, size, sha256, transfer_id),
                            )
                else:
                    # 平台→设备：设备在本地校验大小/哈希后回写；平台记录上报值。
                    # 设备未上报 sha256 时，保留暂存阶段已落库的摘要（complete_download_stage
                    # 计算落库）；暂存记录也缺失时尝试从暂存文件重算；都不可得则留空。
                    final_sha = (
                        sha256 or str(row["sha256"] or "") or self._recompute_staged_digest(row)
                    )
                    conn.execute(
                        "UPDATE device_transfers SET progress = ?, size = ?, sha256 = ? WHERE id = ?",
                        (progress, size, final_sha, transfer_id),
                    )
            else:
                conn.execute(
                    "UPDATE device_transfers SET progress = ?, error = ? WHERE id = ?",
                    (progress, result_msg, transfer_id),
                )
            now = _now()
            terminal = final_state in _TRANSFER_TERMINAL
            # 终态（done/failed/canceled）立即撤销传输票据哈希；在途票据不再有效
            conn.execute(
                "UPDATE device_transfers SET state = ?, error = ?, ticket_hash = CASE WHEN ? THEN '' ELSE ticket_hash END,"
                " updated_at = ? WHERE id = ?",
                (final_state, error or result_msg, terminal, now, transfer_id),
            )
            if not terminal:
                self._record_transfer_sample(conn, transfer_id, progress)
            conn.commit()
            row = self._transfer_row(conn, transfer_id, device_id)
            view = self._transfer_view(row)
            snapshot: dict[str, Any] = {
                "direction": str(row["direction"]),
                "file_name": name,
                "size": int(row["size"] or 0),
                "sha256": str(row["sha256"] or ""),
                "error": str(row["error"] or ""),
            }
        finally:
            conn.close()
        if final_state in ("done", "failed") and self.notifier is not None:
            event_type = "transfer_done" if final_state == "done" else "transfer_failed"
            level = "info" if final_state == "done" else "warning"
            action_label = "上传" if snapshot["direction"] == "upload" else "下载"
            message = f"文件传输{('完成' if final_state == 'done' else '失败')}：{snapshot['file_name'] or transfer_id}（{action_label}）"
            if final_state == "failed" and snapshot["error"]:
                message += f"：{snapshot['error'][:200]}"
            self.notifier.notify(
                device_id=device_id,
                event_type=event_type,
                level=level,
                message=message,
                detail={"transfer_id": transfer_id, **snapshot},
                dedup_key=f"transfer:{transfer_id}:{final_state}",
            )
        return {"transfer": view}

    def _recompute_staged_digest(self, row: Mapping[str, Any]) -> str:
        """从暂存文件重算 SHA-256；文件不存在或读取失败返回空串（不阻塞传输回写）。"""
        try:
            path = self._resolve_staged(row)
            return hashlib.sha256(path.read_bytes()).hexdigest()
        except (ApiError, OSError, ValueError):
            return ""

    def _resolve_staged(self, row: Mapping[str, Any]) -> Path:
        rel = str(row["staged_path"] or "")
        if rel:
            candidate = (self.settings.state_dir / rel).resolve()
            base = self.settings.state_dir.resolve()
            if base in candidate.parents and candidate.is_file():
                return candidate
        # 兼容：暂存记录缺失时按 final 路径回退查找
        final = self._transfer_final(int(row["id"]), str(row["file_name"] or ""))
        if final.is_file():
            return final
        raise ApiError(404, "TSB_TRANSFER_FILE_NOT_FOUND", "传输文件不存在或尚未就绪")

    def transfer_staged_file(self, transfer_id: int, device_id: str) -> tuple[Path, str, int]:
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["direction"] != "download":
                raise ApiError(400, "TSB_INVALID_REQUEST", "该传输不提供平台文件下载")
            if row["state"] in _TRANSFER_TERMINAL:
                raise ApiError(409, "TSB_TRANSFER_NOT_ACTIVE", "传输已结束")
            if int(row["expires_at"]) < _now():
                raise ApiError(410, "TSB_TRANSFER_EXPIRED", "传输票据已过期")
            path = self._resolve_staged(row)
            return path, str(row["file_name"] or path.name), path.stat().st_size
        finally:
            conn.close()

    def transfer_uploaded_file(self, transfer_id: int, device_id: str) -> tuple[Path, str, int]:
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["direction"] != "upload":
                raise ApiError(400, "TSB_INVALID_REQUEST", "该传输不提供已上传文件下载")
            if row["state"] != "done":
                raise ApiError(409, "TSB_TRANSFER_NOT_READY", "传输尚未完成")
            path = self._resolve_staged(row)
            return path, str(row["file_name"] or path.name), path.stat().st_size
        finally:
            conn.close()

    def stage_download_file(self, transfer_id: int, device_id: str, offset: int, body: bytes) -> dict[str, Any]:
        """admin 为平台→设备传输写入暂存分片（与设备上传分片同口径的续传追加）。"""
        if offset < 0:
            raise ApiError(400, "TSB_INVALID_REQUEST", "offset 须为非负整数")
        if len(body) > _TRANSFER_CHUNK_MAX:
            raise ApiError(413, "TSB_TRANSFER_CHUNK_TOO_LARGE", "单个分片不能超过 16 MiB")
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["direction"] != "download":
                raise ApiError(400, "TSB_INVALID_REQUEST", "该方向不接受暂存分片")
            if row["state"] in _TRANSFER_TERMINAL:
                raise ApiError(409, "TSB_TRANSFER_NOT_ACTIVE", "传输已结束")
            name = str(row["file_name"] or "")
            temp = self._transfer_temp(transfer_id, name)
            temp.parent.mkdir(parents=True, exist_ok=True)
            current = temp.stat().st_size if temp.is_file() else 0
            if offset != current:
                raise ApiError(
                    409,
                    "TSB_TRANSFER_OFFSET",
                    f"分片偏移不连续（期望 {current}，收到 {offset}）",
                    extra={"progress": current},
                )
            if current + len(body) > _TRANSFER_MAX_SIZE:
                raise ApiError(413, "TSB_TRANSFER_TOO_LARGE", "传输文件超过 512 MiB 上限")
            with temp.open("ab") as handle:
                handle.write(body)
            progress = current + len(body)
            now = _now()
            # 分片先写 .tsbtmp，由 complete 端点校验大小/哈希后原子落位，避免半成品被设备读到。
            conn.execute(
                "UPDATE device_transfers SET progress = ?, state = 'downloading', staged_path = '',"
                " updated_at = ? WHERE id = ?",
                (progress, now, transfer_id),
            )
            conn.commit()
            row = self._transfer_row(conn, transfer_id, device_id)
            return {"transfer": self._transfer_view(row)}
        finally:
            conn.close()

    def complete_download_stage(self, transfer_id: int, device_id: str) -> dict[str, Any]:
        """admin 暂存分片写满后校验大小/哈希并原子落位，设备待办随即可见。"""
        conn = self._connect()
        try:
            row = self._transfer_row(conn, transfer_id, device_id)
            if row["direction"] != "download":
                raise ApiError(400, "TSB_INVALID_REQUEST", "该传输不是平台→设备")
            if row["state"] in _TRANSFER_TERMINAL:
                return {"transfer": self._transfer_view(row)}
            name = str(row["file_name"] or "")
            temp = self._transfer_temp(transfer_id, name)
            final = self._transfer_final(transfer_id, name)
            if not temp.is_file():
                raise ApiError(409, "TSB_TRANSFER_STAGE_EMPTY", "暂存分片为空")
            digest = hashlib.sha256(temp.read_bytes()).hexdigest()
            size = temp.stat().st_size
            temp.replace(final)
            now = _now()
            conn.execute(
                "UPDATE device_transfers SET size = ?, progress = ?, sha256 = ?, staged_path = ?,"
                " state = 'queued', updated_at = ? WHERE id = ?",
                (size, size, digest, str(final.relative_to(self.settings.state_dir)), now, transfer_id),
            )
            conn.commit()
            row = self._transfer_row(conn, transfer_id, device_id)
            return {"transfer": self._transfer_view(row)}
        finally:
            conn.close()

    # —— 管理查询 ——

    def device_stats(self) -> dict[str, Any]:
        """设备在线率 / 离线原因分布 / 传输统计（只读；供管理面板展示）。

        口径：在线率按 `devices.status`（心跳上线 / 巡检置离线）；离线原因从
        `device_events` 的 `device_offline` 事件聚合（现有事件均为心跳超时，reason 留扩展位）；
        传输统计按 `device_transfers` 分组，含次数、字节数与平均耗时。
        """
        conn = self._connect()
        try:
            total = int(conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"])
            online = int(
                conn.execute("SELECT COUNT(*) AS c FROM devices WHERE status = 'online'").fetchone()["c"]
            )
            reason_rows = conn.execute(
                "SELECT detail, message FROM device_events WHERE event_type = 'device_offline'"
            ).fetchall()
            reasons: dict[str, int] = {}
            for row in reason_rows:
                reason = "unknown"
                try:
                    detail = json.loads(str(row["detail"] or "{}"))
                except (ValueError, TypeError):
                    detail = {}
                if isinstance(detail, dict) and detail.get("reason"):
                    reason = str(detail["reason"])
                elif "心跳超时" in str(row["message"] or ""):
                    reason = "heartbeat_timeout"
                reasons[reason] = reasons.get(reason, 0) + 1

            transfer_rows = conn.execute(
                "SELECT state, COUNT(*) AS c, COALESCE(SUM(size), 0) AS bytes,"
                " AVG(updated_at - created_at) AS avg_duration_sec"
                " FROM device_transfers GROUP BY state"
            ).fetchall()
            by_state: dict[str, dict[str, int]] = {}
            totals = {"count": 0, "bytes": 0}
            avg_weighted = 0.0
            for row in transfer_rows:
                state = str(row["state"])
                count = int(row["c"])
                size = int(row["bytes"])
                by_state[state] = {"count": count, "bytes": size}
                totals["count"] += count
                totals["bytes"] += size
                avg_weighted += float(row["avg_duration_sec"] or 0) * count
            avg_duration_sec = round(avg_weighted / totals["count"], 1) if totals["count"] else 0
            recent_rows = conn.execute(
                "SELECT id, device_id, direction, state, device_path, file_name, size, progress, sha256,"
                " staged_path, error, created_at, updated_at, expires_at"
                " FROM device_transfers ORDER BY id DESC LIMIT 20"
            ).fetchall()
            return {
                "devices": {
                    "total": total,
                    "online": online,
                    "offline": total - online,
                    "online_rate": round(online / total, 4) if total else 0.0,
                },
                "offline_reasons": reasons,
                "transfers": {
                    "by_state": by_state,
                    "total": totals,
                    "avg_duration_sec": avg_duration_sec,
                    "recent": [self._transfer_view(r) for r in recent_rows],
                },
            }
        finally:
            conn.close()

    def list_devices(self, allowed_ids: set[str] | None = None) -> list[dict[str, Any]]:
        now = _now()
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM devices ORDER BY id ASC").fetchall()
            active_rows = conn.execute(
                "SELECT DISTINCT device_id FROM device_tasks WHERE state IN ('downloading', 'installing')"
            ).fetchall()
            active = {str(item["device_id"]) for item in active_rows}
            items = [
                self._device_view(row, now=now, active_task=row["device_id"] in active)
                for row in rows
            ]
            if allowed_ids is not None:
                items = [item for item in items if item["device_id"] in allowed_ids]
            return items
        finally:
            conn.close()

    def device_tasks(self, device_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM device_tasks WHERE device_id = ? ORDER BY id DESC", (device_id,)
            ).fetchall()
            return [self._task_view(r) for r in rows]
        finally:
            conn.close()

    # —— G1：诊断包实时抓取设备 sys25.log 尾部（只读，内部使用） ——

    @staticmethod
    def _is_offline(row: Mapping[str, Any], now: int) -> bool:
        last = row["last_seen_at"]
        if last is None or int(last) == 0:
            return True
        return now - int(last) > _OFFLINE_AFTER_SEC

    def _wait_task_terminal(self, task_id: int, deadline: float, poll: float) -> Mapping[str, Any] | None:
        while time.monotonic() < deadline:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM device_tasks WHERE id = ?", (task_id,)).fetchone()
            finally:
                conn.close()
            if row is not None and row["state"] in _TERMINAL_STATES:
                return row
            time.sleep(poll)
        return None

    def _scrub_internal_tasks(self, task_ids: list[int]) -> None:
        """内部抓取任务落库的回包（可能含日志原文）在读取后覆盖为脱敏占位，平台库不留存敏感原文。"""
        if not task_ids:
            return
        conn = self._connect()
        try:
            for task_id in task_ids:
                conn.execute(
                    "UPDATE device_tasks SET result_msg = ? WHERE id = ?",
                    ("[internal diagnostic log fetch; redacted]", task_id),
                )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _reason_for_row(row: Mapping[str, Any]) -> str:
        msg = str(row["result_msg"] or "")
        if msg.startswith("[platform] invalid"):
            return "response_rejected"
        return "device_error" if str(row["state"]) == "failed" else "unavailable"

    def _insert_internal_task(
        self,
        device_id: str,
        action: str,
        params: dict[str, Any],
        title: str,
        internal: str = "diag_log_fetch",
    ) -> int:
        """插入内部只读抓取任务（不经过公开 dispatch 校验/确认链路）。

        ``detail.internal`` 标记供终态链路识别：内部任务不产生通知事件、不重试、不触发自动清理。
        """
        command, norm = _build_device_command(action, "", "", params)
        conn = self._connect()
        try:
            now = _now()
            fw_row = conn.execute(
                "SELECT firmware FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            device_firmware = str(fw_row["firmware"] or "") if fw_row is not None else ""
            cur = conn.execute(
                "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params,"
                " command, state, detail, created_at, updated_at, device_firmware)"
                " VALUES (?, ?, '', ?, '', ?, ?, 'dispatched', ?, ?, ?, ?)",
                (
                    device_id,
                    action,
                    title,
                    json.dumps(norm, ensure_ascii=False),
                    command,
                    json.dumps({"internal": internal}, ensure_ascii=False),
                    now,
                    now,
                    device_firmware,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def _attempt_log_fetch(
        self,
        device_id: str,
        *,
        max_bytes: int,
        max_lines: int,
        ls_budget_sec: float,
        total_deadline: float,
        poll_sec: float,
        known_size: int | None,
    ) -> tuple[dict[str, Any], list[int], int | None, dict[str, Any]]:
        """单轮只读 LS→GET 尝试；返回 ``(结果, 本轮内部任务 id, 解析到的文件大小, 本轮耗时明细)``。

        失败不抛异常；任务 id 交回外层统一脱敏覆盖（``_scrub_internal_tasks``）。
        ``known_size`` 非空时跳过 LS（上一轮已拿到文件大小），仅补跑 GET。
        本轮耗时明细 ``{ls_ms, get_ms, reason, available}`` 交回外层聚合逐轮明细与累计值。
        """
        task_ids: list[int] = []
        ls_ms = 0
        get_ms = 0

        def _attempt(reason: str | None, available: bool) -> dict[str, Any]:
            return {"ls_ms": ls_ms, "get_ms": get_ms, "reason": reason, "available": available}

        size: int
        if known_size is not None:
            size = known_size
        else:
            ls_started = time.monotonic()
            ls_id = self._insert_internal_task(
                device_id, "fs_list", {"path": _DIAG_LOG_DIR}, "诊断包日志目录读取"
            )
            task_ids.append(ls_id)
            ls_row = self._wait_task_terminal(ls_id, time.monotonic() + ls_budget_sec, poll_sec)
            ls_ms = int((time.monotonic() - ls_started) * 1000)
            if ls_row is None:
                reason = "timeout"
                return {"available": False, "reason": reason, "message": "目录列举任务超时，未读取日志。"}, task_ids, None, _attempt(reason, False)
            parsed_size = _parse_ls_entry_size(ls_row["result_msg"], "sys25.log")
            if parsed_size is None:
                reason = "file_not_found"
                return {"available": False, "reason": reason, "message": "设备未上报 sys25.log 条目。"}, task_ids, None, _attempt(reason, False)
            size = parsed_size

        remaining = total_deadline - time.monotonic()
        if remaining <= 0.2:
            reason = "timeout"
            return {"available": False, "reason": reason, "message": "剩余预算不足，未读取日志尾部。"}, task_ids, size, _attempt(reason, False)
        offset = max(0, size - max_bytes)
        get_id = self._insert_internal_task(
            device_id,
            "fs_read",
            {"path": _DIAG_LOG_PATH, "offset": offset, "want": max_bytes},
            "诊断包日志尾部读取",
        )
        task_ids.append(get_id)
        get_started = time.monotonic()
        get_row = self._wait_task_terminal(get_id, time.monotonic() + remaining, poll_sec)
        get_ms = int((time.monotonic() - get_started) * 1000)
        if get_row is None:
            reason = "timeout"
            return {"available": False, "reason": reason, "message": "日志读取任务超时。"}, task_ids, size, _attempt(reason, False)
        parsed = _parse_get_result(get_row["result_msg"], max_bytes=max_bytes, max_lines=max_lines)
        if parsed is None:
            reason = self._reason_for_row(get_row)
            return {"available": False, "reason": reason, "message": "设备回包不含日志内容。"}, task_ids, size, _attempt(reason, False)
        parsed["file_bytes"] = size
        parsed["truncated"] = size > max_bytes
        parsed["source"] = "device_real_time"
        return parsed, task_ids, size, _attempt(None, True)

    def read_device_log_tail(
        self,
        device_id: str,
        *,
        max_bytes: int = _LOG_FETCH_MAX_BYTES,
        max_lines: int = _LOG_FETCH_MAX_LINES,
        timeout_sec: float = _LOG_FETCH_TIMEOUT_SEC,
        ls_budget_sec: float | None = None,
        poll_sec: float = _LOG_FETCH_POLL_SEC,
        max_retries: int = _LOG_FETCH_MAX_RETRIES,
    ) -> dict[str, Any]:
        """经既有只读任务协议（v47 `LS`/`GET`）实时抓取设备 sys25.log 尾部。

        全程只读：不下发写命令、不写/删设备文件、不重启设备。任何失败都降级为
        ``available=False`` + 原因，不抛异常（诊断包分区独立降级，不阻塞整包）。
        内部任务回包在读取后即脱敏覆盖，平台库不留存日志原文。

        ``timeout_sec`` 为总预算；``ls_budget_sec`` 为 LS 阶段预算（默认按总预算的三分之一、
        且不超过默认快速 LS 上限）。异步链路较慢的 await_log / 后台刷新调用方传入放宽预算。
        H3：首轮可重试原因（超时 / 回包拒绝 / 设备错误 / 未上报条目）失败后，在**总预算内**
        自动补跑一轮（``max_retries``）；总预算不放大，两轮都失败仍如实降级 warning。
        结果透出逐轮明细 ``attempts:[{ls_ms,get_ms,reason,available}]``、轮数 ``attempt_count``
        与累计 ``ls_ms`` / ``get_ms``。
        """
        started = time.monotonic()
        total_timeout = float(timeout_sec)
        if ls_budget_sec is None:
            ls_budget_sec = min(_LOG_FETCH_LS_BUDGET_SEC, total_timeout, max(0.0, total_timeout / 3))
        try:
            row = self.get_device(device_id)
        except ApiError as exc:
            return {"available": False, "reason": "device_unavailable", "message": f"设备不可用：{exc}"}
        if self._is_offline(row, _now()):
            return {"available": False, "reason": "offline", "message": "设备离线（心跳超时），未发起读取。"}

        all_task_ids: list[int] = []
        last_result: dict[str, Any] | None = None
        known_size: int | None = None
        retries_used = 0
        attempts: list[dict[str, Any]] = []

        def _attach_timing(payload: dict[str, Any]) -> dict[str, Any]:
            payload["attempts"] = attempts
            payload["attempt_count"] = len(attempts)
            payload["ls_ms"] = sum(int(a.get("ls_ms") or 0) for a in attempts)
            payload["get_ms"] = sum(int(a.get("get_ms") or 0) for a in attempts)
            return payload

        for attempt in range(max_retries + 1):
            remaining = total_timeout - (time.monotonic() - started)
            if remaining <= 0.2:
                self._scrub_internal_tasks(all_task_ids)
                return _attach_timing(
                    {"available": False, "reason": "timeout", "message": "总预算耗尽，未读取日志尾部。"}
                )
            result, task_ids, size, attempt_record = self._attempt_log_fetch(
                device_id,
                max_bytes=max_bytes,
                max_lines=max_lines,
                ls_budget_sec=min(float(ls_budget_sec), remaining),
                total_deadline=started + total_timeout,
                poll_sec=poll_sec,
                known_size=known_size,
            )
            all_task_ids.extend(task_ids)
            attempts.append(attempt_record)
            if result.get("available"):
                self._scrub_internal_tasks(all_task_ids)
                result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
                result["retried"] = retries_used > 0
                return _attach_timing(result)
            last_result = result
            reason = str(result.get("reason") or "")
            if size is not None:
                known_size = size
            if reason not in _LOG_FETCH_RETRYABLE_REASONS or attempt >= max_retries:
                break
            # 清理本轮失败任务回包后再补跑；两轮均为只读 fs_list/fs_read，不重复下发写命令。
            self._scrub_internal_tasks(task_ids)
            retries_used += 1

        self._scrub_internal_tasks(all_task_ids)
        if last_result is None:
            last_result = {"available": False, "reason": "unavailable", "message": "未发起读取。"}
        last_result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        last_result["retried"] = retries_used > 0
        return _attach_timing(last_result)

    def refresh_diag_log_cache(self, device_id: str) -> dict[str, Any]:
        """后台线程入口：放宽预算跑只读 LS→GET 抓取，成功结果脱敏后写入进程内缓存。

        返回对外状态快照（不含未脱敏原文）。失败原因 / 消息仅落缓存状态，不进设备写任务。
        """
        result = self.read_device_log_tail(
            device_id,
            timeout_sec=_LOG_FETCH_AWAIT_TIMEOUT_SEC,
            ls_budget_sec=_LOG_FETCH_AWAIT_LS_BUDGET_SEC,
        )
        if result.get("available"):
            diag_log_cache.store_success(device_id, result)
        else:
            diag_log_cache.store_failure(
                device_id,
                str(result.get("reason") or "unavailable"),
                str(result.get("message") or ""),
                elapsed_ms=result.get("elapsed_ms"),
            )
        return diag_log_cache.status(device_id)

    def _latest_app_snapshot(self, conn: sqlite3.Connection, device_id: str) -> tuple[list[dict[str, Any]], Any]:
        """读取最近一次 `app_list` 任务回传并解析为快照条目。"""
        latest = conn.execute(
            "SELECT result_msg, updated_at FROM device_tasks"
            " WHERE device_id = ? AND action = 'app_list'"
            " ORDER BY id DESC LIMIT 1",
            (device_id,),
        ).fetchone()
        apps = _parse_app_list(str(latest["result_msg"] or "")) if latest else []
        return apps, latest["updated_at"] if latest else None

    def _assemble_apps(self, conn: sqlite3.Connection, apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """目录关联 + 来源/版本/更新与补丁标记；保持既有字段口径不变。"""
        installed_tids = {item["title_id"] for item in apps}
        task_index = _task_source_index(conn)
        bundle_index = _bundle_source_index(conn)
        enriched: list[dict[str, Any]] = []
        for app in apps:
            merged = dict(app)
            merged.update(_catalog_fields(conn, app["title_id"]))
            merged = app_library.enrich_item(
                merged,
                installed_tids=installed_tids,
                task_index=task_index,
                bundle_index=bundle_index,
            )
            enriched.append(merged)
        return enriched

    def device_apps(self, device_id: str) -> dict[str, Any]:
        """已安装应用列表按目录库关联：TitleID 命中返回名称/封面/版本/大小；未命中保留
        TitleID 并标记未收录，不伪造名称或封面。数据来源为最近一次 `app_list` 任务回传。"""
        device_id = _clean_text(device_id, 64, "device_id")
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在")
            apps, updated_at = self._latest_app_snapshot(conn, device_id)
            items = self._assemble_apps(conn, apps)
            return {
                "device_id": device_id,
                "updated_at": str(updated_at) if updated_at else None,
                "items": items,
            }
        finally:
            conn.close()

    def device_app_library(
        self,
        device_id: str,
        *,
        query: str = "",
        sort: str = "title_id",
        order: str = "asc",
        type_filter: str = "all",
        page: int = 1,
        page_size: int = 200,
    ) -> dict[str, Any]:
        """F2 应用库：在完整快照上做搜索 / 类型筛选 / 排序 / 分页，附加来源与版本标记。"""
        device_id = _clean_text(device_id, 64, "device_id")
        clean_sort = sort if sort in app_library.SORT_FIELDS else "title_id"
        clean_order = "desc" if order.lower() == "desc" else "asc"
        clean_type = type_filter if type_filter in app_library.TYPE_BY_FILTER else "all"
        try:
            page = max(1, int(page))
            page_size = max(1, min(int(page_size), app_library.MAX_PAGE_SIZE))
        except (TypeError, ValueError):
            raise ApiError(400, "TSB_INVALID_REQUEST", "page/page_size 须为整数") from None
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在")
            apps, updated_at = self._latest_app_snapshot(conn, device_id)
            items = self._assemble_apps(conn, apps)
            items = app_library.filter_items(items, query=query, type_filter=clean_type)
            total = len(items)
            items = app_library.sort_items(items, sort=clean_sort, order=clean_order)
            start = (page - 1) * page_size
            page_items = items[start : start + page_size]
            return app_library.library_payload(
                page_items,
                total=total,
                page=page,
                page_size=page_size,
                updated_at=str(updated_at) if updated_at else None,
                device_id=device_id,
            )
        finally:
            conn.close()

    def device_app_export(
        self,
        device_id: str,
        *,
        fmt: str = "json",
        query: str = "",
        type_filter: str = "all",
    ) -> tuple[bytes, str, str]:
        """F2 导出：按当前筛选产出全量 JSON / CSV；返回 (bytes, 文件名, MIME)。"""
        device_id = _clean_text(device_id, 64, "device_id")
        clean_type = type_filter if type_filter in app_library.TYPE_BY_FILTER else "all"
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if row is None:
                raise ApiError(404, "TSB_DEVICE_NOT_FOUND", "设备不存在")
            apps, updated_at = self._latest_app_snapshot(conn, device_id)
            items = self._assemble_apps(conn, apps)
            items = app_library.filter_items(items, query=query, type_filter=clean_type)
            items = app_library.sort_items(items, sort="title_id")
            updated_at_str = str(updated_at) if updated_at else None
            if fmt == "csv":
                body = app_library.serialize_csv(items)
                return body, f"tsb-apps-{device_id}.csv", "text/csv; charset=utf-8"
            body = app_library.serialize_json(items, device_id=device_id, updated_at=updated_at_str)
            return body, f"tsb-apps-{device_id}.json", "application/json; charset=utf-8"
        finally:
            conn.close()

    def device_activity(self, device_id: str, limit: int = 20) -> dict[str, Any]:
        """设备最近活动摘要（重要事件时间线，非原始任务流水账）。"""
        device_id = _clean_text(device_id, 64, "device_id")
        conn = self._connect()
        try:
            self._get_row(conn, device_id)
        finally:
            conn.close()
        if self.notifier is None:
            return {"items": [], "total": 0, "limit": limit}
        return self.notifier.list_activity(device_id, limit)

    # —— 设备端部署文件（device_assets_dir） ——

    def assets_dir(self) -> Path:
        return self.settings.resolved_device_assets_dir

    def list_assets(self) -> dict[str, Any]:
        base = self.assets_dir()
        manifest: dict[str, Any] = {}
        manifest_path = base / "manifest.json"
        if manifest_path.is_file():
            try:
                parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    manifest = parsed
            except (OSError, ValueError):
                manifest = {}
        versions: dict[str, str] = {}
        for item in manifest.get("assets") or []:
            if isinstance(item, dict) and item.get("name"):
                versions[str(item["name"])] = str(item.get("version") or "")
        items: list[dict[str, Any]] = []
        for name, label, mime in ASSET_SPECS:
            path = base / name
            if not path.is_file():
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            items.append(
                {
                    "file": name,
                    "label": label,
                    "mime": mime,
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "version": versions.get(name, ""),
                    "url": f"/api/device-assets/{name}",
                }
            )
        return {
            "available": any(item["file"] in ("tseed-sysmodule.nsp", "tseed-bridge.nro") for item in items),
            "items": items,
            "hint": "" if items else "平台未找到设备端部署文件：请把产物放到 device_assets_dir（TSB_DEVICE_ASSETS_DIR）",
        }

    def asset_file(self, name: str) -> tuple[Path, str, str]:
        if name not in _ASSET_BY_NAME:
            raise ApiError(404, "TSB_ASSET_NOT_FOUND", "部署文件不存在")
        base = self.assets_dir().resolve()
        path = (base / name).resolve()
        if path.parent != base or not path.is_file():
            raise ApiError(404, "TSB_ASSET_NOT_FOUND", "部署文件不存在")
        label, mime = _ASSET_BY_NAME[name]
        return path, label, mime

    def build_bundle(self, device_id: str) -> tuple[bytes, str]:
        """生成单设备部署包 ZIP（含专属 remote.conf），返回 (bytes, 文件名)。

        包内直接是 **SD 卡上的最终目录结构**（`atmosphere/...` + `switch/...`），
        用户解压后把两个文件夹整体拖到卡根目录即可完成安装，不用改名、不用新建空 flag、
        不用再跑安装脚本；空 flag 与 remote.conf 都由本方法写进包内。
        """
        conn = self._connect()
        try:
            row = self._get_row(conn, device_id)
            config_text = self._build_config(row, self._token_from_row(row))
            display_name = str(row["name"] or row["hostname"] or device_id)
        finally:
            conn.close()
        root = f"tsb-switch-{device_id}"
        base = self.assets_dir()
        sys_dir = f"atmosphere/contents/{_SD_SYS_ID}"
        files: list[tuple[str, bytes]] = []
        for name, dst in (
            ("tseed-sysmodule.nsp", f"{sys_dir}/exefs.nsp"),
            ("tseed-bridge.nro", "switch/tseed-bridge.nro"),
        ):
            path = base / name
            if not path.is_file():
                continue
            try:
                files.append((dst, path.read_bytes()))
            except OSError:
                continue
        files.append((f"{sys_dir}/flags/boot2.flag", b""))
        files.append(("switch/agent/awake.flag", b""))
        files.append(("switch/agent/remote.conf", config_text.encode("utf-8")))
        sums_lines = [f"{hashlib.sha256(data).hexdigest()}  {dst}" for dst, data in files]
        readme = (
            f"TorrentSeedBox Switch 接入包 — {display_name}\n"
            f"设备 ID：{device_id}\n\n"
            "怎么装（3 步，不用改名、不用找子目录）：\n"
            f"  1. 解压这个 zip，得到 {root}/ 目录，里面有 atmosphere 与 switch 两个文件夹；\n"
            "  2. 把这两个文件夹整个拖到 Switch SD 卡根目录（能看到 Nintendo 文件夹的那一层）；\n"
            "     卡上已有同名目录时会问你「是否合并/替换」：选「合并」（Windows 选「是」），\n"
            "     只覆盖同名文件，不会动卡上其它插件的目录；\n"
            "  3. 插回 SD 卡开机（已经在跑就重启一次），约 15 秒后回到平台「设备接入」页面，\n"
            "     设备会从「待接入」变成「已连接」。\n\n"
            "包里都是什么：\n"
            f"  {sys_dir}/exefs.nsp          后台服务（sysmodule 本体）\n"
            f"  {sys_dir}/flags/boot2.flag   0 字节空文件，开机自启开关\n"
            "  switch/tseed-bridge.nro      伴生程序（远程启动游戏；相册 hbmenu 里能看到图标）\n"
            "  switch/agent/awake.flag      历史兼容文件（spsm 空操作命令，无实际保活效果，见 sysmodule README）\n"
            "  switch/agent/remote.conf     本机专属配置（含 token）\n\n"
            "想卸载：删掉 atmosphere/contents/" + _SD_SYS_ID + "/ 与 switch/tseed-bridge.nro、switch/agent/ 即可。\n"
            "注意：remote.conf 内含本设备专属 token，请勿分享给他人。\n"
        )
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"{root}/安装说明.txt", readme.encode("utf-8"))
            for dst, data in files:
                archive.writestr(f"{root}/{dst}", data)
            archive.writestr(f"{root}/SHA256SUMS.txt", ("\n".join(sums_lines) + "\n").encode("utf-8"))
        return buffer.getvalue(), f"tsb-switch-{device_id}.zip"

    # —— 视图 ——

    def _device_view(
        self,
        row: Mapping[str, Any],
        *,
        now: int | None = None,
        active_task: bool = False,
    ) -> dict[str, Any]:
        current = _now() if now is None else now
        caps = [c for c in str(row["capabilities"] or "").split(",") if c]
        last_seen = row["last_seen_at"]
        if last_seen is None or int(last_seen) == 0:
            link_state = "pending"
        elif current - int(last_seen) <= DEVICE_ONLINE_TTL_SEC:
            link_state = "online"
        else:
            link_state = "offline"
        machine_state = str(row["machine_state"] or "unknown")
        if machine_state not in _MACHINE_STATES:
            machine_state = "unknown"
        if active_task and machine_state != "installing":
            machine_state = "installing"
        name = str(row["name"] or "")
        hostname = str(row["hostname"] or "")
        display_name = name or hostname or str(row["device_id"])
        return {
            "device_id": row["device_id"],
            "name": name,
            "display_name": display_name,
            "hostname": hostname,
            "firmware": row["firmware"],
            "capabilities": caps,
            "status": "online" if link_state == "online" else "offline",
            "link_state": link_state,
            "machine_state": machine_state,
            "foreground_title_id": str(row["foreground_title_id"] or ""),
            "foreground_title": str(row["foreground_title"] or ""),
            "battery": row["battery"],
            "charging": None if row["charging"] is None else bool(row["charging"]),
            "storage_free": row["storage_free"],
            "sd_mounted": None if row["sd_mounted"] is None else int(row["sd_mounted"]),
            "sd_free": row["sd_free"],
            "sd_total": row["sd_total"],
            "uptime_s": row["uptime_s"],
            "state_updated_at": row["state_updated_at"],
            "token_hint": str(row["token_hint"] or ""),
            "source": str(row["source"] or "self"),
            "has_config": bool(str(row["token_enc"] or "").strip()),
            "created_at": row["created_at"],
            "last_seen_at": last_seen,
        }

    def _task_view(self, row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            detail = json.loads(row["detail"]) if row["detail"] else {}
        except (ValueError, TypeError):
            detail = {}
        keys = set(row.keys())
        try:
            params = json.loads(row["params"]) if "params" in keys and row["params"] else {}
        except (ValueError, TypeError):
            params = {}
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "action": row["action"],
            "title_id": row["title_id"],
            "title": row["title"],
            "nsp_url": row["nsp_url"],
            "params": params,
            "command": row["command"] if "command" in keys else "",
            "state": row["state"],
            "result_code": row["result_code"],
            "result_msg": row["result_msg"],
            "detail": detail,
            "retries": int(row["retries"] or 0) if "retries" in keys else 0,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "reported_at": row["reported_at"],
        }