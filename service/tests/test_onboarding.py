"""I3 多设备接入向导单测（docs/17 §I I3）。

覆盖：
- 模板字段齐全且为占位符；响应/审计/夹具不含真实 token 或 token 哈希；
- 自检三态（等待心跳 / 已连通 / 超时失败）与错误码排查文案；
- 权限矩阵三档（匿名 401 / 只读拒绝 / 管理员允许）+ 审计落库断言；
- 全部用 tmp_path 本地夹具，不连真机、不写生产库。
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.onboarding import PLACEHOLDER_TOKEN, self_check, wizard_template
from tests.conftest import sign_headers

ADMIN_EMAIL = "adep@foxmail.com"
READONLY_EMAIL = "guest@example.test"


@pytest.fixture()
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def _headers(method: str, path: str, email: str) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def _admin_create_device(client: TestClient, name: str = "测试 Switch") -> dict[str, Any]:
    resp = client.post("/api/devices", json={"name": name}, headers=sign_headers(method="POST", path="/api/devices"))
    assert resp.status_code == 201, resp.text
    return resp.json()


def _set_last_seen(settings: Settings, device_id: str, last_seen: int | None) -> None:
    conn = connect(settings.db_path)
    try:
        conn.execute("UPDATE devices SET last_seen_at = ? WHERE device_id = ?", (last_seen, device_id))
        conn.commit()
    finally:
        conn.close()


# —— 通用模板：占位符 / 字段 / 步骤 / 错误码 ——


def test_template_is_placeholder_only_and_viewable_by_readonly(client: TestClient) -> None:
    # 匿名 401
    anon = client.get("/api/devices/onboarding/template")
    assert anon.status_code == 401

    # 只读身份 200（向导说明可见）
    readonly = client.get("/api/devices/onboarding/template", headers=_headers("GET", "/api/devices/onboarding/template", READONLY_EMAIL))
    assert readonly.status_code == 200, readonly.text
    body = readonly.json()

    assert PLACEHOLDER_TOKEN in body["conf_template"]
    keys = {field["key"] for field in body["fields"]}
    assert keys == {"platform_url", "device_id", "token", "poll_interval_s", "tls_verify", "ca_bundle_path"}
    assert body["sd_steps"]
    assert body["sd_files"]
    codes = {item["code"] for item in body["troubleshooting"]}
    assert codes == {"400", "401", "404", "timeout"}
    assert body["token_note"]

    # 管理员同样可读
    admin = client.get("/api/devices/onboarding/template", headers=_headers("GET", "/api/devices/onboarding/template", ADMIN_EMAIL))
    assert admin.status_code == 200
    assert admin.json()["conf_template"] == body["conf_template"]


def test_template_contains_no_real_secret(settings: Settings) -> None:
    template = wizard_template(platform_url="https://box.example.invalid")
    raw = repr(template)
    assert "tsbd_" not in raw
    assert "secret" not in raw.lower()
    assert "password" not in raw.lower()


# —— 自检三态（服务层纯函数） ——


def test_self_check_waiting_when_never_heartbeat() -> None:
    row = {"last_seen_at": None, "firmware": "", "machine_state": "unknown", "status": "offline"}
    result = self_check(row, now=int(time.time()))
    assert result["state"] == "waiting"
    assert result["age_sec"] is None
    assert result["troubleshooting"]


def test_self_check_connected_within_ttl() -> None:
    now = int(time.time())
    row = {"last_seen_at": now - 10, "firmware": "v48", "machine_state": "idle", "status": "online"}
    result = self_check(row, now=now)
    assert result["state"] == "connected"
    assert result["age_sec"] == 10
    assert result["firmware"] == "v48"


def test_self_check_failed_after_timeout() -> None:
    now = int(time.time())
    row = {"last_seen_at": now - 600, "firmware": "v48", "machine_state": "idle", "status": "offline"}
    result = self_check(row, now=now)
    assert result["state"] == "failed"
    assert result["age_sec"] == 600
    advice = {item["code"]: item["advice"] for item in result["troubleshooting"]}
    assert "401" in advice and "Token" in advice["401"]
    assert "timeout" in advice


def test_self_check_timeout_reason_is_human_readable() -> None:
    now = int(time.time())
    row = {"last_seen_at": now - 17669, "firmware": "v48", "machine_state": "idle", "status": "offline"}
    result = self_check(row, now=now)
    assert result["state"] == "failed"
    reason = result["reasons"][0]
    assert "4 小时 54 分钟前" in reason
    assert "秒前" not in reason
    assert str(result["timeout_sec"]) in reason


def test_wizard_texts_have_no_markdown_backticks() -> None:
    payload = wizard_template(platform_url="https://box.adep.top")
    for step in payload["sd_steps"]:
        assert "`" not in step["detail"], step["title"]
    for field in payload["fields"]:
        assert "`" not in field["description"], field["key"]
    for item in payload["troubleshooting"]:
        assert "`" not in item["advice"], item["code"]


# —— 设备向导状态接口：权限矩阵 + 三态 ——


def test_onboarding_state_permission_matrix(settings: Settings, client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    path = f"/api/devices/{device_id}/onboarding"

    anon = client.get(path)
    assert anon.status_code == 401

    readonly = client.get(path, headers=_headers("GET", path, READONLY_EMAIL))
    assert readonly.status_code == 200, readonly.text
    assert readonly.json()["onboarding"]["state"] == "waiting"

    admin = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL))
    assert admin.status_code == 200
    assert admin.json()["device"]["device_id"] == device_id

    missing = client.get("/api/devices/sw-missing/onboarding", headers=_headers("GET", "/api/devices/sw-missing/onboarding", READONLY_EMAIL))
    assert missing.status_code == 404


def test_onboarding_state_reflects_real_heartbeat(settings: Settings, client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    token = created["token"]
    path = f"/api/devices/{device_id}/onboarding"

    # 待接入：无心跳
    waiting = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL)).json()
    assert waiting["onboarding"]["state"] == "waiting"
    assert waiting["bundle"]["download_url"] == f"/api/devices/{device_id}/bundle"
    assert waiting["config"]["has_config"] is True

    # 设备心跳上线
    hb = client.post(
        "/api/devices/me/heartbeat",
        json={"machine_state": "idle", "firmware": "v48"},
        headers={"X-Device-Token": token},
    )
    assert hb.status_code == 200, hb.text
    connected = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL)).json()
    assert connected["onboarding"]["state"] == "connected"
    assert connected["onboarding"]["firmware"] == "v48"

    # 人为把心跳时间推到过去 → 超时失败
    _set_last_seen(settings, device_id, int(time.time()) - 600)
    failed = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL)).json()
    assert failed["onboarding"]["state"] == "failed"
    assert failed["onboarding"]["reasons"]


# —— 向导 conf 模板下载：门禁 + 审计 + 无真实 token ——


def test_onboarding_conf_download_permission_matrix_and_audit(settings: Settings, client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    real_token = created["token"]
    path = f"/api/devices/{device_id}/onboarding/conf"

    anon = client.get(path)
    assert anon.status_code == 401

    readonly = client.get(path, headers=_headers("GET", path, READONLY_EMAIL))
    assert readonly.status_code == 403
    assert readonly.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    admin = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL))
    assert admin.status_code == 200, admin.text
    conf = admin.text
    assert f"device_id={device_id}" in conf
    assert PLACEHOLDER_TOKEN in conf
    assert f"token={real_token}" not in conf
    assert real_token not in conf
    assert "tsbd_" not in conf
    assert admin.headers["cache-control"] == "no-store"

    # 审计落库：动作 + 目标设备 id，detail 不含真实 token
    logs = client.get("/api/audit-logs", headers=_headers("GET", "/api/audit-logs", ADMIN_EMAIL)).json()["items"]
    onboarding_rows = [row for row in logs if row["action"] == "device.onboarding_conf_download"]
    assert onboarding_rows, "向导 conf 下载未写入审计"
    row = onboarding_rows[-1]
    assert row["target"] == device_id
    assert row["result"] == "ok"
    assert real_token not in row["detail"]
    assert real_token not in repr(row)


def test_onboarding_conf_missing_device_403_for_readonly_and_404_admin(client: TestClient) -> None:
    readonly = client.get(
        "/api/devices/sw-missing/onboarding/conf",
        headers=_headers("GET", "/api/devices/sw-missing/onboarding/conf", READONLY_EMAIL),
    )
    assert readonly.status_code == 403  # 管理员门禁先于存在性校验
    admin = client.get(
        "/api/devices/sw-missing/onboarding/conf",
        headers=_headers("GET", "/api/devices/sw-missing/onboarding/conf", ADMIN_EMAIL),
    )
    assert admin.status_code == 404


def test_onboarding_state_response_excludes_token_fields(settings: Settings, client: TestClient) -> None:
    created = _admin_create_device(client)
    device_id = created["device"]["device_id"]
    real_token = created["token"]
    path = f"/api/devices/{device_id}/onboarding"
    body = client.get(path, headers=_headers("GET", path, ADMIN_EMAIL)).json()
    raw = repr(body)
    assert real_token not in raw
    assert "token_hash" not in body and "token_enc" not in body
