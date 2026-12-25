#!/usr/bin/env python3
"""权限矩阵 E2E 夹具服务（docs/17 §R R2）：隔离临时库 + gateway 鉴权 + FakeTorrentEngine。

职责与 `serve_fixture.py` 一致（本地 gateway、无 Hub / 无真实 libtorrent 会话、前端产物由
调用方传入 `static_dir`），区别是只种权限矩阵探测需要的最小合成样本：

- 一台自注册设备 ``sw-e2e-perm``（设备级 GET/写路由的探测目标，token 仅留在夹具库内）；
- 一条已入库的合成下载任务（任务列表/详情/暂停/恢复/重校验/删除链路探测目标）；
- 一份本地上游目录文件（源列表/创建/同步/删除链路探测目标）。

全部数据合成，不连真机、不读生产库；库落在调用方给的临时 data_root，跑完由调用方删除。

用法：python e2e/serve_permission_fixture.py <port> <data_root> <static_dir>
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

DEFAULT_SECRET = "e2e-gateway-secret-0123456789"

PERM_DEVICE_ID = "sw-e2e-perm"
PERM_BTIH = "d" * 40


def seed_permission_fixture(settings: Settings) -> None:
    """种入权限探测最小样本；不写入真实票据/URL/密钥明文。"""
    now = int(time.time())
    devices = DeviceService(settings)
    # 预配设备（provisioned）：token_enc 已落库，config/bundle/onboarding-conf 可正常生成；
    # 设备 id 由服务端生成，e2e 脚本经 `/api/devices` 读取首条拿到。
    devices.create_device("E2E 权限设备", created_by="e2e")

    conn = connect(settings.db_path)
    try:
        # 本地上游目录文件（源列表/同步链路样本；内容为一条公开占位条目）
        local_dir = settings.data_root / "local"
        local_dir.mkdir(parents=True, exist_ok=True)
        (local_dir / "permission.json").write_text(
            '[{"title": "E2E 权限样本", "size": "1.00 GB", '
            f'"magnet": "magnet:?xt=urn:btih:{PERM_BTIH}", "topic_id": "p1", '
            '"genre": "Action", "cover": ""}]',
            encoding="utf-8",
        )
        conn.execute(
            "INSERT INTO tasks (btih, topic_id, title, magnet, save_path, state, wanted, seeding,"
            " total_size, downloaded_bytes, uploaded_bytes, added_at, started_at, completed_at,"
            " updated_at, share_enabled, notes)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                PERM_BTIH,
                0,
                "E2E 权限样本任务",
                "magnet:?xt=urn:btih:" + PERM_BTIH,
                "",
                "seeding",
                1,
                1,
                1_000_000_000,
                1_000_000_000,
                0,
                now - 600,
                now - 600,
                now - 300,
                now - 300,
                1,
                "",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("用法：serve_permission_fixture.py <port> <data_root> <static_dir>")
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
    # 夹具仅种合成数据：关闭真实磁盘预留阈值，避免本机剩余空间不足拦截合成种子；不改生产默认值。
    initialize_database(settings)
    conn = connect(settings.db_path)
    try:
        write_settings(conn, {"bt.min_free_space_gb": 0})
    finally:
        conn.close()
    engine = FakeTorrentEngine(settings)
    engine.set_snapshot(
        PERM_BTIH,
        state="seeding",
        name="E2E 权限样本任务",
        has_metadata=True,
        progress=1.0,
        total_size=1_000_000_000,
        downloaded_bytes=1_000_000_000,
    )
    app = create_app(settings, engine=engine)
    seed_permission_fixture(settings)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
