"""操作审计日志：写操作入账、只读拒绝留痕、过滤查询与分片上传降噪。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import sign_headers

_ADMIN = "adep@foxmail.com"
_GUEST = "guest@example.test"


def _headers(method: str, path: str, email: str = _ADMIN) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    headers["X-Adep-Email"] = email
    return headers


def test_admin_write_is_audited_and_readonly_can_read_logs(client: TestClient) -> None:
    path = "/api/settings"
    response = client.put(
        path,
        json={"settings": {"bt.max_active_downloads": 2}},
        headers=_headers("PUT", path),
    )
    assert response.status_code == 200, response.text

    logs = client.get("/api/audit-logs", headers=_headers("GET", "/api/audit-logs", _GUEST))
    assert logs.status_code == 200, logs.text
    data = logs.json()
    assert data["items"], data
    latest = data["items"][0]
    assert latest["action"] == "settings.update"
    assert latest["action_label"] == "修改系统设置"
    assert latest["actor_email"] == _ADMIN
    assert latest["actor_role"] == "admin"
    assert latest["method"] == "PUT"
    assert latest["path"] == "/api/settings"
    assert latest["status_code"] == 200
    assert latest["result"] == "ok"
    assert any(item["value"] == "settings.update" for item in data["actions"])


def test_readonly_forbidden_write_is_audited_as_denied(client: TestClient) -> None:
    path = "/api/settings"
    denied = client.put(
        path,
        json={"settings": {"bt.max_active_downloads": 9}},
        headers=_headers("PUT", path, _GUEST),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "TSB_FORBIDDEN_READONLY"

    logs = client.get(
        "/api/audit-logs?result=denied",
        headers=_headers("GET", "/api/audit-logs?result=denied"),
    )
    items = logs.json()["items"]
    assert items
    row = items[0]
    assert row["action"] == "settings.update"
    assert row["actor_email"] == _GUEST
    assert row["actor_role"] == "readonly"
    assert row["status_code"] == 403
    assert row["result"] == "denied"


def test_audit_filters_and_validation(client: TestClient) -> None:
    # 产生两条不同类型的记录：管理员改设置（ok）+ 只读撤销分享被拒（denied）
    settings_path = "/api/settings"
    client.put(
        settings_path,
        json={"settings": {"bt.max_active_downloads": 1}},
        headers=_headers("PUT", settings_path),
    )
    share_path = "/api/shares/1"
    client.delete(share_path, headers=_headers("DELETE", share_path, _GUEST))

    all_logs = client.get("/api/audit-logs", headers=_headers("GET", "/api/audit-logs"))
    assert all_logs.status_code == 200
    assert all_logs.json()["total"] >= 2

    by_action = client.get(
        "/api/audit-logs?action=share.revoke",
        headers=_headers("GET", "/api/audit-logs?action=share.revoke"),
    )
    assert by_action.status_code == 200
    rows = by_action.json()["items"]
    assert rows and all(row["action"] == "share.revoke" for row in rows)
    assert rows[0]["target"] == "1"

    by_actor = client.get(
        f"/api/audit-logs?actor={_GUEST}",
        headers=_headers("GET", f"/api/audit-logs?actor={_GUEST}"),
    )
    assert by_actor.status_code == 200
    assert all(row["actor_email"] == _GUEST for row in by_actor.json()["items"])

    bad_limit = client.get(
        "/api/audit-logs?limit=0", headers=_headers("GET", "/api/audit-logs?limit=0")
    )
    assert bad_limit.status_code == 400
    bad_limit_text = client.get(
        "/api/audit-logs?limit=abc", headers=_headers("GET", "/api/audit-logs?limit=abc")
    )
    assert bad_limit_text.status_code == 400


def test_audit_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/audit-logs")
    assert response.status_code == 401


def test_upload_chunk_writes_are_skipped(client: TestClient) -> None:
    before = client.get(
        "/api/audit-logs", headers=_headers("GET", "/api/audit-logs")
    ).json()["total"]
    path = "/api/library/uploads/missing-upload/chunk?offset=0"
    response = client.put(
        path,
        content=b"x" * 16,
        headers=_headers("PUT", path),
    )
    assert response.status_code >= 400
    after = client.get(
        "/api/audit-logs", headers=_headers("GET", "/api/audit-logs")
    ).json()["total"]
    assert after == before


def test_logout_is_audited(client: TestClient) -> None:
    path = "/api/auth/logout"
    response = client.post(path, json={"redirect": "/games"}, headers=_headers("POST", path, _GUEST))
    assert response.status_code == 200, response.text
    logs = client.get(
        "/api/audit-logs?action=auth.logout",
        headers=_headers("GET", "/api/audit-logs?action=auth.logout"),
    )
    assert logs.status_code == 200
    rows = logs.json()["items"]
    assert rows and rows[0]["actor_email"] == _GUEST
    assert rows[0]["actor_role"] == "readonly"
    assert rows[0]["result"] == "ok"