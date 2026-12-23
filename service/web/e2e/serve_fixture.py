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
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parents[2]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import uvicorn  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import connect, initialize_database, write_settings  # noqa: E402
from app.engine import FakeTorrentEngine  # noqa: E402
from app.main import create_app  # noqa: E402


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
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()