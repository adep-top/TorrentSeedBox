#!/usr/bin/env python3
"""设备健康视觉 E2E 夹具服务（docs/17 §P P1）：隔离库 + 四类通道状态 + 时钟三档样本。

由 `service/web/e2e/health-panel-visual.mjs` 启动，职责与 `serve_fixture.py` 一致
（gateway 鉴权头 + FakeTorrentEngine + 本地已构建前端），区别是**只种健康面板相关样本**：

- 通道健康四态各一台设备：``sw-e2e-ok`` / ``sw-e2e-sleeping`` / ``sw-e2e-suspect`` /
  ``sw-e2e-backlog``（休眠那台用生产 #95/#96 的 1848s 停摆间隔回放，且样本落在 30 分钟窗口外）；
- 设备时钟偏差三档：ok（<1s）/ notice（约 −17s，与生产 v49 现场一致）/ warn（约 300s）；
- 固件分组：当前固件 v49、旧固件 v48、以及 ``device_firmware`` 为 NULL 的历史未知行；
- 一台设备带磁力任务时间线与最近活动事件（设备详情折叠子面板视觉走查用）。

数据全部合成，不连真机、不读生产库；库在调用方给的临时 data_root 里，跑完由调用方删除。

用法：python e2e/serve_health_fixture.py <port> <data_root> <static_dir>
环境变量：TSB_E2E_SECRET（缺省用脚本内置测试密钥）
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parents[2]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import uvicorn  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import connect, initialize_database, write_settings  # noqa: E402
from app.engine import FakeTorrentEngine  # noqa: E402
from app.main import create_app  # noqa: E402

DEFAULT_SECRET = "e2e-gateway-secret-0123456789"


def _token_hash(device_id: str) -> str:
    return hashlib.sha256(f"e2e-token::{device_id}".encode()).hexdigest()


def _seed_device(
    conn,
    *,
    device_id: str,
    name: str,
    hostname: str,
    status: str,
    firmware: str,
    last_seen: int,
    machine_state: str,
    battery: int,
    charging: int,
    sd_free: int,
    sd_total: int,
) -> None:
    conn.execute(
        "INSERT INTO devices (device_id, token_hash, token_hint, name, hostname, source, capabilities,"
        " created_at, last_seen_at, status, firmware, machine_state, battery, charging, sd_free,"
        " sd_total, sd_mounted, state_updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'self', '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
        (
            device_id,
            _token_hash(device_id),
            device_id[-4:],
            name,
            hostname,
            last_seen - 86400,
            last_seen,
            status,
            firmware,
            machine_state,
            battery,
            charging,
            sd_free,
            sd_total,
            last_seen,
        ),
    )


def _seed_task(
    conn,
    *,
    device_id: str,
    now: int,
    qc_gap: int,
    picked_after: int,
    report_after: int,
    firmware: str | None,
    clock_offset: float | None,
    title: str = "E2E 健康样本",
) -> None:
    """种一条终态任务：created/picked/reported 三个锚点决定 pickup/report 阶段样本。"""
    created = now - qc_gap
    picked = created + picked_after if picked_after >= 0 else None
    reported = (picked or created) + report_after
    poll_gap = picked_after if picked_after >= 0 else None
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, state,"
        " result_code, result_msg, detail, retries, created_at, updated_at, reported_at,"
        " device_firmware, picked_at, poll_gap_sec, clock_offset_sec)"
        " VALUES (?, 'install', ?, ?, '', '{}', 'done', 0, 'PUSH ok', '{}', 0, ?, ?, ?, ?, ?, ?, ?)",
        (
            device_id,
            "0100e2e00000000",
            title,
            created,
            reported,
            reported,
            firmware,
            picked,
            poll_gap,
            clock_offset,
        ),
    )


def _seed_history_task(
    conn,
    *,
    device_id: str,
    created_at: int,
    gap: int | None,
    clock_offset: float | None,
    picked_after: int = 2,
    report_after: int = 1,
    firmware: str | None = "v49",
) -> None:
    """种一条历史任务（channel_trend 按天聚合用）：锚点与时钟偏差显式落库。"""
    picked = created_at + picked_after
    reported = picked + report_after
    conn.execute(
        "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, state,"
        " result_code, result_msg, detail, retries, created_at, updated_at, reported_at,"
        " device_firmware, picked_at, poll_gap_sec, clock_offset_sec)"
        " VALUES (?, 'install', ?, 'E2E 趋势历史样本', '', '{}', 'done', 0, 'PUSH ok', '{}', 0,"
        " ?, ?, ?, ?, ?, ?, ?)",
        (
            device_id,
            "0100e2e00000000",
            created_at,
            reported,
            reported,
            firmware,
            picked,
            gap,
            clock_offset,
        ),
    )


def _seed_trend_history(conn, now: int) -> None:
    """Q2：跨 7 天的通道趋势样本（ok/suspect/sleeping/backlog + 时钟偏差），供趋势条出数。

    历史行均落在各设备当天的早段，不影响 30 分钟窗口的当下通道分类断言。
    """
    day_sec = 86400
    for day_ago in range(6, -1, -1):
        day_ts = now - day_ago * day_sec + 3600  # 当天 01:00（上海口径下稳定落在自然日）
        # 正常样本 ×2（gap 4/6）+ 时钟偏差 −16s
        for gap in (4, 6):
            _seed_history_task(
                conn,
                device_id="sw-e2e-ok",
                created_at=day_ts,
                gap=gap,
                clock_offset=-16.0,
            )
        # 3 天前：1 条可疑间隔（140s > 3× 预算 84s）
        if day_ago == 3:
            _seed_history_task(
                conn,
                device_id="sw-e2e-ok",
                created_at=day_ts + 600,
                gap=140,
                clock_offset=-16.0,
            )
        # 5 天前：1 条停摆间隔（1848s ≥ 休眠阈值 300s）
        if day_ago == 5:
            _seed_history_task(
                conn,
                device_id="sw-e2e-ok",
                created_at=day_ts + 600,
                gap=1848,
                clock_offset=-19.0,
            )
        # 2 天前：积压设备 3 条慢回包（90s > 60s 阈值，拾取 4s 正常；无 gap 样本）→ backlog 样本
        if day_ago == 2:
            for index in range(3):
                _seed_history_task(
                    conn,
                    device_id="sw-e2e-backlog",
                    created_at=day_ts + index * 300,
                    gap=None,
                    clock_offset=0.8,
                    picked_after=4,
                    report_after=90,
                    firmware="v48",
                )


def seed_health_fixture(settings: Settings) -> None:
    now = int(time.time())
    conn = connect(settings.db_path)
    try:
        gib = 1024**3
        # ① ok：心跳新鲜（4s）+ 轮询间隔在设计预算内（28s）
        _seed_device(
            conn,
            device_id="sw-e2e-ok",
            name="客厅 Switch（正常）",
            hostname="e2e-ok",
            status="online",
            firmware="v49",
            last_seen=now - 4,
            machine_state="awake",
            battery=88,
            charging=1,
            sd_free=21 * gib,
            sd_total=32 * gib,
        )
        # 时钟三档：ok（<5s，见积压设备） / notice（约 −16s，与生产 v49 现场一致，见正常设备） /
        # warn（≥120s，见可疑设备）。样本数按「中位数落在 notice 档」配比：5 条 −16s 主导，
        # 3 条 0.8s 与 1 条 300s 不改变中位数档位。
        for index, gap in enumerate((10, 3, 9, 12, 6)):
            _seed_task(
                conn,
                device_id="sw-e2e-ok",
                now=now,
                qc_gap=180 + index,
                picked_after=gap,
                report_after=1,
                firmware="v49",
                clock_offset=-17.0 if index == 0 else -16.0,
            )
        # 历史未知固件行：device_firmware=NULL（旧行不回填），不参与 poll_gap 统计
        _seed_task(
            conn,
            device_id="sw-e2e-ok",
            now=now,
            qc_gap=150,
            picked_after=-1,
            report_after=10,
            firmware=None,
            clock_offset=None,
            title="E2E 历史未知固件行",
        )

        # ② sleeping：生产 #95/#96 现场回放（心跳停 1h + 上次轮询间隔 1848s，样本在 30min 窗口外）
        _seed_device(
            conn,
            device_id="sw-e2e-sleeping",
            name="卧室 Switch（休眠）",
            hostname="e2e-sleeping",
            status="offline",
            firmware="v49",
            last_seen=now - 3600,
            machine_state="sleeping",
            battery=64,
            charging=0,
            sd_free=12 * gib,
            sd_total=32 * gib,
        )
        _seed_task(
            conn,
            device_id="sw-e2e-sleeping",
            now=now,
            qc_gap=4200,
            picked_after=1848,
            report_after=0,
            firmware="v49",
            clock_offset=-19.0,
            title="E2E 休眠前最后一次任务",
        )

        # ③ suspect：心跳新鲜（3s）但轮询间隔连续超 3× 预算（84s）
        _seed_device(
            conn,
            device_id="sw-e2e-suspect",
            name="书房 Switch（可疑）",
            hostname="e2e-suspect",
            status="online",
            firmware="v49",
            last_seen=now - 3,
            machine_state="awake",
            battery=47,
            charging=0,
            sd_free=8 * gib,
            sd_total=32 * gib,
        )
        # 单样本即可判 suspect（gap 140s > 3× 预算 84s），且只留 1 条 300s 偏差样本，
        # 避免把全局 time_sync 的中位数抬出 notice 档
        _seed_task(
            conn,
            device_id="sw-e2e-suspect",
            now=now,
            qc_gap=900,
            picked_after=140,
            report_after=2,
            firmware="v49",
            clock_offset=300.0,
            title="E2E 可疑样本",
        )

        # ④ backlog：拾取正常（4s）但回包中位超阈值（90s），旧固件 v48 代理锚点
        _seed_device(
            conn,
            device_id="sw-e2e-backlog",
            name="店里的 Switch（积压）",
            hostname="e2e-backlog",
            status="online",
            firmware="v48",
            last_seen=now - 5,
            machine_state="awake",
            battery=72,
            charging=0,
            sd_free=15 * gib,
            sd_total=32 * gib,
        )
        for index in range(3):
            _seed_task(
                conn,
                device_id="sw-e2e-backlog",
                now=now,
                qc_gap=900 + index * 40,
                picked_after=4,
                report_after=90,
                firmware="v48",
                clock_offset=0.8,
                title="E2E 积压样本",
            )

        # 设备详情折叠子面板：磁力任务时间线 + 最近活动
        cur = conn.execute(
            "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding,"
            " total_size, downloaded_bytes, uploaded_bytes, added_at, started_at, completed_at,"
            " updated_at, share_enabled, notes)"
            " VALUES (?, 0, ?, ?, '', 'seeding', 1, 1, ?, ?, 0, ?, ?, ?, ?, 1, '')",
            (
                "e" * 40,
                "E2E 时间线游戏",
                "magnet:?xt=urn:btih:" + "e" * 40,
                3_400_000_000,
                3_400_000_000,
                now - 900,
                now - 880,
                now - 600,
                now - 600,
            ),
        )
        torrent_task_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO device_download_jobs (device_id, torrent_task_id, title, title_id, state,"
            " device_task_id, ticket_hash, file_name, source_format, converted_format, convert_state,"
            " convert_error, convert_mode, convert_progress, convert_bytes, convert_total,"
            " convert_started_at, error, created_at, updated_at)"
            " VALUES ('sw-e2e-ok', ?, ?, '0100e2e00000000', 'done', NULL, '', 'e2e-demo.nsp',"
            " 'nsp', 'nsp', 'none', '', 'after_download', 0.0, 0, 0, NULL, '', ?, ?)",
            (torrent_task_id, "E2E 时间线游戏", now - 900, now - 600),
        )
        job_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO device_job_stage_events (job_id, stage, event, at, meta_json) VALUES (?,?,?,?,?)",
            [
                (job_id, "download", "enter", now - 900, "{}"),
                (job_id, "download", "finish", now - 880, "{}"),
                (job_id, "dispatch", "enter", now - 860, "{}"),
                (job_id, "dispatch", "finish", now - 800, "{}"),
                (job_id, "install", "finish", now - 700, '{"result_code": 0, "retries": 0}'),
            ],
        )
        conn.executemany(
            "INSERT INTO device_events (device_id, event_type, level, message, detail, delivery,"
            " dedup_key, created_at) VALUES (?,?,?,?,?,?,?,?)",
            [
                ("sw-e2e-ok", "heartbeat_timeout", "warning", "设备心跳超时（休眠中）", "{}", "pending", "", now - 3600),
                ("sw-e2e-ok", "heartbeat", "info", "设备恢复在线", "{}", "delivered", "", now - 3300),
                ("sw-e2e-sleeping", "heartbeat_timeout", "warning", "设备心跳超时（休眠中）", "{}", "pending", "", now - 3500),
            ],
        )
        # Q2 通道健康趋势：跨 7 天历史样本（在既有当下状态种子之后、提交之前种入）
        _seed_trend_history(conn, now)
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("用法：serve_health_fixture.py <port> <data_root> <static_dir>")
    port = int(sys.argv[1])
    data_root = Path(sys.argv[2]).resolve()
    static_dir = Path(sys.argv[3]).resolve()
    secret = os.environ.get("TSB_E2E_SECRET", DEFAULT_SECRET)
    settings = Settings(
        data_root=data_root,
        gateway_secret=secret,
        gateway_max_skew_sec=300,
        public_base_url=f"http://127.0.0.1:{port}",
        static_dir=static_dir,
        auth_hub_url="http://127.0.0.1:9",
        admin_emails=frozenset({"admin@e2e.test"}),
    )
    # 夹具仅种合成数据：关闭真实磁盘预留阈值，避免本机剩余空间不足拦截合成种子
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.min_free_space_gb": 0})
    finally:
        conn.close()
    engine = FakeTorrentEngine(settings)
    # 磁力任务面板的字节数来自 tasks 与内存引擎快照的对齐：不注册快照时同步循环会把
    # 合成任务改回 fetching_metadata/0 B（截图里会出现「0 B / 0 B」这种无意义数值）。
    engine.set_snapshot(
        "e" * 40,
        state="seeding",
        name="E2E 时间线游戏",
        has_metadata=True,
        progress=1.0,
        total_size=3_400_000_000,
        downloaded_bytes=3_400_000_000,
    )
    app = create_app(settings, engine=engine)
    seed_health_fixture(settings)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
