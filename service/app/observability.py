"""E4 设备可观测性聚合与告警规则（docs/17 §E4）。

职责：
- **只读聚合**：任务成功率/失败原因分布、下载 job 口径、传输速度（平均/峰值/按状态字节）、
  转换耗时与峰值内存口径、SD 存储趋势快照、离线/崩溃事件时间线。所有聚合只读，鉴权与
  admin/只读角色兼容；响应不返回票据、命令、URL 敏感参数或 token。
- **告警规则**：设备离线/心跳超时、崩溃事件、转换失败率/耗时异常、存储低于阈值、任务连续失败；
  阈值可配置、默认保守不刷屏；去重/限流/脱敏复用既有通知渠道（`NotificationService`）；
  无通知配置时仅落事件记录，不阻断指标 API。告警恢复/静默语义与状态持久化在 settings
  `device_alert.state`，结构与既有 `AlertService` 的 active/sent 口径对齐。

口径边界（不伪造数据）：
- 传输速度基于终态记录的字节/耗时估算，平台未做秒级时间序列采样，峰值为单条记录内的
  字节/耗时最大值，不是实时速率曲线。
- 转换峰值内存：当前转换器未持久化 RSS 历史，接口返回 `peak_memory_rss=null` 与
  `memory_sampling="none"`，不填伪造数值。
- 存储趋势来自 `device_storage_snapshots`（心跳快照 + 迁移回填）；回填点之前无历史序列。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Any, overload
from zoneinfo import ZoneInfo

from . import __version__
from .config import Settings
from .crash_reports import redact
from .db import MIGRATIONS_DIR, connect, read_setting, write_settings
from .retry_policy import classify_failure

# 事件时间线纳入的设备状态/崩溃类型。
_TIMELINE_EVENT_TYPES = (
    "device_online",
    "device_offline",
    "device_crash",
    "device_crash_parse_failed",
)

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 阈值配置键（与 settings.py EDITABLE_SETTINGS / db.default_settings 保持一致）。
_CFG_DEFAULTS: dict[str, Any] = {
    "alert.device_enabled": True,
    "alert.device_offline_after_sec": 90,
    "alert.device_storage_free_mb": 2048,
    "alert.device_convert_fail_rate": 0.5,
    "alert.device_min_samples": 3,
    "alert.device_convert_duration_sec": 1800,
    "alert.device_consecutive_failures": 3,
    "alert.device_cooldown_minutes": 30,
    "alert.device_silenced": [],
    # 离线通知与离线告警共用长冷却窗口（与 settings.notify.device_offline_cooldown_minutes 对齐）
    "notify.device_offline_cooldown_minutes": 360,
    # M1 设备通道健康（docs/17 §M M1）：阈值可调，默认只做分类与提示，不写死强告警。
    # 设计预算 = 长轮询 wait 18s + 空闲退避 cap 10s = 28s。
    "channel.gap_budget_sec": 28,
    "channel.suspect_gap_sec": 84,  # 3 × 设计预算
    "channel.sleep_gap_sec": 300,  # >5 分钟视为轮询暂停（休眠/idle）
    "channel.stale_last_seen_sec": 90,  # 心跳新鲜度边界（与 alert.device_offline_after_sec 默认一致）
    "channel.backlog_report_sec": 60,  # 拾取正常但回包中位超此值 → 积压
    "channel.min_samples": 3,
    "channel.alert_enabled": True,  # 仅站内/既有渠道；静默走 alert.device_silenced
    "channel.alert_cooldown_minutes": 360,
    # N1 设备时钟偏差（docs/17 §N）：offset = server now − device_now，带符号；
    # 默认 notice 5s / warn 120s（真机实测 +16s 只落 notice，不应告警），冷却默认 12h。
    "clock.notice_sec": 5,
    "clock.warn_sec": 120,
    "clock.alert_enabled": True,
    "clock.alert_cooldown_minutes": 720,
}

_MAX_REASON_LEN = 120
_MAX_REASON_TASKS = 20
_MAX_TIMELINE = 200
_MAX_SNAPSHOT_POINTS = 500

# J2 设备通道延迟可观测（docs/17 §J J2）：聚合窗口（分钟），默认 30、上限 1440。
_LATENCY_DEFAULT_WINDOW_MIN = 30
_LATENCY_WINDOW_MIN_RANGE = (1, 1440)

# Q2 通道健康趋势（channel_trend）：默认近 7 天，钳制 1–30 天；按 Asia/Shanghai 自然日切桶。
_TREND_DEFAULT_DAYS = 7
_TREND_DAYS_RANGE = (1, 30)
_TREND_TZ_NAME = "Asia/Shanghai"
_TREND_STATE_KEYS = ("ok", "sleeping", "suspect", "backlog")


def _now() -> int:
    return int(time.time())


@overload
def _clamp(value: int, lo: int, hi: int) -> int: ...


@overload
def _clamp(value: float, lo: float, hi: float) -> float: ...


def _clamp(value: int | float, lo: int | float, hi: int | float) -> int | float:
    return max(lo, min(hi, value))


def _reason_bucket(result_code: int, result_msg: str) -> tuple[str, str]:
    """失败分类桶 + 短原因（脱敏、截断）。返回 (bucket, short_reason)。"""
    retryable, reason = classify_failure(result_code, result_msg)
    if retryable:
        bucket = "retryable_transient"
    elif reason == "not_failed":
        bucket = "not_failed"
    else:
        bucket = "non_retryable"
    raw = str(result_msg or "").strip().splitlines()[0] if str(result_msg or "").strip() else ""
    short = redact(raw)[:_MAX_REASON_LEN] or bucket
    return bucket, short


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _percentile(values: list[float], q: float) -> float | None:
    """线性插值分位数（q ∈ [0,1]）；空列表返回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def _round_or_none(value: float | None, ndigits: int = 1) -> float | None:
    """round 包装：空样本（None）保持 None，有效零值照常舍入（0.0 不被当成缺失）。"""
    return None if value is None else round(value, ndigits)


def _row_value(row: Any, key: str) -> Any:
    """从 sqlite3.Row / dict 里取可选列：迁移前库或旧测试夹具没有该列时返回 None。"""
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return None


class ObservabilityService:
    """设备指标聚合 + 告警评估（只读为主；告警状态写入 settings）。"""

    def __init__(self, settings: Settings, notifier: Any | None = None) -> None:
        self.settings = settings
        self.notifier = notifier
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 配置读取 ——

    def _config(self, conn: sqlite3.Connection) -> dict[str, Any]:
        cfg: dict[str, Any] = {}
        for key, default in _CFG_DEFAULTS.items():
            raw = read_setting(conn, key)
            if raw is None:
                cfg[key] = default
            elif isinstance(default, bool):
                cfg[key] = bool(raw)
            elif isinstance(default, float):
                try:
                    cfg[key] = float(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
            elif isinstance(default, list):
                cfg[key] = [str(item).strip() for item in raw] if isinstance(raw, (list, tuple)) else []
            else:
                try:
                    cfg[key] = int(raw)
                except (TypeError, ValueError):
                    cfg[key] = default
        cfg["alert.device_offline_after_sec"] = _clamp(cfg["alert.device_offline_after_sec"], 30, 3600)
        cfg["alert.device_storage_free_mb"] = _clamp(cfg["alert.device_storage_free_mb"], 0, 10**6)
        cfg["alert.device_min_samples"] = _clamp(cfg["alert.device_min_samples"], 1, 100)
        cfg["alert.device_consecutive_failures"] = _clamp(cfg["alert.device_consecutive_failures"], 1, 50)
        cfg["alert.device_cooldown_minutes"] = _clamp(cfg["alert.device_cooldown_minutes"], 1, 1440)
        cfg["notify.device_offline_cooldown_minutes"] = _clamp(
            cfg["notify.device_offline_cooldown_minutes"], 30, 10080
        )
        cfg["alert.device_convert_fail_rate"] = _clamp(cfg["alert.device_convert_fail_rate"], 0.0, 1.0)
        cfg["alert.device_convert_duration_sec"] = _clamp(cfg["alert.device_convert_duration_sec"], 0, 86400)
        cfg["channel.gap_budget_sec"] = _clamp(cfg["channel.gap_budget_sec"], 5, 3600)
        cfg["channel.suspect_gap_sec"] = _clamp(cfg["channel.suspect_gap_sec"], 5, 86400)
        cfg["channel.sleep_gap_sec"] = _clamp(cfg["channel.sleep_gap_sec"], 60, 86400)
        cfg["channel.stale_last_seen_sec"] = _clamp(cfg["channel.stale_last_seen_sec"], 30, 3600)
        cfg["channel.backlog_report_sec"] = _clamp(cfg["channel.backlog_report_sec"], 5, 86400)
        cfg["channel.min_samples"] = _clamp(cfg["channel.min_samples"], 1, 100)
        cfg["channel.alert_cooldown_minutes"] = _clamp(cfg["channel.alert_cooldown_minutes"], 30, 10080)
        cfg["clock.notice_sec"] = _clamp(int(cfg["clock.notice_sec"]), 0, 3600)
        cfg["clock.warn_sec"] = _clamp(int(cfg["clock.warn_sec"]), 1, 86400)
        cfg["clock.alert_cooldown_minutes"] = _clamp(
            int(cfg["clock.alert_cooldown_minutes"]), 30, 10080
        )
        return cfg

    def _validate_device_id(self, device_id: str | None) -> str | None:
        if not device_id:
            return None
        device_id = device_id.strip()
        if not _DEVICE_ID_RE.fullmatch(device_id):
            from .errors import ApiError

            raise ApiError(400, "TSB_INVALID_REQUEST", "device_id 形状非法")
        return device_id

    # —— 指标聚合 ——

    def metrics(self, *, device_id: str | None = None, window_hours: int = 24, limit: int = 50) -> dict[str, Any]:
        """聚合设备任务/传输/转换/存储/事件指标。

        参数：`device_id` 空=全局；`window_hours` 1–720；`limit` 时间线上限 1–200。
        空数据时计数为 0、比率为 `null`，并在 `sample_note` 说明口径。
        """
        device = self._validate_device_id(device_id)
        window_hours = _clamp(int(window_hours or 24), 1, 720)
        limit = _clamp(int(limit or 50), 1, _MAX_TIMELINE)
        start = _now() - window_hours * 3600

        conn = self._connect()
        try:
            task_rows = self._query_tasks(conn, device, start)
            job_rows = self._query_jobs(conn, device, start)
            transfer_rows = self._query_transfers(conn, device)
            sample_rows = self._query_transfer_samples(conn, device, start)
            storage_points = self._query_storage(conn, device, start)
            storage_daily = self._query_storage_daily(conn, device)
            timeline = self._query_timeline(conn, device, start, limit)
        finally:
            conn.close()

        tasks = self._aggregate_tasks(task_rows)
        jobs = self._aggregate_jobs(job_rows)
        transfers = self._aggregate_transfers(transfer_rows, sample_rows)
        conversion = self._aggregate_conversion(job_rows)
        storage = self._aggregate_storage(storage_points, storage_daily)

        return {
            "window_hours": window_hours,
            "device_id": device,
            "tasks": tasks,
            "download_jobs": jobs,
            "transfers": transfers,
            "conversion": conversion,
            "storage": storage,
            "timeline": timeline,
            "sample_note": (
                "传输速率：终态记录按字节/耗时估算；窗口内轻量快照点给出瞬时速率（秒级口径），"
                "未采样的传输无快照点不插值。转换峰值内存仅聚合真实采样 RSS，历史空窗为 null。"
                "存储趋势来自心跳快照与日聚合；回填点之前无历史序列。"
            ),
        }

    # —— I2 平台与设备健康面板（只读聚合）——

    def health_panel(
        self,
        *,
        window_min: int = _LATENCY_DEFAULT_WINDOW_MIN,
        days: int = _TREND_DEFAULT_DAYS,
    ) -> dict[str, Any]:
        """I2 平台与设备健康只读聚合（docs/17 §I I2）。

        全部来自既有数据源：版本/build 读包版本与 ``TSB_BUILD_*`` 环境变量；迁移状态读
        ``schema_migrations`` 与代码迁移清单；在线率读 ``devices.status``；任务/Job/转换/存储
        复用本类既有聚合；日志体积读进程内 ``diag_log_cache`` 缓存；J2 设备通道延迟读
        ``device_tasks`` 既有时间字段（``created_at``/``updated_at``/``reported_at``）。

        口径约束：只读、不写 settings、不下发任何设备命令；缺失数据返回 ``null`` + ``reason``，
        不伪造计数 / 比率 / 字节；响应不含 token / secret / 票据 / 密钥字段。
        """
        from . import diag_log_cache

        metrics = self.metrics(window_hours=24)
        conn = self._connect()
        try:
            cfg = self._config(conn)
            migrations = self._migration_status(conn)
            devices = self._device_online_summary(conn)
            latency = self._aggregate_device_latency(conn, window_min)
            channel_health = self._aggregate_channel_health(conn, window_min, cfg)
            channel_trend = self._aggregate_channel_trend(conn, cfg, days)
        finally:
            conn.close()
        logs = diag_log_cache.summary()
        return {
            "generated_at": _now(),
            "window_hours": 24,
            "version": {
                "version": __version__,
                "build": {
                    "ref": os.environ.get("TSB_BUILD_REF", "").strip() or "dev",
                    "commit": os.environ.get("TSB_BUILD_COMMIT", "").strip() or "unknown",
                    "time": os.environ.get("TSB_BUILD_TIME", "").strip() or "unknown",
                },
            },
            "migrations": migrations,
            "devices": devices,
            "tasks": metrics["tasks"],
            "download_jobs": metrics["download_jobs"],
            "conversion": metrics["conversion"],
            "storage": metrics["storage"],
            "device_latency": latency,
            "channel_health": channel_health,
            "channel_trend": channel_trend,
            "logs": logs,
        }

    @staticmethod
    def _code_migration_versions() -> list[str]:
        return sorted(
            path.stem for path in MIGRATIONS_DIR.glob("*.sql") if not path.name.startswith("._")
        )

    def _migration_status(self, conn: sqlite3.Connection) -> dict[str, Any]:
        applied_rows = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        applied = [str(row["version"]) for row in applied_rows]
        applied_set = set(applied)
        code = self._code_migration_versions()
        code_set = set(code)
        missing = sorted(code_set - applied_set)
        extra = sorted(applied_set - code_set)
        if not missing and not extra:
            status = "ok"
            reason: str | None = None
        elif missing:
            status = "behind"
            reason = f"代码包含 {len(missing)} 条迁移未在数据库应用"
        else:
            status = "ahead"
            reason = f"数据库有 {len(extra)} 条迁移在代码包中已无对应文件"
        return {
            "applied_count": len(applied),
            "latest_applied": applied[-1] if applied else None,
            "applied_versions": applied,
            "code_count": len(code),
            "missing_in_db": missing,
            "extra_in_db": extra,
            "status": status,
            "reason": reason,
        }

    def _device_online_summary(self, conn: sqlite3.Connection) -> dict[str, Any]:
        total = int(conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"])
        online = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM devices WHERE status = 'online'"
            ).fetchone()["c"]
        )
        offline = total - online
        if total == 0:
            return {
                "total": 0,
                "online": 0,
                "offline": 0,
                "online_rate": None,
                "reason": "暂无设备记录",
                "note": "口径：devices.status（心跳上线 / 巡检置离线），非实时 ping",
            }
        return {
            "total": total,
            "online": online,
            "offline": offline,
            "online_rate": round(online / total, 4),
            "note": "口径：devices.status（心跳上线 / 巡检置离线），非实时 ping",
        }

    # —— J2 设备通道延迟（docs/17 §J J2，只读聚合）——

    # 拾取锚点口径（L1，迁移 035）：v49+ 设备在真正取走任务时上报 picked_at，优先采用；
    # 旧固件/旧行没有 picked_at，回退 updated_at 代理，两套口径分别计数、不混算。
    _LATENCY_PICKUP_NOTE_REAL = (
        "真实锚点（设备 v49+ 取走任务时上报 picked_at，落库前已按 device_now 校准设备/平台"
        "时钟偏移）：派发→拾取=picked_at−created_at、拾取→回包=reported_at−picked_at。"
    )
    _LATENCY_PICKUP_NOTE_PROXY = (
        "代理锚点（缺 picked_at 的旧固件/旧行回退 updated_at）：派发→拾取=updated_at−created_at、"
        "拾取→回包=reported_at−updated_at；代理值会吸收端到端耗时，仅作粗略参考。"
    )
    _LATENCY_PICKUP_NOTE = (
        "优先用真实 picked_at 锚点（设备 v49+ 上报）；缺 picked_at 的旧任务回退 updated_at 代理锚点，"
        "real/proxy 样本数分别计数、不混算。"
    )
    _LATENCY_POLL_GAP_NOTE = (
        "poll_gap=设备端「上次取任务回包 → 本次取任务」的秒数（v49+ 上报），仅用于验证空闲退避"
        "（base 2s / cap 10s / 长轮询 wait 18s）；旧固件无该样本。"
    )

    _LATENCY_FIRMWARE_UNKNOWN_NOTE = (
        "历史任务（迁移 034 之前）无固件快照，归入 unknown 单列，不回填、不造假；"
        "新任务在派发时从 devices.firmware 快照设备固件版本。"
    )

    # —— N1 设备时钟偏差（docs/17 §N，只读聚合 + 告警）——

    _CLOCK_NOTE = (
        "设备时钟偏差 = server now − device_now（秒，带符号，正=设备快于服务器；任务回包时按设备上报的 "
        "device_now 计算，迁移 036）。offset_sec 取窗口内样本中位数、abs_max_sec 为最大绝对偏差；"
        "status：|offset| < notice 阈值 → ok、< warn 阈值 → notice、≥ warn 阈值 → warn（阈值走 settings "
        "clock.notice_sec / clock.warn_sec，默认 5s / 120s）；平台已按 device_now 把它折算后的锚点落库，"
        "偏差本身不影响延迟统计。"
    )
    _CLOCK_NO_SAMPLE_NOTE = (
        "窗口内无设备时钟偏差样本（v48 及更早不回 device_now，或迁移 036 之前的旧行），不回填、不估算。"
    )
    _CLOCK_ALERT_WINDOW_MIN = 1440  # 时钟偏差告警用 24h 窗口：设备 idle/休眠时不会误清空告警

    @staticmethod
    def _clock_status(abs_offset: float, cfg: dict[str, Any]) -> str:
        if abs_offset >= float(cfg["clock.warn_sec"]):
            return "warn"
        if abs_offset >= float(cfg["clock.notice_sec"]):
            return "notice"
        return "ok"

    def _time_sync_summary(
        self, rows: list[sqlite3.Row], cfg: dict[str, Any]
    ) -> dict[str, Any] | None:
        """由窗口内任务行汇总设备时钟偏差（无样本返回 None，不伪造）。"""
        samples: list[float] = []
        last_at: int | None = None
        for row in rows:
            raw = _row_value(row, "clock_offset_sec")
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            samples.append(value)
            ts = int(
                _row_value(row, "reported_at")
                or _row_value(row, "updated_at")
                or row["created_at"]
                or 0
            )
            last_at = ts if last_at is None else max(last_at, ts)
        if not samples:
            return None
        median = _median(samples)
        assert median is not None
        abs_max = max(abs(v) for v in samples)
        return {
            "offset_sec": round(float(median), 1),
            "abs_max_sec": round(float(abs_max), 1),
            "sample_count": len(samples),
            "last_at": last_at,
            "status": self._clock_status(abs(median), cfg),
            "thresholds": {
                "notice_sec": cfg["clock.notice_sec"],
                "warn_sec": cfg["clock.warn_sec"],
            },
            "note": self._CLOCK_NOTE,
        }

    @staticmethod
    def _latency_summarize(rows: list[sqlite3.Row]) -> tuple[int, dict[str, Any], dict[str, Any]]:
        """把任务行汇总为（终态样本数, 三阶段 p50/p95/max/样本数 + 真实/代理锚点计数）。

        拾取锚点在行内分别累加：``picked_at`` 存在（v49+）计入 real，否则 ``updated_at``
        计入 proxy；两套口径各算各自的中位数，不做平均、不互相补齐。
        """
        pickup_real: list[float] = []
        pickup_proxy: list[float] = []
        p2r_real: list[float] = []
        p2r_proxy: list[float] = []
        total: list[float] = []
        gaps: list[float] = []
        terminal = 0
        for row in rows:
            created = row["created_at"]
            updated = row["updated_at"]
            reported = row["reported_at"]
            picked = _row_value(row, "picked_at")
            gap = _row_value(row, "poll_gap_sec")
            if reported is not None:
                terminal += 1
            # 真实锚点是否可用：必须落在 [created_at, reported_at] 区间内，
            # 否则（时钟回拨 / 平台侧未收敛的历史脏值）按「缺锚点」处理、回退代理。
            picked_ok = picked is not None
            if picked_ok and created is not None and int(picked) < int(created):
                picked_ok = False
            if picked_ok and reported is not None and int(reported) < int(picked):
                picked_ok = False
            if picked_ok:
                if created is not None:
                    pickup_real.append(float(int(picked) - int(created)))
                if reported is not None:
                    p2r_real.append(float(int(reported) - int(picked)))
            else:
                if created is not None and updated is not None and int(updated) - int(created) >= 0:
                    pickup_proxy.append(float(int(updated) - int(created)))
                if reported is not None and updated is not None and int(reported) - int(updated) >= 0:
                    p2r_proxy.append(float(int(reported) - int(updated)))
            if reported is not None and created is not None and int(reported) - int(created) >= 0:
                total.append(float(int(reported) - int(created)))
            if gap is not None and int(gap) >= 0:
                gaps.append(float(int(gap)))

        def _phase(
            real: list[float],
            proxy: list[float],
            note: str,
        ) -> dict[str, Any]:
            merged = real + proxy
            return {
                "p50_sec": _round_or_none(_percentile(merged, 0.5)),
                "p95_sec": _round_or_none(_percentile(merged, 0.95)),
                "max_sec": round(max(merged), 1) if merged else None,
                "sample_count": len(merged),
                "real_anchor_count": len(real),
                "proxy_anchor_count": len(proxy),
                "real_p50_sec": _round_or_none(_percentile(real, 0.5)),
                "proxy_p50_sec": _round_or_none(_percentile(proxy, 0.5)),
                "note": note,
            }

        phases = {
            "dispatch_to_pickup": _phase(
                pickup_real, pickup_proxy, ObservabilityService._LATENCY_PICKUP_NOTE
            ),
            "pickup_to_report": _phase(
                p2r_real, p2r_proxy, ObservabilityService._LATENCY_PICKUP_NOTE
            ),
            "total": {
                "p50_sec": _round_or_none(_percentile(total, 0.5)),
                "p95_sec": _round_or_none(_percentile(total, 0.95)),
                "max_sec": round(max(total), 1) if total else None,
                "sample_count": len(total),
                "note": "总耗时=终态 reported_at−created_at；在途/超时清理前任务不计入。",
            },
        }
        poll_gap = {
            "p50_sec": _round_or_none(_percentile(gaps, 0.5)),
            "p95_sec": _round_or_none(_percentile(gaps, 0.95)),
            "max_sec": round(max(gaps), 1) if gaps else None,
            "sample_count": len(gaps),
            "note": ObservabilityService._LATENCY_POLL_GAP_NOTE,
        }
        return terminal, phases, poll_gap

    def _aggregate_device_latency(self, conn: sqlite3.Connection, window_min: int) -> dict[str, Any]:
        """聚合 device_tasks 通道延迟：总览 + 按设备固件分组（K1，迁移 034）。

        口径（不伪造、不回填历史、不估算）：
        - 窗口按任务 ``created_at`` 计入，``window_min`` 钳制在 1–1440 分钟；
        - 总耗时 = ``reported_at − created_at``，仅终态（done/failed，``reported_at`` 非空）计入；
        - 派发→拾取 = ``picked_at − created_at``、拾取→回包 = ``reported_at − picked_at``（真实锚点，
          设备 v49+ 上报）；缺 ``picked_at`` 的旧行回退 ``updated_at`` 代理锚点，real/proxy 分别计数；
        - 锚点缺失或差值 <0（时钟回拨/重试复位）的行不进入该阶段样本；
        - 按 ``device_tasks.device_firmware`` 分组（任务派发时快照）；旧行为 NULL，归入
          ``unknown`` 单列且不混入当前固件；``current_firmware`` 取最近有心跳的设备固件；
        - 窗口内无终态任务时整体返回 ``samples=0`` + 说明，各阶段为 ``null``，``by_firmware`` 为空。
        """
        lo, hi = _LATENCY_WINDOW_MIN_RANGE
        try:
            window_min = _clamp(int(window_min or _LATENCY_DEFAULT_WINDOW_MIN), lo, hi)
        except (TypeError, ValueError):
            window_min = _LATENCY_DEFAULT_WINDOW_MIN
        start = _now() - window_min * 60
        cfg = self._config(conn)
        rows = conn.execute(
            "SELECT created_at, updated_at, reported_at, state, device_firmware,"
            " picked_at, poll_gap_sec, clock_offset_sec FROM device_tasks WHERE created_at >= ?",
            (start,),
        ).fetchall()
        time_sync = self._time_sync_summary(rows, cfg)
        cur_row = conn.execute(
            "SELECT firmware FROM devices WHERE firmware IS NOT NULL AND firmware != ''"
            " ORDER BY last_seen_at DESC LIMIT 1"
        ).fetchone()
        current_firmware = str(cur_row["firmware"]) if cur_row is not None and cur_row["firmware"] else None

        terminal, phases, poll_gap = self._latency_summarize(rows)
        if terminal == 0:
            return {
                "window_min": window_min,
                "samples": 0,
                "current_firmware": current_firmware,
                "note": (
                    f"近 {window_min} 分钟无已完成设备任务（终态 done/failed），延迟暂不出数；"
                    "不回填历史、不造假、不估算。"
                ),
                "phases": {
                    "dispatch_to_pickup": None,
                    "pickup_to_report": None,
                    "total": None,
                },
                "poll_gap": None,
                "by_firmware": {},
                "time_sync": time_sync,
                "time_sync_note": None if time_sync is not None else self._CLOCK_NO_SAMPLE_NOTE,
            }

        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            fw = str(row["device_firmware"] or "").strip() or "unknown"
            groups.setdefault(fw, []).append(row)
        by_firmware: dict[str, Any] = {}
        for fw in sorted(groups, key=lambda k: (k == "unknown", k)):
            g_terminal, g_phases, g_poll_gap = self._latency_summarize(groups[fw])
            if g_terminal == 0:
                continue
            entry: dict[str, Any] = {
                "firmware": fw,
                "samples": g_terminal,
                "is_current": bool(current_firmware is not None and fw == current_firmware),
                "unknown": fw == "unknown",
                "phases": g_phases,
                "poll_gap": g_poll_gap,
            }
            if fw == "unknown":
                entry["note"] = self._LATENCY_FIRMWARE_UNKNOWN_NOTE
            by_firmware[fw] = entry

        return {
            "window_min": window_min,
            "samples": terminal,
            "current_firmware": current_firmware,
            "note": (
                "口径：窗口按任务 created_at 计入；总耗时=reported_at−created_at（终态 done/failed，"
                "在途任务无 reported_at 不计入）；" + self._LATENCY_PICKUP_NOTE
                + " 按固件分组来自任务派发时的固件快照，旧行无快照归入 unknown（不回填）。"
            ),
            "phases": phases,
            "poll_gap": poll_gap,
            "by_firmware": by_firmware,
            "time_sync": time_sync,
            "time_sync_note": None if time_sync is not None else self._CLOCK_NO_SAMPLE_NOTE,
        }

    # —— M1 设备通道健康分类（docs/17 §M M1，只读）——

    _CHANNEL_NOTE = (
        "口径：分类只读 devices（status/last_seen_at）与 device_tasks（poll_gap_sec / picked_at / reported_at）。"
        "设计预算 = 长轮询 wait 18s + 空闲退避 cap 10s = 28s；"
        "① sleeping=心跳不新鲜（last_seen 超时或 status=offline）且最近一次轮询间隔已远超预算（>5 分钟，取该设备最近样本、不受窗口限制，避免休眠证据滑出窗口）→ 主机休眠/idle，唤醒自恢复，不是链路故障；"
        "② suspect=心跳新鲜但轮询间隔超 3× 预算（84s）或连续多次超预算 → 网络/服务异常；心跳过期但没有停摆证据也按 suspect 保守提示（文案标明心跳过期）；"
        "③ backlog=拾取正常（p50 ≤ 3× 预算）但回包中位超阈值（默认 60s）或存在超预算未取走的派发任务 → 服务端/执行积压。"
        "阈值走 settings（channel.*），默认仅分类与站内提示，不放大外部推送。"
    )
    _CHANNEL_REASON = {
        "ok": "轮询间隔在设计预算内，心跳新鲜",
        "sleeping": "主机休眠/空闲中：心跳与任务轮询已暂停，唤醒后自动恢复",
        "suspect": "心跳新鲜但轮询间隔明显超预算，疑似网络抖动或服务端异常",
        "suspect_stale": "心跳已过期且未见轮询停摆证据，可能刚休眠或断网，暂按可疑提示",
        "backlog": "任务能正常拾取，但回包/执行偏慢，疑似服务端或任务执行积压",
    }
    # P2 窗口语义：告警与前端提示固定用 30 分钟窗口，接口要显式说明「结论只对该窗口成立」
    _CHANNEL_WINDOW_DEFAULT_MIN = 30
    _CHANNEL_SUGGEST = {
        "ok": "无需处置",
        "sleeping": "唤醒主机即可；长期如此可关闭休眠或降低巡检频率",
        "suspect": "先看设备网络与平台负载；持续超阈值再查心跳间隔与退避参数",
        "backlog": "看任务执行/回包耗时与平台负载，必要时分流或延后批量任务",
    }

    @staticmethod
    def _channel_poll_gaps(
        conn: sqlite3.Connection, device_id: str, since: int | None = None, limit: int = 50
    ) -> list[int]:
        """取该设备最近 limit 个 poll_gap 样本（按任务 id 倒序，即最近在前）。

        since=None 表示不限时间窗口：休眠停摆证据不能随窗口滑动而丢失（O2 QA 发现：
        生产 #95/#96 的 1848s gap 落出 30min 窗口后，离线设备会被降级成「可疑」）。
        """
        sql = (
            "SELECT poll_gap_sec FROM device_tasks"
            " WHERE device_id = ? AND poll_gap_sec IS NOT NULL"
        )
        params: list[Any] = [device_id]
        if since is not None:
            sql += " AND created_at >= ?"
            params.append(since)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:  # 迁移 035 之前的库没有该列
            return []
        return [int(r["poll_gap_sec"]) for r in rows if r["poll_gap_sec"] is not None]

    @staticmethod
    def _channel_pending(conn: sqlite3.Connection, device_id: str, now: int) -> dict[str, Any]:
        rows = conn.execute(
            "SELECT created_at FROM device_tasks WHERE device_id = ? AND state = 'dispatched'"
            " ORDER BY id DESC LIMIT 50",
            (device_id,),
        ).fetchall()
        ages = [max(0, now - int(r["created_at"] or 0)) for r in rows]
        return {
            "pending_dispatched": len(ages),
            "oldest_pending_age_sec": max(ages) if ages else None,
        }

    @classmethod
    def _classify_channel_state(
        cls,
        *,
        online: bool,
        last_seen_age_sec: int | None,
        gaps: list[int],
        pickup_p50_sec: float | None,
        report_p50_sec: float | None,
        report_samples: int,
        pending: dict[str, Any],
        cfg: dict[str, Any],
        recent_gaps: list[int] | None = None,
    ) -> dict[str, Any]:
        """把单设备分类为 ok / sleeping / suspect / backlog（阈值全部来自 settings）。

        gaps 为窗口内「最近在前」的 poll_gap 样本；recent_gaps 为不限窗口的最近样本，
        只用于「心跳停了但轮询也确实停摆」的休眠证据（避免证据滑出窗口后被误判可疑）。
        """
        budget = int(cfg["channel.gap_budget_sec"])
        suspect_gap = int(cfg["channel.suspect_gap_sec"])
        sleep_gap = int(cfg["channel.sleep_gap_sec"])
        stale = int(cfg["channel.stale_last_seen_sec"])
        backlog_report = int(cfg["channel.backlog_report_sec"])
        min_samples = int(cfg["channel.min_samples"])

        gap_p50 = _median([float(g) for g in gaps]) if gaps else None
        gap_p95 = _percentile([float(g) for g in gaps], 0.95) if gaps else None
        gap_max = float(max(gaps)) if gaps else None
        gap_last = float(gaps[0]) if gaps else None
        stall_source = gaps if recent_gaps is None else recent_gaps
        stall_gap_max = float(max(stall_source)) if stall_source else None
        anomalies = 0
        for gap in gaps:
            if gap > budget:
                anomalies += 1
            else:
                break

        stale_heartbeat = last_seen_age_sec is None or last_seen_age_sec > stale or not online
        oldest_pending = pending.get("oldest_pending_age_sec")

        state = "ok"
        if stale_heartbeat:
            # 心跳都停了：轮询也确实停摆（或派发任务久等）才算休眠现场；否则按「心跳过期」可疑提示
            paused = (stall_gap_max is not None and stall_gap_max >= sleep_gap) or (
                oldest_pending is not None and oldest_pending >= sleep_gap
            )
            state = "sleeping" if paused else "suspect"
        else:
            backlog = (
                report_samples >= min_samples
                and report_p50_sec is not None
                and report_p50_sec > backlog_report
                and (pickup_p50_sec is None or pickup_p50_sec <= suspect_gap)
            ) or (oldest_pending is not None and oldest_pending > budget * 3)
            if backlog:
                state = "backlog"
            elif (gap_p50 is not None and gap_p50 > suspect_gap) or (
                gap_max is not None and gap_max > suspect_gap
            ) or anomalies >= min_samples:
                state = "suspect"

        detail: dict[str, Any] = {}
        explain_key = state
        if state == "sleeping":
            seen = f"{last_seen_age_sec}s" if last_seen_age_sec is not None else "未知"
            if stall_gap_max is not None and stall_gap_max >= sleep_gap:
                gap_txt = f"最近轮询间隔 {stall_gap_max:.0f}s"
            elif gap_max is not None:
                gap_txt = f"窗口内轮询最长 {gap_max:.0f}s"
            else:
                gap_txt = "无轮询样本"
            wait_txt = f"最早派发任务已等 {oldest_pending}s" if oldest_pending is not None else "无在途派发"
            detail["reason"] = (
                f"{cls._CHANNEL_REASON['sleeping']}（最近心跳 {seen} 前，{gap_txt}，{wait_txt}）"
            )
        elif state == "suspect":
            bits = []
            if stale_heartbeat:
                # 心跳已过期但没有停摆证据：文案必须如实说「心跳过期」，不能说成「心跳新鲜」
                explain_key = "suspect_stale"
                seen = f"{last_seen_age_sec}s" if last_seen_age_sec is not None else "未知"
                bits.append(f"最近心跳 {seen} 前")
                if gap_p50 is not None:
                    bits.append(f"窗口内轮询 p50 {gap_p50:.0f}s / 最长 {gap_max:.0f}s")
                elif stall_gap_max is not None:
                    bits.append(f"最近轮询间隔 {stall_gap_max:.0f}s（低于休眠阈值 {sleep_gap}s）")
            else:
                bits.append("心跳新鲜")
                if gap_p50 is not None:
                    bits.append(f"轮询 p50 {gap_p50:.0f}s / 最长 {gap_max:.0f}s")
                if anomalies:
                    bits.append(f"连续 {anomalies} 次超预算")
            detail["reason"] = f"{cls._CHANNEL_REASON[explain_key]}（" + "，".join(bits) + "）"
        elif state == "backlog":
            bits = []
            if report_p50_sec is not None:
                bits.append(f"回包 p50 {report_p50_sec:.0f}s（{report_samples} 样本）")
            if pickup_p50_sec is not None:
                bits.append(f"拾取 p50 {pickup_p50_sec:.0f}s")
            if oldest_pending is not None and oldest_pending > budget * 3:
                bits.append(f"{pending.get('pending_dispatched', 0)} 个派发任务未取走，最早等 {oldest_pending}s")
            detail["reason"] = f"{cls._CHANNEL_REASON['backlog']}（" + "，".join(bits) + "）"
        else:
            bits = []
            if gap_p50 is not None:
                bits.append(f"轮询 p50 {gap_p50:.0f}s / 最长 {gap_max:.0f}s（预算 {budget}s）")
            if last_seen_age_sec is not None:
                bits.append(f"最近心跳 {last_seen_age_sec}s 前")
            detail["reason"] = f"{cls._CHANNEL_REASON['ok']}（" + "，".join(bits or ["暂无轮询样本"]) + "）"

        return {
            "state": state,
            "explain": cls._CHANNEL_REASON[explain_key],
            "reason": detail["reason"],
            "suggestion": cls._CHANNEL_SUGGEST[state],
            "consecutive_anomalies": anomalies,
            "poll_gap": {
                "p50_sec": None if gap_p50 is None else round(gap_p50, 1),
                "p95_sec": None if gap_p95 is None else round(gap_p95, 1),
                "max_sec": gap_max,
                "recent_max_sec": stall_gap_max,
                "last_sec": gap_last,
                "sample_count": len(gaps),
                "budget_sec": budget,
            },
        }

    def _channel_window_note(self, window_min: int) -> str:
        """P2：说明本结论只对请求的窗口成立，并点明告警/前端提示用的是 30 分钟窗口。"""
        default = self._CHANNEL_WINDOW_DEFAULT_MIN
        if window_min == default:
            return (
                f"窗口口径：本结论只统计最近 {default} 分钟窗口内的轮询/回包样本，即当下现场；"
                f"告警与前端提示同样使用 {default} 分钟窗口，更长时间尺度的历史样本不计入。"
            )
        return (
            f"窗口口径：本结论只统计最近 {window_min} 分钟窗口内的样本，是该时间尺度的历史统计，"
            "不是当下现场；已恢复的历史休眠/停摆间隔（如 1848s 轮询暂停）也会被计入而显示 suspect。"
            f"判断当前是否正常请对照 {default} 分钟窗口，告警也只按 {default} 分钟窗口评估。"
        )

    def _aggregate_channel_health(
        self,
        conn: sqlite3.Connection,
        window_min: int,
        cfg: dict[str, Any],
        *,
        with_baseline: bool = True,
    ) -> dict[str, Any]:
        """M1：每设备通道健康（ok/sleeping/suspect/backlog）+ 窗口 poll_gap 统计。

        P2：返回显式 ``window_min`` / ``window_note``；请求窗口≠默认 30 分钟时额外给出
        ``baseline``（同一时刻 30 分钟窗口的结论与差异设备），避免大窗口被误读成当前故障。
        """
        now = _now()
        lo, hi = _LATENCY_WINDOW_MIN_RANGE
        window_min = _clamp(int(window_min or self._CHANNEL_WINDOW_DEFAULT_MIN), lo, hi)
        start = now - window_min * 60
        devices = conn.execute("SELECT * FROM devices ORDER BY device_id").fetchall()
        latency_by_device = self._device_latency_phase_summary(conn, start)
        items: list[dict[str, Any]] = []
        summary = {"ok": 0, "sleeping": 0, "suspect": 0, "backlog": 0}
        for dev in devices:
            device_id = str(dev["device_id"])
            last_seen = int(dev["last_seen_at"] or 0)
            age = now - last_seen if last_seen else None
            gaps = self._channel_poll_gaps(conn, device_id, start)
            recent_gaps = self._channel_poll_gaps(conn, device_id, None, 20)
            pending = self._channel_pending(conn, device_id, now)
            phases = latency_by_device.get(device_id, {})
            pickup = phases.get("pickup") or {}
            report = phases.get("report") or {}
            classified = self._classify_channel_state(
                online=str(dev["status"] or "") == "online",
                last_seen_age_sec=age,
                gaps=gaps,
                recent_gaps=recent_gaps,
                pickup_p50_sec=pickup.get("p50_sec"),
                report_p50_sec=report.get("p50_sec"),
                report_samples=int(report.get("sample_count") or 0),
                pending=pending,
                cfg=cfg,
            )
            state = classified["state"]
            summary[state] = summary.get(state, 0) + 1
            clock_ts = self._time_sync_summary(
                conn.execute(
                    "SELECT clock_offset_sec, created_at, updated_at, reported_at FROM device_tasks"
                    " WHERE device_id = ? AND created_at >= ? AND clock_offset_sec IS NOT NULL"
                    " ORDER BY id DESC LIMIT 50",
                    (device_id, start),
                ).fetchall(),
                cfg,
            )
            _clock_hint = {
                "clock_offset_sec": None if clock_ts is None else clock_ts["offset_sec"],
                "clock_status": None if clock_ts is None else clock_ts["status"],
                "clock_sample_count": 0 if clock_ts is None else clock_ts["sample_count"],
            }
            items.append(
                {
                    "device_id": device_id,
                    "state": state,
                    "status": str(dev["status"] or "unknown"),
                    "firmware": str(_row_value(dev, "firmware") or "unknown"),
                    "last_seen_age_sec": age,
                    **pending,
                    **classified,
                    "dispatch_to_pickup_p50_sec": pickup.get("p50_sec"),
                    "pickup_to_report_p50_sec": report.get("p50_sec"),
                    **_clock_hint,
                }
            )
        payload: dict[str, Any] = {
            "window_min": window_min,
            "window_note": self._channel_window_note(window_min),
            "thresholds": {
                key.split(".", 1)[1]: cfg[key]
                for key in (
                    "channel.gap_budget_sec",
                    "channel.suspect_gap_sec",
                    "channel.sleep_gap_sec",
                    "channel.stale_last_seen_sec",
                    "channel.backlog_report_sec",
                    "channel.min_samples",
                    "channel.alert_enabled",
                    "channel.alert_cooldown_minutes",
                )
            },
            "summary": summary,
            "devices": items,
            "note": self._CHANNEL_NOTE,
        }
        if with_baseline and window_min != self._CHANNEL_WINDOW_DEFAULT_MIN:
            default = self._CHANNEL_WINDOW_DEFAULT_MIN
            base = self._aggregate_channel_health(conn, default, cfg, with_baseline=False)
            base_states = {str(d["device_id"]): d["state"] for d in base["devices"]}
            changed = [
                {
                    "device_id": str(item["device_id"]),
                    "window_state": item["state"],
                    "baseline_state": base_states.get(str(item["device_id"])),
                }
                for item in items
                if base_states.get(str(item["device_id"])) != item["state"]
            ]
            if changed:
                note = (
                    f"近 {default} 分钟窗口结论与 {window_min} 分钟窗口不一致（{len(changed)} 台设备）："
                    "差异来自窗口之外的历史轮询/回包样本，不代表当前故障。"
                )
            else:
                note = f"近 {default} 分钟窗口与 {window_min} 分钟窗口结论一致。"
            payload["baseline"] = {
                "window_min": default,
                "summary": base["summary"],
                "differs": bool(changed),
                "changed": changed,
                "note": note,
            }
        return payload

    # —— Q2 通道健康趋势（channel_trend，按天聚合，只读诊断，不触发告警）——

    _TREND_NOTE = (
        "口径：按 Asia/Shanghai 自然日切桶（存储为 epoch 秒/UTC）；样本来自 device_tasks 历史行，"
        "每条参与归类的样本复用 channel.* 阈值归入 ok/sleeping/suspect/backlog，份额=该类样本数/当日已归类样本数。"
        "局限：历史心跳明细不落库（devices.status/last_seen_at 仅当前快照），趋势中的 sleeping 只由 "
        "poll_gap ≥ sleep_gap_sec 的停摆间隔证据推导，不能区分真休眠与断网重试，也不代表休眠停留时长；"
        "心跳过期但无停摆证据的 suspect_stale 现场在历史序列中不可复现；backlog 的「派发任务久等」分支"
        "因在途任务历史快照不可得，趋势口径只看回包 p50。区间内无样本的日期不出桶，不补 0、不回填、不估算。"
    )

    @staticmethod
    def _trend_day_bounds(now: int, days: int) -> tuple[list[str], dict[str, tuple[int, int]]]:
        """返回 [今天-(days-1), 今天] 的上海自然日标签与各自 [00:00, 24:00) epoch 边界。"""
        tz = ZoneInfo(_TREND_TZ_NAME)
        today = datetime.fromtimestamp(now, tz).date()
        labels = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
        bounds: dict[str, tuple[int, int]] = {}
        for label in labels:
            day = datetime.fromisoformat(label)
            lo = datetime(day.year, day.month, day.day, tzinfo=tz)
            bounds[label] = (int(lo.timestamp()), int((lo + timedelta(days=1)).timestamp()))
        return labels, bounds

    def _aggregate_channel_trend(
        self, conn: sqlite3.Connection, cfg: dict[str, Any], days: int
    ) -> dict[str, Any]:
        """Q2：近 N 天通道健康趋势（样本占比口径，只读；不评估告警、不写库）。

        口径与局限见 ``_TREND_NOTE``。无任何样本时 ``buckets=[]`` + 空态 note，不补 0、不回填。
        """
        lo_d, hi_d = _TREND_DAYS_RANGE
        try:
            days = _TREND_DEFAULT_DAYS if days is None else _clamp(int(days), lo_d, hi_d)
        except (TypeError, ValueError):
            days = _TREND_DEFAULT_DAYS
        now = _now()
        labels, bounds = self._trend_day_bounds(now, days)
        start_epoch = bounds[labels[0]][0]

        rows = conn.execute(
            "SELECT device_id, created_at, updated_at, reported_at, picked_at,"
            " poll_gap_sec, clock_offset_sec FROM device_tasks WHERE created_at >= ?",
            (start_epoch,),
        ).fetchall()

        grouped: dict[tuple[str, str], list[sqlite3.Row]] = {}
        tz = ZoneInfo(_TREND_TZ_NAME)
        for row in rows:
            ts = int(row["created_at"] or 0)
            label = datetime.fromtimestamp(ts, tz).date().isoformat()
            if label not in bounds:
                continue
            grouped.setdefault((label, str(row["device_id"])), []).append(row)

        budget = int(cfg["channel.gap_budget_sec"])
        suspect_gap = int(cfg["channel.suspect_gap_sec"])
        sleep_gap = int(cfg["channel.sleep_gap_sec"])
        backlog_report = int(cfg["channel.backlog_report_sec"])
        min_samples = int(cfg["channel.min_samples"])

        def _pickup_report(r: sqlite3.Row) -> tuple[float, float] | None:
            """成对样本（派发→拾取, 拾取→回包）：锚点不可用时整体返回 None，不拆分口径。"""
            created = int(r["created_at"] or 0)
            reported = _row_value(r, "reported_at")
            picked = _row_value(r, "picked_at")
            updated = int(_row_value(r, "updated_at") or 0)
            if reported is None:
                return None
            reported = int(reported)
            if picked is not None and created <= int(picked) <= reported:
                return float(int(picked) - created), float(reported - int(picked))
            if updated >= created and updated <= reported:
                return float(updated - created), float(reported - updated)
            return None

        day_devices: dict[str, list[dict[str, Any]]] = {}
        day_totals: dict[str, dict[str, Any]] = {}
        for label in labels:
            day_devices[label] = []
            day_totals[label] = {
                "gaps": [],
                "clock": [],
                "counts": {k: 0 for k in _TREND_STATE_KEYS},
                "classified": 0,
            }

        for (label, device_id), drows in grouped.items():
            gaps: list[float] = []
            clock: list[float] = []
            pickups: list[float] = []
            reports: list[float] = []
            for r in drows:
                gap = _row_value(r, "poll_gap_sec")
                if gap is not None and int(gap) >= 0:
                    gaps.append(float(int(gap)))
                offset = _row_value(r, "clock_offset_sec")
                if offset is not None:
                    try:
                        clock.append(float(offset))
                    except (TypeError, ValueError):
                        pass
                pair = _pickup_report(r)
                if pair is not None:
                    pickups.append(pair[0])
                    reports.append(pair[1])

            pickup_p50 = _median(pickups)
            report_p50 = _percentile(reports, 0.5)
            backlog = (
                len(reports) >= min_samples
                and report_p50 is not None
                and report_p50 > backlog_report
                and (pickup_p50 is None or pickup_p50 <= suspect_gap)
            )
            anomalies = sum(1 for g in gaps if g > budget)
            counts = {k: 0 for k in _TREND_STATE_KEYS}
            classified = 0
            for r in drows:
                gap = _row_value(r, "poll_gap_sec")
                if gap is not None:
                    g = int(gap)
                    if g >= sleep_gap:
                        state = "sleeping"
                    elif g > suspect_gap:
                        state = "suspect"
                    elif g > budget:
                        state = "suspect" if anomalies >= min_samples else "ok"
                    else:
                        state = "ok"
                elif backlog:
                    state = "backlog"
                else:
                    continue
                counts[state] += 1
                classified += 1

            shares = (
                {k: round(counts[k] / classified, 4) for k in _TREND_STATE_KEYS}
                if classified
                else {k: None for k in _TREND_STATE_KEYS}
            )
            entry: dict[str, Any] = {
                "device_id": device_id,
                "state_counts": counts,
                "sample_count": classified,
                "shares": shares,
                "poll_gap": {
                    "p50_sec": _round_or_none(_median(gaps)),
                    "p95_sec": _round_or_none(_percentile(gaps, 0.95)),
                    "sample_count": len(gaps),
                },
                "time_sync": {
                    "offset_sec": _round_or_none(_median(clock)),
                    "sample_count": len(clock),
                },
            }
            day_devices[label].append(entry)

            total = day_totals[label]
            total["gaps"].extend(gaps)
            total["clock"].extend(clock)
            total["classified"] += classified
            for k in _TREND_STATE_KEYS:
                total["counts"][k] += counts[k]

        buckets: list[dict[str, Any]] = []
        for label in labels:
            total = day_totals[label]
            if not total["gaps"] and not total["clock"] and total["classified"] == 0:
                continue  # 当日无任何通道证据：不出桶，不补 0
            day_shares = (
                {k: round(total["counts"][k] / total["classified"], 4) for k in _TREND_STATE_KEYS}
                if total["classified"]
                else {k: None for k in _TREND_STATE_KEYS}
            )
            buckets.append(
                {
                    "day": label,
                    "devices": day_devices[label],
                    "state_counts": total["counts"],
                    "sample_count": total["classified"],
                    "shares": day_shares,
                    "poll_gap": {
                        "p50_sec": _round_or_none(_median(total["gaps"])),
                        "p95_sec": _round_or_none(_percentile(total["gaps"], 0.95)),
                        "sample_count": len(total["gaps"]),
                    },
                    "time_sync": {
                        "offset_sec": _round_or_none(_median(total["clock"])),
                        "sample_count": len(total["clock"]),
                    },
                }
            )

        empty = not buckets
        note = (
            f"近 {days} 天没有通道样本，唤醒设备派一个只读任务后开始积累。"
            if empty
            else self._TREND_NOTE
        )
        return {
            "days": days,
            "timezone": _TREND_TZ_NAME,
            "day_range": {"start": labels[0], "end": labels[-1]},
            "empty": empty,
            "buckets": buckets,
            "note": note,
        }

    def _device_latency_phase_summary(
        self, conn: sqlite3.Connection, start: int
    ) -> dict[str, dict[str, Any]]:
        """窗口内每设备真实锚点的派发→拾取 / 拾取→回包 p50 与样本数（供通道健康分类）。"""
        rows = conn.execute(
            "SELECT id, device_id, state, created_at, updated_at, reported_at,"
            " picked_at, poll_gap_sec"
            " FROM device_tasks WHERE created_at >= ?",
            (start,),
        ).fetchall()
        buckets: dict[str, dict[str, Any]] = {}
        for row in rows:
            if str(row["state"]) not in ("done", "failed"):
                continue
            reported = _row_value(row, "reported_at")
            if reported is None:
                continue
            created = int(row["created_at"] or 0)
            picked = _row_value(row, "picked_at")
            updated = int(row["updated_at"] or 0)
            pickup_anchor = int(picked) if picked is not None and created <= int(picked) <= int(reported) else None
            b = buckets.setdefault(str(row["device_id"]), {"pickup": [], "report": []})
            if pickup_anchor is not None:
                b["pickup"].append(float(pickup_anchor - created))
                b["report"].append(float(int(reported) - pickup_anchor))
            elif updated >= created and updated <= int(reported):
                b["pickup"].append(float(updated - created))
                b["report"].append(float(int(reported) - updated))
        out: dict[str, dict[str, Any]] = {}
        for device_id, b in buckets.items():
            out[device_id] = {
                "pickup": {
                    "p50_sec": _percentile(b["pickup"], 0.5),
                    "sample_count": len(b["pickup"]),
                },
                "report": {
                    "p50_sec": _percentile(b["report"], 0.5),
                    "sample_count": len(b["report"]),
                },
            }
        return out

    def _query_tasks(
        self, conn: sqlite3.Connection, device: str | None, start: int
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT id, action, state, result_code, result_msg, retries, created_at, updated_at"
            " FROM device_tasks WHERE created_at >= ?"
        )
        params: list[Any] = [start]
        if device:
            sql += " AND device_id = ?"
            params.append(device)
        return conn.execute(sql, params).fetchall()

    def _query_jobs(
        self, conn: sqlite3.Connection, device: str | None, start: int
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT id, state, convert_state, convert_error, error, created_at, updated_at,"
            " convert_started_at, convert_finished_at, title, file_name, peak_memory_rss"
            " FROM device_download_jobs WHERE created_at >= ?"
        )
        params: list[Any] = [start]
        if device:
            sql += " AND device_id = ?"
            params.append(device)
        return conn.execute(sql, params).fetchall()

    def _query_transfers(self, conn: sqlite3.Connection, device: str | None) -> list[sqlite3.Row]:
        sql = (
            "SELECT id, direction, state, size, created_at, updated_at, error"
            " FROM device_transfers WHERE 1=1"
        )
        params: list[Any] = []
        if device:
            sql += " AND device_id = ?"
            params.append(device)
        return conn.execute(sql, params).fetchall()

    def _query_storage(
        self, conn: sqlite3.Connection, device: str | None, start: int
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT device_id, captured_at, sd_free, sd_total, sd_mounted, source"
            " FROM device_storage_snapshots WHERE captured_at >= ?"
        )
        params: list[Any] = [start]
        if device:
            sql += " AND device_id = ?"
            params.append(device)
        return conn.execute(sql, params).fetchall()

    def _query_storage_daily(
        self, conn: sqlite3.Connection, device: str | None
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT device_id, day, free_min, free_avg, free_max, sd_total, point_count"
            " FROM device_storage_daily"
        )
        params: list[Any] = []
        if device:
            sql += " WHERE device_id = ?"
            params.append(device)
        sql += " ORDER BY day ASC LIMIT 500"
        return conn.execute(sql, params).fetchall()

    def _query_transfer_samples(
        self, conn: sqlite3.Connection, device: str | None, start: int
    ) -> list[sqlite3.Row]:
        sql = (
            "SELECT s.transfer_id, s.captured_at, s.bytes, t.direction"
            " FROM device_transfer_samples s"
            " JOIN device_transfers t ON t.id = s.transfer_id"
            " WHERE s.captured_at >= ?"
        )
        params: list[Any] = [start]
        if device:
            sql += " AND t.device_id = ?"
            params.append(device)
        sql += " ORDER BY s.transfer_id ASC, s.captured_at ASC"
        return conn.execute(sql, params).fetchall()

    def _query_timeline(
        self, conn: sqlite3.Connection, device: str | None, start: int, limit: int
    ) -> dict[str, Any]:
        placeholders = ",".join("?" for _ in _TIMELINE_EVENT_TYPES)
        sql = (
            "SELECT id, device_id, event_type, level, message, detail, delivery, created_at"
            f" FROM device_events WHERE event_type IN ({placeholders}) AND created_at >= ?"
        )
        params: list[Any] = [*_TIMELINE_EVENT_TYPES, start]
        if device:
            sql += " AND device_id = ?"
            params.append(device)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        total_sql = (
            "SELECT COUNT(*) AS c FROM device_events"
            f" WHERE event_type IN ({placeholders}) AND created_at >= ?"
        )
        total_params: list[Any] = [*_TIMELINE_EVENT_TYPES, start]
        if device:
            total_sql += " AND device_id = ?"
            total_params.append(device)
        total = int(conn.execute(total_sql, total_params).fetchone()["c"])
        items: list[dict[str, Any]] = []
        for row in rows:
            try:
                detail = json.loads(row["detail"]) if row["detail"] else {}
            except (ValueError, TypeError):
                detail = {}
            items.append(
                {
                    "id": int(row["id"]),
                    "device_id": str(row["device_id"]),
                    "event_type": str(row["event_type"]),
                    "level": str(row["level"]),
                    "message": str(row["message"]),
                    "detail": detail,
                    "delivery": str(row["delivery"]),
                    "created_at": int(row["created_at"]),
                }
            )
        return {"items": items, "total": total, "limit": limit}

    @staticmethod
    def _aggregate_tasks(rows: list[sqlite3.Row]) -> dict[str, Any]:
        done = failed = other = 0
        reasons: dict[str, dict[str, Any]] = {}
        for row in rows:
            state = str(row["state"])
            if state == "done":
                done += 1
            elif state == "failed":
                failed += 1
                bucket, short = _reason_bucket(int(row["result_code"] or 0), str(row["result_msg"] or ""))
                key = f"{bucket}|{short}"
                entry = reasons.setdefault(
                    key, {"bucket": bucket, "reason": short, "count": 0, "task_ids": []}
                )
                entry["count"] += 1
                if len(entry["task_ids"]) < _MAX_REASON_TASKS:
                    entry["task_ids"].append(int(row["id"]))
            else:
                other += 1
        denominator = done + failed
        return {
            "total": len(rows),
            "done": done,
            "failed": failed,
            "other": other,
            "success_rate": round(done / denominator, 4) if denominator > 0 else None,
            "success_rate_denominator": denominator,
            "failure_reasons": sorted(reasons.values(), key=lambda item: -item["count"]),
        }

    @staticmethod
    def _aggregate_jobs(rows: list[sqlite3.Row]) -> dict[str, Any]:
        done = failed = other = 0
        reasons: dict[str, dict[str, Any]] = {}
        for row in rows:
            state = str(row["state"])
            if state == "done":
                done += 1
            elif state == "failed":
                failed += 1
                raw_err = str(row["error"] or "") or str(row["convert_error"] or "")
                bucket, short = _reason_bucket(0, raw_err)
                key = f"{bucket}|{short}"
                entry = reasons.setdefault(
                    key, {"bucket": bucket, "reason": short, "count": 0, "job_ids": []}
                )
                entry["count"] += 1
                if len(entry["job_ids"]) < _MAX_REASON_TASKS:
                    entry["job_ids"].append(int(row["id"]))
            else:
                other += 1
        denominator = done + failed
        return {
            "total": len(rows),
            "done": done,
            "failed": failed,
            "other": other,
            "success_rate": round(done / denominator, 4) if denominator > 0 else None,
            "success_rate_denominator": denominator,
            "failure_reasons": sorted(reasons.values(), key=lambda item: -item["count"]),
        }

    @staticmethod
    def _aggregate_transfers(
        rows: list[sqlite3.Row], sample_rows: list[sqlite3.Row]
    ) -> dict[str, Any]:
        by_direction: dict[str, dict[str, Any]] = {}
        totals: dict[str, Any] = {"count": 0, "bytes": 0, "duration_sec": 0.0}
        peak_rate = 0.0
        for row in rows:
            direction = str(row["direction"])
            size = int(row["size"] or 0)
            duration = max(0, int(row["updated_at"] or 0) - int(row["created_at"] or 0))
            entry = by_direction.setdefault(
                direction, {"count": 0, "bytes": 0, "duration_sec": 0.0, "avg_rate_bps": None}
            )
            entry["count"] += 1
            entry["bytes"] += size
            entry["duration_sec"] += duration
            totals["count"] += 1
            totals["bytes"] += size
            totals["duration_sec"] += duration
            if duration > 0:
                peak_rate = max(peak_rate, size / duration)
        for entry in by_direction.values():
            entry["avg_rate_bps"] = (
                round(entry["bytes"] / entry["duration_sec"], 1) if entry["duration_sec"] > 0 else None
            )
        totals["avg_rate_bps"] = (
            round(totals["bytes"] / totals["duration_sec"], 1) if totals["duration_sec"] > 0 else None
        )
        totals["peak_rate_bps"] = round(peak_rate, 1) if peak_rate > 0 else None

        # 轻量快照点：按传输分组，相邻两点算瞬时速率；间隔 ≤0 或字节回退的点不参与，不插值。
        samples_by_transfer: dict[int, dict[str, Any]] = {}
        for row in sample_rows:
            transfer_id = int(row["transfer_id"])
            bucket = samples_by_transfer.setdefault(
                transfer_id,
                {"transfer_id": transfer_id, "direction": str(row["direction"]), "points": []},
            )
            bucket["points"].append(
                {"captured_at": int(row["captured_at"]), "bytes": int(row["bytes"]), "rate_bps": None}
            )
        for bucket in samples_by_transfer.values():
            points = bucket["points"]
            for idx in range(1, len(points)):
                prev, cur = points[idx - 1], points[idx]
                dt = cur["captured_at"] - prev["captured_at"]
                db = cur["bytes"] - prev["bytes"]
                if dt > 0 and db >= 0:
                    cur["rate_bps"] = round(db / dt, 1)
        return {
            "by_direction": by_direction,
            "total": totals,
            # samples 仅含窗口内有快照点的传输；未采样的传输不出现在此列表。
            "samples": sorted(samples_by_transfer.values(), key=lambda item: item["transfer_id"]),
            "sample_note": "终态速率=字节/耗时估算；快照点为秒级瞬时速率（相邻采样差），未采样传输无点、不插值；进行中记录耗时不完整。",
        }

    @staticmethod
    def _aggregate_conversion(rows: list[sqlite3.Row]) -> dict[str, Any]:
        durations: list[float] = []
        converting = 0
        convert_failed = 0
        sampled_rss: list[int] = []
        for row in rows:
            state = str(row["state"])
            if str(row["convert_state"]) == "converting":
                converting += 1
            if str(row["convert_state"]) == "convert_failed":
                convert_failed += 1
            started = row["convert_started_at"]
            finished = row["convert_finished_at"]
            duration: int | None = None
            if started is not None and finished is not None:
                # 迁移 033 口径：转换完成时间 - 转换开始时间，与后续派发/安装耗时解耦。
                duration = int(finished) - int(started)
            elif state == "done" and started is not None:
                # 旧行兜底（无 convert_finished_at）：沿用 updated_at - convert_started_at。
                duration = int(row["updated_at"] or 0) - int(started)
            if duration is not None and duration >= 0:
                durations.append(float(duration))
            peak = row["peak_memory_rss"]
            if peak is not None:
                sampled_rss.append(int(peak))
        durations.sort()
        avg = round(sum(durations) / len(durations), 1) if durations else None
        peak_rss = max(sampled_rss) if sampled_rss else None
        return {
            "sample_count": len(durations),
            "avg_duration_sec": avg,
            "median_duration_sec": _median(durations),
            "max_duration_sec": round(max(durations), 1) if durations else None,
            "in_flight": converting,
            "convert_failed": convert_failed,
            # 峰值内存：仅聚合迁移 026 之后真实采样落库的 RSS；历史空窗保持 null，不回填。
            "peak_memory_rss": peak_rss,
            "memory_sampling": "rss" if sampled_rss else "none",
            "memory_note": (
                "RSS 为进程级常驻集峰值（单 job 为上界）；迁移 026 之前的历史任务无采样点，"
                "保持 null 不回填。大样本 RSS 实测口径见 docs/12 §14。"
            ),
        }

    @staticmethod
    def _aggregate_storage(
        points: list[sqlite3.Row], daily_rows: list[sqlite3.Row]
    ) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for row in points[-_MAX_SNAPSHOT_POINTS:]:
            items.append(
                {
                    "captured_at": int(row["captured_at"]),
                    "sd_free": int(row["sd_free"]) if row["sd_free"] is not None else None,
                    "sd_total": int(row["sd_total"]) if row["sd_total"] is not None else None,
                    "sd_mounted": int(row["sd_mounted"]) if row["sd_mounted"] is not None else None,
                    "source": str(row["source"]),
                }
            )
        latest = items[-1] if items else None
        daily: list[dict[str, Any]] = []
        for row in daily_rows:
            daily.append(
                {
                    "day": str(row["day"]),
                    "free_min": int(row["free_min"]) if row["free_min"] is not None else None,
                    "free_avg": int(row["free_avg"]) if row["free_avg"] is not None else None,
                    "free_max": int(row["free_max"]) if row["free_max"] is not None else None,
                    "sd_total": int(row["sd_total"]) if row["sd_total"] is not None else None,
                    "point_count": int(row["point_count"] or 0),
                }
            )
        return {"points": items, "latest": latest, "sample_count": len(items), "daily": daily}

    # —— 告警规则与评估 ——

    def _evaluate_rules(self, conn: sqlite3.Connection, cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """按规则计算当前激活告警；返回 {key: {type, level, message, detail, device_id}}。"""
        issues: dict[str, dict[str, Any]] = {}
        now = _now()

        device_rows = conn.execute("SELECT * FROM devices").fetchall()
        for dev in device_rows:
            device_id = str(dev["device_id"])
            last_seen = int(dev["last_seen_at"] or 0)
            age_sec = now - last_seen if last_seen else None
            offline = str(dev["status"]) == "offline" or (
                age_sec is not None and age_sec > cfg["alert.device_offline_after_sec"]
            )
            if offline:
                issues[f"offline:{device_id}"] = {
                    "type": "device_offline",
                    "level": "warning",
                    "message": "设备离线（心跳超时）",
                    "detail": {
                        "device_id": device_id,
                        "machine_state": str(dev["machine_state"] or "unknown"),
                        "last_seen_at": last_seen or None,
                        "age_sec": age_sec,
                    },
                    "device_id": device_id,
                }

            # 存储水位：阈值 >0 才评估；无快照数据不告警。
            if cfg["alert.device_storage_free_mb"] > 0:
                snap = conn.execute(
                    "SELECT sd_free, sd_total FROM device_storage_snapshots"
                    " WHERE device_id = ? ORDER BY captured_at DESC LIMIT 1",
                    (device_id,),
                ).fetchone()
                if snap is not None and snap["sd_total"] and int(snap["sd_total"]) > 0:
                    free = int(snap["sd_free"] or 0)
                    total = int(snap["sd_total"])
                    threshold_bytes = cfg["alert.device_storage_free_mb"] * 1024 * 1024
                    if free < threshold_bytes:
                        ratio = free / total
                        level = "critical" if ratio < 0.1 else "warning"
                        issues[f"storage_low:{device_id}"] = {
                            "type": "storage_low",
                            "level": level,
                            "message": f"SD 剩余空间低于阈值（{free / 1024**3:.1f} GiB / 共 {total / 1024**3:.1f} GiB）",
                            "detail": {"device_id": device_id, "sd_free": free, "sd_total": total, "threshold_mb": cfg["alert.device_storage_free_mb"]},
                            "device_id": device_id,
                        }

            # 任务连续失败：最近 N 条任务开头连续失败数达到阈值。
            recent = conn.execute(
                "SELECT state FROM device_tasks WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                (device_id, cfg["alert.device_consecutive_failures"]),
            ).fetchall()
            consecutive = 0
            for row in recent:
                if str(row["state"]) == "failed":
                    consecutive += 1
                else:
                    break
            if consecutive >= cfg["alert.device_consecutive_failures"]:
                issues[f"consecutive_failures:{device_id}"] = {
                    "type": "consecutive_failures",
                    "level": "warning",
                    "message": f"连续 {consecutive} 个任务失败",
                    "detail": {"device_id": device_id, "consecutive": consecutive},
                    "device_id": device_id,
                }

            # M1 通道健康：仅 suspect/backlog 进告警（sleeping 由既有 device_offline 覆盖，
            # 避免同一现场两条告警）；心跳过期一律交给离线规则，不在这里重复报。
            # 去重键 channel_health:{device_id}:{state}。
            heartbeat_fresh = (
                str(dev["status"] or "") == "online"
                and age_sec is not None
                and age_sec <= cfg["channel.stale_last_seen_sec"]
            )
            if cfg["channel.alert_enabled"] and heartbeat_fresh:
                gaps = self._channel_poll_gaps(conn, device_id, now - _LATENCY_DEFAULT_WINDOW_MIN * 60)
                phases = self._device_latency_phase_summary(
                    conn, now - _LATENCY_DEFAULT_WINDOW_MIN * 60
                ).get(device_id, {})
                pickup = phases.get("pickup") or {}
                report = phases.get("report") or {}
                channel = self._classify_channel_state(
                    online=str(dev["status"] or "") == "online",
                    last_seen_age_sec=age_sec,
                    gaps=gaps,
                    pickup_p50_sec=pickup.get("p50_sec"),
                    report_p50_sec=report.get("p50_sec"),
                    report_samples=int(report.get("sample_count") or 0),
                    pending=self._channel_pending(conn, device_id, now),
                    cfg=cfg,
                )
                channel_state = channel["state"]
                if channel_state in ("suspect", "backlog"):
                    issues[f"channel_health:{device_id}:{channel_state}"] = {
                        "type": f"channel_{channel_state}",
                        "level": "warning",
                        "message": (
                            "设备通道异常（网络/服务可疑）" if channel_state == "suspect" else "设备通道积压（回包偏慢）"
                        ),
                        "detail": {
                            "device_id": device_id,
                            "channel_state": channel_state,
                            "reason": channel["reason"],
                            "suggestion": channel["suggestion"],
                            "consecutive_anomalies": channel["consecutive_anomalies"],
                            "poll_gap": channel["poll_gap"],
                            "last_seen_age_sec": age_sec,
                        },
                        "device_id": device_id,
                    }

            # N1 设备时钟偏差：仅 warn（|中位偏差| ≥ clock.warn_sec 且样本 ≥2）才告警，
            # notice（真机 +16s 之类）只展示不动告警；去重键 device_clock_skew:{device_id}，冷却默认 12h。
            # 用 24h 窗口而非 30 分钟：设备 idle/休眠时近期无样本，不该让已成立的偏差告警被误清空。
            if cfg["clock.alert_enabled"]:
                clock_rows = conn.execute(
                    "SELECT clock_offset_sec, created_at, updated_at, reported_at FROM device_tasks"
                    " WHERE device_id = ? AND created_at >= ? AND clock_offset_sec IS NOT NULL"
                    " ORDER BY id DESC LIMIT 50",
                    (device_id, now - self._CLOCK_ALERT_WINDOW_MIN * 60),
                ).fetchall()
                clock_ts = self._time_sync_summary(clock_rows, cfg)
                if (
                    clock_ts is not None
                    and clock_ts["sample_count"] >= 2
                    and clock_ts["status"] == "warn"
                ):
                    offset = float(clock_ts["offset_sec"])
                    direction = "快" if offset > 0 else "慢"
                    issues[f"device_clock_skew:{device_id}"] = {
                        "type": "device_clock_skew",
                        "level": "warning",
                        "message": f"设备时钟偏差过大（{direction} {abs(offset):.0f}s，阈值 {cfg['clock.warn_sec']}s）",
                        "detail": {
                            "device_id": device_id,
                            "offset_sec": clock_ts["offset_sec"],
                            "abs_max_sec": clock_ts["abs_max_sec"],
                            "sample_count": clock_ts["sample_count"],
                            "last_at": clock_ts["last_at"],
                            "thresholds": clock_ts["thresholds"],
                        },
                        "device_id": device_id,
                    }

        # 崩溃事件：去重窗口内出现的 device_crash 告警（同错误码/Program ID 合并）。
        crash_window = max(60, cfg["alert.device_cooldown_minutes"] * 60)
        crashes = conn.execute(
            "SELECT device_id, detail, level, message, created_at FROM device_events"
            " WHERE event_type = 'device_crash' AND created_at >= ? ORDER BY id DESC",
            (now - crash_window,),
        ).fetchall()
        for crash in crashes:
            try:
                detail = json.loads(crash["detail"]) if crash["detail"] else {}
            except (ValueError, TypeError):
                detail = {}
            device_id = str(crash["device_id"])
            error_code = str(detail.get("error_code") or "-")
            program_id = str(detail.get("program_id") or "-")
            key = f"crash:{device_id}:{error_code}:{program_id}"
            if key in issues:
                continue
            issues[key] = {
                "type": "device_crash",
                "level": str(crash["level"] or "warning"),
                "message": str(crash["message"] or "设备崩溃事件"),
                "detail": {"device_id": device_id, **detail},
                "device_id": device_id,
            }

        # 转换失败率 / 耗时异常：按设备在窗口内 job 样本评估。
        by_device: dict[str, list[sqlite3.Row]] = {}
        job_rows = conn.execute(
            "SELECT id, device_id, state, convert_state, convert_started_at, updated_at, error, convert_error"
            " FROM device_download_jobs WHERE created_at >= ?",
            (now - cfg["alert.device_offline_after_sec"] * 10,),
        ).fetchall()
        for row in job_rows:
            by_device.setdefault(str(row["device_id"]), []).append(row)
        min_samples = cfg["alert.device_min_samples"]
        for device_id, rows in by_device.items():
            done = sum(1 for r in rows if str(r["state"]) == "done")
            failed = sum(1 for r in rows if str(r["state"]) == "failed")
            denominator = done + failed
            if denominator >= min_samples:
                fail_rate = failed / denominator
                if fail_rate >= cfg["alert.device_convert_fail_rate"]:
                    issues[f"convert_fail_rate:{device_id}"] = {
                        "type": "convert_fail_rate",
                        "level": "warning",
                        "message": f"转换失败率 {fail_rate:.0%}（{failed}/{denominator}），高于阈值 {cfg['alert.device_convert_fail_rate']:.0%}",
                        "detail": {"device_id": device_id, "failed": failed, "sample": denominator, "fail_rate": round(fail_rate, 4)},
                        "device_id": device_id,
                    }
            durations = [
                float(int(r["updated_at"] or 0) - int(r["convert_started_at"]))
                for r in rows
                if str(r["state"]) == "done" and r["convert_started_at"] is not None
            ]
            if len(durations) >= min_samples and cfg["alert.device_convert_duration_sec"] > 0:
                avg_duration = sum(durations) / len(durations)
                if avg_duration > cfg["alert.device_convert_duration_sec"]:
                    issues[f"convert_duration_slow:{device_id}"] = {
                        "type": "convert_duration_slow",
                        "level": "warning",
                        "message": f"转换平均耗时 {avg_duration:.0f}s，高于阈值 {cfg['alert.device_convert_duration_sec']}s",
                        "detail": {"device_id": device_id, "avg_duration_sec": round(avg_duration, 1), "sample": len(durations)},
                        "device_id": device_id,
                    }
        return issues

    def evaluate_alerts(self) -> dict[str, Any]:
        """执行一轮告警评估：更新激活/恢复状态，按规则外发或落事件。返回摘要。"""
        with self._lock:
            conn = self._connect()
            try:
                cfg = self._config(conn)
                prev_state = read_setting(conn, "device_alert.state")
                if not isinstance(prev_state, dict):
                    prev_state = {}
                # 取值一次再判型：两次独立 .get 的判型不保证非空（规划 §3.3 根因）。
                prev_active = prev_state.get("active")
                if not isinstance(prev_active, dict):
                    prev_active = {}
                sent = prev_state.get("sent")
                if not isinstance(sent, dict):
                    sent = {}
                issues = self._evaluate_rules(conn, cfg)
            finally:
                conn.close()

            now = _now()
            cooldown_min = cfg["alert.device_cooldown_minutes"]
            offline_cooldown_min = max(cooldown_min, cfg["notify.device_offline_cooldown_minutes"])
            silenced = set(cfg["alert.device_silenced"])
            events: list[dict[str, Any]] = []
            new_sent = dict(sent)
            notifications: list[tuple[str, str, dict[str, Any], str]] = []

            def _cooldown_for(key: str, rule_type: Any) -> int:
                # 离线类告警走长冷却（设备心跳抖动时不再每 30 分钟提醒一次）
                if str(rule_type or "") == "device_offline" or str(key).startswith("offline:"):
                    return offline_cooldown_min
                # M1 通道健康：冷却默认 6h，避免休眠/网络抖动的通道告警反复刷屏
                if str(key).startswith("channel_health:") or str(rule_type or "").startswith("channel_"):
                    return _clamp(cfg["channel.alert_cooldown_minutes"], 30, 10080)
                # N1 设备时钟偏差：冷却默认 12h（偏差不会秒级变化，避免刷屏）
                if str(key).startswith("device_clock_skew:") or str(rule_type or "") == "device_clock_skew":
                    return _clamp(cfg["clock.alert_cooldown_minutes"], 30, 10080)
                return cooldown_min

            for key, issue in issues.items():
                prior = prev_active.get(key)
                key_cooldown = _cooldown_for(key, issue.get("type"))
                transition: str | None = None
                if not isinstance(prior, dict):
                    transition = "triggered"
                elif (
                    str(prior.get("type") or "") != str(issue.get("type") or "")
                    or str(prior.get("level") or "") != str(issue.get("level") or "")
                ):
                    # 仅按规则类型/级别判变更；告警文案里的年龄/容量等动态数字不触发重复外发
                    transition = "changed"
                else:
                    last_sent = int(sent.get(key) or 0)
                    if last_sent > 0 and now - last_sent >= key_cooldown * 60:
                        transition = "reminder"
                if transition is None:
                    continue
                # 冷却窗口内同一告警键不重复外发/落事件（含设备心跳抖动导致 offline→online→offline 反复）
                last_sent = int(sent.get(key) or 0)
                if last_sent > 0 and now - last_sent < key_cooldown * 60:
                    continue
                notifications.append((transition, key, issue, "active"))
            for key, prior in prev_active.items():
                if key in issues or not isinstance(prior, dict):
                    continue
                key_cooldown = _cooldown_for(key, prior.get("type"))
                last_sent = int(sent.get(key) or 0)
                if last_sent > 0 and now - last_sent < key_cooldown * 60:
                    continue
                notifications.append(
                    ("resolved", key, {**prior, "type": prior.get("type", "resolved")}, "resolved")
                )

            for transition, key, issue, mode in notifications:
                level = str(issue.get("level") or "warning")
                message = str(issue.get("message") or key)
                if mode == "resolved" and str(issue.get("type") or "") == "device_offline":
                    # 恢复通知不再复用「设备离线（心跳超时）」文案，避免恢复时误读为又离线
                    message = "设备恢复在线（心跳恢复）"
                if mode == "resolved" and str(issue.get("type") or "").startswith("channel_"):
                    message = "设备通道恢复（心跳与轮询间隔回到预算内）"
                if mode == "resolved" and str(issue.get("type") or "") == "device_clock_skew":
                    message = "设备时钟偏差恢复正常（|偏差| 回到阈值内）"
                device_id = str(issue.get("device_id") or "")
                persisted = False
                if not cfg["alert.device_enabled"]:
                    delivery = "disabled"
                elif key in silenced:
                    delivery = "skipped"
                elif self.notifier is None:
                    delivery = "unconfigured"
                else:
                    event = self.notifier.notify(
                        device_id=device_id,
                        event_type="device_alert",
                        level=level,
                        message=message,
                        detail={"alert_key": key, "alert_type": issue.get("type"), **issue.get("detail", {})},
                        dedup_key=key,
                    )
                    delivery = str(event.get("delivery") or "pending")
                    # NotificationService.notify 自己会落一条 device_events；这里避免重复再插一行
                    persisted = bool(event.get("id"))

                events.append(
                    {
                        "key": key,
                        "type": issue.get("type"),
                        "transition": transition,
                        "level": level,
                        "message": message,
                        "detail": issue.get("detail") or {},
                        "delivery": delivery,
                        # notifier 已落库时不重复写；仅 disabled/skipped/unconfigured 走本模块补录
                        "persisted": persisted,
                        "created_at": now,
                    }
                )
                if mode == "resolved":
                    new_sent.pop(key, None)
                else:
                    # 记录本次告警/冷却尝试时间：即使未发出（静默/未配置/被限流）也等冷却后再说，避免每轮刷屏
                    new_sent[key] = now

            active_out: dict[str, Any] = {}
            for key, issue in issues.items():
                active_out[key] = {
                    "type": issue.get("type"),
                    "level": issue.get("level"),
                    "message": issue.get("message"),
                    "detail": issue.get("detail") or {},
                    "device_id": issue.get("device_id"),
                    "silenced": key in silenced,
                }

            state = {"active": active_out, "sent": new_sent, "last_check": now}
            conn = self._connect()
            try:
                write_settings(conn, {"device_alert.state": state})
                # 告警触发/变更/提醒/恢复落 device_events，供时间线与审计追溯；无通知配置也留记录。
                # 已通过 NotificationService.notify 落库的事件不重复插入（events 里以 persisted 标记）。
                for event in events:
                    if event.get("persisted"):
                        continue
                    detail = {
                        "alert_key": event["key"],
                        "alert_type": event["type"],
                        "transition": event["transition"],
                        "delivery": event["delivery"],
                        **(event["detail"] or {}),
                    }
                    conn.execute(
                        "INSERT INTO device_events (device_id, event_type, level, message, detail, delivery, created_at)"
                        " VALUES (?, 'device_alert', ?, ?, ?, ?, ?)",
                        (
                            str(event.get("detail", {}).get("device_id") or ""),
                            event["level"],
                            redact(event["message"]),
                            json.dumps(detail, ensure_ascii=False),
                            event["delivery"],
                            now,
                        ),
                    )
                conn.commit()
            finally:
                conn.close()

            return {
                "enabled": cfg["alert.device_enabled"],
                "active_count": len(active_out),
                "active": active_out,
                "silenced": sorted(silenced),
                "events": events,
                "checked_at": now,
            }

    def alerts_status(self) -> dict[str, Any]:
        """只读告警状态：激活项、静默名单、最近事件、阈值与样本概览；不触发评估。"""
        conn = self._connect()
        try:
            cfg = self._config(conn)
            state = read_setting(conn, "device_alert.state")
            if not isinstance(state, dict):
                state = {}
            active = state.get("active")
            if not isinstance(active, dict):
                active = {}
            rows = conn.execute(
                "SELECT id, device_id, event_type, level, message, detail, delivery, created_at"
                " FROM device_events WHERE event_type = 'device_alert'"
                " ORDER BY id DESC LIMIT 50"
            ).fetchall()
            day_ago = _now() - 24 * 3600
            sample_summary = {
                "devices": int(conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"]),
                "recent_tasks": int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM device_tasks WHERE created_at >= ?", (day_ago,)
                    ).fetchone()["c"]
                ),
                "recent_jobs": int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM device_download_jobs WHERE created_at >= ?", (day_ago,)
                    ).fetchone()["c"]
                ),
                "recent_crashes": int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM device_events"
                        " WHERE event_type = 'device_crash' AND created_at >= ?",
                        (day_ago,),
                    ).fetchone()["c"]
                ),
                "storage_snapshots": int(
                    conn.execute("SELECT COUNT(*) AS c FROM device_storage_snapshots").fetchone()["c"]
                ),
            }
        finally:
            conn.close()
        events: list[dict[str, Any]] = []
        for row in rows:
            try:
                detail = json.loads(row["detail"]) if row["detail"] else {}
            except (ValueError, TypeError):
                detail = {}
            events.append(
                {
                    "id": int(row["id"]),
                    "device_id": str(row["device_id"]),
                    "event_type": str(row["event_type"]),
                    "level": str(row["level"]),
                    "message": str(row["message"]),
                    "detail": detail,
                    "delivery": str(row["delivery"]),
                    "created_at": int(row["created_at"]),
                }
            )
        return {
            "enabled": cfg["alert.device_enabled"],
            "webhook_configured": bool((self.settings.feishu_webhook or "").strip()),
            "active": active,
            "active_count": len(active),
            "silenced": sorted(set(cfg["alert.device_silenced"])),
            "thresholds": {
                "offline_after_sec": cfg["alert.device_offline_after_sec"],
                "storage_free_mb": cfg["alert.device_storage_free_mb"],
                "convert_fail_rate": cfg["alert.device_convert_fail_rate"],
                "min_samples": cfg["alert.device_min_samples"],
                "convert_duration_sec": cfg["alert.device_convert_duration_sec"],
                "consecutive_failures": cfg["alert.device_consecutive_failures"],
                "cooldown_minutes": cfg["alert.device_cooldown_minutes"],
                "offline_cooldown_minutes": cfg["notify.device_offline_cooldown_minutes"],
            },
            "sample_summary": sample_summary,
            "last_check": state.get("last_check"),
            "events": events,
        }
