"""已安装应用库增强（docs/17 §F F2）。

基于最新完整 APP LIST 快照，提供搜索 / 排序 / 类型筛选 / 来源与版本标记 /
更新与补丁提示 / JSON+CSV 导出所需的纯函数与组装逻辑。

口径与约束：
- 只读：所有数据来自平台已落库的快照 / 目录 / 任务 / 合集记录；不下发命令、不写设备。
- 不造假：名称 / 封面仅取目录命中条目；未命中保留 TitleID 并 ``matched=false``，
  不编造名称或封面。
- 版本：设备快照版本取 APP LIST 真实 ``v=``；目录版本仅在 ``raw_json`` 存在时回填，
  缺省留空，不猜测最新版本。
- 更新判定：目录通常不含可比较的版本号，因此后端不输出“可更新 / 已是最新”结论；
  只如实标注更新判定不可用及原因。
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

# —— 类型键（``_parse_app_list`` 产出的十进制字符串） ——
TYPE_BASE = "128"
TYPE_PATCH = "129"
TYPE_DLC = "130"

TYPE_BY_FILTER: dict[str, tuple[str, ...] | None] = {
    "all": None,
    "base": (TYPE_BASE,),
    "patch": (TYPE_PATCH,),
    "dlc": (TYPE_DLC,),
    # unknown：在组装层按“不在 base/patch/dlc 枚举内”判定
    "unknown": None,
}

SORT_FIELDS = ("title_id", "name", "type", "version", "size_bytes")

MAX_PAGE_SIZE = 1000
# 真机全量口径（r92：698 条 / 26,841 B）；导出与分页兜底上限。
MAX_EXPORT_ITEMS = 698
MAX_EXPORT_BYTES = 2 * 1024 * 1024

# —— 安装来源（仅按平台真实记录推断；无记录标未知，不臆断手动安装） ——
SOURCE_TASK = "task"
SOURCE_BUNDLE = "bundle"
SOURCE_UNKNOWN = "unknown"

SOURCE_LABELS: dict[str, str] = {
    SOURCE_TASK: "平台任务",
    SOURCE_BUNDLE: "合集安装",
    SOURCE_UNKNOWN: "未知来源",
}

# 应用库整体数据限制提示（随响应返回，前端如实展示）。
DATA_LIMITS: tuple[str, ...] = (
    "目录条目通常不含可比较的版本号；未取得目录版本时，不做“可更新”自动判定。",
    "安装来源仅依据平台安装任务 / 合集记录推断；无记录的条目标为未知来源，不臆断为手动安装。",
)


def _paired_patch_title_id(base_title_id: str) -> str:
    """标准 Switch 本体 → 更新补丁 TitleID 配对：最后 4 位置上 0x800 位。

    例：本体 ``010081A00EE62000`` → 补丁 ``010081A00EE62800``。
    输入非法（非 16 位十六进制）时返回空串。
    """
    tid = base_title_id.strip().lower()
    if len(tid) != 16:
        return ""
    try:
        last = int(tid[12:16], 16)
    except ValueError:
        return ""
    return f"{tid[:12]}{last | 0x800:04X}".lower()


def _safe_lower(value: Any) -> str:
    return str(value or "").lower()


def match_query(item: dict[str, Any], query: str) -> bool:
    """按 TitleID / 名称 / 类型 / 版本 / 目录版本 / 来源做不区分大小写的包含匹配。"""
    if not query:
        return True
    needle = query.lower()
    haystack = " ".join(
        [
            str(item.get("title_id") or ""),
            str(item.get("name") or ""),
            str(item.get("type_label") or ""),
            str(item.get("version") or ""),
            str(item.get("catalog_version") or ""),
            str(item.get("source_label") or ""),
        ]
    ).lower()
    return needle in haystack


def match_type(item: dict[str, Any], type_filter: str) -> bool:
    """按类型筛选；``unknown`` 保留不在 base/patch/dlc 枚举内的条目。"""
    types = TYPE_BY_FILTER.get(type_filter)
    if types is None:
        if type_filter == "unknown":
            return item.get("type") not in (TYPE_BASE, TYPE_PATCH, TYPE_DLC)
        return True
    return item.get("type") in types


def filter_items(
    items: list[dict[str, Any]],
    *,
    query: str = "",
    type_filter: str = "all",
) -> list[dict[str, Any]]:
    clean_query = (query or "").strip()
    clean_type = type_filter if type_filter in TYPE_BY_FILTER else "all"
    return [item for item in items if match_query(item, clean_query) and match_type(item, clean_type)]


def _sort_key(item: dict[str, Any], field: str) -> Any:
    if field == "name":
        return _safe_lower(item.get("name") or "")
    if field == "type":
        return (str(item.get("type") or ""), str(item.get("title_id") or ""))
    if field == "version":
        return (int(item.get("version") or 0), str(item.get("title_id") or ""))
    if field == "size_bytes":
        return (item.get("size_bytes") if item.get("size_bytes") is not None else -1,
                str(item.get("title_id") or ""))
    return str(item.get("title_id") or "")


def sort_items(
    items: list[dict[str, Any]],
    *,
    sort: str = "title_id",
    order: str = "asc",
) -> list[dict[str, Any]]:
    field = sort if sort in SORT_FIELDS else "title_id"
    reverse = order.lower() == "desc"
    return sorted(items, key=lambda item: _sort_key(item, field), reverse=reverse)


def summarize(items: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合口径：总数 / 命中 / 未收录 / 类型分布 / 来源分布。"""
    by_type: dict[str, int] = {}
    by_source: dict[str, int] = {}
    matched = 0
    for item in items:
        if item.get("matched"):
            matched += 1
        type_key = str(item.get("type_label") or "未知")
        by_type[type_key] = by_type.get(type_key, 0) + 1
        source = str(item.get("source") or SOURCE_UNKNOWN)
        by_source[SOURCE_LABELS.get(source, source)] = by_source.get(
            SOURCE_LABELS.get(source, source), 0
        ) + 1
    return {
        "total": len(items),
        "matched": matched,
        "unmatched": len(items) - matched,
        "by_type": by_type,
        "by_source": by_source,
    }


def _update_status(item: dict[str, Any]) -> dict[str, str]:
    """更新判定：仅输出 unknown + 如实原因；不猜测“可更新 / 已是最新”。"""
    if not item.get("matched"):
        return {
            "update_status": "unknown",
            "update_reason": "目录未收录该 TitleID，无目录版本信息，无法判断是否可更新",
        }
    catalog_version = str(item.get("catalog_version") or "").strip()
    if not catalog_version:
        return {
            "update_status": "unknown",
            "update_reason": "目录缺少版本信息，无法比较版本，未做可更新判定",
        }
    return {
        "update_status": "unknown",
        "update_reason": (
            f"目录版本 {catalog_version}，设备快照 v{item.get('version')}；"
            "版本口径不一致，未做自动更新判定"
        ),
    }


def _patch_status(item: dict[str, Any], installed_tids: set[str]) -> dict[str, str]:
    """本体条目：按标准配对规则检查快照内是否存在更新补丁；非本体不适用。"""
    if item.get("type") != TYPE_BASE:
        return {"patch_status": "not_base", "patch_reason": "非本体条目，不做补丁配对检查"}
    paired = _paired_patch_title_id(str(item.get("title_id") or ""))
    if not paired:
        return {"patch_status": "unknown", "patch_reason": "TitleID 非法，无法配对补丁"}
    if paired in installed_tids:
        return {"patch_status": "has_patch", "patch_reason": f"快照内存在配对补丁 {paired}"}
    return {"patch_status": "missing_patch", "patch_reason": f"快照内未发现配对补丁 {paired}"}


def enrich_item(
    item: dict[str, Any],
    *,
    installed_tids: set[str],
    task_index: dict[str, dict[str, str]],
    bundle_index: dict[str, dict[str, str]],
) -> dict[str, Any]:
    """在快照条目上补充来源 / 版本 / 更新与补丁标记；不改动既有字段。"""
    enriched = dict(item)
    title_id = str(item.get("title_id") or "").lower()

    task = task_index.get(title_id)
    bundle = bundle_index.get(title_id)
    if task is not None:
        enriched["source"] = SOURCE_TASK
        enriched["source_label"] = SOURCE_LABELS[SOURCE_TASK]
        enriched["source_basis"] = (
            f"平台任务 #{task.get('id', '')}（{task.get('action', 'install')}，"
            f"{task.get('state', '')}）"
        )
    elif bundle is not None:
        enriched["source"] = SOURCE_BUNDLE
        enriched["source_label"] = SOURCE_LABELS[SOURCE_BUNDLE]
        enriched["source_basis"] = (
            f"合集项 #{bundle.get('id', '')}（{bundle.get('state', '')}）"
        )
    else:
        enriched["source"] = SOURCE_UNKNOWN
        enriched["source_label"] = SOURCE_LABELS[SOURCE_UNKNOWN]
        enriched["source_basis"] = "平台无安装任务 / 合集记录，无法判定安装来源"

    enriched.update(_update_status(enriched))
    enriched.update(_patch_status(enriched, installed_tids))
    return enriched


def library_payload(
    items: list[dict[str, Any]],
    *,
    total: int,
    page: int,
    page_size: int,
    updated_at: Any,
    device_id: str,
) -> dict[str, Any]:
    """组装应用库分页响应。"""
    return {
        "device_id": device_id,
        "updated_at": updated_at,
        "total": total,
        "page": page,
        "page_size": page_size,
        "summary": summarize(items),
        "data_limits": list(DATA_LIMITS),
        "items": items,
    }


CSV_FIELDS: tuple[str, ...] = (
    "TitleID",
    "名称",
    "类型",
    "版本",
    "存储",
    "目录收录",
    "来源",
    "来源依据",
    "大小(字节)",
    "目录版本",
    "补丁状态",
    "更新说明",
)


def _csv_rows(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in items:
        rows.append(
            {
                "TitleID": str(item.get("title_id") or ""),
                "名称": str(item.get("name") or ""),
                "类型": str(item.get("type_label") or ""),
                "版本": str(item.get("version") or ""),
                "存储": "SD 卡" if item.get("storage") == "sd" else "机身存储",
                "目录收录": "是" if item.get("matched") else "否",
                "来源": str(item.get("source_label") or ""),
                "来源依据": str(item.get("source_basis") or ""),
                "大小(字节)": "" if item.get("size_bytes") is None else str(item.get("size_bytes")),
                "目录版本": str(item.get("catalog_version") or ""),
                "补丁状态": str(item.get("patch_status") or ""),
                "更新说明": str(item.get("update_reason") or ""),
            }
        )
    return rows


def serialize_csv(items: list[dict[str, Any]]) -> bytes:
    """把应用清单序列化为 UTF-8 BOM CSV（csv 模块负责转义，换行 / 逗号 / 引号安全）。"""
    buf = io.StringIO()
    rows = _csv_rows(items[:MAX_EXPORT_ITEMS])
    writer = csv.DictWriter(buf, fieldnames=list(CSV_FIELDS), lineterminator="\r\n")
    writer.writeheader()
    if rows:
        writer.writerows(rows)
    body = buf.getvalue().encode("utf-8")
    if len(body) > MAX_EXPORT_BYTES:
        raise ValueError("export_exceeds_max_size")
    return b"\xef\xbb\xbf" + body


def serialize_json(items: list[dict[str, Any]], *, device_id: str, updated_at: Any) -> bytes:
    """把应用清单序列化为 JSON（未截断时全量；超上限按条目二分兜底在调用侧处理）。"""
    payload = {
        "device_id": device_id,
        "updated_at": updated_at,
        "summary": summarize(items),
        "data_limits": list(DATA_LIMITS),
        "items": items[:MAX_EXPORT_ITEMS],
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    if len(body) > MAX_EXPORT_BYTES:
        raise ValueError("export_exceeds_max_size")
    return body
