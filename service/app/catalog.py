"""目录上游同步与聚合（S2）：上游源 CRUD、抓取/镜像/条件请求、解析规范化、去重合并与 FTS 查询。

口径见 docs/03-architecture.md §5、docs/04-data-model.md §二 与 docs/05-api-design.md §三：
- 上游源支持 `json_url`（URL + 镜像顺序故障转移，If-None-Match/If-Modified-Since）与 `local_file`（限数据根内路径）；
- 单源失败隔离：抓取/解析失败只记 `last_status=error` 并保留上次成功缓存，不影响其他源；
- 解析：坏条目（非对象/缺 topic_id/缺 title）跳过计数；无合法 magnet 条目仍入库展示，但不参与发布/下载；
- 聚合：同源按 topic_id 去重；跨源按 btih 去重（优先级小者为主，低优先级补空字段，alt_topic_ids 记录其他 topic_id）；
  不同 btih 撞 topic_id 时后加入者使用稳定前缀 `src{source_id}-{topic_id}` 并持久化在 games.exported_topic_id；
- 原子替换：事务内重建 games + games_fts + catalog_meta（内容哈希变化时 catalog_version 自增）。
"""

from __future__ import annotations

import email.utils
import hashlib
import http.client
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .collections import (
    COLLECTION_BY_ID,
    COLLECTION_DEFS,
    COLLECTION_FETCH_ATTEMPTS,
    COLLECTION_FETCH_TIMEOUT_SEC,
    COLLECTION_FETCH_WORKERS,
    COLLECTIONS_BASE_URL_DEFAULT,
    COLLECTIONS_TTL_SEC,
    MAX_COLLECTION_BYTES,
    PORTS_COLLECTION_ID,
    REMOTE_COLLECTION_IDS,
    collection_cache_rel,
    derive_language_fields,
    is_port_game,
    match_collection_entries,
    parse_collection_entries,
)
from .config import Settings
from .db import connect, read_setting
from .errors import ApiError
from .search import (
    SIMILAR_LIMIT,
    build_candidate,
    normalize_base_title,
    normalize_search_text,
    rank_similar_candidates,
)
from .tasks import parse_btih

logger = logging.getLogger("tsb.catalog")

MAX_CATALOG_BYTES = 128 * 1024 * 1024
FETCH_TIMEOUT_SEC = 30.0
MAX_MIRRORS = 16
MAX_HEADERS = 32
# 本站自建游戏（上传/本地文件夹制种）在 games 表中的 id 起始值，避免与上游聚合重建时的 1..N 冲突。
CUSTOM_GAME_ID_BASE = 1_000_000_000
CUSTOM_SOURCE_URL = "custom://library"

_LANG_RE = re.compile(r"^[a-z0-9_]{2,16}$")
_SIZE_RE = re.compile(
    r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*(B|KB|KIB|MB|MIB|GB|GIB|TB|TIB)\s*$",
    re.IGNORECASE,
)
_SIZE_MULTIPLIERS = {
    "B": 1,
    "KB": 1024,
    "KIB": 1024,
    "MB": 1024**2,
    "MIB": 1024**2,
    "GB": 1024**3,
    "GIB": 1024**3,
    "TB": 1024**4,
    "TIB": 1024**4,
}
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,128}$")
_SENSITIVE_HEADER_RE = re.compile(r"(authorization|cookie|token|secret|key|password)", re.IGNORECASE)


class CatalogFetchError(Exception):
    """抓取/解析上游目录失败（仅记录到源状态，不抛出到 API 层）。"""


@dataclass
class FetchOutcome:
    status: str  # "ok" | "not_modified"
    data: bytes | None
    etag: str | None
    last_modified: str | None
    url_used: str
    http_status: int | None


def _now() -> int:
    return int(time.time())


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def parse_size_text(text: str | None) -> int | None:
    """解析 `3.29 GB` / `603.4 MB` 等文本（1024 进制）；失败返回 None。"""
    if not isinstance(text, str):
        return None
    match = _SIZE_RE.match(text)
    if match is None:
        return None
    number = float(match.group(1).replace(",", "."))
    multiplier = _SIZE_MULTIPLIERS[match.group(2).upper()]
    value = number * multiplier
    if value <= 0:
        return 0
    return int(value)


def _clean_retro_title(title: str) -> str:
    s = title.strip()
    if s.startswith("["):
        close = s.find("]")
        if close != -1 and close <= 4:
            inside = s[1:close]
            if not any(ch.isalnum() for ch in inside):
                s = s[close + 1 :].lstrip()
    while s:
        s = s.rstrip()
        if not s:
            break
        if s.endswith("]"):
            open_index = s.rfind("[")
            if open_index <= 0:
                break
            s = s[:open_index]
        elif s.endswith(")"):
            open_index = s.rfind("(")
            if open_index <= 0:
                break
            inside = s[open_index + 1 : -1]
            if "compilation" in inside or "ENG" in inside or "RUS" in inside:
                s = s[:open_index]
            else:
                break
        else:
            break
    return s.strip() or title.strip()


def clean_title(title: str) -> str:
    """清理展示标题（与 TorrentShopNX `cleanTitle` 口径一致：首个 `[` 前截断，必要时走 retro 清理）。"""
    if not isinstance(title, str):
        return ""
    title = title.strip()
    if not title:
        return ""
    position = title.find("[")
    if position > 0:
        cleaned = title[:position].rstrip()
        if cleaned:
            return cleaned
    return _clean_retro_title(title)


def _is_empty_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def _fill_missing(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    for key, value in source.items():
        if key == "topic_id":
            continue
        if (key not in target or _is_empty_value(target.get(key))) and not _is_empty_value(value):
            target[key] = value


def _normalize_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    topic_id = _text(raw.get("topic_id"))
    if not topic_id:
        return None
    title_raw = raw.get("title")
    title = title_raw.strip() if isinstance(title_raw, str) else ""
    if not title:
        return None
    magnet_raw = raw.get("magnet")
    magnet = magnet_raw.strip() if isinstance(magnet_raw, str) else ""
    btih = parse_btih(magnet) if magnet else None
    size_raw = raw.get("size")
    size_text = size_raw.strip() if isinstance(size_raw, str) else ""
    screenshots_raw = raw.get("screenshots")
    screenshots = (
        [item for item in screenshots_raw if isinstance(item, str)]
        if isinstance(screenshots_raw, list)
        else []
    )
    normalized = {
        "topic_id": topic_id,
        "title": title,
        "title_clean": clean_title(title),
        "size_text": size_text.strip(),
        "size_bytes": parse_size_text(size_text) if size_text else None,
        "magnet": magnet,
        "btih": btih,
        "url": _text(raw.get("url")),
        "year": _text(raw.get("year")),
        "genre": _text(raw.get("genre")),
        "developer": _text(raw.get("developer")),
        "publisher": _text(raw.get("publisher")),
        "image_format": _text(raw.get("image_format")),
        "interface_lang": _text(raw.get("interface_lang")),
        "voice_lang": _text(raw.get("voice_lang")),
        "multiplayer": _text(raw.get("multiplayer")),
        "cover": _text(raw.get("cover")),
        "screenshots": screenshots,
        "description": _text(raw.get("description")),
        "raw": raw,
    }
    for extra in ("variants", "selected_file_path", "schema_version", "console"):
        if extra in raw and raw.get(extra) not in (None, "", []):
            normalized[extra] = raw[extra]
    return normalized


def _columns_from_raw(
    raw: Mapping[str, Any], btih: str | None, fallback_topic_id: str
) -> dict[str, Any]:
    title = _text(raw.get("title")) or fallback_topic_id
    size_text = _text(raw.get("size"))
    screenshots_raw = raw.get("screenshots")
    screenshots = (
        [item for item in screenshots_raw if isinstance(item, str)]
        if isinstance(screenshots_raw, list)
        else []
    )
    titles_value = raw.get("titles")
    titles_list = list(titles_value) if isinstance(titles_value, list) else []
    alt_titles = raw.get("alt_titles")
    if isinstance(alt_titles, str):
        for part in alt_titles.split("|"):
            text_part = part.strip()
            if text_part and text_part not in titles_list:
                titles_list.append(text_part)
    titles_json = json.dumps(titles_list, ensure_ascii=False)
    return {
        "title": title,
        "title_clean": clean_title(title),
        "size_text": size_text,
        "size_bytes": parse_size_text(size_text) if size_text else None,
        "magnet": _text(raw.get("magnet")),
        "url": _text(raw.get("url")),
        "year": _text(raw.get("year")),
        "genre": _text(raw.get("genre")),
        "developer": _text(raw.get("developer")),
        "publisher": _text(raw.get("publisher")),
        "image_format": _text(raw.get("image_format")),
        "interface_lang": _text(raw.get("interface_lang")),
        "voice_lang": _text(raw.get("voice_lang")),
        "multiplayer": _text(raw.get("multiplayer")),
        "cover": _text(raw.get("cover")),
        "screenshots_json": json.dumps(screenshots, ensure_ascii=False),
        "description": _text(raw.get("description")),
        "titles_json": titles_json,
        "btih": btih,
    }


def _parse_retro_v2_document(parsed: Mapping[str, Any]) -> list[dict[str, Any] | Any]:
    """把 TorrentShopNX 复古目录 Schema v2 文档（sources.romsets + games + variants）展开为内部条目。

    兼容 romset 变体：变体通过 `source_id` 引用 `sources.romsets` 时解析出磁力/topic；
    有 `file_path` 的条目会在 topic_id 上追加 `::file_path` 保证同一 romset 中多个游戏唯一，
    并把解析后的 `variants` 与 `selected_file_path` 保留在 raw_json 中供详情页选择。
    """
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("games"), list):
        raise CatalogFetchError("上游目录须为 JSON 数组或复古 schema v2 文档（含 games 数组）")
    sources_raw = parsed.get("sources") if isinstance(parsed.get("sources"), Mapping) else {}
    romsets: dict[str, Mapping[str, Any]] = {}
    romsets_raw = sources_raw.get("romsets") if isinstance(sources_raw, Mapping) else None
    if isinstance(romsets_raw, list):
        for item in romsets_raw:
            if isinstance(item, Mapping) and _text(item.get("id")):
                romsets[_text(item.get("id"))] = item
    elif isinstance(romsets_raw, Mapping):
        for key, item in romsets_raw.items():
            if isinstance(item, Mapping):
                romsets[str(key)] = item
    console = _text(parsed.get("console"))
    entries: list[dict[str, Any]] = []
    for game in parsed["games"]:
        if not isinstance(game, Mapping):
            entries.append(game)  # 交给上层计入坏条数
            continue
        variants_lookup = game.get("variants")
        variants_raw = variants_lookup if isinstance(variants_lookup, list) else []
        resolved: list[dict[str, Any]] = []
        seen_variants: set[tuple[str, str]] = set()
        for index, variant in enumerate(variants_raw):
            if not isinstance(variant, Mapping):
                continue
            item = dict(variant)
            source_id = _text(item.get("source_id"))
            source = romsets.get(source_id) if source_id else None
            magnet = _text(item.get("magnet"))
            topic_id = _text(item.get("topic_id"))
            url = _text(item.get("url"))
            if source is not None:
                magnet = magnet or _text(source.get("magnet"))
                topic_id = topic_id or _text(source.get("topic_id"))
                url = url or _text(source.get("url"))
            if not magnet and not topic_id:
                continue
            file_path = _text(item.get("file_path")).strip().lstrip("/")
            key = (topic_id or magnet, file_path)
            if key in seen_variants:
                continue
            seen_variants.add(key)
            item["id"] = _text(item.get("id")) or f"v{index}"
            item["kind"] = _text(item.get("kind")) or "original"
            item["label"] = _text(item.get("label")) or _text(item.get("region")) or item["id"]
            item["magnet"] = magnet
            item["topic_id"] = topic_id
            item["url"] = url
            item["source_id"] = source_id or None
            item["file_path"] = file_path
            resolved.append(item)
        root = dict(game)
        root_magnet = _text(root.get("magnet"))
        root_topic = _text(root.get("topic_id"))
        root_url = _text(root.get("url"))
        root_file = _text(root.get("file_path")).strip().lstrip("/")
        chosen = None
        if not root_magnet and resolved:
            chosen = next((item for item in resolved if _text(item.get("magnet"))), resolved[0])
            root_magnet = _text(chosen.get("magnet"))
            root_topic = root_topic or _text(chosen.get("topic_id"))
            root_url = root_url or _text(chosen.get("url"))
            root_file = root_file or _text(chosen.get("file_path"))
        if root_magnet and not root_file:
            # 顶层磁力若与某个变体一致，采用该变体的 file_path/变体级 topic
            if chosen is None:
                chosen = next(
                    (item for item in resolved if _text(item.get("magnet")) == root_magnet),
                    None,
                )
            if chosen is not None:
                root_file = _text(chosen.get("file_path"))
        if root_file:
            base_topic = root_topic or _text((chosen or {}).get("topic_id"))
            if base_topic:
                root_topic = f"{base_topic}::{root_file}"
        root["magnet"] = root_magnet
        root["topic_id"] = root_topic
        root["url"] = root_url
        root["selected_file_path"] = root_file
        root["variants"] = resolved
        root["schema_version"] = 2
        if console:
            root["console"] = console
        alt_titles = _text(root.get("alt_titles"))
        if alt_titles and not isinstance(root.get("titles"), list):
            root["titles"] = [part.strip() for part in alt_titles.split("|") if part.strip()]
        entries.append(root)
    return entries


def parse_catalog_bytes(data: bytes) -> tuple[list[dict[str, Any]], int, int, int]:
    """解析上游目录 JSON 数组；返回 (有效记录, 坏条数, 同源重复 topic 条数, 无合法 magnet 条数)。"""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as cause:
        raise CatalogFetchError("上游内容不是合法 UTF-8") from cause
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError) as cause:
        raise CatalogFetchError("上游返回非法 JSON") from cause
    if isinstance(parsed, dict):
        parsed = _parse_retro_v2_document(parsed)
    if not isinstance(parsed, list):
        raise CatalogFetchError("上游目录须为 JSON 数组或复古 schema v2 文档")
    records: list[dict[str, Any]] = []
    bad = 0
    invalid_magnet = 0
    duplicate = 0
    seen_topics: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            bad += 1
            continue
        normalized = _normalize_entry(item)
        if normalized is None:
            bad += 1
            continue
        topic_id = normalized["topic_id"]
        if topic_id in seen_topics:
            duplicate += 1
            continue
        seen_topics.add(topic_id)
        if normalized["btih"] is None:
            invalid_magnet += 1
        records.append(normalized)
    return records, bad, duplicate, invalid_magnet


def resolve_local_path(settings: Settings, raw_path: str) -> Path:
    """解析 `local_file` 路径：相对数据根或数据根内绝对路径；越界抛 ApiError(400)。"""
    if not isinstance(raw_path, str) or raw_path.strip() == "":
        raise ApiError(400, "TSB_INVALID_REQUEST", "local_file 路径不能为空")
    candidate = Path(raw_path.strip()).expanduser()
    if not candidate.is_absolute():
        candidate = settings.data_root / candidate
    resolved = candidate.resolve(strict=False)
    root = settings.data_root.resolve()
    if resolved != root and root not in resolved.parents:
        raise ApiError(400, "TSB_INVALID_REQUEST", "local_file 路径须位于数据根目录内")
    return resolved


def _validate_json_url(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 须为字符串")
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 2048:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 长度非法")
    if any(ord(ch) < 33 or ch.isspace() for ch in trimmed):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 不能包含空白或控制字符")
    parts = urllib.parse.urlsplit(trimmed)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 须为 http(s):// 开头的合法 URL")
    return trimmed


def _validate_source_url(value: Any, source_type: str, settings: Settings, field: str) -> str:
    if source_type == "json_url":
        return _validate_json_url(value, field)
    if not isinstance(value, str):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 须为字符串")
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 2048 or "\x00" in trimmed:
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 路径非法")
    if any(ord(ch) < 32 for ch in trimmed):
        raise ApiError(400, "TSB_INVALID_REQUEST", f"{field} 路径非法")
    # 仅做包含性校验，不要求文件已存在
    resolve_local_path(settings, trimmed)
    return trimmed


def _like_escape(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fts_query(q: str) -> str | None:
    tokens: list[str] = []
    for raw in q.split():
        cleaned = "".join(ch for ch in raw if ch.isalnum() or ch == "_")
        if not cleaned:
            continue
        tokens.append('"' + cleaned.replace('"', '""') + '"*')
    if not tokens:
        return None
    return " ".join(tokens)


class CatalogService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._last_attempts: dict[int, float] = {}

    def _connect(self) -> sqlite3.Connection:
        return connect(self.settings.db_path)

    # —— 上游源 CRUD ——

    def _validate_source_fields(
        self,
        payload: Mapping[str, Any],
        conn: sqlite3.Connection,
        *,
        partial: bool,
        existing_row: sqlite3.Row | None,
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ApiError(400, "TSB_INVALID_REQUEST", "请求体须为 JSON 对象")
        default_lang = str(read_setting(conn, "catalog.default_lang") or "zh_hans")
        if existing_row is not None:
            base: dict[str, Any] = {
                "name": existing_row["name"],
                "type": existing_row["type"],
                "url": existing_row["url"],
                "mirrors": json.loads(existing_row["mirrors_json"] or "[]"),
                "lang": existing_row["lang"],
                "priority": int(existing_row["priority"]),
                "enabled": bool(existing_row["enabled"]),
                "sync_interval_hours": existing_row["sync_interval_hours"],
                "headers": json.loads(existing_row["headers_json"] or "{}"),
            }
        else:
            base = {
                "name": "",
                "type": "",
                "url": "",
                "mirrors": [],
                "lang": default_lang,
                "priority": 100,
                "enabled": True,
                "sync_interval_hours": None,
                "headers": {},
            }
        if not partial:
            for required in ("name", "type", "url"):
                if required not in payload:
                    raise ApiError(400, "TSB_INVALID_REQUEST", f"缺少必填字段：{required}")
        for key in (
            "name",
            "type",
            "url",
            "mirrors",
            "lang",
            "priority",
            "enabled",
            "sync_interval_hours",
            "headers",
        ):
            if key in payload:
                base[key] = payload[key]

        name = base["name"]
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
            raise ApiError(400, "TSB_INVALID_REQUEST", "name 须为 1~120 字符的字符串")
        source_type = base["type"]
        if source_type not in ("json_url", "local_file"):
            raise ApiError(400, "TSB_INVALID_REQUEST", "type 须为 json_url 或 local_file")
        url = _validate_source_url(base["url"], source_type, self.settings, "url")
        mirrors_raw = base["mirrors"]
        if mirrors_raw is None:
            mirrors_raw = []
        if not isinstance(mirrors_raw, list) or len(mirrors_raw) > MAX_MIRRORS:
            raise ApiError(
                400, "TSB_INVALID_REQUEST", f"mirrors 须为数组且不超过 {MAX_MIRRORS} 项"
            )
        mirrors: list[str] = []
        for index, item in enumerate(mirrors_raw):
            normalized = _validate_source_url(
                item, source_type, self.settings, f"mirrors[{index}]"
            )
            if normalized != url and normalized not in mirrors:
                mirrors.append(normalized)
        lang_raw = base["lang"]
        if not isinstance(lang_raw, str):
            raise ApiError(400, "TSB_INVALID_REQUEST", "lang 须为字符串")
        lang = lang_raw.strip().lower()
        if not _LANG_RE.match(lang):
            raise ApiError(400, "TSB_INVALID_REQUEST", "lang 须为 2~16 位小写字母/数字/下划线")
        priority = base["priority"]
        if isinstance(priority, bool) or not isinstance(priority, int) or priority < 0 or priority > 100000:
            raise ApiError(400, "TSB_INVALID_REQUEST", "priority 须为 0~100000 的整数")
        enabled = base["enabled"]
        if not isinstance(enabled, bool):
            raise ApiError(400, "TSB_INVALID_REQUEST", "enabled 须为布尔值")
        interval = base["sync_interval_hours"]
        if interval is not None and (isinstance(interval, bool) or not isinstance(interval, int) or interval < 1 or interval > 720):
            raise ApiError(400, "TSB_INVALID_REQUEST", "sync_interval_hours 须为 1~720 的整数或 null")
        headers_raw = base["headers"]
        if headers_raw is None:
            headers_raw = {}
        if not isinstance(headers_raw, dict) or len(headers_raw) > MAX_HEADERS:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"headers 须为对象且不超过 {MAX_HEADERS} 项")
        previous_headers: dict[str, str] = {}
        if existing_row is not None and "headers" in payload:
            previous_headers = json.loads(existing_row["headers_json"] or "{}")
        headers: dict[str, str] = {}
        for raw_key, raw_value in headers_raw.items():
            if not isinstance(raw_key, str) or not _HEADER_NAME_RE.match(raw_key):
                raise ApiError(400, "TSB_INVALID_REQUEST", "headers 名称非法")
            if not isinstance(raw_value, str) or len(raw_value) > 2048 or any(ch in raw_value for ch in "\r\n"):
                raise ApiError(400, "TSB_INVALID_REQUEST", "headers 值非法")
            value = raw_value
            if value == "***" and _SENSITIVE_HEADER_RE.search(raw_key):
                if raw_key not in previous_headers:
                    raise ApiError(400, "TSB_INVALID_REQUEST", "敏感请求头掩码值无法恢复，请填写新值")
                value = previous_headers[raw_key]
            headers[raw_key] = value
        return {
            "name": name.strip(),
            "type": source_type,
            "url": url,
            "mirrors": mirrors,
            "lang": lang,
            "priority": priority,
            "enabled": enabled,
            "sync_interval_hours": interval,
            "headers": headers,
        }

    def _source_view(self, row: sqlite3.Row) -> dict[str, Any]:
        headers_raw = json.loads(row["headers_json"] or "{}")
        headers = {
            key: ("***" if _SENSITIVE_HEADER_RE.search(str(key)) else value)
            for key, value in headers_raw.items()
        }
        return {
            "id": row["id"],
            "name": row["name"],
            "type": row["type"],
            "url": row["url"],
            "mirrors": json.loads(row["mirrors_json"] or "[]"),
            "lang": row["lang"],
            "priority": int(row["priority"]),
            "enabled": bool(row["enabled"]),
            "sync_interval_hours": row["sync_interval_hours"],
            "headers": headers,
            "etag": row["etag"],
            "last_modified": row["last_modified"],
            "last_synced_at": row["last_synced_at"],
            "last_status": row["last_status"],
            "last_error": row["last_error"],
            "last_count": int(row["last_count"] or 0),
            "cache_path": row["cache_path"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_sources(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM catalog_sources WHERE hidden = 0 ORDER BY priority ASC, id ASC"
            ).fetchall()
            return [self._source_view(row) for row in rows]
        finally:
            conn.close()

    def get_source(self, source_id: int) -> dict[str, Any]:
        return self._source_view(self.get_source_row(source_id))

    def get_source_row(self, source_id: int) -> sqlite3.Row:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM catalog_sources WHERE id = ? AND hidden = 0", (source_id,)
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_SOURCE_NOT_FOUND", "上游源不存在")
            return row
        finally:
            conn.close()

    def create_source(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                fields = self._validate_source_fields(
                    payload, conn, partial=False, existing_row=None
                )
                now = _now()
                cursor = conn.execute(
                    "INSERT INTO catalog_sources "
                    "(name, type, url, mirrors_json, lang, priority, enabled, sync_interval_hours, "
                    "headers_json, last_status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'never', ?, ?)",
                    (
                        fields["name"],
                        fields["type"],
                        fields["url"],
                        json.dumps(fields["mirrors"], ensure_ascii=False),
                        fields["lang"],
                        fields["priority"],
                        1 if fields["enabled"] else 0,
                        fields["sync_interval_hours"],
                        json.dumps(fields["headers"], ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                rowid = cursor.lastrowid
                if rowid is None:
                    raise ApiError(500, "TSB_SOURCE_INSERT_FAILED", "插入上游源后未返回 ID")
                row = conn.execute(
                    "SELECT * FROM catalog_sources WHERE id = ?", (rowid,)
                ).fetchone()
                return self._source_view(row)
            finally:
                conn.close()

    def update_source(
        self, source_id: int, payload: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM catalog_sources WHERE id = ?", (source_id,)
                ).fetchone()
                if existing is None:
                    raise ApiError(404, "TSB_SOURCE_NOT_FOUND", "上游源不存在")
                fields = self._validate_source_fields(
                    payload, conn, partial=True, existing_row=existing
                )
                reset_conditional = (
                    fields["type"] != existing["type"] or fields["url"] != existing["url"]
                )
                assignments = [
                    "name = ?",
                    "type = ?",
                    "url = ?",
                    "mirrors_json = ?",
                    "lang = ?",
                    "priority = ?",
                    "enabled = ?",
                    "sync_interval_hours = ?",
                    "headers_json = ?",
                    "updated_at = ?",
                ]
                params: list[Any] = [
                    fields["name"],
                    fields["type"],
                    fields["url"],
                    json.dumps(fields["mirrors"], ensure_ascii=False),
                    fields["lang"],
                    fields["priority"],
                    1 if fields["enabled"] else 0,
                    fields["sync_interval_hours"],
                    json.dumps(fields["headers"], ensure_ascii=False),
                    _now(),
                ]
                if reset_conditional:
                    assignments.extend(["etag = NULL", "last_modified = NULL"])
                params.append(source_id)
                conn.execute(
                    f"UPDATE catalog_sources SET {', '.join(assignments)} WHERE id = ?",
                    params,
                )
                updated = conn.execute(
                    "SELECT * FROM catalog_sources WHERE id = ?", (source_id,)
                ).fetchone()
                aggregate = self._aggregate_locked()
                return self._source_view(updated), aggregate
            finally:
                conn.close()

    def delete_source(self, source_id: int) -> dict[str, Any]:
        with self._lock:
            conn = self._connect()
            try:
                existing = conn.execute(
                    "SELECT * FROM catalog_sources WHERE id = ?", (source_id,)
                ).fetchone()
                if existing is None:
                    raise ApiError(404, "TSB_SOURCE_NOT_FOUND", "上游源不存在")
                cache_path = existing["cache_path"]
                conn.execute("DELETE FROM catalog_sources WHERE id = ?", (source_id,))
                candidates = [f"cache/sources/{source_id}.json"]
                if cache_path:
                    candidates.append(str(cache_path))
                for candidate in candidates:
                    self._unlink_within_data_root(candidate)
                return self._aggregate_locked()
            finally:
                conn.close()

    def _unlink_within_data_root(self, relative_path: str) -> None:
        root = self.settings.data_root.resolve()
        target = (self.settings.data_root / relative_path).resolve(strict=False)
        if target != root and root not in target.parents:
            return
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass

    # —— 抓取 ——

    def _http_get(
        self,
        url: str,
        extra_headers: Mapping[str, str],
        etag: str | None,
        last_modified: str | None,
        conditional: bool,
    ) -> FetchOutcome:
        request_headers = {
            "User-Agent": "TorrentSeedBox/0.1",
            "Accept": "application/json, */*",
        }
        request_headers.update(extra_headers)
        if conditional:
            if etag:
                request_headers["If-None-Match"] = etag
            if last_modified:
                request_headers["If-Modified-Since"] = last_modified
        request = urllib.request.Request(url, headers=request_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SEC) as response:
                status = int(getattr(response, "status", 200) or 200)
                if status == 304:
                    return FetchOutcome(
                        "not_modified", None, etag, last_modified, url, 304
                    )
                content_length = response.headers.get("Content-Length")
                if content_length and content_length.isdigit() and int(content_length) > MAX_CATALOG_BYTES:
                    raise CatalogFetchError(f"响应过大（Content-Length={content_length}）")
                data = response.read(MAX_CATALOG_BYTES + 1)
                if len(data) > MAX_CATALOG_BYTES:
                    raise CatalogFetchError("响应超过大小上限")
                return FetchOutcome(
                    "ok",
                    data,
                    response.headers.get("ETag"),
                    response.headers.get("Last-Modified"),
                    url,
                    status,
                )
        except urllib.error.HTTPError as exc:
            try:
                if exc.code == 304:
                    return FetchOutcome("not_modified", None, etag, last_modified, url, 304)
                raise CatalogFetchError(f"HTTP {exc.code}") from exc
            finally:
                exc.close()
        except CatalogFetchError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise CatalogFetchError(f"连接失败：{reason}") from exc
        except ValueError as exc:
            raise CatalogFetchError(f"请求地址非法：{exc}") from exc

    def _fetch_source(self, row: sqlite3.Row, *, conditional: bool) -> FetchOutcome:
        source_type = row["type"]
        mirrors = json.loads(row["mirrors_json"] or "[]")
        candidates = [row["url"], *mirrors]
        headers = json.loads(row["headers_json"] or "{}")
        etag = row["etag"] if conditional else None
        last_modified = row["last_modified"] if conditional else None
        errors: list[str] = []
        for index, candidate in enumerate(candidates):
            label = "主地址" if index == 0 else f"镜像{index}"
            if source_type == "json_url":
                try:
                    return self._http_get(
                        candidate,
                        headers,
                        etag if index == 0 else None,
                        last_modified if index == 0 else None,
                        conditional and index == 0,
                    )
                except CatalogFetchError as exc:
                    errors.append(f"{label}: {exc}")
            else:
                try:
                    path = resolve_local_path(self.settings, candidate)
                    if not path.is_file():
                        raise CatalogFetchError("文件不存在")
                    stat = path.stat()
                    if stat.st_size > MAX_CATALOG_BYTES:
                        raise CatalogFetchError("文件过大")
                    data = path.read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    file_etag = f'"{digest}"'
                    mtime_header = email.utils.formatdate(stat.st_mtime, usegmt=True)
                    if conditional and etag == file_etag:
                        return FetchOutcome(
                            "not_modified", None, file_etag, mtime_header, candidate, None
                        )
                    return FetchOutcome(
                        "ok", data, file_etag, mtime_header, candidate, None
                    )
                except (CatalogFetchError, ApiError) as exc:
                    errors.append(f"{label}: {exc}")
                except OSError as exc:
                    errors.append(f"{label}: 读取失败：{exc}")
        raise CatalogFetchError("；".join(errors)[:300] or "抓取失败")

    def _write_cache(self, relative_path: str, data: bytes) -> None:
        target = (self.settings.data_root / relative_path).resolve(strict=False)
        root = self.settings.data_root.resolve()
        if target != root and root not in target.parents:
            raise CatalogFetchError("缓存路径越界")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.parent / f".tmp-{target.name}-{uuid.uuid4().hex}"
        try:
            with temp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    pass

    def _sync_one(self, row: sqlite3.Row) -> dict[str, Any]:
        source_id = int(row["id"])
        name = str(row["name"])
        started = time.monotonic()
        result: dict[str, Any] = {
            "source_id": source_id,
            "name": name,
            "ok": False,
            "status": "error",
            "count": 0,
            "bad_count": 0,
            "duplicate_count": 0,
            "invalid_magnet_count": 0,
            "url_used": None,
            "http_status": None,
            "error": None,
            "duration_ms": 0,
        }
        try:
            outcome = self._fetch_source(row, conditional=True)
        except CatalogFetchError as exc:
            message = str(exc)[:300]
            self._mark_source(source_id, ok=False, error=message)
            result["error"] = message
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            return result
        if outcome.status == "not_modified":
            self._mark_source(
                source_id,
                ok=True,
                error=None,
                synced=True,
                etag=outcome.etag or row["etag"],
                last_modified=outcome.last_modified or row["last_modified"],
            )
            result.update(
                {
                    "ok": True,
                    "status": "not_modified",
                    "count": int(row["last_count"] or 0),
                    "url_used": outcome.url_used,
                    "http_status": outcome.http_status,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            )
            return result
        try:
            if outcome.data is None:
                raise CatalogFetchError("上游返回空内容")
            records, bad, duplicate, invalid_magnet = parse_catalog_bytes(outcome.data)
        except CatalogFetchError as exc:
            message = str(exc)[:300]
            self._mark_source(source_id, ok=False, error=message)
            result["error"] = message
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            return result
        cache_relative = f"cache/sources/{source_id}.json"
        try:
            self._write_cache(cache_relative, outcome.data)
        except (OSError, CatalogFetchError) as exc:
            message = f"写入缓存失败：{exc}"[:300]
            self._mark_source(source_id, ok=False, error=message)
            result["error"] = message
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            return result
        now = _now()
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE catalog_sources SET cache_path = ?, etag = ?, last_modified = ?, "
                "last_synced_at = ?, last_status = 'ok', last_error = NULL, last_count = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    cache_relative,
                    outcome.etag,
                    outcome.last_modified,
                    now,
                    len(records),
                    now,
                    source_id,
                ),
            )
        finally:
            conn.close()
        result.update(
            {
                "ok": True,
                "status": "synced",
                "count": len(records),
                "bad_count": bad,
                "duplicate_count": duplicate,
                "invalid_magnet_count": invalid_magnet,
                "url_used": outcome.url_used,
                "http_status": outcome.http_status,
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        )
        return result

    def _mark_source(
        self,
        source_id: int,
        *,
        ok: bool,
        error: str | None,
        synced: bool = False,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> None:
        now = _now()
        conn = self._connect()
        try:
            if ok:
                if synced:
                    conn.execute(
                        "UPDATE catalog_sources SET "
                        "etag = COALESCE(?, etag), last_modified = COALESCE(?, last_modified), "
                        "last_synced_at = ?, last_status = 'ok', last_error = NULL, updated_at = ? "
                        "WHERE id = ?",
                        (etag, last_modified, now, now, source_id),
                    )
                else:
                    conn.execute(
                        "UPDATE catalog_sources SET last_status = 'ok', last_error = NULL, "
                        "updated_at = ? WHERE id = ?",
                        (now, source_id),
                    )
            else:
                conn.execute(
                    "UPDATE catalog_sources SET last_status = 'error', last_error = ?, "
                    "updated_at = ? WHERE id = ?",
                    (error, now, source_id),
                )
        finally:
            conn.close()

    def test_source(self, source_id: int) -> dict[str, Any]:
        row = self.get_source_row(source_id)
        started = time.monotonic()
        result: dict[str, Any] = {
            "source_id": source_id,
            "name": row["name"],
            "ok": False,
            "count": 0,
            "bad_count": 0,
            "duplicate_count": 0,
            "invalid_magnet_count": 0,
            "url_used": None,
            "http_status": None,
            "duration_ms": 0,
            "sample": [],
            "error": None,
        }
        try:
            outcome = self._fetch_source(row, conditional=False)
            if outcome.data is None:
                raise CatalogFetchError("上游返回空内容")
            records, bad, duplicate, invalid_magnet = parse_catalog_bytes(outcome.data)
        except CatalogFetchError as exc:
            result["error"] = str(exc)[:300]
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            return result
        sample = [
            {
                "topic_id": record["topic_id"],
                "title": record["title"],
                "title_clean": record["title_clean"],
                "size": record["size_text"],
                "size_bytes": record["size_bytes"],
                "btih": record["btih"],
                "magnet": record["magnet"],
            }
            for record in records[:3]
        ]
        result.update(
            {
                "ok": True,
                "count": len(records),
                "bad_count": bad,
                "duplicate_count": duplicate,
                "invalid_magnet_count": invalid_magnet,
                "url_used": outcome.url_used,
                "http_status": outcome.http_status,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "sample": sample,
            }
        )
        return result

    # —— 同步与聚合 ——

    def sync_sources(
        self, source_ids: list[int] | None = None
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if source_ids is None:
                    rows = conn.execute(
                        "SELECT * FROM catalog_sources WHERE enabled = 1 AND hidden = 0 "
                        "ORDER BY priority ASC, id ASC"
                    ).fetchall()
                else:
                    rows = []
                    for source_id in source_ids:
                        row = conn.execute(
                            "SELECT * FROM catalog_sources WHERE id = ?", (source_id,)
                        ).fetchone()
                        if row is None:
                            raise ApiError(404, "TSB_SOURCE_NOT_FOUND", "上游源不存在")
                        rows.append(row)
            finally:
                conn.close()
            results: list[dict[str, Any]] = []
            for row in rows:
                try:
                    results.append(self._sync_one(row))
                except Exception as exc:  # 单源异常隔离
                    logger.warning("sync source %s failed: %s", row["id"], exc)
                    results.append(
                        {
                            "source_id": int(row["id"]),
                            "name": row["name"],
                            "ok": False,
                            "status": "error",
                            "count": 0,
                            "bad_count": 0,
                            "duplicate_count": 0,
                            "invalid_magnet_count": 0,
                            "url_used": None,
                            "http_status": None,
                            "error": str(exc)[:300],
                            "duration_ms": 0,
                        }
                    )
            aggregate = self._aggregate_locked()
            return results, aggregate

    def sync_source(self, source_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
        results, aggregate = self.sync_sources([source_id])
        return results[0], aggregate

    def sync_due_sources(self) -> tuple[list[dict[str, Any]], dict[str, Any]] | tuple[None, None]:
        with self._lock:
            conn = self._connect()
            try:
                default_interval = int(read_setting(conn, "catalog.sync_interval_hours") or 12)
                rows = conn.execute(
                    "SELECT * FROM catalog_sources WHERE enabled = 1 AND hidden = 0 "
                    "ORDER BY priority ASC, id ASC"
                ).fetchall()
            finally:
                conn.close()
            now = time.time()
            due: list[sqlite3.Row] = []
            for row in rows:
                source_id = int(row["id"])
                interval = int(row["sync_interval_hours"] or default_interval)
                interval_sec = max(1, interval) * 3600
                last_synced = row["last_synced_at"]
                if last_synced is not None and now - int(last_synced) < interval_sec:
                    continue
                attempted = self._last_attempts.get(source_id)
                if attempted is not None and now - attempted < min(interval_sec, 1800):
                    continue
                due.append(row)
            if not due:
                return None, None
            results: list[dict[str, Any]] = []
            for row in due:
                self._last_attempts[int(row["id"])] = time.time()
                try:
                    results.append(self._sync_one(row))
                except Exception as exc:
                    logger.warning("due sync source %s failed: %s", row["id"], exc)
                    results.append(
                        {
                            "source_id": int(row["id"]),
                            "name": row["name"],
                            "ok": False,
                            "status": "error",
                            "count": 0,
                            "bad_count": 0,
                            "duplicate_count": 0,
                            "invalid_magnet_count": 0,
                            "url_used": None,
                            "http_status": None,
                            "error": str(exc)[:300],
                            "duration_ms": 0,
                        }
                    )
            aggregate = self._aggregate_locked()
            return results, aggregate

    def _read_source_records(
        self, row: sqlite3.Row
    ) -> tuple[list[dict[str, Any]], int, int, int] | None:
        cache_path = row["cache_path"]
        if not cache_path:
            return None
        root = self.settings.data_root.resolve()
        target = (self.settings.data_root / str(cache_path)).resolve(strict=False)
        if target != root and root not in target.parents:
            return None
        if not target.is_file():
            return None
        try:
            data = target.read_bytes()
            return parse_catalog_bytes(data)
        except (OSError, CatalogFetchError) as exc:
            logger.warning("read cache for source %s failed: %s", row["id"], exc)
            return None

    # —— 本站自建游戏（is_custom=1）辅助 ——

    def _custom_source_id(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT id FROM catalog_sources WHERE url = ?", (CUSTOM_SOURCE_URL,)
        ).fetchone()
        if row is not None:
            return int(row["id"])
        now = _now()
        cursor = conn.execute(
            "INSERT INTO catalog_sources (id, name, type, url, mirrors_json, lang, priority, enabled, "
            "last_status, hidden, created_at, updated_at) "
            "VALUES (-1, '本站自建游戏', 'local_file', ?, '[]', 'zh_hans', 0, 0, 'never', 1, ?, ?)",
            (CUSTOM_SOURCE_URL, now, now),
        )
        return int(cursor.lastrowid or -1)

    @staticmethod
    def _custom_content_hash(conn: sqlite3.Connection) -> str:
        rows = conn.execute(
            "SELECT id, exported_topic_id, raw_json, btih, lang FROM games "
            "WHERE is_custom = 1 ORDER BY id ASC"
        ).fetchall()
        parts = [
            [
                int(row["id"]),
                str(row["exported_topic_id"]),
                str(row["raw_json"] or ""),
                str(row["btih"] or ""),
                str(row["lang"] or ""),
            ]
            for row in rows
        ]
        return hashlib.sha256(
            json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def next_custom_game_id(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT MAX(id) AS m FROM games WHERE is_custom = 1").fetchone()
        current = int(row["m"] or 0) if row is not None else 0
        return max(CUSTOM_GAME_ID_BASE, current) + 1

    def refresh_custom_catalog(self) -> dict[str, Any]:
        """自建游戏增删改后刷新 FTS/语言标签/合集/热度并递增目录版本（不重建上游聚合）。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "DELETE FROM games_fts WHERE rowid IN "
                        "(SELECT id FROM games WHERE is_custom = 1)"
                    )
                    conn.execute(
                        "INSERT INTO games_fts (rowid, title_clean, genre, developer, description) "
                        "SELECT id, title_clean, genre, developer, description FROM games "
                        "WHERE is_custom = 1"
                    )
                    self._enrich_base_fields(conn)
                    self._apply_collections(conn)
                    meta = conn.execute("SELECT * FROM catalog_meta WHERE id = 1").fetchone()
                    custom_hash = self._custom_content_hash(conn)
                    upstream_hash = (
                        str(meta["upstream_hash"])
                        if meta is not None and meta["upstream_hash"]
                        else hashlib.sha256(b"[]").hexdigest()
                    )
                    old_custom_hash = meta["custom_hash"] if meta is not None else None
                    old_version = int(meta["catalog_version"] or 0) if meta is not None else 0
                    old_built_at = meta["built_at"] if meta is not None else None
                    upstream_count = int(
                        conn.execute(
                            "SELECT COUNT(*) AS c FROM games WHERE is_custom = 0"
                        ).fetchone()["c"]
                        or 0
                    )
                    custom_count = int(
                        conn.execute(
                            "SELECT COUNT(*) AS c FROM games WHERE is_custom = 1"
                        ).fetchone()["c"]
                        or 0
                    )
                    changed = old_custom_hash != custom_hash
                    now = _now()
                    version = old_version + 1 if changed else old_version
                    built_at = now if changed else old_built_at
                    content_hash = hashlib.sha256(
                        f"{upstream_hash}:{custom_hash}".encode()
                    ).hexdigest()
                    source_counts_json = (
                        str(meta["source_counts_json"] or "{}") if meta is not None else "{}"
                    )
                    conn.execute(
                        "INSERT INTO catalog_meta (id, catalog_version, built_at, item_count, "
                        "source_counts_json, content_hash, upstream_hash, custom_hash) "
                        "VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET catalog_version = excluded.catalog_version, "
                        "built_at = excluded.built_at, item_count = excluded.item_count, "
                        "source_counts_json = excluded.source_counts_json, "
                        "content_hash = excluded.content_hash, upstream_hash = excluded.upstream_hash, "
                        "custom_hash = excluded.custom_hash",
                        (
                            version, built_at, upstream_count + custom_count, source_counts_json,
                            content_hash, upstream_hash, custom_hash,
                        ),
                    )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
            return {
                "changed": changed,
                "catalog_version": version,
                "built_at": built_at,
                "item_count": upstream_count + custom_count,
                "custom_count": custom_count,
            }

    def _aggregate_locked(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            now = _now()
            default_lang = str(read_setting(conn, "catalog.default_lang") or "zh_hans")
            sources = conn.execute(
                "SELECT * FROM catalog_sources WHERE enabled = 1 AND hidden = 0 "
                "ORDER BY priority ASC, id ASC"
            ).fetchall()
            previous_map: dict[tuple[int, str], str] = {}
            previous_btih_map: dict[str, str] = {}
            for previous in conn.execute(
                "SELECT source_id, topic_id, exported_topic_id, btih FROM games WHERE is_custom = 0"
            ).fetchall():
                exported_previous = str(previous["exported_topic_id"])
                previous_map[(int(previous["source_id"]), str(previous["topic_id"]))] = (
                    exported_previous
                )
                if previous["btih"]:
                    previous_btih_map[str(previous["btih"])] = exported_previous
            groups: dict[tuple[Any, ...], dict[str, Any]] = {}
            source_counts: dict[str, dict[str, Any]] = {}
            for source in sources:
                source_id = int(source["id"])
                parsed = self._read_source_records(source)
                if parsed is None:
                    source_counts[str(source_id)] = {
                        "name": source["name"],
                        "entries": 0,
                        "bad": 0,
                        "invalid_magnet": 0,
                        "cached": False,
                    }
                    continue
                records, bad, _duplicate, invalid_magnet = parsed
                source_lang = str(source["lang"] or "auto")
                lang = default_lang if source_lang == "auto" else source_lang
                source_counts[str(source_id)] = {
                    "name": source["name"],
                    "entries": len(records),
                    "bad": bad,
                    "invalid_magnet": invalid_magnet,
                    "cached": True,
                }
                for record in records:
                    btih = record["btih"]
                    key: tuple[Any, ...] = (
                        ("btih", btih)
                        if btih
                        else ("entry", source_id, record["topic_id"])
                    )
                    group = groups.get(key)
                    if group is None:
                        groups[key] = {
                            "primary_source_id": source_id,
                            "primary_topic_id": record["topic_id"],
                            "btih": btih,
                            "raw": dict(record["raw"]),
                            "source_ids": [source_id],
                            "alt_topic_ids": [],
                            "lang": lang,
                        }
                    else:
                        if source_id not in group["source_ids"]:
                            group["source_ids"].append(source_id)
                        alt_id = record["topic_id"]
                        if (
                            alt_id != group["primary_topic_id"]
                            and alt_id not in group["alt_topic_ids"]
                        ):
                            group["alt_topic_ids"].append(alt_id)
                        _fill_missing(group["raw"], record["raw"])
            rows_to_insert: list[tuple[Any, ...]] = []
            fts_rows: list[tuple[Any, ...]] = []
            hash_parts: list[tuple[Any, ...]] = []
            used_exported: set[str] = set()
            for index, group in enumerate(groups.values(), start=1):
                raw = group["raw"]
                base_topic = str(group["primary_topic_id"])
                previous_exported = None
                if group["btih"]:
                    previous_exported = previous_btih_map.get(str(group["btih"]))
                if previous_exported is None:
                    previous_exported = previous_map.get(
                        (int(group["primary_source_id"]), base_topic)
                    )
                if previous_exported and previous_exported not in used_exported:
                    exported = previous_exported
                elif base_topic not in used_exported:
                    exported = base_topic
                else:
                    candidate = f"src{group['primary_source_id']}-{base_topic}"
                    if candidate in used_exported:
                        suffix = 2
                        while f"src{group['primary_source_id']}-{base_topic}-{suffix}" in used_exported:
                            suffix += 1
                        candidate = f"src{group['primary_source_id']}-{base_topic}-{suffix}"
                    exported = candidate
                used_exported.add(exported)
                cols = _columns_from_raw(raw, group["btih"], base_topic)
                raw_json = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
                rows_to_insert.append(
                    (
                        index,
                        base_topic,
                        exported,
                        int(group["primary_source_id"]),
                        json.dumps(group["source_ids"], ensure_ascii=False),
                        json.dumps(group["alt_topic_ids"], ensure_ascii=False),
                        cols["title"],
                        cols["title_clean"],
                        cols["size_text"],
                        cols["size_bytes"],
                        group["btih"],
                        cols["magnet"],
                        cols["url"],
                        cols["year"],
                        cols["genre"],
                        cols["developer"],
                        cols["publisher"],
                        cols["image_format"],
                        cols["interface_lang"],
                        cols["voice_lang"],
                        cols["multiplayer"],
                        cols["cover"],
                        cols["screenshots_json"],
                        cols["description"],
                        cols["titles_json"],
                        now,
                        now,
                        group["lang"],
                        raw_json,
                    )
                )
                fts_rows.append(
                    (
                        index,
                        cols["title_clean"],
                        cols["genre"],
                        cols["developer"],
                        cols["description"],
                    )
                )
                hash_parts.append(
                    (exported, int(group["primary_source_id"]), base_topic, raw_json)
                )
            upstream_hash = hashlib.sha256(
                json.dumps(hash_parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            custom_hash = self._custom_content_hash(conn)
            custom_count = int(
                conn.execute("SELECT COUNT(*) AS c FROM games WHERE is_custom = 1").fetchone()["c"]
                or 0
            )
            content_hash = hashlib.sha256(
                f"{upstream_hash}:{custom_hash}".encode()
            ).hexdigest()
            item_count = len(groups) + custom_count
            meta_row = conn.execute("SELECT * FROM catalog_meta WHERE id = 1").fetchone()
            old_hash = meta_row["content_hash"] if meta_row is not None else None
            old_version = int(meta_row["catalog_version"] or 0) if meta_row is not None else 0
            old_built_at = meta_row["built_at"] if meta_row is not None else None
            changed = old_hash != content_hash
            version = old_version + 1 if changed else old_version
            built_at = now if changed else old_built_at
            source_counts_json = json.dumps(source_counts, ensure_ascii=False)
            conn.execute("BEGIN IMMEDIATE")
            try:
                # 只重建上游聚合条目；本站自建游戏（is_custom=1）及其 FTS/合集成员保留。
                conn.execute(
                    "DELETE FROM games_fts WHERE rowid IN "
                    "(SELECT id FROM games WHERE is_custom = 0)"
                )
                conn.execute("DELETE FROM games WHERE is_custom = 0")
                conn.executemany(
                    "INSERT INTO games ("
                    "id, topic_id, exported_topic_id, source_id, source_ids_json, alt_topic_ids_json, "
                    "title, title_clean, size_text, size_bytes, btih, magnet, url, year, genre, developer, "
                    "publisher, image_format, interface_lang, voice_lang, multiplayer, cover, "
                    "screenshots_json, description, titles_json, first_seen_at, updated_at, lang, raw_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows_to_insert,
                )
                conn.executemany(
                    "INSERT INTO games_fts (rowid, title_clean, genre, developer, description) "
                    "VALUES (?, ?, ?, ?, ?)",
                    fts_rows,
                )
                self._apply_enrichment(conn)
                conn.execute(
                    "INSERT INTO catalog_meta (id, catalog_version, built_at, item_count, "
                    "source_counts_json, content_hash, upstream_hash, custom_hash) "
                    "VALUES (1, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET catalog_version = excluded.catalog_version, "
                    "built_at = excluded.built_at, item_count = excluded.item_count, "
                    "source_counts_json = excluded.source_counts_json, content_hash = excluded.content_hash, "
                    "upstream_hash = excluded.upstream_hash, custom_hash = excluded.custom_hash",
                    (
                        version, built_at, item_count, source_counts_json,
                        content_hash, upstream_hash, custom_hash,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return {
                "changed": changed,
                "catalog_version": version,
                "built_at": built_at,
                "item_count": item_count,
                "source_counts": source_counts,
            }
        finally:
            conn.close()

    # —— 目录查询 ——

    def _game_view(
        self,
        row: sqlite3.Row,
        *,
        collections_list: list[str] | None = None,
    ) -> dict[str, Any]:
        raw = json.loads(row["raw_json"] or "{}")
        if not isinstance(raw, dict):
            raw = {}
        try:
            screenshots = json.loads(row["screenshots_json"] or "[]")
        except json.JSONDecodeError:
            screenshots = []
        try:
            titles = json.loads(row["titles_json"] or "[]")
        except json.JSONDecodeError:
            titles = []
        try:
            source_ids = json.loads(row["source_ids_json"] or "[]")
        except json.JSONDecodeError:
            source_ids = []
        try:
            alt_topic_ids = json.loads(row["alt_topic_ids_json"] or "[]")
        except json.JSONDecodeError:
            alt_topic_ids = []
        return {
            "id": row["id"],
            "topic_id": row["topic_id"],
            "exported_topic_id": row["exported_topic_id"],
            "title": row["title"],
            "title_clean": row["title_clean"],
            "size": row["size_text"] or "",
            "size_bytes": row["size_bytes"],
            "magnet": row["magnet"],
            "btih": row["btih"],
            "url": row["url"] or "",
            "year": row["year"] or "",
            "genre": row["genre"] or "",
            "developer": row["developer"] or "",
            "publisher": row["publisher"] or "",
            "image_format": row["image_format"] or "",
            "interface_lang": row["interface_lang"] or "",
            "voice_lang": row["voice_lang"] or "",
            "multiplayer": row["multiplayer"] or "",
            "cover": row["cover"] or "",
            "screenshots": screenshots if isinstance(screenshots, list) else [],
            "description": row["description"] or "",
            "titles": titles,
            "languages": raw.get("languages", ""),
            "update_version": raw.get("update_version"),
            "version": raw.get("version", ""),
            "is_romset": raw.get("is_romset", False),
            "content_type": raw.get("content_type", ""),
            "schema_version": raw.get("schema_version", 1),
            "console": raw.get("console", ""),
            "selected_file_path": raw.get("selected_file_path") or raw.get("file_path") or "",
            "variants": raw.get("variants") if isinstance(raw.get("variants"), list) else [],
            "performance": raw.get("performance", ""),
            "source_id": row["source_id"],
            "source_ids": source_ids if isinstance(source_ids, list) else [],
            "alt_topic_ids": alt_topic_ids if isinstance(alt_topic_ids, list) else [],
            "lang": row["lang"],
            "title_id": row["title_id"] or raw.get("title_id", ""),
            "lang_codes": [code for code in str(row["lang_codes"] or "").split(",") if code],
            "lang_primary": row["lang_primary"] or "",
            "is_port": bool(row["is_port"]),
            "metacritic": row["metacritic"],
            "collection_count": int(row["collection_count"] or 0),
            "hot_score": float(row["hot_score"] or 0.0),
            "collections": collections_list or [],
            "publishable": bool(row["btih"]),
            "has_task": row["task_id"] is not None,
            "task_id": row["task_id"],
            "task_state": row["task_state"],
            "is_custom": bool(row["is_custom"]),
            "first_seen_at": row["first_seen_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _int_param(
        value: Any,
        name: str,
        *,
        default: int | None = None,
        minimum: int | None = None,
        clamp_max: int | None = None,
    ) -> int | None:
        if value is None or (isinstance(value, str) and value.strip() == ""):
            return default
        if isinstance(value, bool):
            raise ApiError(400, "TSB_INVALID_REQUEST", f"{name} 须为整数")
        try:
            parsed = int(str(value).strip())
        except (TypeError, ValueError) as cause:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"{name} 须为整数") from cause
        if minimum is not None and parsed < minimum:
            raise ApiError(400, "TSB_INVALID_REQUEST", f"{name} 不能小于 {minimum}")
        if clamp_max is not None and parsed > clamp_max:
            parsed = clamp_max
        return parsed

    def list_games(self, params: Mapping[str, Any]) -> dict[str, Any]:
        q = str(params.get("q") or "").strip()
        genre = str(params.get("genre") or "").strip()
        lang = str(params.get("lang") or "").strip()
        language = str(params.get("language") or "").strip().lower()
        if language and language not in ("zh", "en", "ru", "ja", "ko", "es", "fr", "de", "it", "pt"):
            raise ApiError(400, "TSB_INVALID_REQUEST", "language 须为 zh/en/ru/ja/ko/es/fr/de/it/pt")
        collection_raw = str(params.get("collection") or "").strip()
        collection: str | None = None
        if collection_raw and collection_raw not in ("all", "all_games"):
            if collection_raw not in COLLECTION_BY_ID:
                raise ApiError(400, "TSB_INVALID_REQUEST", "collection 非法")
            collection = collection_raw
        sort_raw = str(params.get("sort") or "").strip().lower()
        allowed_sorts = {
            "relevance",
            "size_desc",
            "size_asc",
            "updated",
            "rating_desc",
            "rating_asc",
            "year_desc",
            "name_asc",
            "hot",
            "curated",
        }
        if sort_raw and sort_raw not in allowed_sorts:
            raise ApiError(
                400,
                "TSB_INVALID_REQUEST",
                "sort 须为 relevance/size_desc/size_asc/updated/rating_desc/rating_asc/year_desc/name_asc/hot/curated",
            )
        if sort_raw:
            sort = sort_raw
        elif collection:
            sort = "curated"
        elif q:
            sort = "relevance"
        else:
            sort = "updated"
        if sort == "curated" and not collection:
            raise ApiError(400, "TSB_INVALID_REQUEST", "sort=curated 须同时指定 collection")
        page = self._int_param(params.get("page"), "page", default=1, minimum=1) or 1
        page_size = (
            self._int_param(
                params.get("page_size"), "page_size", default=24, minimum=1, clamp_max=100
            )
            or 24
        )
        min_size = self._int_param(params.get("min_size"), "min_size", default=None, minimum=0)
        max_size = self._int_param(params.get("max_size"), "max_size", default=None, minimum=0)
        has_task_raw = params.get("has_task")
        has_task: bool | None = None
        if has_task_raw is not None and str(has_task_raw).strip() != "":
            lowered = str(has_task_raw).strip().lower()
            if lowered in ("true", "1", "yes"):
                has_task = True
            elif lowered in ("false", "0", "no"):
                has_task = False
            else:
                raise ApiError(400, "TSB_INVALID_REQUEST", "has_task 须为 true/false")
        rated_raw = params.get("rated")
        rated: bool | None = None
        if rated_raw is not None and str(rated_raw).strip() != "":
            lowered = str(rated_raw).strip().lower()
            if lowered in ("true", "1", "yes"):
                rated = True
            elif lowered in ("false", "0", "no"):
                rated = False
            else:
                raise ApiError(400, "TSB_INVALID_REQUEST", "rated 须为 true/false")
        ids_raw = params.get("ids")
        ids: list[int] | None = None
        if ids_raw is not None and str(ids_raw).strip() != "":
            parts = [part.strip() for part in str(ids_raw).split(",") if part.strip()]
            if len(parts) > 300:
                raise ApiError(400, "TSB_INVALID_REQUEST", "ids 最多 300 个")
            try:
                parsed_ids = [int(part) for part in parts]
            except ValueError as cause:
                raise ApiError(400, "TSB_INVALID_REQUEST", "ids 须为逗号分隔的整数") from cause
            if any(value <= 0 for value in parsed_ids):
                raise ApiError(400, "TSB_INVALID_REQUEST", "ids 须为正整数")
            ids = sorted(set(parsed_ids)) or None

        join_parts = ["FROM games g"]
        args: list[Any] = []
        fts_expr = _fts_query(q) if q else None
        if fts_expr:
            join_parts.append(
                "LEFT JOIN (SELECT rowid AS id, bm25(games_fts) AS rank FROM games_fts "
                "WHERE games_fts MATCH ?) f ON f.id = g.id"
            )
            args.append(fts_expr)
        else:
            join_parts.append("LEFT JOIN (SELECT NULL AS id, NULL AS rank) f ON 1 = 0")
        join_parts.append("LEFT JOIN tasks t ON t.btih = g.btih")
        if collection:
            join_parts.append(
                "INNER JOIN game_collections gc_filter ON gc_filter.game_id = g.id "
                "AND gc_filter.collection_id = ?"
            )
            args.append(collection)
        if sort == "curated":
            join_parts.append(
                "LEFT JOIN game_collections gc_order ON gc_order.game_id = g.id "
                "AND gc_order.collection_id = ?"
            )
            args.append(collection)
        from_sql = " ".join(join_parts)

        where_clauses: list[str] = []
        where_args: list[Any] = []
        base_where_clauses: list[str] = []
        base_where_args: list[Any] = []
        if q:
            like = _like_escape(q)
            q_conditions = [
                "g.title_clean LIKE ? ESCAPE '\\'",
                "g.title LIKE ? ESCAPE '\\'",
                "g.titles_json LIKE ? ESCAPE '\\'",
                "g.title_id LIKE ? ESCAPE '\\'",
                "g.developer LIKE ? ESCAPE '\\'",
                "g.genre LIKE ? ESCAPE '\\'",
                "g.description LIKE ? ESCAPE '\\'",
            ]
            where_args.extend([like] * len(q_conditions))
            if fts_expr:
                q_conditions.insert(0, "f.id IS NOT NULL")
            where_clauses.append("(" + " OR ".join(q_conditions) + ")")
        if genre:
            base_where_clauses.append("g.genre = ? COLLATE NOCASE")
            base_where_args.append(genre)
        if lang:
            base_where_clauses.append(
                "(g.lang = ? COLLATE NOCASE OR g.interface_lang LIKE ? ESCAPE '\\')"
            )
            base_where_args.extend([lang, _like_escape(lang)])
        if language:
            base_where_clauses.append("instr(',' || g.lang_codes || ',', ',' || ? || ',') > 0")
            base_where_args.append(language)
        if min_size is not None:
            base_where_clauses.append("g.size_bytes IS NOT NULL AND g.size_bytes >= ?")
            base_where_args.append(min_size)
        if max_size is not None:
            base_where_clauses.append("g.size_bytes IS NOT NULL AND g.size_bytes <= ?")
            base_where_args.append(max_size)
        if has_task is True:
            base_where_clauses.append("t.id IS NOT NULL")
        elif has_task is False:
            base_where_clauses.append("t.id IS NULL")
        if rated is True:
            base_where_clauses.append("g.metacritic IS NOT NULL")
        elif rated is False:
            base_where_clauses.append("g.metacritic IS NULL")
        if ids:
            base_where_clauses.append("g.id IN (" + ",".join("?" for _ in ids) + ")")
            base_where_args.extend(ids)
        where_clauses.extend(base_where_clauses)
        where_args.extend(base_where_args)
        where_sql = (" WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
        base_where_sql = (
            " WHERE " + " AND ".join(base_where_clauses) if base_where_clauses else ""
        )

        order_by = {
            "relevance": (
                "(f.rank IS NULL) ASC, f.rank ASC, (g.size_bytes IS NULL) ASC, "
                "g.size_bytes DESC, g.id ASC"
                if fts_expr
                else "g.updated_at DESC, g.id ASC"
            ),
            "size_desc": "(g.size_bytes IS NULL) ASC, g.size_bytes DESC, g.id ASC",
            "size_asc": "(g.size_bytes IS NULL) ASC, g.size_bytes ASC, g.id ASC",
            "updated": "g.updated_at DESC, g.id ASC",
            "rating_desc": "(g.metacritic IS NULL) ASC, g.metacritic DESC, g.hot_score DESC, g.id ASC",
            "rating_asc": "(g.metacritic IS NULL) ASC, g.metacritic ASC, g.hot_score DESC, g.id ASC",
            "year_desc": (
                "(CAST(substr(g.year, 1, 4) AS INTEGER) = 0) ASC, "
                "CAST(substr(g.year, 1, 4) AS INTEGER) DESC, g.hot_score DESC, g.id ASC"
            ),
            "name_asc": "g.title_clean COLLATE NOCASE ASC, g.id ASC",
            "hot": "g.hot_score DESC, (g.metacritic IS NULL) ASC, g.metacritic DESC, g.id ASC",
            "curated": "(gc_order.position IS NULL) ASC, gc_order.position ASC, g.id ASC",
        }[sort]

        all_args = [*args, *where_args]
        conn = self._connect()
        try:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS total {from_sql}{where_sql}", all_args
            ).fetchone()
            total = int(total_row["total"] or 0)
            offset = (page - 1) * page_size
            rows = conn.execute(
                "SELECT g.*, t.id AS task_id, t.state AS task_state, f.rank AS fts_rank "
                f"{from_sql}{where_sql} ORDER BY {order_by} LIMIT ? OFFSET ?",
                [*all_args, page_size, offset],
            ).fetchall()
            members: dict[int, list[str]] = {}
            row_ids = [int(row["id"]) for row in rows]
            if row_ids:
                placeholders = ",".join("?" for _ in row_ids)
                for member in conn.execute(
                    f"SELECT game_id, collection_id FROM game_collections "
                    f"WHERE game_id IN ({placeholders}) ORDER BY collection_id",
                    row_ids,
                ).fetchall():
                    members.setdefault(int(member["game_id"]), []).append(str(member["collection_id"]))
            items = [
                self._game_view(row, collections_list=members.get(int(row["id"]), []))
                for row in rows
            ]
            similar_items: list[dict[str, Any]] = []
            similar_total = 0
            if q and page == 1:
                exact_ids: set[int] = set()
                if total > 0:
                    exact_rows = conn.execute(
                        f"SELECT g.id {from_sql}{where_sql}", all_args
                    ).fetchall()
                    exact_ids = {int(row["id"]) for row in exact_rows}
                candidate_rows = conn.execute(
                    "SELECT g.id, g.title, g.title_clean, g.titles_json, g.developer, g.genre, "
                    f"g.metacritic, g.hot_score {from_sql}{base_where_sql}",
                    [*args, *base_where_args],
                ).fetchall()
                candidates = [
                    build_candidate(
                        int(row["id"]),
                        row["title"],
                        row["title_clean"],
                        row["titles_json"],
                        row["developer"],
                        row["genre"],
                    )
                    for row in candidate_rows
                ]
                ranked = rank_similar_candidates(
                    q,
                    candidates,
                    exclude_ids=exact_ids,
                    limit=SIMILAR_LIMIT * 3,
                )
                meta_by_id = {int(row["id"]): row for row in candidate_rows}
                ranked.sort(
                    key=lambda item: (
                        -item[1],
                        -(float(meta_by_id[item[0]]["metacritic"]) if meta_by_id[item[0]]["metacritic"] is not None else -1.0),
                        -(float(meta_by_id[item[0]]["hot_score"] or 0.0)),
                        item[0],
                    )
                )
                ranked = ranked[:SIMILAR_LIMIT]
                similar_total = len(ranked)
                similar_ids = [game_id for game_id, _score in ranked]
                if similar_ids:
                    placeholders = ",".join("?" for _ in similar_ids)
                    similar_rows = conn.execute(
                        "SELECT g.*, t.id AS task_id, t.state AS task_state, NULL AS fts_rank "
                        "FROM games g LEFT JOIN tasks t ON t.btih = g.btih "
                        f"WHERE g.id IN ({placeholders})",
                        similar_ids,
                    ).fetchall()
                    similar_by_id = {int(row["id"]): row for row in similar_rows}
                    similar_members: dict[int, list[str]] = {}
                    for member in conn.execute(
                        f"SELECT game_id, collection_id FROM game_collections "
                        f"WHERE game_id IN ({placeholders}) ORDER BY collection_id",
                        similar_ids,
                    ).fetchall():
                        similar_members.setdefault(int(member["game_id"]), []).append(
                            str(member["collection_id"])
                        )
                    for game_id, score in ranked:
                        similar_row = similar_by_id.get(game_id)
                        if similar_row is None:
                            continue
                        view = self._game_view(
                            similar_row,
                            collections_list=similar_members.get(game_id, []),
                        )
                        view["search_score"] = round(score, 3)
                        similar_items.append(view)
        finally:
            conn.close()
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "sort": sort,
            "collection": collection,
            "similar_items": similar_items,
            "similar_total": similar_total,
            "query_normalized": normalize_search_text(q) if q else "",
        }

    def get_game(self, game_id: int) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT g.*, t.id AS task_id, t.state AS task_state FROM games g "
                "LEFT JOIN tasks t ON t.btih = g.btih WHERE g.id = ?",
                (game_id,),
            ).fetchone()
            if row is None:
                raise ApiError(404, "TSB_GAME_NOT_FOUND", "目录游戏不存在")
            member_ids = [
                str(member["collection_id"])
                for member in conn.execute(
                    "SELECT collection_id FROM game_collections WHERE game_id = ? "
                    "ORDER BY collection_id",
                    (game_id,),
                ).fetchall()
            ]
            view = self._game_view(row, collections_list=member_ids)
            versions, related = self._related_games(conn, row, member_ids)
            view["versions"] = versions
            view["related"] = related
            return view
        finally:
            conn.close()

    @staticmethod
    def _related_view(row: sqlite3.Row, relation: str) -> dict[str, Any]:
        try:
            lang_codes = [code for code in str(row["lang_codes"] or "").split(",") if code]
        except (IndexError, KeyError):
            lang_codes = []
        return {
            "id": int(row["id"]),
            "title": row["title"],
            "title_clean": row["title_clean"],
            "metacritic": row["metacritic"],
            "lang_codes": lang_codes,
            "lang_primary": row["lang_primary"] or "",
            "lang": row["lang"] or "",
            "size": row["size_text"] or "",
            "size_bytes": row["size_bytes"],
            "year": row["year"] or "",
            "genre": row["genre"] or "",
            "developer": row["developer"] or "",
            "cover": row["cover"] or "",
            "magnet": row["magnet"] or "",
            "btih": row["btih"],
            "is_port": bool(row["is_port"]),
            "publishable": bool(row["btih"]),
            "has_task": row["task_id"] is not None,
            "task_id": row["task_id"],
            "task_state": row["task_state"],
            "relation": relation,
        }

    def _related_games(
        self,
        conn: sqlite3.Connection,
        current: sqlite3.Row,
        member_ids: list[str],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """详情页的「其他版本」与「相关作品」：按 Title ID / 基础标题 / 开发商 / 合集关联。"""
        base_title = normalize_base_title(current["title"])
        title_id = str(current["title_id"] or "").strip().lower()
        developer = str(current["developer"] or "").strip().casefold()
        current_id = int(current["id"])
        rows = conn.execute(
            "SELECT g.id, g.title, g.title_clean, g.title_id, g.is_port, g.metacritic, "
            "g.lang_codes, g.lang_primary, g.lang, g.size_text, g.size_bytes, g.year, "
            "g.genre, g.developer, g.cover, g.magnet, g.btih, "
            "t.id AS task_id, t.state AS task_state "
            "FROM games g LEFT JOIN tasks t ON t.btih = g.btih"
        ).fetchall()
        collection_members: dict[int, set[str]] = {}
        for member in conn.execute("SELECT game_id, collection_id FROM game_collections").fetchall():
            collection_members.setdefault(int(member["game_id"]), set()).add(
                str(member["collection_id"])
            )
        current_collections = set(member_ids)

        version_candidates: list[tuple[int, float, int, sqlite3.Row, str]] = []
        related_candidates: list[tuple[int, float, int, sqlite3.Row, str]] = []
        for item in rows:
            item_id = int(item["id"])
            if item_id == current_id:
                continue
            same_title_id = bool(title_id) and str(item["title_id"] or "").strip().lower() == title_id
            candidate_base = normalize_base_title(item["title"])
            same_base = (
                len(base_title) >= 4
                and base_title not in ("game", "demo", "test")
                and candidate_base == base_title
            )
            score = float(item["metacritic"]) if item["metacritic"] is not None else -1.0
            if same_title_id:
                version_candidates.append((0, score, item_id, item, "同 Title ID"))
                continue
            if same_base:
                version_candidates.append((1, score, item_id, item, "其他版本"))
                continue
            item_dev = str(item["developer"] or "").strip().casefold()
            if developer and len(developer) >= 2 and item_dev == developer:
                related_candidates.append((0, score, item_id, item, "同开发商"))
                continue
            shared_collections = collection_members.get(item_id, set()) & current_collections
            if shared_collections:
                related_candidates.append((1, score, item_id, item, "同合集"))

        version_candidates.sort(key=lambda entry: (entry[0], -entry[1], entry[2]))
        versions = [self._related_view(entry[3], entry[4]) for entry in version_candidates[:8]]
        version_ids = {entry[2] for entry in version_candidates}
        related_candidates = [entry for entry in related_candidates if entry[2] not in version_ids]
        related_candidates.sort(key=lambda entry: (entry[0], -entry[1], entry[2]))
        related = [self._related_view(entry[3], entry[4]) for entry in related_candidates[:6]]
        return versions, related

    # —— 目录增强：精选合集 / 评分 / 热度 ——

    def _enrich_base_fields(self, conn: sqlite3.Connection) -> None:
        """重算每款游戏的 title_id / 语言标签 / 移植判定（聚合后或合集刷新时调用）。"""
        rows = conn.execute(
            "SELECT id, title, raw_json, image_format, genre, topic_id, interface_lang FROM games"
        ).fetchall()
        updates: list[tuple[Any, ...]] = []
        for row in rows:
            try:
                raw = json.loads(row["raw_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                raw = {}
            if not isinstance(raw, dict):
                raw = {}
            title_id = str(raw.get("title_id") or "").strip().lower()
            lang_codes, lang_primary = derive_language_fields(raw, str(row["interface_lang"] or ""))
            is_port = 1 if is_port_game(
                str(row["title"] or ""),
                str(row["image_format"] or ""),
                str(row["genre"] or ""),
                str(row["topic_id"] or ""),
            ) else 0
            updates.append((title_id, lang_codes, lang_primary, is_port, int(row["id"])))
        conn.executemany(
            "UPDATE games SET title_id = ?, lang_codes = ?, lang_primary = ?, is_port = ? WHERE id = ?",
            updates,
        )

    def _apply_collections(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """读取合集缓存匹配目录游戏，重建 game_collections 并重算评分/入选数/热度。"""
        rows = conn.execute(
            "SELECT id, title, title_clean, title_id, is_port, raw_json, year FROM games"
        ).fetchall()
        games_meta = [
            {
                "id": int(row["id"]),
                "title": str(row["title"] or ""),
                "title_clean": str(row["title_clean"] or ""),
                "title_id": str(row["title_id"] or ""),
            }
            for row in rows
        ]
        members: dict[str, list[tuple[int, int, float | None]]] = {}
        for collection_id in REMOTE_COLLECTION_IDS:
            cache_path = self.settings.data_root / collection_cache_rel(collection_id)
            if not cache_path.is_file():
                members[collection_id] = []
                continue
            try:
                entries = parse_collection_entries(cache_path.read_bytes())
            except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                logger.warning("collection cache %s unreadable: %s", collection_id, exc)
                members[collection_id] = []
                continue
            members[collection_id] = match_collection_entries(entries, games_meta)
        port_members: list[tuple[int, int, float | None]] = []
        port_position = 0
        for row in rows:
            if row["is_port"]:
                port_members.append((int(row["id"]), port_position, None))
                port_position += 1
        members[PORTS_COLLECTION_ID] = port_members

        conn.execute("DELETE FROM game_collections")
        insert_rows: list[tuple[str, int, int]] = []
        metacritic: dict[int, float] = {}
        collection_count: dict[int, int] = {}
        for collection_id, matched in members.items():
            for game_id, position, score in matched:
                insert_rows.append((collection_id, game_id, position))
                collection_count[game_id] = collection_count.get(game_id, 0) + 1
                if score is not None:
                    previous = metacritic.get(game_id)
                    if previous is None or score > previous:
                        metacritic[game_id] = score
        if insert_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO game_collections (collection_id, game_id, position) VALUES (?, ?, ?)",
                insert_rows,
            )

        now = _now()
        local_bonus: dict[int, float] = {}
        btih_to_game = {
            str(row["btih"]): int(row["id"])
            for row in conn.execute("SELECT id, btih FROM games WHERE btih IS NOT NULL AND btih != ''")
        }
        for task in conn.execute("SELECT btih, state FROM tasks").fetchall():
            task_game_id = btih_to_game.get(str(task["btih"]))
            if task_game_id is None:
                continue
            state = str(task["state"] or "")
            bonus = 200.0 if state in ("downloading", "seeding", "fetching_metadata", "checking") else 60.0
            local_bonus[task_game_id] = max(local_bonus.get(task_game_id, 0.0), bonus)
        for share in conn.execute(
            "SELECT t.btih AS btih, COUNT(*) AS c FROM share_links s "
            "JOIN tasks t ON t.id = s.task_id "
            "WHERE s.enabled = 1 AND (s.expires_at IS NULL OR s.expires_at > ?) GROUP BY t.btih",
            (now,),
        ).fetchall():
            share_game_id = btih_to_game.get(str(share["btih"]))
            if share_game_id is None:
                continue
            local_bonus[share_game_id] = local_bonus.get(share_game_id, 0.0) + min(300.0, float(share["c"] or 0) * 120.0)

        score_updates: list[tuple[Any, ...]] = []
        for row in rows:
            game_id = int(row["id"])
            score = metacritic.get(game_id)
            count = collection_count.get(game_id, 0)
            year_text = str(row["year"] or "")
            year_num = 0
            try:
                year_num = int(year_text[:4])
            except ValueError:
                year_num = 0
            year_bonus = max(0, year_num - 2000) * 0.2 if year_num > 0 else 0.0
            hot = count * 10.0 + (score or 0.0) * 0.5 + year_bonus + local_bonus.get(game_id, 0.0)
            score_updates.append((score, count, round(hot, 3), game_id))
        conn.executemany(
            "UPDATE games SET metacritic = ?, collection_count = ?, hot_score = ? WHERE id = ?",
            score_updates,
        )
        matched_total = sum(len(items) for items in members.values() if items)
        return {
            "matched_total": matched_total,
            "collections": {cid: len(items) for cid, items in members.items()},
        }

    def _apply_enrichment(self, conn: sqlite3.Connection) -> None:
        self._enrich_base_fields(conn)
        self._apply_collections(conn)

    def rebuild_collections(self) -> dict[str, Any]:
        """用现有缓存重建合集成员/评分/热度（不联网）。"""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._enrich_base_fields(conn)
                    summary = self._apply_collections(conn)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
            return summary

    def _fetch_collection_bytes(self, url: str) -> bytes:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "TorrentSeedBox/0.1",
                "Accept": "application/json, */*",
            },
            method="GET",
        )
        last_error: Exception | None = None
        for attempt in range(COLLECTION_FETCH_ATTEMPTS):
            try:
                with urllib.request.urlopen(request, timeout=COLLECTION_FETCH_TIMEOUT_SEC) as response:
                    data = response.read(MAX_COLLECTION_BYTES + 1)
                    if len(data) > MAX_COLLECTION_BYTES:
                        raise CatalogFetchError("响应超过大小上限")
                    return data
            except Exception as exc:  # noqa: BLE001 - 网络异常统一重试
                last_error = exc
                if attempt + 1 < COLLECTION_FETCH_ATTEMPTS:
                    time.sleep(0.6 * (attempt + 1))
        raise CatalogFetchError(f"抓取失败：{last_error}")

    def sync_collections(self, *, force: bool = False) -> dict[str, Any]:
        """抓取全部合集缓存并重建成员；失败保留旧缓存，单合集异常隔离。"""
        with self._lock:
            conn = self._connect()
            try:
                base_url = str(
                    read_setting(conn, "catalog.collections_base_url")
                    or COLLECTIONS_BASE_URL_DEFAULT
                ).strip()
                if not base_url.endswith("/"):
                    base_url += "/"
                now = _now()
                fetched: dict[str, tuple[list[Any] | None, str | None, int]] = {}
                with ThreadPoolExecutor(max_workers=COLLECTION_FETCH_WORKERS) as pool:
                    future_map = {
                        pool.submit(
                            self._fetch_collection_entries, f"{base_url}{collection_id}.json"
                        ): collection_id
                        for collection_id in REMOTE_COLLECTION_IDS
                    }
                    for future, collection_id in future_map.items():
                        try:
                            entries = future.result()
                            fetched[collection_id] = (entries, None, len(entries))
                        except Exception as exc:  # noqa: BLE001 - 单合集失败隔离
                            fetched[collection_id] = (None, str(exc)[:300], 0)
                results: list[dict[str, Any]] = []
                for collection_id in REMOTE_COLLECTION_IDS:
                    fetched_entries, error, entry_count = fetched[collection_id]
                    cache_rel = collection_cache_rel(collection_id)
                    cache_path = self.settings.data_root / cache_rel
                    item: dict[str, Any] = {
                        "id": collection_id,
                        "ok": False,
                        "entries": 0,
                        "error": None,
                    }
                    if fetched_entries is not None:
                        data = json.dumps(fetched_entries, ensure_ascii=False).encode("utf-8")
                        self._write_cache(cache_rel, data)
                        item["ok"] = True
                        item["entries"] = entry_count
                        conn.execute(
                            "INSERT INTO collection_sync_meta (collection_id, fetched_at, entry_count, "
                            "matched_count, last_status, last_error) VALUES (?, ?, ?, 0, 'ok', NULL) "
                            "ON CONFLICT(collection_id) DO UPDATE SET fetched_at = excluded.fetched_at, "
                            "entry_count = excluded.entry_count, last_status = 'ok', last_error = NULL",
                            (collection_id, now, entry_count),
                        )
                    else:
                        item["error"] = error
                        logger.warning("collection %s refresh failed: %s", collection_id, error)
                        if cache_path.is_file():
                            item["ok"] = True
                            item["cached"] = True
                        conn.execute(
                            "INSERT INTO collection_sync_meta (collection_id, fetched_at, entry_count, "
                            "matched_count, last_status, last_error) VALUES (?, NULL, 0, 0, 'error', ?) "
                            "ON CONFLICT(collection_id) DO UPDATE SET last_status = 'error', "
                            "last_error = excluded.last_error",
                            (collection_id, error),
                        )
                    results.append(item)
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._enrich_base_fields(conn)
                    summary = self._apply_collections(conn)
                    for collection_id, matched_count in summary["collections"].items():
                        if collection_id in REMOTE_COLLECTION_IDS:
                            conn.execute(
                                "UPDATE collection_sync_meta SET matched_count = ? WHERE collection_id = ?",
                                (int(matched_count), collection_id),
                            )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
            return {
                "results": results,
                "matched_total": summary["matched_total"],
                "collections": summary["collections"],
                "ok": all(item["ok"] for item in results),
            }

    def _fetch_collection_entries(self, url: str) -> list[dict[str, Any]]:
        data = self._fetch_collection_bytes(url)
        entries = parse_collection_entries(data)
        if not entries:
            raise CatalogFetchError("合集内容为空")
        return entries

    def refresh_collections_if_due(self) -> dict[str, Any] | None:
        """合集缓存缺失或超过 TTL 时自动刷新（调度器调用）。"""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT collection_id, fetched_at, last_status FROM collection_sync_meta"
                ).fetchall()
                meta = {str(row["collection_id"]): row for row in rows}
                games_count = int(conn.execute("SELECT COUNT(*) AS c FROM games").fetchone()["c"] or 0)
                member_count = int(
                    conn.execute("SELECT COUNT(*) AS c FROM game_collections").fetchone()["c"] or 0
                )
            finally:
                conn.close()
            if games_count == 0:
                return None
            now = time.time()
            due = False
            for collection_id in REMOTE_COLLECTION_IDS:
                cache_path = self.settings.data_root / collection_cache_rel(collection_id)
                row = meta.get(collection_id)
                if not cache_path.is_file() or row is None or row["fetched_at"] is None:
                    due = True
                    break
                if now - int(row["fetched_at"]) >= COLLECTIONS_TTL_SEC:
                    due = True
                    break
            if not due and games_count > 0 and member_count == 0:
                # 缓存齐全但成员表为空（例如上次聚合时缓存尚未就绪）：仅本地重建
                return {"rebuilt": True, **self.rebuild_collections()}
            if not due:
                return None
            return self.sync_collections()

    def startup_collections(self) -> dict[str, Any]:
        """启动时用现有缓存本地重建合集成员/评分/热度（不联网，联网刷新由调度器后台线程完成）。"""
        try:
            return {"rebuild": self.rebuild_collections()}
        except Exception as exc:  # noqa: BLE001 - 启动增强失败不阻塞服务
            logger.warning("startup collections rebuild failed: %s", exc)
            return {"error": str(exc)}

    def list_collections(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            total_games = int(conn.execute("SELECT COUNT(*) AS c FROM games").fetchone()["c"] or 0)
            rated_games = int(
                conn.execute("SELECT COUNT(*) AS c FROM games WHERE metacritic IS NOT NULL").fetchone()["c"]
                or 0
            )
            port_count = int(
                conn.execute("SELECT COUNT(*) AS c FROM games WHERE is_port = 1").fetchone()["c"] or 0
            )
            stats: dict[str, tuple[int, float | None]] = {}
            for row in conn.execute(
                "SELECT gc.collection_id AS cid, COUNT(*) AS c, MAX(g.metacritic) AS top_score "
                "FROM game_collections gc JOIN games g ON g.id = gc.game_id GROUP BY gc.collection_id"
            ).fetchall():
                stats[str(row["cid"])] = (int(row["c"] or 0), row["top_score"])
            sync_meta = {
                str(row["collection_id"]): row
                for row in conn.execute("SELECT * FROM collection_sync_meta").fetchall()
            }
        finally:
            conn.close()
        items: list[dict[str, Any]] = [
            {
                "id": "all_games",
                "name": "全部游戏",
                "description": "目录中的全部游戏",
                "group": "main",
                "count": total_games,
                "rated_count": rated_games,
                "top_score": None,
            },
            {
                "id": "favorites",
                "name": "我的收藏",
                "description": "你收藏的游戏",
                "group": "main",
                "count": None,
                "top_score": None,
            },
        ]
        max_fetched_at: int | None = None
        last_error: str | None = None
        for definition in COLLECTION_DEFS:
            collection_id = definition["id"]
            if collection_id == PORTS_COLLECTION_ID:
                count, top_score = port_count, None
            else:
                count, top_score = stats.get(collection_id, (0, None))
                row = sync_meta.get(collection_id)
                if row is not None and row["fetched_at"] is not None:
                    fetched = int(row["fetched_at"])
                    if max_fetched_at is None or fetched > max_fetched_at:
                        max_fetched_at = fetched
                if row is not None and row["last_status"] == "error" and row["last_error"]:
                    last_error = str(row["last_error"])
            items.append(
                {
                    "id": collection_id,
                    "name": definition["name"],
                    "description": definition["description"],
                    "group": definition["group"],
                    "count": count,
                    "top_score": float(top_score) if top_score is not None else None,
                    "fetched_at": (
                        int(sync_meta[collection_id]["fetched_at"])
                        if collection_id in sync_meta and sync_meta[collection_id]["fetched_at"] is not None
                        else None
                    ),
                }
            )
        return {
            "items": items,
            "total_games": total_games,
            "rated_games": rated_games,
            "meta": {
                "fetched_at": max_fetched_at,
                "last_error": last_error,
                "remote_collections": len(REMOTE_COLLECTION_IDS),
            },
        }
