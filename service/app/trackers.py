"""公共 tracker 追加：默认列表、校验/规范化与 magnet 追加辅助。

- 默认列表混用 https 与 udp，避免 UDP 被封时（DHT 同样走 UDP）全部失效；
- `normalize_tracker_list` 用于 settings 校验与引擎读取兜底；
- `append_trackers_to_magnet` 仅作为 add_torrent_params 赋值失败的降级路径。
"""

from __future__ import annotations

from urllib.parse import parse_qsl, quote, urlsplit

ALLOWED_TRACKER_SCHEMES = ("http", "https", "udp", "ws", "wss")
MAX_EXTRA_TRACKERS = 20
MAX_TRACKER_URL_LENGTH = 512

DEFAULT_PUBLIC_TRACKERS: list[str] = [
    "https://tracker.opentrackr.org:443/announce",
    "https://open.tracker.cl:443/announce",
    "https://tracker.torrent.eu.org:443/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://opentracker.io:6969/announce",
]


class TrackerListError(ValueError):
    """tracker 列表非法（scheme/格式/数量超限）。"""


def tracker_key(url: str) -> str:
    """去重键：忽略首尾空白、大小写与末尾斜杠差异。"""
    return str(url).strip().rstrip("/").lower()


def validate_tracker_url(url: str) -> str:
    """校验单个 tracker URL 并返回 strip 后的原值；非法时抛 TrackerListError。"""
    if not isinstance(url, str):
        raise TrackerListError("tracker 须为字符串")
    cleaned = url.strip()
    if not cleaned:
        raise TrackerListError("tracker 不能为空")
    if len(cleaned) > MAX_TRACKER_URL_LENGTH:
        raise TrackerListError(f"tracker 过长（最多 {MAX_TRACKER_URL_LENGTH} 字符）")
    if any(ch.isspace() for ch in cleaned):
        raise TrackerListError(f"tracker 不能包含空白字符：{cleaned[:80]}")
    try:
        parts = urlsplit(cleaned)
        port = parts.port  # 触发端口合法性校验
    except ValueError as cause:
        raise TrackerListError(f"tracker 格式非法：{cleaned[:80]}") from cause
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_TRACKER_SCHEMES:
        raise TrackerListError(
            f"tracker 协议仅支持 {'/'.join(ALLOWED_TRACKER_SCHEMES)}：{cleaned[:80]}"
        )
    if not parts.hostname or port is not None and not (0 < port <= 65535):
        raise TrackerListError(f"tracker 缺少合法主机或端口：{cleaned[:80]}")
    return cleaned


def normalize_tracker_list(
    values: object, *, max_count: int = MAX_EXTRA_TRACKERS
) -> list[str]:
    """校验并去重（保持顺序）tracker 列表；非列表/超限/非法条目抛 TrackerListError。"""
    if not isinstance(values, (list, tuple)):
        raise TrackerListError("tracker 列表须为字符串数组")
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        if isinstance(item, str) and not item.strip():
            continue
        cleaned = validate_tracker_url(item)  # type: ignore[arg-type]
        key = tracker_key(cleaned)
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    if len(result) > max_count:
        raise TrackerListError(f"tracker 数量过多（最多 {max_count} 个）")
    return result


def magnet_tracker_urls(magnet: str) -> list[str]:
    """提取 magnet 查询串里所有 tr= 值（用于判断磁力是否自带 tracker）。"""
    if not isinstance(magnet, str):
        return []
    trimmed = magnet.strip()
    if not trimmed.lower().startswith("magnet:?"):
        return []
    query = trimmed[len("magnet:?") :]
    result: list[str] = []
    for key, value in parse_qsl(query, keep_blank_values=False):
        if key.lower() == "tr" and value.strip():
            result.append(value.strip())
    return result


def append_trackers_to_magnet(magnet: str, trackers: list[str]) -> str:
    """把 trackers 以 &tr= 追加到 magnet（按去重键跳过已存在的）；仅作降级路径。"""
    existing = {tracker_key(url) for url in magnet_tracker_urls(magnet)}
    additions: list[str] = []
    for url in trackers:
        key = tracker_key(url)
        if key in existing:
            continue
        existing.add(key)
        additions.append(url)
    if not additions:
        return magnet
    separator = "&" if "?" in magnet else "?"
    return magnet + separator + "&".join(
        f"tr={quote(url, safe='')}" for url in additions
    )