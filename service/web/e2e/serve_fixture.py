#!/usr/bin/env python3
"""本地 E2E 夹具服务：gateway 鉴权模式 + FakeTorrentEngine + 本地已构建前端。

由 `service/web/e2e/readonly-audit.mjs` 启动；浏览器请求由 Playwright 路由按邮箱补签
`X-Adep-*` 网关身份头，从而在无 Hub / 无 libtorrent 的本机环境复现管理员与只读账号。

用法：python e2e/serve_fixture.py <port> <data_root> <static_dir>
环境变量：TSB_E2E_SECRET（缺省用脚本内置测试密钥）
"""

from __future__ import annotations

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
from app.devices import DeviceService  # noqa: E402
from app.engine import FakeTorrentEngine  # noqa: E402
from app.main import create_app  # noqa: E402


def seed_e2e_job(settings: Settings) -> None:
    """种入一条已完成的合成下载/安装任务（I1 时间线面板 e2e 渲染断言用，不走真实设备）。

    事件锚点为相对当前时间的合成区间；不写入票据/URL/密钥明文。
    """
    now = int(time.time())
    devices = DeviceService(settings)
    conn = connect(settings.db_path)
    try:
        devices.register(device_id="sw-e2e-job", hostname="e2e-switch", firmware="v48")
        conn.execute("UPDATE devices SET last_seen_at = ? WHERE device_id = ?", (now, "sw-e2e-job"))
        cur = conn.execute(
            "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding,"
            " total_size, downloaded_bytes, uploaded_bytes, added_at, started_at, completed_at,"
            " updated_at, share_enabled, notes)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("f" * 40, 0, "E2E 时间线游戏", "magnet:?xt=urn:btih:" + "f" * 40, "", "seeding", 1, 1,
             1_234_567, 1_234_567, 0, now - 300, now - 300, now - 250, now - 250, 1, ""),
        )
        torrent_task_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO device_tasks (device_id, action, title_id, title, nsp_url, params, state,"
            " result_code, result_msg, detail, retries, created_at, updated_at, reported_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("sw-e2e-job", "install", "010081a00ee62000", "E2E 时间线游戏", "", "{}", "done",
             0, "PUSH dl=1200 1200 install rc=0 ok", "{}", 0, now - 240, now - 180, now - 180),
        )
        install_task_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO device_download_jobs (device_id, torrent_task_id, title, title_id, state,"
            " device_task_id, ticket_hash, file_name, source_format, converted_format, convert_state,"
            " convert_error, convert_mode, convert_progress, convert_bytes, convert_total,"
            " convert_started_at, error, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("sw-e2e-job", torrent_task_id, "E2E 时间线游戏", "010081a00ee62000", "done",
             install_task_id, "", "timeline-demo.nsp", "nsp", "nsp", "none", "", "after_download",
             0.0, 0, 0, None, "", now - 300, now - 180),
        )
        job_id = cur.lastrowid
        events = [
            (job_id, "download", "enter", now - 300, "{}"),
            (job_id, "download", "finish", now - 250, "{}"),
            (job_id, "dispatch", "enter", now - 240, "{}"),
            (job_id, "dispatch", "finish", now - 200, "{}"),
            (job_id, "install", "finish", now - 180, '{"result_code": 0, "retries": 0}'),
        ]
        conn.executemany(
            "INSERT INTO device_job_stage_events (job_id, stage, event, at, meta_json) VALUES (?,?,?,?,?)",
            events,
        )
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("用法：serve_fixture.py <port> <data_root> <static_dir>")
    port = int(sys.argv[1])
    data_root = Path(sys.argv[2]).resolve()
    static_dir = Path(sys.argv[3]).resolve()
    secret = os.environ.get("TSB_E2E_SECRET", "e2e-gateway-secret-0123456789")
    settings = Settings(
        data_root=data_root,
        gateway_secret=secret,
        gateway_max_skew_sec=300,
        public_base_url=f"http://127.0.0.1:{port}",
        static_dir=static_dir,
        auth_hub_url="http://127.0.0.1:9",
        admin_emails=frozenset({"admin@e2e.test"}),
    )
    # 夹具仅种入合成数据：关闭真实磁盘预留阈值（bt.min_free_space_gb），避免本机剩余空间
    # 不足 50 GB 时拦截 /api/tasks 等合成种子；不改动生产默认值。
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.min_free_space_gb": 0})
    finally:
        conn.close()
    app = create_app(settings, engine=FakeTorrentEngine(settings))
    seed_e2e_job(settings)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()