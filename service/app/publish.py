"""目录发布（S3）：TorrentShopNX 兼容整包/增量导出、ETag/304、墓碑、令牌前缀与静态服务。

口径见 docs/03-architecture.md §6 与 docs/05-api-design.md §三「目录发布」：
- 发布文件落 `exports/{lang}/{FileName}_catalog.json` 与同目录 `catalog_diff.json`，流式写临时文件后原子替换；
- 整包为 JSON 数组，条目按上游原值透传，仅将 `topic_id` 替换为 `exported_topic_id`；
- diff：`{"version":1,"generated_at":...,"deleted_topic_ids":[...],"added_or_updated":{"<langKey>":[全量...]}}`，
  `added_or_updated` 同时写入所有已发布语言的 key，墓碑记录历史已发布但当前不存在的 topic_id；
- ETag 为发布字节 SHA-256 强 ETag（带引号）；支持 If-None-Match→304、If-Modified-Since、HEAD、Last-Modified、
  `Cache-Control: no-cache`，不 gzip；内容未变不改 ETag/published_at；
- 默认公开 `/catalog/{lang}/...`；开启 `publish.access_token_enabled` 后仅 `/c/{token}/{lang}/...` 可访问，令牌错误/缺失 404。
"""

from __future__ import annotations

import email.utils
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import timezone
from pathlib import Path
from typing import Any, Mapping

from .config import Settings
from .db import connect, read_setting, write_settings
from .errors import ApiError

_LANG_RE = re.compile(r"^[a-z0-9_]{2,16}$")
_LANG_STEMS = {
    "zh_hans": "ZH_Hans",
    "zh_hant": "ZH_Hant",
    "en": "EN",
    "ru": "RU",
    "es": "ES",
    "fr": "FR",
    "de": "DE",
    "it": "IT",
    "pt_br": "PT_BR",
}
_CLIENT_LANG_KEYS = {
    "zh_hans": "zh_hans",
    "en": "en",
    "ru": "ru",
    "es": "es",
    "fr": "fr",
    "de": "de",
    "it": "it",
    "pt_br": "pt_br",
}
DIFF_FILE_NAME = "catalog_diff.json"
MAX_PUBLISH_LANGS = 16


def catalog_file_name(lang: str) -> str:
    """语言 → 客户端可识别的目录整包文件名（其他自定义语言走 `{LANG}_catalog.json`）。"""
    stem = _LANG_STEMS.get(lang) or lang.upper()
    return f"{stem}_catalog.json"


def client_lang_key(lang: str) -> str:
    """语言 → 客户端 diff 语言键（无法识别的文件名客户端回退 ru）。"""
    return _CLIENT_LANG_KEYS.get(lang, "ru")


def _now() -> int:
    return int(time.time())


def _validate_lang(raw: Any, *, for_public: bool = False) -> str:
    lang = str(raw or "").strip()
    if not _LANG_RE.match(lang) or lang == "auto":
        if for_public:
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录不存在")
        raise ApiError(400, "TSB_INVALID_REQUEST", "lang 须为 2~16 位小写字母/数字/下划线")
    return lang


def _etag_matches(header_value: str, etag: str) -> bool:
    expected = etag.strip()
    expected_unquoted = expected[2:] if expected.startswith("W/") else expected
    expected_unquoted = expected_unquoted.strip('"')
    for raw in header_value.split(","):
        candidate = raw.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == expected:
            return True
        if candidate.strip('"') == expected_unquoted:
            return True
    return False


def _parse_http_date(value: str) -> int | None:
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


class PublishService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    def _bool_setting(self, conn: sqlite3.Connection, key: str, default: bool) -> bool:
        value = read_setting(conn, key)
        if value is None:
            return default
        return bool(value)

    def _publish_settings(self, conn: sqlite3.Connection) -> dict[str, Any]:
        enabled = self._bool_setting(conn, "publish.enabled", True)
        public_base_raw = read_setting(conn, "publish.public_base_url")
        public_base_url = (
            str(public_base_raw).rstrip("/")
            if isinstance(public_base_raw, str) and public_base_raw.strip()
            else self.settings.public_base_url.rstrip("/")
        )
        languages_raw = read_setting(conn, "publish.languages")
        if isinstance(languages_raw, list) and languages_raw:
            languages = [str(item) for item in languages_raw]
        else:
            default_lang = str(read_setting(conn, "catalog.default_lang") or "zh_hans")
            languages = [default_lang]
        access_token_enabled = self._bool_setting(conn, "publish.access_token_enabled", False)
        token_raw = read_setting(conn, "publish.access_token")
        access_token = str(token_raw) if isinstance(token_raw, str) and token_raw else None
        auto_publish = self._bool_setting(conn, "publish.auto_publish", True)
        return {
            "enabled": enabled,
            "public_base_url": public_base_url,
            "languages": languages,
            "access_token_enabled": access_token_enabled,
            "access_token": access_token,
            "auto_publish": auto_publish,
        }

    # —— 管理状态与配置 ——

    def status(self, direct_base: str | None = None) -> dict[str, Any]:
        conn = self._connect()
        try:
            publish_settings = self._publish_settings(conn)
            meta = conn.execute("SELECT * FROM catalog_meta WHERE id = 1").fetchone()
            rows = {
                str(row["lang"]): dict(row)
                for row in conn.execute(
                    "SELECT * FROM published_catalogs WHERE enabled = 1"
                ).fetchall()
            }
        finally:
            conn.close()
        token = publish_settings["access_token"]
        token_enabled = publish_settings["access_token_enabled"]
        items: list[dict[str, Any]] = []
        for lang in publish_settings["languages"]:
            file_name = catalog_file_name(lang)
            if token_enabled and token:
                base_path = f"/c/{token}/{lang}/"
            else:
                base_path = f"/catalog/{lang}/"
            catalog_path = base_path + file_name
            diff_path = base_path + DIFF_FILE_NAME
            row = rows.get(lang)
            item: dict[str, Any] = {
                "lang": lang,
                "file_name": file_name,
                "published": row is not None,
                "item_count": int(row["item_count"]) if row is not None else 0,
                "catalog_version": int(row["catalog_version"]) if row is not None else 0,
                "published_at": int(row["published_at"]) if row is not None else None,
                "sha256": row["sha256"] if row is not None else None,
                "etag": row["etag"] if row is not None else None,
                "diff_sha256": row["diff_sha256"] if row is not None else None,
                "diff_etag": row["diff_etag"] if row is not None else None,
                "catalog_path": catalog_path,
                "diff_path": diff_path,
                "client_url": publish_settings["public_base_url"] + catalog_path,
                "diff_url": publish_settings["public_base_url"] + diff_path,
                "direct_client_url": (direct_base + catalog_path) if direct_base else None,
                "direct_diff_url": (direct_base + diff_path) if direct_base else None,
            }
            items.append(item)
        if meta is not None:
            try:
                source_counts = json.loads(meta["source_counts_json"] or "{}")
            except json.JSONDecodeError:
                source_counts = {}
            catalog_meta = {
                "catalog_version": int(meta["catalog_version"] or 0),
                "built_at": meta["built_at"],
                "item_count": int(meta["item_count"] or 0),
                "source_counts": source_counts,
            }
        else:
            catalog_meta = {
                "catalog_version": 0,
                "built_at": None,
                "item_count": 0,
                "source_counts": {},
            }
        return {
            "enabled": publish_settings["enabled"],
            "public_base_url": publish_settings["public_base_url"],
            "languages": publish_settings["languages"],
            "access_token_enabled": token_enabled,
            "access_token": token,
            "auto_publish": publish_settings["auto_publish"],
            "catalog": catalog_meta,
            "items": items,
        }

    def update_settings(self, payload: Mapping[str, Any], direct_base: str | None = None) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
        updates: dict[str, Any] = {}
        for key in ("enabled", "auto_publish", "access_token_enabled"):
            if key in payload:
                value = payload[key]
                if not isinstance(value, bool):
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"{key} 须为布尔值")
                updates[f"publish.{key}"] = value
        if "public_base_url" in payload:
            raw = payload["public_base_url"]
            if not isinstance(raw, str):
                raise ApiError(400, "TSB_INVALID_REQUEST", "public_base_url 须为字符串")
            value = raw.strip().rstrip("/")
            if (
                not value
                or len(value) > 512
                or any(ch.isspace() for ch in value)
                or not (value.startswith("http://") or value.startswith("https://"))
            ):
                raise ApiError(
                    400, "TSB_INVALID_REQUEST", "public_base_url 须为 http(s):// 开头的合法地址"
                )
            updates["publish.public_base_url"] = value
        if "languages" in payload:
            raw_languages = payload["languages"]
            if not isinstance(raw_languages, list) or not raw_languages:
                raise ApiError(400, "TSB_INVALID_REQUEST", "languages 须为非空数组")
            if len(raw_languages) > MAX_PUBLISH_LANGS:
                raise ApiError(
                    400, "TSB_INVALID_REQUEST", f"languages 不能超过 {MAX_PUBLISH_LANGS} 项"
                )
            normalized: list[str] = []
            for item in raw_languages:
                if not isinstance(item, str):
                    raise ApiError(400, "TSB_INVALID_REQUEST", "languages 条目须为字符串")
                lang = _validate_lang(item)
                if lang not in normalized:
                    normalized.append(lang)
            updates["publish.languages"] = normalized
        with self._lock:
            conn = self._connect()
            try:
                if updates:
                    write_settings(conn, updates)
                publish_settings = self._publish_settings(conn)
                if publish_settings["access_token_enabled"] and not publish_settings["access_token"]:
                    write_settings(
                        conn, {"publish.access_token": secrets.token_urlsafe(24)}
                    )
            finally:
                conn.close()
        return self.status(direct_base)

    def rotate_access_token(self, direct_base: str | None = None) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                token = secrets.token_urlsafe(24)
                write_settings(conn, {"publish.access_token": token})
            finally:
                conn.close()
        return self.status(direct_base)

    # —— 重建发布文件 ——

    @staticmethod
    def _entry_from_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            raw = json.loads(row["raw_json"] or "{}")
        except json.JSONDecodeError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        entry = dict(raw)
        entry["topic_id"] = str(row["exported_topic_id"])
        return entry

    def _write_catalog_temp(
        self, tmp_path: Path, conn: sqlite3.Connection, lang: str
    ) -> tuple[str, int]:
        hasher = hashlib.sha256()
        count = 0
        with tmp_path.open("wb") as handle:
            def write_text(text: str) -> None:
                data = text.encode("utf-8")
                handle.write(data)
                hasher.update(data)

            write_text("[")
            cursor = conn.execute(
                "SELECT exported_topic_id, raw_json FROM games "
                "WHERE lang = ? AND btih IS NOT NULL AND btih != '' ORDER BY id ASC",
                (lang,),
            )
            for row in cursor:
                entry = self._entry_from_row(row)
                if count:
                    write_text(",")
                write_text(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
                count += 1
            write_text("]")
            handle.flush()
            os.fsync(handle.fileno())
        return hasher.hexdigest(), count

    def _write_diff_temp(
        self,
        tmp_path: Path,
        conn: sqlite3.Connection,
        lang_keys: list[tuple[str, str]],
        tombstones: list[str],
    ) -> str:
        # diff 不含时间戳，保证内容未变时字节与 ETag 稳定
        hasher = hashlib.sha256()
        with tmp_path.open("wb") as handle:
            def write_text(text: str) -> None:
                data = text.encode("utf-8")
                handle.write(data)
                hasher.update(data)

            write_text("{")
            write_text('"version":1,')
            write_text('"deleted_topic_ids":')
            write_text(json.dumps(tombstones, ensure_ascii=False, separators=(",", ":")))
            write_text(',"added_or_updated":{')
            for index, (lang, key) in enumerate(lang_keys):
                if index:
                    write_text(",")
                write_text(json.dumps(key, ensure_ascii=False) + ":[")
                first = True
                cursor = conn.execute(
                    "SELECT exported_topic_id, raw_json FROM games "
                    "WHERE lang = ? AND btih IS NOT NULL AND btih != '' ORDER BY id ASC",
                    (lang,),
                )
                for row in cursor:
                    entry = self._entry_from_row(row)
                    if not first:
                        write_text(",")
                    write_text(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
                    first = False
                write_text("]")
            write_text("}}")
            handle.flush()
            os.fsync(handle.fileno())
        return hasher.hexdigest()

    def rebuild(self) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            tmp_files: list[Path] = []
            try:
                publish_settings = self._publish_settings(conn)
                configured_langs = [
                    lang
                    for lang in publish_settings["languages"]
                    if _LANG_RE.match(lang) and lang != "auto"
                ]
                if not configured_langs:
                    configured_langs = ["zh_hans"]
                meta = conn.execute("SELECT * FROM catalog_meta WHERE id = 1").fetchone()
                catalog_version = int(meta["catalog_version"] or 0) if meta is not None else 0
                existing_rows = {
                    str(row["lang"]): dict(row)
                    for row in conn.execute("SELECT * FROM published_catalogs").fetchall()
                }
                now = _now()
                any_changed = False
                results: dict[str, dict[str, Any]] = {}
                conn.execute("BEGIN IMMEDIATE")
                try:
                    new_topic_sets: dict[str, set[str]] = {}
                    for lang in configured_langs:
                        new_ids = {
                            str(row["exported_topic_id"])
                            for row in conn.execute(
                                "SELECT exported_topic_id FROM games "
                                "WHERE lang = ? AND btih IS NOT NULL AND btih != ''",
                                (lang,),
                            ).fetchall()
                        }
                        old_ids = {
                            str(row["topic_id"])
                            for row in conn.execute(
                                "SELECT topic_id FROM published_topics WHERE lang = ?", (lang,)
                            ).fetchall()
                        }
                        new_topic_sets[lang] = new_ids
                        for topic_id in sorted(old_ids - new_ids):
                            conn.execute(
                                "INSERT INTO catalog_tombstones (topic_id, deleted_at) VALUES (?, ?) "
                                "ON CONFLICT(topic_id) DO UPDATE SET deleted_at = excluded.deleted_at",
                                (topic_id, now),
                            )
                    all_new: set[str] = set()
                    for ids in new_topic_sets.values():
                        all_new.update(ids)
                    existing_tombstones = [
                        str(row["topic_id"])
                        for row in conn.execute(
                            "SELECT topic_id FROM catalog_tombstones ORDER BY deleted_at, topic_id"
                        ).fetchall()
                    ]
                    for topic_id in existing_tombstones:
                        if topic_id in all_new:
                            conn.execute(
                                "DELETE FROM catalog_tombstones WHERE topic_id = ?", (topic_id,)
                            )
                    tombstones = [
                        str(row["topic_id"])
                        for row in conn.execute(
                            "SELECT topic_id FROM catalog_tombstones ORDER BY deleted_at, topic_id"
                        ).fetchall()
                    ]
                    for lang in configured_langs:
                        conn.execute("DELETE FROM published_topics WHERE lang = ?", (lang,))
                        if new_topic_sets[lang]:
                            conn.executemany(
                                "INSERT INTO published_topics (lang, topic_id) VALUES (?, ?)",
                                [(lang, topic_id) for topic_id in sorted(new_topic_sets[lang])],
                            )

                    exports_dir = self.settings.exports_dir
                    exports_dir.mkdir(parents=True, exist_ok=True)
                    plans: list[dict[str, Any]] = []
                    for lang in configured_langs:
                        file_name = catalog_file_name(lang)
                        lang_dir = exports_dir / lang
                        lang_dir.mkdir(parents=True, exist_ok=True)
                        catalog_tmp = lang_dir / f".tmp-{file_name}-{uuid.uuid4().hex}"
                        tmp_files.append(catalog_tmp)
                        sha, count = self._write_catalog_temp(catalog_tmp, conn, lang)
                        existing = existing_rows.get(lang)
                        catalog_file = lang_dir / file_name
                        catalog_same = (
                            existing is not None
                            and existing.get("sha256") == sha
                            and catalog_file.is_file()
                        )
                        plans.append(
                            {
                                "lang": lang,
                                "file_name": file_name,
                                "lang_dir": lang_dir,
                                "catalog_tmp": catalog_tmp,
                                "catalog_file": catalog_file,
                                "sha": sha,
                                "count": count,
                                "catalog_same": catalog_same,
                                "existing": existing,
                            }
                        )
                    diff_keys = [(lang, client_lang_key(lang)) for lang in configured_langs]
                    diff_tmp = exports_dir / f".tmp-catalog_diff-{uuid.uuid4().hex}"
                    tmp_files.append(diff_tmp)
                    diff_sha = self._write_diff_temp(diff_tmp, conn, diff_keys, tombstones)

                    for plan in plans:
                        lang = plan["lang"]
                        existing = plan["existing"]
                        catalog_changed = not plan["catalog_same"]
                        diff_file = plan["lang_dir"] / DIFF_FILE_NAME
                        diff_same = (
                            existing is not None
                            and existing.get("diff_sha256") == diff_sha
                            and diff_file.is_file()
                        )
                        diff_changed = not diff_same
                        if catalog_changed:
                            os.replace(plan["catalog_tmp"], plan["catalog_file"])
                        else:
                            try:
                                plan["catalog_tmp"].unlink()
                            except OSError:
                                pass
                        if diff_changed:
                            copy_tmp = plan["lang_dir"] / f".tmp-{DIFF_FILE_NAME}-{uuid.uuid4().hex}"
                            try:
                                shutil.copyfile(diff_tmp, copy_tmp)
                                os.replace(copy_tmp, diff_file)
                            finally:
                                if copy_tmp.exists():
                                    try:
                                        copy_tmp.unlink()
                                    except OSError:
                                        pass
                        changed = catalog_changed or diff_changed or existing is None
                        if changed:
                            any_changed = True
                            etag_value = (
                                f'"{plan["sha"]}"'
                                if catalog_changed or existing is None
                                else str(existing["etag"])
                            )
                            diff_etag_value = (
                                f'"{diff_sha}"'
                                if diff_changed or existing is None
                                else str(existing["diff_etag"])
                            )
                            published_at_value = now
                            conn.execute(
                                "INSERT INTO published_catalogs (lang, file_name, catalog_version, "
                                "item_count, sha256, etag, diff_sha256, diff_etag, published_at, "
                                "access_token, enabled, public_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?) "
                                "ON CONFLICT(lang) DO UPDATE SET file_name = excluded.file_name, "
                                "catalog_version = excluded.catalog_version, item_count = excluded.item_count, "
                                "sha256 = excluded.sha256, etag = excluded.etag, "
                                "diff_sha256 = excluded.diff_sha256, diff_etag = excluded.diff_etag, "
                                "published_at = excluded.published_at, access_token = excluded.access_token, "
                                "enabled = 1, public_path = excluded.public_path",
                                (
                                    lang,
                                    plan["file_name"],
                                    catalog_version,
                                    plan["count"],
                                    plan["sha"],
                                    etag_value,
                                    diff_sha,
                                    diff_etag_value,
                                    published_at_value,
                                    publish_settings["access_token"],
                                    f"exports/{lang}/{plan['file_name']}",
                                ),
                            )
                        else:
                            etag_value = str(existing["etag"])
                            diff_etag_value = str(existing["diff_etag"])
                            published_at_value = int(existing["published_at"])
                        results[lang] = {
                            "lang": lang,
                            "file_name": plan["file_name"],
                            "changed": changed,
                            "catalog_changed": catalog_changed,
                            "diff_changed": diff_changed,
                            "item_count": plan["count"],
                            "sha256": plan["sha"],
                            "etag": etag_value,
                            "diff_sha256": diff_sha,
                            "diff_etag": diff_etag_value,
                            "published_at": published_at_value,
                        }
                    try:
                        diff_tmp.unlink()
                    except OSError:
                        pass
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
                return {
                    "changed": any_changed,
                    "catalog_version": catalog_version,
                    "generated_at": now,
                    "tombstones": tombstones,
                    "languages": results,
                }
            finally:
                for path in tmp_files:
                    try:
                        if path.exists():
                            path.unlink()
                    except OSError:
                        pass
                conn.close()

    def maybe_auto_publish(self) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            publish_settings = self._publish_settings(conn)
        finally:
            conn.close()
        if not (publish_settings["enabled"] and publish_settings["auto_publish"]):
            return None
        return self.rebuild()

    # —— 预览 ——

    def preview(self, raw_lang: str, limit: int = 5) -> dict[str, Any]:
        lang = _validate_lang(raw_lang)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 20:
            raise ApiError(400, "TSB_INVALID_REQUEST", "limit 须为 1~20 的整数")
        conn = self._connect()
        try:
            publish_settings = self._publish_settings(conn)
            row = conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN title = '' THEN 1 ELSE 0 END) AS title_missing, "
                "SUM(CASE WHEN magnet = '' THEN 1 ELSE 0 END) AS magnet_missing, "
                "SUM(CASE WHEN size_text IS NULL OR size_text = '' THEN 1 ELSE 0 END) AS size_missing, "
                "SUM(CASE WHEN btih IS NULL OR btih = '' THEN 1 ELSE 0 END) AS btih_missing "
                "FROM games WHERE lang = ? AND btih IS NOT NULL AND btih != ''",
                (lang,),
            ).fetchone()
            samples: list[dict[str, Any]] = []
            for sample_row in conn.execute(
                "SELECT exported_topic_id, raw_json FROM games "
                "WHERE lang = ? AND btih IS NOT NULL AND btih != '' ORDER BY id ASC LIMIT ?",
                (lang, limit),
            ).fetchall():
                entry = self._entry_from_row(sample_row)
                samples.append(
                    {
                        key: entry.get(key)
                        for key in (
                            "topic_id",
                            "title",
                            "size",
                            "magnet",
                            "genre",
                            "developer",
                            "year",
                            "languages",
                            "title_id",
                        )
                    }
                )
        finally:
            conn.close()
        return {
            "lang": lang,
            "file_name": catalog_file_name(lang),
            "configured": lang in publish_settings["languages"],
            "item_count": int(row["total"] or 0),
            "fields": {
                "title_missing": int(row["title_missing"] or 0),
                "magnet_missing": int(row["magnet_missing"] or 0),
                "size_missing": int(row["size_missing"] or 0),
                "btih_missing": int(row["btih_missing"] or 0),
            },
            "samples": samples,
        }

    # —— 公开静态服务 ——

    def public_file(
        self,
        *,
        lang: str,
        file_name: str,
        token: str | None,
        token_route: bool,
        method: str,
        headers: Mapping[str, str],
    ) -> tuple[int, dict[str, str], bytes | None, int | None]:
        """解析公开目录请求；返回 `(status, headers, body, content_length)`（304/HEAD 时 body 为 None）。"""
        lang_value = _validate_lang(lang, for_public=True)
        file_name_value = str(file_name or "")
        allowed = {catalog_file_name(lang_value), DIFF_FILE_NAME}
        if file_name_value not in allowed:
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录文件不存在")
        conn = self._connect()
        try:
            publish_settings = self._publish_settings(conn)
            if not publish_settings["enabled"]:
                raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录发布未启用")
            if token_route:
                stored = publish_settings["access_token"]
                if not stored or not token or not hmac.compare_digest(str(stored), str(token)):
                    raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录令牌无效")
            elif publish_settings["access_token_enabled"]:
                raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录需使用带令牌的地址")
            if lang_value not in publish_settings["languages"]:
                raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录语言未发布")
            row = conn.execute(
                "SELECT * FROM published_catalogs WHERE lang = ? AND enabled = 1",
                (lang_value,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录尚未发布")
        is_diff = file_name_value == DIFF_FILE_NAME
        if not is_diff and str(row["file_name"]) != file_name_value:
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录文件不存在")
        exports_dir = self.settings.exports_dir.resolve()
        target = (exports_dir / lang_value / file_name_value).resolve(strict=False)
        if target != exports_dir and exports_dir not in target.parents:
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录文件不存在")
        if not target.is_file():
            raise ApiError(404, "TSB_CATALOG_NOT_FOUND", "目录文件不存在")
        etag = str(row["diff_etag"] if is_diff else row["etag"])
        published_at = int(row["published_at"] or 0)
        base_headers = {
            "Content-Type": "application/json; charset=utf-8",
            "ETag": etag,
            "Last-Modified": email.utils.formatdate(published_at, usegmt=True),
            "Cache-Control": "no-cache",
        }
        if_none_match = headers.get("If-None-Match")
        if_none_match_value = str(if_none_match) if if_none_match is not None else ""
        not_modified = False
        if if_none_match_value:
            not_modified = _etag_matches(if_none_match_value, etag)
        else:
            ims = headers.get("If-Modified-Since")
            if ims:
                parsed = _parse_http_date(str(ims))
                if parsed is not None and published_at <= parsed:
                    not_modified = True
        if not_modified:
            return 304, base_headers, None, None
        size = target.stat().st_size
        if str(method).upper() == "HEAD":
            return 200, base_headers, None, size
        body = target.read_bytes()
        return 200, base_headers, body, len(body)
