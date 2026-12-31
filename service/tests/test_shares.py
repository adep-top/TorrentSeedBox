from __future__ import annotations

import os
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.engine import FakeTorrentEngine, TorrentFile
from app.errors import ApiError
from app.shares import ShareService
from tests.conftest import app_for, delete_confirmed, direct_headers, sign_headers

BTIH = "c" * 40
MAGNET = f"magnet:?xt=urn:btih:{BTIH}&dn=Demo"
BASE = "http://[2001:db8:6ce9:8200::1]:18080"


def _signed(method: str, path: str, *, direct: bool = False) -> dict[str, str]:
    headers = sign_headers(method=method, path=path)
    if direct:
        headers.update(direct_headers(BASE))
    return headers


def _setup_task(
    client: TestClient,
    settings: Settings,
    engine: FakeTorrentEngine,
    *,
    files: dict[str, bytes] | None = None,
    title: str = "Demo",
    complete: bool = True,
) -> dict[str, Any]:
    response = client.post(
        "/api/tasks",
        json={"magnet": MAGNET, "title": title},
        headers=_signed("POST", "/api/tasks"),
    )
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    directory = settings.data_dir / BTIH
    directory.mkdir(parents=True, exist_ok=True)
    entries: list[TorrentFile] = []
    for relative, content in (files or {}).items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        entries.append(TorrentFile(path=relative, size=len(content)))
    if entries and complete:
        engine.complete(BTIH, files=entries)
    return task


def _create_share(
    client: TestClient,
    task_id: int,
    payload: dict[str, Any] | None = None,
    *,
    direct: bool = False,
) -> dict[str, Any]:
    path = f"/api/tasks/{task_id}/share"
    response = client.post(
        path, json=payload or {}, headers=_signed("POST", path, direct=direct)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _share_list(client: TestClient, *, direct: bool = False) -> list[dict[str, Any]]:
    response = client.get(
        "/api/shares", headers=_signed("GET", "/api/shares", direct=direct)
    )
    assert response.status_code == 200
    return response.json()["items"]


def test_create_share_with_direct_base_list_and_revoke(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"a.bin": b"0123456789"})
    share = _create_share(client, task["id"], direct=True)
    token = share["token"]
    assert share["page_url"] == f"https://box.adep.top/s/{token}"
    assert share["direct_url"] == f"{BASE}/s/{token}"
    assert share["token"] != "" and share["task_id"] == task["id"]
    assert share["enabled"] is True and share["status"] == "active"
    assert share["password_required"] is False
    assert share["download_count"] == 0 and share["traffic_bytes"] == 0
    assert share["task_title"] == "Demo"

    with_direct = _share_list(client, direct=True)
    assert with_direct[0]["direct_url"] == f"{BASE}/s/{token}"
    without_direct = _share_list(client, direct=False)
    assert without_direct[0]["direct_url"] == ""

    revoke_path = f"/api/shares/{share['id']}"
    revoked = delete_confirmed(client, revoke_path, _signed("DELETE", revoke_path, direct=True))
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["enabled"] is False

    page = client.get(f"/s/{token}")
    assert page.status_code == 404
    assert page.json()["error"]["code"] == "TSB_SHARE_NOT_FOUND"
    file_response = client.get(f"/s/{token}/a.bin")
    assert file_response.status_code == 404
    assert file_response.json()["error"]["code"] == "TSB_SHARE_NOT_FOUND"

    missing = delete_confirmed(client, "/api/shares/9999", _signed("DELETE", "/api/shares/9999"))
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TSB_SHARE_NOT_FOUND"

    tasks = client.get("/api/tasks", headers=_signed("GET", "/api/tasks")).json()["items"]
    assert tasks[0]["active_share_count"] == 0
    assert tasks[0]["share_enabled"] is False


def test_create_share_validation(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine)
    path = f"/api/tasks/{task['id']}/share"
    for payload, code in (
        ({"password": 123}, "TSB_INVALID_REQUEST"),
        ({"password": "x" * 129}, "TSB_INVALID_REQUEST"),
        ({"download_limit": -1}, "TSB_INVALID_REQUEST"),
        ({"download_limit": True}, "TSB_INVALID_REQUEST"),
        ({"download_limit": "fast"}, "TSB_INVALID_REQUEST"),
        ({"expires_in_days": -1}, "TSB_INVALID_REQUEST"),
        ({"expires_in_days": 99999}, "TSB_INVALID_REQUEST"),
        ({"expires_in_days": "x"}, "TSB_INVALID_REQUEST"),
        ({"max_downloads": 0}, "TSB_INVALID_REQUEST"),
        ({"max_downloads": True}, "TSB_INVALID_REQUEST"),
    ):
        response = client.post(
            path, json=payload, headers=_signed("POST", path)
        )
        assert response.status_code == 400, payload
        assert response.json()["error"]["code"] == code

    bad_json = client.post(
        path,
        content=b"not-json{",
        headers={**_signed("POST", path), "content-type": "application/json"},
    )
    assert bad_json.status_code == 400

    missing = client.post(
        "/api/tasks/9999/share", json={}, headers=_signed("POST", "/api/tasks/9999/share")
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TSB_TASK_NOT_FOUND"

    now = int(time.time())
    timed = _create_share(client, task["id"], {"expires_in_days": 1, "max_downloads": 5})
    assert timed["expires_at"] is not None
    assert now + 86400 - 5 <= timed["expires_at"] <= now + 86400 + 5
    assert timed["status"] == "active"

    unsigned = client.post(path, json={})
    assert unsigned.status_code == 401


def test_share_page_lists_files_with_direct_and_relative_links(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    files = {"folder/电影 file.bin": b"0123456789"}
    task = _setup_task(client, settings, engine, files=files, title="Demo Game")
    share = _create_share(client, task["id"])
    token = share["token"]
    encoded = "folder/%E7%94%B5%E5%BD%B1%20file.bin"

    # 即使 Hub 注入有效 IPv6 直连基地址，分享页仍输出相对链接（域名访问走 IPv4/Hub，
    # IPv6 直连地址访问时相对链接自然解析到 IPv6 字面量）。
    direct_page = client.get(f"/s/{token}", headers=direct_headers(BASE))
    assert direct_page.status_code == 200
    assert direct_page.headers["content-type"].startswith("text/html")
    assert direct_page.headers["cache-control"] == "no-store"
    assert 'data-mode="relative"' in direct_page.text
    assert f'href="/s/{token}"' in direct_page.text
    assert BASE not in direct_page.text
    assert "Demo Game" in direct_page.text
    assert "100.0%" in direct_page.text
    assert f'href="/s/{token}/{encoded}"' in direct_page.text
    assert "10 B" in direct_page.text
    # 公开落地页需带开源仓库入口（源码链接）
    assert "源码已开源" in direct_page.text
    assert "adep-top/TorrentSeedBox" in direct_page.text

    relative_page = client.get(f"/s/{token}")
    assert relative_page.status_code == 200
    assert 'data-mode="relative"' in relative_page.text
    assert f'href="/s/{token}/{encoded}"' in relative_page.text
    assert "/assets/" not in relative_page.text


def test_share_page_falls_back_to_filesystem_scan_and_metadata_pending(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={}, title="Scan")
    directory = settings.data_dir / BTIH
    (directory / "sub").mkdir(parents=True, exist_ok=True)
    (directory / "sub" / "sample.dat").write_bytes(b"12345")
    share = _create_share(client, task["id"])
    page = client.get(f"/s/{share['token']}")
    assert page.status_code == 200
    assert f'href="/s/{share["token"]}/sub/sample.dat"' in page.text
    assert "5 B" in page.text

    # 空目录且元数据未就绪时提示等待
    other_btih = "d" * 40
    other_task = client.post(
        "/api/tasks",
        json={"magnet": f"magnet:?xt=urn:btih:{other_btih}&dn=Waiting", "title": "Waiting"},
        headers=_signed("POST", "/api/tasks"),
    ).json()["task"]
    other_share = _create_share(client, other_task["id"])
    waiting = client.get(f"/s/{other_share['token']}")
    assert waiting.status_code == 200
    assert "种子元数据尚未就绪" in waiting.text


def test_download_full_head_and_counts(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"dir/a b.bin": b"0123456789"})
    share = _create_share(client, task["id"])
    token = share["token"]
    url = f"/s/{token}/dir/a%20b.bin"

    head = client.head(url)
    assert head.status_code == 200
    assert head.headers["content-type"] == "application/octet-stream"
    assert head.headers["content-length"] == "10"
    assert head.headers["accept-ranges"] == "bytes"
    assert head.headers["cache-control"] == "no-store"
    assert head.headers["etag"].startswith('"')
    assert "last-modified" in head.headers
    assert "filename*=UTF-8''a%20b.bin" in head.headers["content-disposition"]
    assert head.content == b""
    after_head = _share_list(client)[0]
    assert after_head["download_count"] == 0 and after_head["traffic_bytes"] == 0

    full = client.get(url)
    assert full.status_code == 200
    assert full.content == b"0123456789"
    assert full.headers["content-length"] == "10"
    assert "content-range" not in full.headers
    after_get = _share_list(client)[0]
    assert after_get["download_count"] == 1
    assert after_get["traffic_bytes"] == 10
    assert after_get["last_access_at"] is not None

    head_again = client.head(url)
    assert head_again.status_code == 200
    assert _share_list(client)[0]["download_count"] == 1


def test_range_requests_and_if_range(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    content = bytes(range(10))
    task = _setup_task(client, settings, engine, files={"r.bin": content})
    share = _create_share(client, task["id"])
    token = share["token"]
    url = f"/s/{token}/r.bin"

    first = client.get(url, headers={"Range": "bytes=0-3"})
    assert first.status_code == 206
    assert first.content == content[0:4]
    assert first.headers["content-range"] == "bytes 0-3/10"
    assert first.headers["content-length"] == "4"

    tail_open = client.get(url, headers={"Range": "bytes=7-"})
    assert tail_open.status_code == 206
    assert tail_open.content == content[7:]
    assert tail_open.headers["content-range"] == "bytes 7-9/10"

    suffix = client.get(url, headers={"Range": "bytes=-3"})
    assert suffix.status_code == 206
    assert suffix.content == content[-3:]
    assert suffix.headers["content-range"] == "bytes 7-9/10"

    clamped = client.get(url, headers={"Range": "bytes=8-100"})
    assert clamped.status_code == 206
    assert clamped.content == content[8:]
    assert clamped.headers["content-range"] == "bytes 8-9/10"

    count_before_416 = _share_list(client)[0]["download_count"]
    for bad in ("bytes=10-", "bytes=5-2", "bytes=-0"):
        response = client.get(url, headers={"Range": bad})
        assert response.status_code == 416, bad
        assert response.headers["content-range"] == "bytes */10"
        assert response.json()["error"]["code"] == "TSB_RANGE_NOT_SATISFIABLE"
    assert _share_list(client)[0]["download_count"] == count_before_416

    # 非法/多段 Range 按无 Range 处理（200 整文件）
    for ignored in ("bytes=abc", "bytes=0-1,3-4", "bytes=-", "items=0-1"):
        response = client.get(url, headers={"Range": ignored})
        assert response.status_code == 200, ignored
        assert response.content == content

    head_range = client.head(url, headers={"Range": "bytes=2-5"})
    assert head_range.status_code == 206
    assert head_range.headers["content-range"] == "bytes 2-5/10"
    assert head_range.headers["content-length"] == "4"
    assert head_range.content == b""

    etag = head_range.headers["etag"]
    matched = client.get(url, headers={"Range": "bytes=0-1", "If-Range": etag})
    assert matched.status_code == 206
    assert matched.content == content[0:2]
    stale = client.get(url, headers={"Range": "bytes=0-1", "If-Range": '"stale"'})
    assert stale.status_code == 200
    assert stale.content == content


def test_share_expiry_exhaustion_and_revoke_statuses(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"f.bin": b"abcd"})
    limited = _create_share(client, task["id"], {"max_downloads": 1})
    token = limited["token"]
    url = f"/s/{token}/f.bin"
    assert client.head(url).status_code == 200
    assert _share_list(client)[0]["download_count"] == 0
    ok = client.get(url)
    assert ok.status_code == 200 and ok.content == b"abcd"
    exhausted = client.get(url)
    assert exhausted.status_code == 410
    assert exhausted.json()["error"]["code"] == "TSB_SHARE_EXHAUSTED"
    page_exhausted = client.get(f"/s/{token}")
    assert page_exhausted.status_code == 410
    assert page_exhausted.json()["error"]["code"] == "TSB_SHARE_EXHAUSTED"

    expiring = _create_share(client, task["id"])
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE share_links SET expires_at = ? WHERE token = ?",
            (int(time.time()) - 10, expiring["token"]),
        )
    finally:
        conn.close()
    expired_page = client.get(f"/s/{expiring['token']}")
    assert expired_page.status_code == 410
    assert expired_page.json()["error"]["code"] == "TSB_SHARE_EXPIRED"
    expired_file = client.get(f"/s/{expiring['token']}/f.bin")
    assert expired_file.status_code == 410
    assert expired_file.json()["error"]["code"] == "TSB_SHARE_EXPIRED"

    assert client.get("/s/unknown_token_value").status_code == 404
    assert client.get("/s/bad.token").status_code == 404


def test_download_path_traversal_and_symlink_rejected(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"ok.bin": b"safe"})
    secret = settings.data_root / "secret.txt"
    secret.write_bytes(b"TOP-SECRET")
    share = _create_share(client, task["id"])
    token = share["token"]

    encoded_traversal = client.get(f"/s/{token}/%2e%2e%2fsecret.txt")
    assert encoded_traversal.status_code in (400, 404)
    assert b"TOP-SECRET" not in encoded_traversal.content
    assert encoded_traversal.json()["error"]["code"] in (
        "TSB_INVALID_PATH",
        "TSB_SHARE_FILE_NOT_FOUND",
        "TSB_NOT_FOUND",
    )

    task_dir = settings.data_dir / BTIH
    link = task_dir / "link.bin"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pass
    else:
        escaped = client.get(f"/s/{token}/link.bin")
        assert escaped.status_code == 400
        assert escaped.json()["error"]["code"] == "TSB_INVALID_PATH"
        assert b"TOP-SECRET" not in escaped.content

    missing = client.get(f"/s/{token}/missing.bin")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TSB_SHARE_FILE_NOT_FOUND"

    app = app_for(client)
    service = ShareService(settings, app.state.tasks)
    task_dict = {"btih": BTIH, "save_path": f"data/{BTIH}"}
    for bad in ("../secret.txt", "/etc/passwd", "a//b", "a\\b", "", ".", "a/../b"):
        with pytest.raises(ApiError) as caught:
            service.resolve_download_path(task_dict, bad)
        assert caught.value.status == 400
        assert caught.value.code in ("TSB_INVALID_PATH", "TSB_SHARE_FILE_NOT_FOUND")


def test_delete_task_removes_its_shares(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"x.bin": b"x"})
    share = _create_share(client, task["id"])
    path = f"/api/tasks/{task['id']}?delete_data=false"
    deleted = delete_confirmed(client, path, _signed("DELETE", path))
    assert deleted.status_code == 200
    assert client.get(f"/s/{share['token']}").status_code == 404
    assert _share_list(client) == []


def test_password_protected_share_verification_and_cookie(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(
        client, settings, engine, files={"folder/secret.bin": b"hello-password"}, title="Locked Game"
    )
    share = _create_share(client, task["id"], {"password": "s3cret-pass"}, direct=True)
    token = share["token"]
    assert share["password_required"] is True
    assert share["download_limit"] == 0

    # 明文密码不入库
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT password_hash FROM share_links WHERE token = ?", (token,)
        ).fetchone()
    finally:
        conn.close()
    stored = str(row["password_hash"])
    assert stored.startswith("pbkdf2_sha256$")
    assert "s3cret-pass" not in stored

    # 未验证：页面仅展示验证入口，不泄露标题/文件名/下载链接
    gate = client.get(f"/s/{token}", headers=direct_headers(BASE))
    assert gate.status_code == 200
    assert gate.headers["content-type"].startswith("text/html")
    assert 'id="share-password-form"' in gate.text
    assert f'action="/s/{token}/verify"' in gate.text
    assert "Locked Game" not in gate.text
    assert "secret.bin" not in gate.text
    assert "/assets/" not in gate.text

    # 未验证下载/HEAD 均被拒绝
    file_url = f"/s/{token}/folder/secret.bin"
    denied = client.get(file_url)
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "TSB_SHARE_PASSWORD_REQUIRED"
    denied_head = client.head(file_url)
    assert denied_head.status_code == 401
    assert denied_head.content == b""
    assert _share_list(client)[0]["download_count"] == 0

    # 表单错误密码：401 HTML 带错误提示；JSON 错误密码：401 JSON
    wrong_form = client.post(f"/s/{token}/verify", data={"password": "nope"})
    assert wrong_form.status_code == 401
    assert 'id="share-password-error"' in wrong_form.text
    assert "secret.bin" not in wrong_form.text
    wrong_json = client.post(f"/s/{token}/verify", json={"password": "nope"})
    assert wrong_json.status_code == 401
    assert wrong_json.json()["error"]["code"] == "TSB_SHARE_PASSWORD_INVALID"

    # 表单正确密码：303 回分享页并种下 Path=/s/{token} HttpOnly Cookie
    verified = client.post(
        f"/s/{token}/verify", data={"password": "s3cret-pass"}, follow_redirects=False
    )
    assert verified.status_code == 303
    assert verified.headers["location"] == f"/s/{token}"
    set_cookie = verified.headers["set-cookie"]
    assert set_cookie.startswith("tsb_s_")
    assert "Path=/s/" + token in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie.replace("Lax", "lax")
    assert "s3cret-pass" not in set_cookie

    # Cookie 生效后：分享页完整渲染，下载成功并计数
    page = client.get(f"/s/{token}")
    assert page.status_code == 200
    assert "Locked Game" in page.text
    assert f'/s/{token}/folder/secret.bin' in page.text
    assert 'id="share-password-form"' not in page.text
    downloaded = client.get(file_url)
    assert downloaded.status_code == 200
    assert downloaded.content == b"hello-password"
    listed = _share_list(client)[0]
    assert listed["download_count"] == 1
    assert listed["traffic_bytes"] == len(b"hello-password")

    # JSON 验证路径（另一个无 Cookie 客户端）
    from app.main import create_app
    from tests.conftest import TEST_SECRET

    other_settings = Settings(
        data_root=settings.data_root,
        gateway_secret=TEST_SECRET,
        gateway_max_skew_sec=60,
        public_base_url=settings.public_base_url,
    )
    # 复用同一个 app（同一 engine）避免重复初始化；仅用裸 TestClient 清除 Cookie
    with TestClient(create_app(other_settings, engine=engine)) as fresh:
        assert fresh.get(file_url).status_code == 401
        ok_json = fresh.post(f"/s/{token}/verify", json={"password": "s3cret-pass"})
        assert ok_json.status_code == 200
        assert ok_json.json() == {"verified": True, "password_required": True}
        assert fresh.get(file_url).status_code == 200
        bad_body = fresh.post(
            f"/s/{token}/verify",
            content=b"not-json",
            headers={"content-type": "application/json"},
        )
        assert bad_body.status_code == 400

    # 无密码分享的 verify 直接回分享页
    open_share = _create_share(client, task["id"])
    plain = client.post(f"/s/{open_share['token']}/verify", data={"password": "x"}, follow_redirects=False)
    assert plain.status_code == 303
    assert plain.headers["location"] == f"/s/{open_share['token']}"


def test_per_share_download_limit_validation_and_effective_limit(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"speed.bin": b"0123456789"})
    share = _create_share(client, task["id"], {"download_limit": 262144})
    token = share["token"]
    assert share["download_limit"] == 262144
    listed = _share_list(client)[0]
    assert listed["download_limit"] == 262144

    app = app_for(client)
    service = ShareService(settings, app.state.tasks)
    plan = service.build_download_plan(token, "speed.bin", {}, count_download=False)
    assert plan.download_limit == 262144

    # 全局限速非零时取较小值；全局更大时仍用单分享；单分享为 0 跟随全局
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'share.global_download_limit'",
            ("131072",),
        )
    finally:
        conn.close()
    plan_both = service.build_download_plan(token, "speed.bin", {}, count_download=False)
    assert plan_both.download_limit == 131072

    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'share.global_download_limit'",
            ("1048576",),
        )
    finally:
        conn.close()
    plan_share_smaller = service.build_download_plan(token, "speed.bin", {}, count_download=False)
    assert plan_share_smaller.download_limit == 262144

    follow = _create_share(client, task["id"])
    plan_follow = service.build_download_plan(follow["token"], "speed.bin", {}, count_download=False)
    assert plan_follow.download_limit == 1048576

    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'share.global_download_limit'",
            ("0",),
        )
    finally:
        conn.close()
    plan_only_share = service.build_download_plan(token, "speed.bin", {}, count_download=False)
    assert plan_only_share.download_limit == 262144
    limited_download = client.get(f"/s/{token}/speed.bin")
    assert limited_download.status_code == 200
    assert limited_download.content == b"0123456789"


def test_share_password_locked_after_repeated_failures(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    from app.shares import _PASSWORD_MAX_ATTEMPTS

    task = _setup_task(
        client, settings, engine, files={"folder/secret.bin": b"hello"}, title="Locked"
    )
    share = _create_share(client, task["id"], {"password": "right-pass"}, direct=True)
    token = share["token"]
    path = f"/s/{token}/verify"

    # 阈值内的失败均为 401
    for _ in range(_PASSWORD_MAX_ATTEMPTS):
        resp = client.post(path, json={"password": "wrong"})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "TSB_SHARE_PASSWORD_INVALID"

    # 达到阈值后再尝试：JSON 429 锁定
    locked_json = client.post(path, json={"password": "wrong"})
    assert locked_json.status_code == 429
    assert locked_json.json()["error"]["code"] == "TSB_SHARE_PASSWORD_LOCKED"

    # HTML 分支同样 429，展示锁定文案
    locked_form = client.post(path, data={"password": "wrong"})
    assert locked_form.status_code == 429
    assert "失败尝试过多" in locked_form.text


def test_share_password_success_resets_failure_count(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    from app.shares import _PASSWORD_MAX_ATTEMPTS

    task = _setup_task(
        client, settings, engine, files={"folder/secret.bin": b"hello"}, title="Locked"
    )
    share = _create_share(client, task["id"], {"password": "right-pass"}, direct=True)
    token = share["token"]
    path = f"/s/{token}/verify"

    # 先失败两次
    for _ in range(2):
        resp = client.post(path, json={"password": "wrong"})
        assert resp.status_code == 401

    # 成功验证后清零计数
    ok = client.post(path, json={"password": "right-pass"})
    assert ok.status_code == 200
    assert ok.json()["verified"] is True

    # 再失败两次，未达阈值，不应锁定
    for _ in range(2):
        resp = client.post(path, json={"password": "wrong"})
        assert resp.status_code == 401
    assert _PASSWORD_MAX_ATTEMPTS > 2


def test_share_concurrency_limit_rejects_excess_and_releases_slot(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"conc.bin": b"0123456789"})
    share = _create_share(client, task["id"])
    token = share["token"]
    app = app_for(client)
    service = ShareService(settings, app.state.tasks)

    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'share.max_concurrent_downloads'",
            ("2",),
        )
    finally:
        conn.close()

    # 两个并发槽被占用
    service.build_download_plan(token, "conc.bin", {}, count_download=True)
    service.build_download_plan(token, "conc.bin", {}, count_download=True)
    assert service.active_downloads(token) == 2

    # 第三个下载请求被并发上限拒绝
    with pytest.raises(ApiError) as exc:
        service.build_download_plan(token, "conc.bin", {}, count_download=True)
    assert exc.value.status == 429
    assert exc.value.code == "TSB_SHARE_CONCURRENCY_LIMIT"

    # 释放槽位后可再次占用
    service.release(token)
    service.release(token)
    assert service.active_downloads(token) == 0
    service.build_download_plan(token, "conc.bin", {}, count_download=True)
    assert service.active_downloads(token) == 1
    service.release(token)


def test_share_per_share_concurrent_overrides_global(
    client: TestClient, engine: FakeTorrentEngine, settings: Settings
) -> None:
    task = _setup_task(client, settings, engine, files={"conc.bin": b"0123456789"})
    conn = connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE settings SET value = ? WHERE key = 'share.max_concurrent_downloads'",
            ("5",),
        )
    finally:
        conn.close()

    scoped = _create_share(client, task["id"], {"max_concurrent": 1})
    app = app_for(client)
    service = ShareService(settings, app.state.tasks)
    scoped_row, _ = service.resolve_share(scoped["token"])
    assert service.effective_max_concurrent(scoped_row) == 1

    unlimited = _create_share(client, task["id"])
    unlimited_row, _ = service.resolve_share(unlimited["token"])
    assert service.effective_max_concurrent(unlimited_row) == 5


def test_share_concurrent_value_validation(client: TestClient, engine: FakeTorrentEngine, settings: Settings) -> None:
    task = _setup_task(client, settings, engine, files={"conc.bin": b"x"})
    path = f"/api/tasks/{task['id']}/share"
    bad = client.post(path, json={"max_concurrent": -1}, headers=_signed("POST", path))
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "TSB_INVALID_REQUEST"

    bad_bool = client.post(path, json={"max_concurrent": True}, headers=_signed("POST", path))
    assert bad_bool.status_code == 400


def test_public_pages_carry_open_source_footer() -> None:
    """landing / 密码验证 / 分享三类独立页面都必须带开源源码链接。"""
    from app.web.share import (
        render_landing_page,
        render_share_page,
        render_share_password_form,
    )

    pages = {
        "landing": render_landing_page(),
        "verify": render_share_password_form("tok"),
        "share": render_share_page("tok", context={"files": [], "task": {}, "share": {}}),
    }
    for name, html_text in pages.items():
        assert "源码已开源" in html_text, name
        assert "https://github.com/adep-top/TorrentSeedBox" in html_text, name

