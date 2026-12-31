"""目录增强（精选合集 / Metacritic 评分 / 移植判定 / 语言标签）。

数据来源与口径和 TorrentShopNX 保持兼容：
- 榜单/分类合集来自上游仓库的 `*.json`（与 TorrentShopNX `CollectionsManager` 同一批文件：
  `top_100` / `new_release` / 15 个题材合集），条目为 `{title, title_id, metacritic?}`；
- 与目录条目匹配顺序：`title_id` 精确 → 规范化标题精确 → 标题去标签精确 → 模糊分词；
- `ports_homebrew`（移植游戏）按 TorrentShopNX `isHomebrewPort` 规则本地计算；
- 语言标签由目录条目 `languages` + `interface_lang` 归一化得到。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

COLLECTIONS_BASE_URL_DEFAULT = (
    "https://raw.githubusercontent.com/Langegen/switch-game-collection/refs/heads/main/"
)
COLLECTIONS_TTL_SEC = 12 * 3600
MAX_COLLECTION_BYTES = 4 * 1024 * 1024
COLLECTION_FETCH_ATTEMPTS = 2
COLLECTION_FETCH_TIMEOUT_SEC = 12.0
COLLECTION_FETCH_WORKERS = 6

# 顺序即前端侧边栏顺序；group: main（主要板块）| genre（分类精选）
COLLECTION_DEFS: tuple[dict[str, Any], ...] = (
    {"id": "new_release", "name": "最新发布", "description": "最近加入的游戏", "group": "main", "remote": True},
    {"id": "top_100", "name": "Top 100 佳作", "description": "Metacritic 高分", "group": "main", "remote": True},
    {"id": "ports_homebrew", "name": "移植游戏", "description": "PC 移植与同人游戏", "group": "main", "computed": "ports"},
    {"id": "action_adventure", "name": "动作与冒险", "description": "战斗、追逐与寻宝", "group": "genre", "remote": True},
    {"id": "arcade", "name": "街机经典", "description": "经典与新作", "group": "genre", "remote": True},
    {"id": "horror", "name": "恐怖惊悚", "description": "恐惧与生存", "group": "genre", "remote": True},
    {"id": "metroidvania", "name": "银河恶魔城", "description": "探索与解锁", "group": "genre", "remote": True},
    {"id": "party_multiplayer", "name": "聚会狂欢", "description": "和朋友一起玩", "group": "genre", "remote": True},
    {"id": "platformers", "name": "平台跳跃", "description": "2D 与 3D 跳跃", "group": "genre", "remote": True},
    {"id": "puzzles", "name": "益智推理", "description": "逻辑与解谜", "group": "genre", "remote": True},
    {"id": "racing", "name": "赛车竞速", "description": "速度与赛道", "group": "genre", "remote": True},
    {"id": "roguelike_roguelite", "name": "肉鸽与地牢探险", "description": "Roguelike 与卡组", "group": "genre", "remote": True},
    {"id": "rpg_jrpg", "name": "RPG与日式RPG", "description": "世界、任务与英雄", "group": "genre", "remote": True},
    {"id": "shooters", "name": "射击游戏 (STG/FPS)", "description": "第一与第三人称", "group": "genre", "remote": True},
    {"id": "simulation_cozy", "name": "温馨治愈与休闲农场", "description": "农场与休闲", "group": "genre", "remote": True},
    {"id": "sports", "name": "体育运动", "description": "球场与赛场", "group": "genre", "remote": True},
    {"id": "strategy_tactics", "name": "策略与战术", "description": "运筹帷幄", "group": "genre", "remote": True},
    {"id": "visual_novels", "name": "文字冒险与视觉小说", "description": "剧情故事", "group": "genre", "remote": True},
)
COLLECTION_BY_ID: dict[str, dict[str, Any]] = {defn["id"]: defn for defn in COLLECTION_DEFS}
REMOTE_COLLECTION_IDS: tuple[str, ...] = tuple(
    defn["id"] for defn in COLLECTION_DEFS if defn.get("remote")
)
PORTS_COLLECTION_ID = "ports_homebrew"

# 规范语言代码（与目录 raw.languages 的 BCP-47 前缀对齐）
_CANON_LANG_ORDER = ("zh", "en", "ru", "ja", "ko", "es", "fr", "de", "it", "pt", "nl", "pl", "th", "ar")
_CANON_LANG_SET = set(_CANON_LANG_ORDER)

_INTERFACE_TAG_MAP = {
    "ENG": "en",
    "EN": "en",
    "RUS": "ru",
    "RU": "ru",
    "JAP": "ja",
    "JP": "ja",
    "KOR": "ko",
    "KR": "ko",
    "CHI": "zh",
    "CHS": "zh",
    "CHT": "zh",
    "ZH": "zh",
    "FRE": "fr",
    "FRA": "fr",
    "GER": "de",
    "DEU": "de",
    "SPA": "es",
    "POR": "pt",
    "PTB": "pt",
    "ITA": "it",
    "DUT": "nl",
    "POL": "pl",
}

_BRACKETS_RE = re.compile(r"\[[^\]]*\]")
_BRACKET_TAG_RE = re.compile(r"\[([^\]]+)\]")

_ZH_WORD_RES = (
    re.compile(r"(?<![a-z0-9])port(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])homebrew(?![a-z0-9])"),
    re.compile(r"(?<![а-яa-z0-9])порт(?![а-яa-z0-9])"),
    re.compile(r"(?<![а-яa-z0-9])хоумбрю(?![а-яa-z0-9])"),
    re.compile(r"(?<![а-яa-z0-9])хомбрю(?![а-яa-z0-9])"),
)


def collection_cache_rel(collection_id: str) -> str:
    return f"cache/collections/{collection_id}.json"


def normalize_title(value: str) -> str:
    """小写，仅保留字母/数字/汉字等（CJK 的 isalnum 为真），其余字符折叠为单个空格。"""
    out: list[str] = []
    prev_space = False
    for ch in str(value or "").lower():
        keep = ch.isalnum()
        if keep:
            out.append(ch)
            prev_space = False
        elif not prev_space and out:
            out.append(" ")
            prev_space = True
    return "".join(out).strip()


def strip_brackets(value: str) -> str:
    return _BRACKETS_RE.sub(" ", str(value or ""))


def parse_collection_entries(data: bytes) -> list[dict[str, Any]]:
    """解析合集 JSON 数组；非法内容抛 ValueError。"""
    text = data.decode("utf-8-sig")
    parsed = json.loads(text)
    if not isinstance(parsed, list):
        raise ValueError("合集内容须为 JSON 数组")
    entries: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        title_raw = item.get("title")
        title = title_raw.strip() if isinstance(title_raw, str) else ""
        title_id_raw = item.get("title_id")
        title_id = title_id_raw.strip() if isinstance(title_id_raw, str) else ""
        if not title and not title_id:
            continue
        metacritic = item.get("metacritic")
        if isinstance(metacritic, bool) or not isinstance(metacritic, (int, float)):
            metacritic = None
        else:
            metacritic = float(metacritic)
        entries.append({"title": title.strip(), "title_id": title_id.strip(), "metacritic": metacritic})
    return entries


def _match_one(
    entry: Mapping[str, Any],
    by_tid: Mapping[str, int],
    by_title: Mapping[str, int],
    title_items: list[tuple[str, int]],
) -> int | None:
    tid = str(entry.get("title_id") or "").strip().lower()
    if tid and tid in by_tid:
        return by_tid[tid]
    raw_title = str(entry.get("title") or "")
    t = normalize_title(raw_title)
    if t and t in by_title:
        return by_title[t]
    tc = normalize_title(strip_brackets(raw_title))
    if tc and tc in by_title:
        return by_title[tc]
    if not t:
        return None
    best: int | None = None
    best_score = 0
    tokens = t.split()
    for nc, game_id in title_items:
        score = 0
        if len(t) >= 6 and t in nc:
            score = 500 + len(t)
        elif len(nc) >= 6 and nc in t:
            score = 300 + len(nc)
        elif len(tokens) >= 2:
            matched = sum(1 for tok in tokens if len(tok) >= 3 and tok in nc)
            if matched >= 2 and matched * 2 >= len(tokens):
                score = matched * 100
        if score > best_score:
            best_score = score
            best = game_id
    return best


def match_collection_entries(
    entries: Iterable[Mapping[str, Any]],
    games: Iterable[Mapping[str, Any]],
) -> list[tuple[int, int, float | None]]:
    """把合集条目匹配到目录游戏；返回 [(game_id, position, metacritic)]，position 从 0 起。"""
    by_tid: dict[str, int] = {}
    by_title: dict[str, int] = {}
    title_items: list[tuple[str, int]] = []
    seen_title: set[str] = set()
    for game in games:
        game_id = int(game["id"])
        tid = str(game.get("title_id") or "").strip().lower()
        if tid and tid not in by_tid:
            by_tid[tid] = game_id
        raw_title = str(game.get("title") or "")
        for key in (normalize_title(raw_title), normalize_title(strip_brackets(raw_title))):
            if key and key not in by_title:
                by_title[key] = game_id
            if key and key not in seen_title:
                seen_title.add(key)
                title_items.append((key, game_id))
    matched: list[tuple[int, int, float | None]] = []
    seen_games: set[int] = set()
    for position, entry in enumerate(entries):
        matched_id = _match_one(entry, by_tid, by_title, title_items)
        if matched_id is None or matched_id in seen_games:
            continue
        seen_games.add(matched_id)
        matched.append((matched_id, position, entry.get("metacritic")))
    return matched


def derive_language_fields(raw: Mapping[str, Any], interface_lang: str) -> tuple[str, str]:
    """返回 (lang_codes, lang_primary)：lang_codes 为逗号分隔规范代码，lang_primary 为界面主语言。"""
    codes: set[str] = set()
    languages_raw = raw.get("languages")
    if isinstance(languages_raw, str):
        for token in languages_raw.split(","):
            token = token.strip().lower()
            if not token:
                continue
            head = token.split("-")[0]
            if head in _CANON_LANG_SET:
                codes.add(head)
    interface = str(interface_lang or "")
    primary = ""
    tag_match = _BRACKET_TAG_RE.search(interface)
    if tag_match:
        tag_inner = tag_match.group(1)
        first = re.split(r"[/,]", tag_inner)[0].strip().upper()
        primary = _INTERFACE_TAG_MAP.get(first, "")
        for piece in re.split(r"[/,]", tag_inner):
            mapped = _INTERFACE_TAG_MAP.get(piece.strip().upper(), "")
            if mapped:
                codes.add(mapped)
    if not primary and interface:
        if "中文" in interface or "汉语" in interface:
            primary = "zh"
        elif "英语" in interface or "英文" in interface:
            primary = "en"
        elif "俄语" in interface or "俄文" in interface:
            primary = "ru"
        elif "日语" in interface or "日文" in interface:
            primary = "ja"
        elif "韩语" in interface or "韩文" in interface:
            primary = "ko"
    if primary and primary in _CANON_LANG_SET:
        codes.add(primary)
    ordered = ",".join(code for code in _CANON_LANG_ORDER if code in codes)
    return ordered, primary


def _has_word(text: str, word: str) -> bool:
    if not text or not word:
        return False
    return re.search(rf"(?<![a-z0-9а-я]){re.escape(word)}(?![a-z0-9а-я])", text) is not None


def has_switch_nro_format(title: str, image_format: str) -> bool:
    t = str(title or "").lower()
    f = str(image_format or "").lower()
    if "[nro]" in t or "(nro)" in t:
        return True
    for match in re.finditer("nro", f):
        i = match.start()
        before = f[i - 1] if i > 0 else ""
        after = f[i + 3] if i + 3 < len(f) else ""
        def word(ch: str) -> bool:
            return ch.isalnum() or ch == "_"
        if (not before or not word(before)) and (not after or not word(after)):
            return True
    return False


def _has_localized_port_tag(title: str, genre: str) -> bool:
    return any(tag in title for tag in ("移植版", "（移植）", "(移植)", "[移植]")) or genre in ("移植", "移植版")


def is_port_game(title: str, image_format: str, genre: str, topic_id: str) -> bool:
    """移植/同人游戏判定，对齐 TorrentShopNX `isHomebrewGame` + `isHomebrewPort`。"""
    t = str(title or "")
    f = str(image_format or "")
    g = str(genre or "")
    lt, lf, lg = t.lower(), f.lower(), g.lower()
    tid = str(topic_id or "")
    # isHomebrewGame：NRO 形态 + homebrew 类型/标题标签
    nro = "nro" in lf or "[nro]" in lt
    if nro:
        if g:
            if any(tag in lg for tag in ("homebrew", "хомбрю", "хоумбрю")):
                return True
        elif any(tag in lt for tag in ("[homebrew]", "[хомбрю]", "[хоумбрю]")):
            return True
    has_nro = has_switch_nro_format(t, f)
    if not has_nro and tid != "5799905":
        return False
    if has_nro and _has_localized_port_tag(t, g):
        return True
    if any(_has_word(lt, w) for w in ("port", "homebrew", "порт", "хоумбрю", "хомбрю")):
        return True
    if any(_has_word(lg, w) for w in ("homebrew", "хоумбрю", "хомбрю")):
        return True
    if _has_word(lg, "port") and "sport" not in lg:
        return True
    if _has_word(lg, "порт") and "спорт" not in lg:
        return True
    return tid == "5799905"