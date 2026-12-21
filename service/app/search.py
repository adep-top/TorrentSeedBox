"""目录搜索：文本规范化与两级容错匹配（精确 + 相似）。

对应 TorrentShopNX 的 two-tier typo-tolerant search 思路：
- 精确匹配仍由 SQLite FTS/LIKE 负责，保持原有排序与分页；
- 相似匹配在这里做规范化（大小写/重音/ё/罗马数字/发布标签/撇号）与
  有界 Damerau-Levenshtein（OSA），支持错字、漏字、多字、相邻颠倒、连写与多词部分匹配。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_TAG_RE = re.compile(r"\[[^\]]*\]")
_APOSTROPHE_RE = re.compile(r"['’`]")
_NON_WORD_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")
_ROMAN_TO_ARABIC = {
    "i": "1",
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
}
SIMILAR_LIMIT = 24
_MIN_TYPO_QUERY_LEN = 3


def _strip_diacritics(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize_search_text(value: Any) -> str:
    """规范化搜索文本：用于查询与候选标题的比较。"""
    if value is None:
        return ""
    raw = unicodedata.normalize("NFKC", str(value)).casefold()
    raw = raw.replace("ё", "е").replace("ʼ", "'")
    raw = _strip_diacritics(raw)
    raw = _TAG_RE.sub(" ", raw)
    raw = _APOSTROPHE_RE.sub("", raw)
    raw = _NON_WORD_RE.sub(" ", raw)
    tokens: list[str] = []
    for token in raw.split():
        tokens.append(_ROMAN_TO_ARABIC.get(token, token))
    return _WS_RE.sub(" ", " ".join(tokens)).strip()


def compact_text(normalized: str) -> str:
    return normalized.replace(" ", "")


def normalize_base_title(value: Any) -> str:
    """用于「同一作品不同版本」归组的基础标题：去掉方括号标签、括号地区/版本说明后规范化。"""
    if value is None:
        return ""
    raw = unicodedata.normalize("NFKC", str(value)).casefold()
    raw = _TAG_RE.sub(" ", raw)
    raw = re.sub(r"\([^)]*\)", " ", raw)
    return normalize_search_text(raw)


def _max_distance(length: int) -> int:
    if length <= _MIN_TYPO_QUERY_LEN:
        return 0
    if length <= 6:
        return 1
    if length <= 12:
        return 2
    return min(4, max(3, length // 6))


def bounded_osa_distance(a: str, b: str, max_distance: int) -> int | None:
    """有界最优字符串对齐距离（Damerau-Levenshtein OSA）；超过上限返回 None。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_distance:
        return None
    if max_distance <= 0:
        return None
    previous_previous: list[int] | None = None
    previous = list(range(lb + 1))
    for i in range(1, la + 1):
        current = [i] + [0] * lb
        row_min = current[0]
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            cost = 0 if ca == cb else 1
            value = min(
                previous[j] + 1,      # 删除
                current[j - 1] + 1,   # 插入
                previous[j - 1] + cost,  # 替换
            )
            if (
                previous_previous is not None
                and i > 1
                and j > 1
                and ca == b[j - 2]
                and a[i - 2] == cb
            ):
                value = min(value, previous_previous[j - 2] + 1)  # 相邻颠倒
            current[j] = value
            if value < row_min:
                row_min = value
        if row_min > max_distance:
            return None
        previous_previous, previous = previous, current
    distance = previous[lb]
    return distance if distance <= max_distance else None


def _tokens_fuzzy_match(qtokens: list[str], ctokens: list[str]) -> float | None:
    """多词查询：每个查询词都能在候选词中模糊匹配到（按词序贪心），返回匹配度。"""
    if not qtokens or not ctokens:
        return None
    cursor = 0
    total = 0.0
    for token in qtokens:
        best: tuple[float, int] | None = None
        for index in range(cursor, len(ctokens)):
            candidate = ctokens[index]
            if token == candidate:
                score = 1.0
            elif len(token) >= 3 and token in candidate:
                score = 0.86 + 0.1 * (len(token) / max(len(candidate), 1))
            else:
                limit = _max_distance(len(token))
                if limit <= 0 or abs(len(token) - len(candidate)) > limit:
                    continue
                distance = bounded_osa_distance(token, candidate, limit)
                if distance is None:
                    continue
                score = 1.0 - 0.14 * distance
            if best is None or score > best[0]:
                best = (score, index)
                if score >= 0.99:
                    break
        if best is None:
            return None
        total += best[0]
        cursor = best[1] + 1
    return total / len(qtokens)


def score_similar_text(query_normalized: str, candidate_normalized: str) -> float | None:
    """计算单个候选文本的相似匹配分（0..1）；不相似返回 None。"""
    if not query_normalized or not candidate_normalized:
        return None
    if query_normalized == candidate_normalized:
        return 1.0
    q_compact = compact_text(query_normalized)
    c_compact = compact_text(candidate_normalized)
    if not q_compact or not c_compact:
        return None
    if len(q_compact) <= _MIN_TYPO_QUERY_LEN and len(c_compact) <= _MIN_TYPO_QUERY_LEN:
        return None
    # 子串（部分标题/前缀）匹配：例如 mario -> super mario kart
    if q_compact in c_compact or (len(c_compact) >= 4 and c_compact in q_compact):
        ratio = min(len(q_compact), len(c_compact)) / max(len(q_compact), len(c_compact))
        # 短查询子串噪声较大（如 ys 命中 many），限制最低长度
        if len(q_compact) >= 3:
            return min(0.95, 0.72 + 0.23 * ratio)

    best: float | None = None
    max_dist = _max_distance(len(q_compact))
    if max_dist > 0 and abs(len(q_compact) - len(c_compact)) <= max_dist:
        # 便宜的字符集合预筛：避免对明显不相关候选做完整 DP
        shared = len(set(q_compact) & set(c_compact))
        if shared >= max(1, len(set(q_compact)) - max_dist):
            distance = bounded_osa_distance(q_compact, c_compact, max_dist)
            if distance is not None:
                best = max(0.0, 0.98 - 0.12 * distance)
                if distance == 0:
                    best = 0.99

    qtokens = query_normalized.split()
    if max_dist > 0 and len(qtokens) >= 1:
        ctokens = candidate_normalized.split()
        token_score = _tokens_fuzzy_match(qtokens, ctokens)
        if token_score is not None:
            # 单字查询词仅允许整词精确/前缀，防止噪声
            if len(qtokens) == 1 and len(qtokens[0]) <= 2 and token_score < 1.0:
                token_score = None
            elif token_score is not None:
                token_score *= 0.96
        if token_score is not None:
            best = token_score if best is None else max(best, token_score)
    return best


@dataclass(frozen=True)
class SearchCandidate:
    game_id: int
    texts: tuple[str, ...]
    score_hint: float = 0.0


@lru_cache(maxsize=16384)
def _normalized_variants(title: str, title_clean: str, titles_json: str, developer: str, genre: str) -> tuple[str, ...]:
    variants: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        normalized = normalize_search_text(value)
        if normalized and normalized not in seen:
            seen.add(normalized)
            variants.append(normalized)

    add(title)
    add(title_clean)
    add(developer)
    add(genre)
    if titles_json:
        try:
            import json

            decoded = json.loads(titles_json)
        except (json.JSONDecodeError, TypeError):
            decoded = []
        if isinstance(decoded, list):
            for item in decoded:
                if isinstance(item, str):
                    add(item)
                elif isinstance(item, dict):
                    for key in ("title", "name", "text"):
                        if isinstance(item.get(key), str):
                            add(item[key])
    return tuple(variants)


def build_candidate(
    game_id: int,
    title: Any,
    title_clean: Any,
    titles_json: Any,
    developer: Any,
    genre: Any,
) -> SearchCandidate:
    variants = _normalized_variants(
        str(title or ""),
        str(title_clean or ""),
        str(titles_json or ""),
        str(developer or ""),
        str(genre or ""),
    )
    return SearchCandidate(game_id=game_id, texts=variants)


def score_candidate(query_normalized: str, candidate: SearchCandidate) -> float | None:
    best: float | None = None
    for text in candidate.texts:
        score = score_similar_text(query_normalized, text)
        if score is None:
            continue
        if best is None or score > best:
            best = score
            if best >= 0.99:
                break
    return best


def rank_similar_candidates(
    query: str,
    candidates: Iterable[SearchCandidate],
    *,
    exclude_ids: set[int] | None = None,
    limit: int = SIMILAR_LIMIT,
) -> list[tuple[int, float]]:
    """返回按相似度排序的 (game_id, score)，最多 limit 条。"""
    normalized_query = normalize_search_text(query)
    if not normalized_query:
        return []
    excluded = exclude_ids or set()
    scored: list[tuple[float, int]] = []
    for candidate in candidates:
        if candidate.game_id in excluded:
            continue
        score = score_candidate(normalized_query, candidate)
        if score is None:
            continue
        # 低分噪声过滤：相似匹配至少达到阈值
        if score < 0.55:
            continue
        scored.append((score, candidate.game_id))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [(game_id, score) for score, game_id in scored[:limit]]
