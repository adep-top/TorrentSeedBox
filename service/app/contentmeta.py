"""ContentMeta（NSP/NSZ 容器内 CNMT）解析与合集安装计划编排（E2，docs/17 §E2）。

解析口径（按可信度从高到低）：

1. **容器内 `*.cnmt.nca` 条目**：CNMT 头部首条记录——
   `title_id u64 LE@0`、`version u32 LE@8`、`type u8@12`（0=本体 / 1=补丁 / 2=DLC）、
   `entries_count u16 LE@0x18`；段加密导致正文不可读时回退文件名口径，不伪造元数据。
2. **文件名**：`[0100000000000000][v1507328]`、`...[v1507328].nsz`、后缀 `v<版本>`。
3. **TitleID 后缀兜底推断类型**：`0000`=本体，`8000/800`=补丁，其余=DLC。

计划编排：按 TitleID 归组，顺序为 base → 最高版本 patch → DLC；识别缺失本体、
重复版本冲突、已装同版本跳过与「无法确认已装版本」的待复核项；不静默跳过任何条目。
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .nsz_convert import ConvertError, detect_format, parse_pfs0

#: XML 条目读取上限（1 MiB）；绝不整文件读入内存。
_XML_READ_LIMIT = 1 << 20
#: 二进制 CNMT NCA 头部读取上限（NCA 头 + 段记录区）。
_NCA_HEAD_LIMIT = 0x4020
_NCA_MAGICS = (b"NCA3", b"NCA2")
#: CNMT XML 类型名 → 平台口径。
_XML_TYPE = {"Application": "base", "Patch": "patch", "AddOnContent": "dlc"}

#: 安装计划项终态/状态口径。
ITEM_STATUSES = (
    "planned",        # 计划安装
    "needs_review",   # 设备应用列表未同步，无法确认已装版本，需人工复核
    "skipped",        # 已装同版本/更高版本，跳过
    "conflict",       # 重复版本 / 元数据冲突，不参与安装
)

CONTENT_TYPES = ("base", "patch", "dlc", "unknown")

_TITLE_ID_RE = re.compile(r"[0-9a-fA-F]{16}")
_VERSION_BRACKET_RE = re.compile(r"\[v(\d+)\]")
_VERSION_SUFFIX_RE = re.compile(r"v(\d+)(?=\.[A-Za-z0-9]+$)")
#: CNMT type 字段 → 平台口径。
_CNMT_TYPE = {0: "base", 1: "patch", 2: "dlc"}


@dataclass(frozen=True)
class ContentMeta:
    """单个 NSP/NSZ 条目的 ContentMeta 解析结果。"""

    file_path: Path
    file_name: str
    title_id: str
    version: int | None
    content_type: str
    contents: int | None
    #: 元数据来源：`cnmt`（容器内 CNMT 记录）/ `filename`（文件名）/ `guess`（后缀推断）。
    source: str
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_name": self.file_name,
            "title_id": self.title_id,
            "version": self.version,
            "content_type": self.content_type,
            "contents": self.contents,
            "source": self.source,
            "warning": self.warning,
        }


@dataclass(frozen=True)
class PlanItem:
    """合集安装计划中的一条目（base/patch/DLC 之一）。"""

    position: int
    file_name: str
    file_path: Path
    title_id: str
    version: int | None
    content_type: str
    contents: int | None
    status: str
    reason: str
    source: str
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "position": self.position,
            "file_name": self.file_name,
            "title_id": self.title_id,
            "version": self.version,
            "content_type": self.content_type,
            "contents": self.contents,
            "status": self.status,
            "reason": self.reason,
            "source": self.source,
            "warning": self.warning,
        }


@dataclass(frozen=True)
class CollectionPlan:
    items: tuple[PlanItem, ...]
    issues: tuple[str, ...]
    summary: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "issues": list(self.issues),
            "summary": dict(self.summary),
        }


def _infer_type_from_title_id(title_id: str) -> str:
    """按 TitleID 后缀兜底推断类型；无法判定返回 `unknown`。"""
    if len(title_id) != 16:
        return "unknown"
    suffix = title_id[-4:]
    if suffix == "0000":
        return "base"
    if suffix in ("8000", "0800"):
        return "patch"
    # DLC 常见 3001…3FFF / C000 段；补丁之外的非本体段归入 DLC。
    return "dlc"


def _parse_filename_meta(file_name: str) -> tuple[str, int | None]:
    """从文件名提取 TitleID 与版本；缺失返回 `("", None)`。"""
    title_id = ""
    match = _TITLE_ID_RE.search(file_name)
    if match:
        candidate = match.group(0).lower()
        # 排除纯 32/40 位哈希片段误命中：TitleID 首字节应为 01。
        if candidate.startswith("01"):
            title_id = candidate
    version: int | None = None
    bracket = _VERSION_BRACKET_RE.search(file_name)
    if bracket:
        version = int(bracket.group(1))
    else:
        suffix = _VERSION_SUFFIX_RE.search(file_name)
        if suffix:
            version = int(suffix.group(1))
    return title_id, version


def _read_entry_chunk(handle: Any, data_off: int, entry: Any, limit: int) -> bytes:
    """按条目 offset/size 局部 seek 读取，上限 `limit`；绝不整文件读入。"""
    handle.seek(data_off + entry.offset)
    return handle.read(min(entry.size, limit))


def _parse_xml_meta(data: bytes) -> tuple[str, int | None, str, int | None] | None:
    """解析明文 `*.cnmt.xml`；口径对齐设备端 `cnmt_xml.cpp`。

    `<ContentMeta><Type>Application|Patch|AddOnContent</Type><Id>0x…</Id><Version>…</Version></ContentMeta>`。
    不可解析返回 `None`，由调用方回退二进制/文件名口径。
    """
    if not data:
        return None
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    meta = root.find("ContentMeta")
    if meta is None:
        meta = root
    type_el = meta.find("Type")
    id_el = meta.find("Id")
    ver_el = meta.find("Version")
    if type_el is None or id_el is None:
        return None
    type_name = (type_el.text or "").strip()
    id_text = (id_el.text or "").strip().lower()
    if id_text.startswith("0x"):
        id_text = id_text[2:]
    if len(id_text) != 16 or any(ch not in "0123456789abcdef" for ch in id_text):
        return None
    version: int | None = None
    if ver_el is not None and (ver_el.text or "").strip():
        try:
            version = int(ver_el.text.strip())
        except ValueError:
            version = None
    return id_text, version, _XML_TYPE.get(type_name, "unknown"), None


def _parse_binary_cnmt(handle: Any, data_off: int, entry: Any) -> tuple[str, int | None, str, int | None] | None:
    """从 CNMT NCA 条目解析 `(title_id, version, content_type, contents)`。

    真实 NCA 头：NCA3/NCA2 魔数位于 0x100，段记录位于 0x4000；不是条目首字节。
    段加密/结构不符时返回 `None`，由调用方回退文件名口径。
    """
    if entry.size < 0x1A:
        return None
    head = _read_entry_chunk(handle, data_off, entry, _NCA_HEAD_LIMIT)
    if len(head) < 0x1A:
        return None
    magic = head[0x100:0x104] if len(head) >= 0x104 else b""
    if magic in _NCA_MAGICS:
        # 段 0 记录：offset u64、size u64、crypto_type u32 ……
        if len(head) < 0x4020:
            return None
        sec_off, sec_size = struct.unpack_from("<QQ", head, 0x4000)
        if sec_off == 0 or sec_size < 0x1A:
            return None
        handle.seek(data_off + entry.offset + sec_off)
        body = handle.read(0x1A)
        if len(body) < 0x1A:
            return None
    else:
        # 合成夹具/无 NCA 头：条目正文即 CNMT 记录。
        body = head[:0x1A]
    (title_id_int,) = struct.unpack_from("<Q", body, 0)
    title_id = f"{title_id_int:016x}"
    if not title_id.startswith("01"):
        # 加密 NCA 正文首字节不符合程序 TitleID 口径，判定为不可读。
        return None
    (version,) = struct.unpack_from("<I", body, 8)
    cnmt_type = body[12]
    (entries_count,) = struct.unpack_from("<H", body, 0x18)
    return title_id, version, _CNMT_TYPE.get(cnmt_type, "unknown"), entries_count or None


def parse_container(path: Path) -> ContentMeta:
    """解析单个 NSP/NSZ 文件的 ContentMeta；容器不可解析时退化为文件名/后缀口径。

    解析顺序：明文 `*.cnmt.xml` → 二进制 `*.cnmt.nca`（真实 NCA 头偏移）→ 文件名/后缀兜底。
    全程按条目 offset/size 局部 seek，不整文件读入内存。
    """
    file_name = path.name
    fallback_title_id, fallback_version = _parse_filename_meta(file_name)
    fallback_type = _infer_type_from_title_id(fallback_title_id) if fallback_title_id else "unknown"
    warning = ""

    title_id, version, content_type, contents = "", None, "unknown", None
    source = "guess"
    try:
        with path.open("rb") as handle:
            entries, data_off = parse_pfs0(handle)
            xml_entry = next(
                (entry for entry in entries if entry.name.lower().endswith(".cnmt.xml")),
                None,
            )
            meta = None
            if xml_entry is not None:
                meta = _parse_xml_meta(_read_entry_chunk(handle, data_off, xml_entry, _XML_READ_LIMIT))
            if meta is None:
                cnmt_entry = next(
                    (entry for entry in entries if entry.name.lower().endswith(".cnmt.nca")),
                    None,
                )
                if cnmt_entry is not None:
                    meta = _parse_binary_cnmt(handle, data_off, cnmt_entry)
        if meta:
            title_id, version, content_type, contents = meta
            source = "cnmt"
        else:
            title_id, version = fallback_title_id, fallback_version
            content_type = fallback_type
            source = "filename" if fallback_title_id else "guess"
            if not fallback_title_id:
                warning = "无法从容器或文件名识别 TitleID，需人工确认"
            else:
                warning = "CNMT 段不可读，已按文件名口径解析（置信度低于 CNMT 直读）"
    except (OSError, ConvertError, struct.error, ET.ParseError):
        title_id, version = fallback_title_id, fallback_version
        content_type = fallback_type
        source = "filename" if fallback_title_id else "guess"
        warning = "容器元数据不可读，已按文件名口径解析"

    if content_type == "unknown" and title_id:
        content_type = _infer_type_from_title_id(title_id)
    return ContentMeta(
        file_path=path,
        file_name=file_name,
        title_id=title_id,
        version=version,
        content_type=content_type,
        contents=contents,
        source=source,
        warning=warning,
    )


def _installed_for(installed: Mapping[str, Any] | None, title_id: str) -> list[dict[str, Any]]:
    if not installed:
        return []
    return list(installed.get(title_id) or [])


def _is_same_or_newer(installed: list[dict[str, Any]], candidate: ContentMeta) -> tuple[bool, str]:
    """判断已装条目是否同版本/更高版本；返回 `(应跳过, 原因)`。"""
    for entry in installed:
        installed_version = int(entry.get("version") or 0)
        if candidate.version is not None and installed_version >= candidate.version:
            return True, f"设备已装同版本/更高版本 v={installed_version}"
    return False, ""


def build_plan(
    metas: list[ContentMeta],
    installed: Mapping[str, Any] | None,
) -> CollectionPlan:
    """按 TitleID 归组并生成 base → 最高版本 patch → DLC 的安装计划。

    `installed` 为设备最近一次 `APP LIST` 回传快照：`{title_id: [{version, type}, ...]}`；
    传 `None` 表示设备应用列表从未同步，条目进入 `needs_review`，不静默跳过。
    """
    groups: dict[str, list[ContentMeta]] = {}
    for meta in metas:
        key = meta.title_id or f"__unknown_{meta.file_name}"
        groups.setdefault(key, []).append(meta)

    issues: list[str] = []
    planned: list[PlanItem] = []
    position = 0

    for group_key, group in groups.items():
        bases = [m for m in group if m.content_type == "base"]
        patches = [m for m in group if m.content_type == "patch"]

        if not bases and group_key.startswith("01"):
            issues.append(f"TitleID {group_key} 缺少本体（base），补丁/DLC 无法独立安装")

        # 补丁按版本去重：同 TitleID 同版本重复条目标记冲突，不参与安装。
        seen_patch_versions: dict[int, ContentMeta] = {}
        for patch in sorted(patches, key=lambda m: (m.version or 0, m.file_name)):
            version = patch.version or 0
            if version in seen_patch_versions:
                issues.append(
                    f"{patch.file_name} 与 {seen_patch_versions[version].file_name} 版本重复 v={version}"
                )
                planned.append(
                    PlanItem(
                        position=position,
                        file_name=patch.file_name,
                        file_path=patch.file_path,
                        title_id=patch.title_id,
                        version=patch.version,
                        content_type=patch.content_type,
                        contents=patch.contents,
                        status="conflict",
                        reason=f"重复版本 v={version}，已跳过冲突条目",
                        source=patch.source,
                        warning=patch.warning,
                    )
                )
                position += 1
                continue
            seen_patch_versions[version] = patch

    # 全局排序：本体 → 最高版本补丁 → DLC → 未知类型；同类型按 TitleID/版本稳定排列。
    def _rank(meta: ContentMeta) -> int:
        return {"base": 0, "patch": 1, "dlc": 2}.get(meta.content_type, 3)

    ordered: list[ContentMeta] = sorted(
        [m for group in groups.values() for m in group],
        key=lambda m: (
            _rank(m),
            -(m.version or 0) if m.content_type == "patch" else 0,
            m.title_id,
            m.file_name,
        ),
    )

    for meta in ordered:
        installed_entries = _installed_for(installed, meta.title_id) if meta.title_id else []
        if installed is None and meta.title_id:
            status = "needs_review"
            reason = "设备应用列表未同步，无法确认已装版本，需人工复核后安装"
        elif installed is not None and meta.title_id:
            skip, skip_reason = _is_same_or_newer(installed_entries, meta)
            if skip:
                status = "skipped"
                reason = skip_reason
            else:
                status = "planned"
                reason = ""
        else:
            status = "needs_review"
            reason = "元数据缺少 TitleID，需人工确认安装顺序"

        planned.append(
            PlanItem(
                position=position,
                file_name=meta.file_name,
                file_path=meta.file_path,
                title_id=meta.title_id,
                version=meta.version,
                content_type=meta.content_type,
                contents=meta.contents,
                status=status,
                reason=reason,
                source=meta.source,
                warning=meta.warning,
            )
        )
        position += 1

    summary = {
        "planned": sum(item.status == "planned" for item in planned),
        "needs_review": sum(item.status == "needs_review" for item in planned),
        "skipped": sum(item.status == "skipped" for item in planned),
        "conflict": sum(item.status == "conflict" for item in planned),
        "total": len(planned),
    }
    return CollectionPlan(items=tuple(planned), issues=tuple(issues), summary=summary)


def detect_container_format(file_name: str) -> str:
    """复用转换器格式识别；仅接受 nsp/nsz，其余返回 unknown。"""
    fmt = detect_format(file_name)
    return fmt if fmt in ("nsp", "nsz") else "unknown"
