from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import direct_headers, sign_headers


def _btih(number: int) -> str:
    return f"{number:040x}"


def _entry(
    topic_id: str, title: str, btih: str | None, *, size: str = "1.00 GB", **extra: Any
) -> dict[str, Any]:
    magnet = f"magnet:?xt=urn:btih:{btih}&dn=demo" if btih is not None else ""
    data: dict[str, Any] = {
        "title": title,
        "size": size,
        "magnet": magnet,
        "topic_id": topic_id,
        "url": f"https://example.test/topic/{topic_id}",
        "genre": "Action",
        "developer": "Dev",
        "description": f"desc {topic_id}",
        "cover": f"https://example.test/cover/{topic_id}.jpg",
        "screenshots": [f"https://example.test/shot/{topic_id}.jpg"],
    }
    data.update(extra)
    return data


def _write_catalog(settings: Settings, relative: str, entries: list[Any]) -> Path:
    path = settings.data_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return path


def _create_source(client: TestClient, *, name: str, url: str, priority: int = 100) -> dict[str, Any]:
    response = client.post(
        "/api/catalog/sources",
        json={"name": name, "type": "local_file", "url": url, "priority": priority},
        headers=sign_headers(method="POST", path="/api/catalog/sources"),
    )
    assert response.status_code == 201, response.text
    return response.json()["source"]


def _post(client: TestClient, path: str, body: dict[str, Any] | None = None):
    return client.post(path, json=body, headers=sign_headers(method="POST", path=path))


def _put(client: TestClient, path: str, body: dict[str, Any]):
    return client.put(path, json=body, headers=sign_headers(method="PUT", path=path))


def _get(client: TestClient, path: str, headers: dict[str, str] | None = None):
    merged = sign_headers(path=path)
    merged.setdefault("Accept-Encoding", "identity")
    if headers:
        merged.update(headers)
    return client.get(path, headers=merged)


def _head(client: TestClient, path: str, headers: dict[str, str] | None = None):
    merged = sign_headers(method="HEAD", path=path)
    merged.setdefault("Accept-Encoding", "identity")
    if headers:
        merged.update(headers)
    return client.head(path, headers=merged)


def test_publish_rebuild_files_etag_304_head_and_diff(
    client: TestClient, settings: Settings
) -> None:
    entries = [
        _entry(
            "1001",
            "Game One [NSZ]",
            _btih(1),
            size="2.50 GB",
            languages="中文",
            title_id="010000000001000",
        ),
        _entry("1002", "Game Two [NSP]", _btih(2), size="500 MB"),
        _entry("1003", "No Magnet", None),
    ]
    _write_catalog(settings, "local/main.json", entries)
    _create_source(client, name="Main", url="local/main.json")

    disabled_auto = _put(client, "/api/publish/settings", {"auto_publish": False})
    assert disabled_auto.status_code == 200
    assert disabled_auto.json()["auto_publish"] is False

    sync = _post(client, "/api/catalog/sync").json()
    assert sync["ok"] is True
    assert sync["aggregate"]["item_count"] == 3
    assert sync["publish"] is None
    not_published = client.get("/catalog/zh_hans/ZH_Hans_catalog.json")
    assert not_published.status_code == 404
    assert not_published.json()["error"]["code"] == "TSB_CATALOG_NOT_FOUND"
    before = _get(client, "/api/publish").json()
    assert before["items"][0]["published"] is False
    assert before["enabled"] is True
    assert before["languages"] == ["zh_hans"]
    assert before["catalog"]["item_count"] == 3

    rebuild = _post(client, "/api/publish/rebuild")
    assert rebuild.status_code == 200
    rebuild_body = rebuild.json()
    summary = rebuild_body["rebuild"]
    assert summary["changed"] is True
    assert summary["tombstones"] == []
    lang_summary = summary["languages"]["zh_hans"]
    assert lang_summary["file_name"] == "ZH_Hans_catalog.json"
    assert lang_summary["catalog_changed"] is True
    assert lang_summary["diff_changed"] is True
    assert lang_summary["item_count"] == 2
    etag = lang_summary["etag"]
    diff_etag = lang_summary["diff_etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert diff_etag.startswith('"') and diff_etag.endswith('"')
    publish = rebuild_body["publish"]
    item = publish["items"][0]
    assert item["published"] is True
    assert item["item_count"] == 2
    assert item["etag"] == etag
    assert item["diff_etag"] == diff_etag
    assert item["client_url"] == "https://box.adep.top/catalog/zh_hans/ZH_Hans_catalog.json"
    assert item["diff_url"] == "https://box.adep.top/catalog/zh_hans/catalog_diff.json"
    assert item["direct_client_url"] is None

    exports_dir = settings.exports_dir / "zh_hans"
    catalog_file = exports_dir / "ZH_Hans_catalog.json"
    diff_file = exports_dir / "catalog_diff.json"
    assert catalog_file.is_file()
    assert diff_file.is_file()

    # 整包：字段透传、exported topic_id、排除无合法 magnet 条目
    response = _get(client, "/catalog/zh_hans/ZH_Hans_catalog.json")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert response.headers["etag"] == etag
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["last-modified"]
    catalog_bytes = response.content
    exported = json.loads(catalog_bytes)
    assert len(exported) == 2
    assert [entry["topic_id"] for entry in exported] == ["1001", "1002"]
    assert exported[0]["title"] == "Game One [NSZ]"
    assert exported[0]["languages"] == "中文"
    assert exported[0]["title_id"] == "010000000001000"
    assert exported[0]["screenshots"] == ["https://example.test/shot/1001.jpg"]
    assert exported[0]["size"] == "2.50 GB"

    # If-None-Match → 304
    not_modified = _get(
        client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-None-Match": etag}
    )
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == etag
    assert not_modified.headers["cache-control"] == "no-cache"
    weak = _get(
        client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-None-Match": f"W/{etag}"}
    )
    assert weak.status_code == 304
    wildcard = _get(
        client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-None-Match": "*"}
    )
    assert wildcard.status_code == 304
    mismatched = _get(
        client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-None-Match": '"nope"'}
    )
    assert mismatched.status_code == 200
    assert mismatched.content == catalog_bytes

    # If-Modified-Since → 304 / 200
    last_modified = response.headers["last-modified"]
    ims = _get(
        client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-Modified-Since": last_modified}
    )
    assert ims.status_code == 304
    ims_old = _get(
        client,
        "/catalog/zh_hans/ZH_Hans_catalog.json",
        {"If-Modified-Since": "Mon, 01 Jan 2000 00:00:00 GMT"},
    )
    assert ims_old.status_code == 200

    # HEAD：无 body，保留长度/ETag/Last-Modified
    head = _head(client, "/catalog/zh_hans/ZH_Hans_catalog.json")
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == str(len(catalog_bytes))
    assert head.headers["etag"] == etag
    assert head.headers["content-type"] == "application/json; charset=utf-8"
    head_304 = _head(client, "/catalog/zh_hans/ZH_Hans_catalog.json", {"If-None-Match": etag})
    assert head_304.status_code == 304
    assert head_304.content == b""

    # diff：结构、语言 key、与整包一致
    diff_response = _get(client, "/catalog/zh_hans/catalog_diff.json")
    assert diff_response.status_code == 200
    assert diff_response.headers["etag"] == diff_etag
    diff = json.loads(diff_response.content)
    assert diff["version"] == 1
    assert diff["deleted_topic_ids"] == []
    assert list(diff["added_or_updated"].keys()) == ["zh_hans"]
    assert [entry["topic_id"] for entry in diff["added_or_updated"]["zh_hans"]] == [
        "1001",
        "1002",
    ]
    diff_304 = _get(
        client, "/catalog/zh_hans/catalog_diff.json", {"If-None-Match": diff_etag}
    )
    assert diff_304.status_code == 304
    diff_head = _head(client, "/catalog/zh_hans/catalog_diff.json")
    assert diff_head.status_code == 200
    assert diff_head.headers["content-length"] == str(len(diff_response.content))
    catalog_headers_304 = _get(
        client, "/catalog/zh_hans/catalog_diff.json", {"If-None-Match": etag}
    )
    assert catalog_headers_304.status_code == 200

    # 内容未变：重建不改 ETag / published_at，且 changed=false
    first_published_at = item["published_at"]
    second = _post(client, "/api/publish/rebuild").json()
    assert second["rebuild"]["changed"] is False
    assert second["rebuild"]["languages"]["zh_hans"]["changed"] is False
    assert second["rebuild"]["languages"]["zh_hans"]["etag"] == etag
    assert second["rebuild"]["languages"]["zh_hans"]["diff_etag"] == diff_etag
    assert second["rebuild"]["languages"]["zh_hans"]["published_at"] == first_published_at
    assert second["publish"]["items"][0]["published_at"] == first_published_at

    # 直连基地址（有效短签名）→ direct_client_url；伪造无效
    direct = _get(
        client,
        "/api/publish",
        direct_headers("http://[2001:db8:6ce9:8200::1]:18080"),
    ).json()
    assert (
        direct["items"][0]["direct_client_url"]
        == "http://[2001:db8:6ce9:8200::1]:18080/catalog/zh_hans/ZH_Hans_catalog.json"
    )
    assert (
        direct["items"][0]["direct_diff_url"]
        == "http://[2001:db8:6ce9:8200::1]:18080/catalog/zh_hans/catalog_diff.json"
    )
    forged = _get(
        client,
        "/api/publish",
        {
            "X-Adep-Direct-Base": "http://[2001:db8::9]:18080",
            "X-Adep-Direct-Ts": "1",
            "X-Adep-Direct-Signature": "bad",
        },
    ).json()
    assert forged["items"][0]["direct_client_url"] is None


def test_publish_tombstones_on_removal_and_readd(client: TestClient, settings: Settings) -> None:
    _write_catalog(
        settings,
        "local/main.json",
        [_entry("1001", "Game One", _btih(1)), _entry("1002", "Game Two", _btih(2))],
    )
    _create_source(client, name="Main", url="local/main.json")

    first = _post(client, "/api/catalog/sync").json()
    assert first["publish"]["changed"] is True
    first_etag = first["publish"]["languages"]["zh_hans"]["etag"]
    diff_path = "/catalog/zh_hans/catalog_diff.json"
    diff1 = json.loads(_get(client, diff_path).content)
    assert diff1["deleted_topic_ids"] == []

    # 移除 1001，新增 1003
    _write_catalog(
        settings,
        "local/main.json",
        [_entry("1002", "Game Two", _btih(2)), _entry("1003", "Game Three", _btih(3))],
    )
    second = _post(client, "/api/catalog/sync").json()
    assert second["aggregate"]["changed"] is True
    assert second["publish"]["changed"] is True
    second_etag = second["publish"]["languages"]["zh_hans"]["etag"]
    assert second_etag != first_etag
    diff2 = json.loads(_get(client, diff_path).content)
    assert diff2["deleted_topic_ids"] == ["1001"]
    assert [entry["topic_id"] for entry in diff2["added_or_updated"]["zh_hans"]] == [
        "1002",
        "1003",
    ]
    catalog2 = json.loads(_get(client, "/catalog/zh_hans/ZH_Hans_catalog.json").content)
    assert [entry["topic_id"] for entry in catalog2] == ["1002", "1003"]

    # 再次重建未变化：墓碑保留
    again = _post(client, "/api/publish/rebuild").json()
    assert again["rebuild"]["changed"] is False
    diff2_again = json.loads(_get(client, diff_path).content)
    assert diff2_again["deleted_topic_ids"] == ["1001"]

    # 1001 重新出现：墓碑移除
    _write_catalog(
        settings,
        "local/main.json",
        [
            _entry("1001", "Game One", _btih(1)),
            _entry("1002", "Game Two", _btih(2)),
            _entry("1003", "Game Three", _btih(3)),
        ],
    )
    third = _post(client, "/api/catalog/sync").json()
    assert third["publish"]["changed"] is True
    diff3 = json.loads(_get(client, diff_path).content)
    assert diff3["deleted_topic_ids"] == []
    catalog3 = json.loads(_get(client, "/catalog/zh_hans/ZH_Hans_catalog.json").content)
    assert [entry["topic_id"] for entry in catalog3] == ["1001", "1002", "1003"]

    # 全部移除（仅剩无合法 magnet 条目）：发布空数组并记录墓碑
    _write_catalog(
        settings, "local/main.json", [_entry("9999", "No Magnet", None)]
    )
    fourth = _post(client, "/api/catalog/sync").json()
    assert fourth["publish"]["changed"] is True
    assert fourth["publish"]["languages"]["zh_hans"]["item_count"] == 0
    empty_catalog = json.loads(_get(client, "/catalog/zh_hans/ZH_Hans_catalog.json").content)
    assert empty_catalog == []
    diff4 = json.loads(_get(client, diff_path).content)
    assert sorted(diff4["deleted_topic_ids"]) == ["1001", "1002", "1003"]


def test_publish_access_token_rotate_and_path_safety(
    client: TestClient, settings: Settings
) -> None:
    _write_catalog(
        settings, "local/main.json", [_entry("1001", "Game One", _btih(1))]
    )
    _create_source(client, name="Main", url="local/main.json")
    _post(client, "/api/catalog/sync")
    catalog_path = "/catalog/zh_hans/ZH_Hans_catalog.json"
    catalog_body = _get(client, catalog_path).content
    assert json.loads(catalog_body)[0]["topic_id"] == "1001"
    assert len(catalog_body) > 0

    # 初始关闭令牌：错误令牌路径仍 404
    assert client.get("/c/wrong/zh_hans/ZH_Hans_catalog.json").status_code == 404

    rotated = _post(client, "/api/publish/access-token/rotate")
    assert rotated.status_code == 200
    token = rotated.json()["access_token"]
    assert isinstance(token, str) and len(token) >= 20
    assert rotated.json()["access_token_enabled"] is False

    enabled = _put(client, "/api/publish/settings", {"access_token_enabled": True})
    assert enabled.status_code == 200
    status = enabled.json()
    assert status["access_token_enabled"] is True
    assert status["items"][0]["client_url"] == (
        f"https://box.adep.top/c/{token}/zh_hans/ZH_Hans_catalog.json"
    )

    # 开启令牌后 /catalog/* 拒绝，带令牌路径可用
    assert _get(client, catalog_path).status_code == 404
    token_path = f"/c/{token}/zh_hans/ZH_Hans_catalog.json"
    token_response = client.get(token_path)
    assert token_response.status_code == 200
    assert token_response.content == catalog_body
    assert token_response.headers["etag"] == rotated.json()["items"][0]["etag"]
    diff_token_path = f"/c/{token}/zh_hans/catalog_diff.json"
    assert client.get(diff_token_path).status_code == 200
    assert _head(client, token_path).status_code == 200
    assert client.get("/c/wrong/zh_hans/ZH_Hans_catalog.json").status_code == 404

    # 轮换令牌：旧令牌立即失效
    rotated_again = _post(client, "/api/publish/access-token/rotate")
    new_token = rotated_again.json()["access_token"]
    assert new_token != token
    assert client.get(token_path).status_code == 404
    new_path = f"/c/{new_token}/zh_hans/ZH_Hans_catalog.json"
    assert client.get(new_path).status_code == 200

    # 关闭令牌：/catalog 恢复；当前令牌路径仍可用，旧令牌仍 404
    disabled = _put(client, "/api/publish/settings", {"access_token_enabled": False})
    assert disabled.status_code == 200
    assert disabled.json()["access_token_enabled"] is False
    assert _get(client, catalog_path).status_code == 200
    assert client.get(new_path).status_code == 200
    assert client.get(token_path).status_code == 404

    # 路径穿越 / 非法文件名 / 非法语言均 404
    secret_file = settings.data_root / "secret.txt"
    secret_file.write_text("TOP-SECRET", encoding="utf-8")
    traversal_paths = [
        "/catalog/zh_hans/OTHER_catalog.json",
        "/catalog/zh_hans/..%2F..%2Fsecret.txt",
        "/catalog/zh_hans/%2e%2e%2f%2e%2e%2fsecret.txt",
        "/catalog/zh_hans/catalog_diff.json%2F..%2Fsecret.txt",
        "/catalog/bad-lang/ZH_Hans_catalog.json",
        "/catalog/auto/ZH_Hans_catalog.json",
        "/catalog/zh_hans",
        "/catalog/zh_hans/ZH_Hans_catalog.json%00.txt",
    ]
    for path in traversal_paths:
        response = client.get(path)
        assert response.status_code == 404, f"{path} -> {response.status_code}"
        assert b"TOP-SECRET" not in response.content
    assert client.get("/catalog/zh_hans/../../secret.txt").status_code == 404
    assert client.get("/catalog/en/EN_catalog.json").status_code == 404

    # 禁用发布后公开目录 404（文件仍在也不可访问）
    assert _put(client, "/api/publish/settings", {"enabled": False}).status_code == 200
    assert _get(client, catalog_path).status_code == 404
    assert _head(client, catalog_path).status_code == 404
    assert _post(client, "/api/publish/rebuild").status_code == 200
    assert _put(client, "/api/publish/settings", {"enabled": True}).status_code == 200
    assert _get(client, catalog_path).status_code == 200


def test_publish_preview_and_settings_validation(
    client: TestClient, settings: Settings
) -> None:
    _write_catalog(
        settings,
        "local/main.json",
        [
            _entry("1001", "Game One", _btih(1), languages="中文", title_id="0100"),
            _entry("1002", "Game Two", _btih(2)),
        ],
    )
    _create_source(client, name="Main", url="local/main.json")
    _post(client, "/api/catalog/sync")

    preview = _get(client, "/api/publish/preview/zh_hans?limit=1")
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["lang"] == "zh_hans"
    assert preview_body["file_name"] == "ZH_Hans_catalog.json"
    assert preview_body["configured"] is True
    assert preview_body["item_count"] == 2
    assert preview_body["fields"] == {
        "title_missing": 0,
        "magnet_missing": 0,
        "size_missing": 0,
        "btih_missing": 0,
    }
    assert len(preview_body["samples"]) == 1
    assert preview_body["samples"][0]["topic_id"] == "1001"
    assert preview_body["samples"][0]["title"] == "Game One"
    assert preview_body["samples"][0]["languages"] == "中文"

    # 查询参数含非 ASCII 需按 URL 编码后的 path 签名
    import urllib.parse

    encoded_path = "/api/publish/preview/zh_hans?limit=1&x=" + urllib.parse.quote("中文")
    assert _get(client, encoded_path).status_code == 200
    assert _get(client, "/api/publish/preview/en").json()["item_count"] == 0
    assert _get(client, "/api/publish/preview/bad-lang").status_code == 400
    assert _get(client, "/api/publish/preview/zh_hans?limit=0").status_code == 400
    assert _get(client, "/api/publish/preview/zh_hans?limit=100").status_code == 400
    assert _get(client, "/api/publish/preview/zh_hans?limit=abc").status_code == 400

    # 配置校验
    assert _put(client, "/api/publish/settings", {"languages": []}).status_code == 400
    assert _put(client, "/api/publish/settings", {"languages": ["auto"]}).status_code == 400
    assert _put(client, "/api/publish/settings", {"languages": ["bad-lang"]}).status_code == 400
    assert _put(client, "/api/publish/settings", {"languages": "zh_hans"}).status_code == 400
    assert (
        _put(client, "/api/publish/settings", {"public_base_url": "ftp://box.test"}).status_code
        == 400
    )
    assert _put(client, "/api/publish/settings", {"enabled": "yes"}).status_code == 400
    assert _put(client, "/api/publish/settings", {"auto_publish": 1}).status_code == 400
    valid = _put(
        client,
        "/api/publish/settings",
        {
            "public_base_url": "https://seedbox.example.test/",
            "languages": ["zh_hans", "zh_hans"],
        },
    )
    assert valid.status_code == 200
    assert valid.json()["public_base_url"] == "https://seedbox.example.test"
    assert valid.json()["languages"] == ["zh_hans"]
    assert valid.json()["items"][0]["client_url"] == (
        "https://seedbox.example.test/catalog/zh_hans/ZH_Hans_catalog.json"
    )


def test_access_log_redacts_publish_and_share_tokens() -> None:
    import logging

    from app.main import _RedactTokenFilter

    log_filter = _RedactTokenFilter()
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "192.168.128.3:40000",
            "HEAD",
            "/c/secret-publish-token-abc/zh_hans/ZH_Hans_catalog.json",
            "1.1",
            200,
        ),
        None,
    )
    assert log_filter.filter(record) is True
    message = record.getMessage()
    assert "secret-publish-token-abc" not in message
    assert "/c/<redacted>/zh_hans/ZH_Hans_catalog.json" in message

    share_record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        2,
        '%s - "%s %s HTTP/%s" %d',
        ("192.168.128.3:40001", "GET", "/s/share-token-xyz/file.bin?x=1", "1.1", 200),
        None,
    )
    log_filter.filter(share_record)
    share_message = share_record.getMessage()
    assert "share-token-xyz" not in share_message
    assert "/s/<redacted>/file.bin?x=1" in share_message


def test_publish_gzip_negotiation_and_incremental_diff(
    client: TestClient, settings: Settings
) -> None:
    _write_catalog(
        settings,
        "local/main.json",
        [
            _entry("1001", "Game One", _btih(1)),
            _entry("1002", "Game Two", _btih(2)),
            _entry("1003", "Game Three", _btih(3)),
        ],
    )
    _create_source(client, name="Main", url="local/main.json")
    first = _post(client, "/api/catalog/sync").json()
    first_summary = first["publish"]["languages"]["zh_hans"]
    first_diff_etag = first_summary["diff_etag"]
    diff_path = "/catalog/zh_hans/catalog_diff.json"
    catalog_path = "/catalog/zh_hans/ZH_Hans_catalog.json"

    # gzip 协商：显式 gzip 返回压缩表示且复用同目录 .gz 预压缩缓存
    gz_catalog = _get(client, catalog_path, {"Accept-Encoding": "gzip"})
    assert gz_catalog.status_code == 200
    assert gz_catalog.headers["content-encoding"] == "gzip"
    assert gz_catalog.headers["vary"] == "Accept-Encoding"
    assert gz_catalog.headers["etag"] == first_summary["etag"]
    assert [entry["topic_id"] for entry in gz_catalog.json()] == ["1001", "1002", "1003"]
    gz_file = settings.exports_dir / "zh_hans" / "ZH_Hans_catalog.json.gz"
    assert gz_file.is_file()
    plain_catalog = _get(client, catalog_path)
    gz_head = _head(client, catalog_path, {"Accept-Encoding": "gzip"})
    assert gz_head.status_code == 200
    assert gz_head.headers["content-encoding"] == "gzip"
    assert int(gz_head.headers["content-length"]) < len(plain_catalog.content)
    identity_head = _head(client, catalog_path)
    assert "content-encoding" not in identity_head.headers
    assert identity_head.headers["content-length"] == str(len(plain_catalog.content))
    # q=0 不接受 gzip；* 通配可接受
    rejected = _get(client, catalog_path, {"Accept-Encoding": "gzip;q=0, identity"})
    assert "content-encoding" not in rejected.headers
    wildcard = _get(client, catalog_path, {"Accept-Encoding": "*"})
    assert wildcard.headers["content-encoding"] == "gzip"
    assert [entry["topic_id"] for entry in wildcard.json()] == ["1001", "1002", "1003"]

    gz_diff = _get(client, diff_path, {"Accept-Encoding": "gzip"})
    assert gz_diff.headers["content-encoding"] == "gzip"
    assert gz_diff.headers["etag"] == first_diff_etag
    assert (settings.exports_dir / "zh_hans" / "catalog_diff.json.gz").is_file()
    assert len(gz_diff.json()["added_or_updated"]["zh_hans"]) == 3

    # 第二次发布：删 1001、改 1002、保留 1003、新增 1004
    _write_catalog(
        settings,
        "local/main.json",
        [
            _entry("1002", "Game Two Patched", _btih(2)),
            _entry("1003", "Game Three", _btih(3)),
            _entry("1004", "Game Four", _btih(4)),
        ],
    )
    second = _post(client, "/api/catalog/sync").json()
    second_diff_etag = second["publish"]["languages"]["zh_hans"]["diff_etag"]
    assert second_diff_etag != first_diff_etag

    # 携带旧 diff ETag：命中保留的历史版本快照 → 只返回自该版本以来的增量
    incremental = _get(client, diff_path, {"If-None-Match": first_diff_etag})
    assert incremental.status_code == 200
    assert incremental.headers["etag"] == second_diff_etag
    payload = incremental.json()
    assert payload["version"] == 1
    assert payload["deleted_topic_ids"] == ["1001"]
    entries = payload["added_or_updated"]["zh_hans"]
    assert [entry["topic_id"] for entry in entries] == ["1002", "1004"]
    assert entries[0]["title"] == "Game Two Patched"
    assert len(incremental.content) < len(_get(client, diff_path).content)

    # 增量同样支持 gzip
    incremental_gz = _get(
        client, diff_path, {"If-None-Match": first_diff_etag, "Accept-Encoding": "gzip"}
    )
    assert incremental_gz.status_code == 200
    assert incremental_gz.headers["content-encoding"] == "gzip"
    assert incremental_gz.headers["etag"] == second_diff_etag
    assert incremental_gz.json() == payload
    incremental_head = _head(client, diff_path, {"If-None-Match": first_diff_etag})
    assert incremental_head.status_code == 200
    assert int(incremental_head.headers["content-length"]) == len(incremental.content)

    # 旧 ETag 已是历史后再次携带旧 ETag 仍可增量；无/未知 ETag 回落全量 diff
    full = _get(client, diff_path, {"If-None-Match": '"unknown-etag"'})
    assert full.status_code == 200
    assert full.headers["etag"] == second_diff_etag
    full_payload = full.json()
    assert full_payload["deleted_topic_ids"] == ["1001"]
    assert [entry["topic_id"] for entry in full_payload["added_or_updated"]["zh_hans"]] == [
        "1002",
        "1003",
        "1004",
    ]
    # 携带当前 ETag → 304（即使同时接受 gzip）
    up_to_date = _get(
        client, diff_path, {"If-None-Match": second_diff_etag, "Accept-Encoding": "gzip"}
    )
    assert up_to_date.status_code == 304
    assert up_to_date.headers["etag"] == second_diff_etag
    assert up_to_date.content == b""

    # 第三版发布后，前两版 ETag 均命中各自快照做增量
    _write_catalog(
        settings,
        "local/main.json",
        [
            _entry("1002", "Game Two Patched", _btih(2)),
            _entry("1004", "Game Four", _btih(4)),
            _entry("1005", "Game Five", _btih(5)),
        ],
    )
    third = _post(client, "/api/catalog/sync").json()
    third_diff_etag = third["publish"]["languages"]["zh_hans"]["diff_etag"]
    from_second = _get(client, diff_path, {"If-None-Match": second_diff_etag}).json()
    assert from_second["deleted_topic_ids"] == ["1003"]
    assert [entry["topic_id"] for entry in from_second["added_or_updated"]["zh_hans"]] == ["1005"]
    from_first = _get(client, diff_path, {"If-None-Match": first_diff_etag}).json()
    assert from_first["deleted_topic_ids"] == ["1001", "1003"]
    assert [entry["topic_id"] for entry in from_first["added_or_updated"]["zh_hans"]] == [
        "1002",
        "1004",
        "1005",
    ]
    assert third_diff_etag != second_diff_etag
