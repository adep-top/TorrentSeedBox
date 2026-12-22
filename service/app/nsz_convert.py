"""平台侧 NSZ/NCZ -> 标准 NSP 转换器（ADR docs/15 §14，阶段 A 预转换保底）。

口径与边界（见 docs/15 §14.2/§14.7）：

- 外层 NSZ 是标准 PFS0 容器；未压缩条目（`.tik/.cert/.cnmt.xml/.nca`）原样直通，
  压缩条目为 `.ncz`（压缩 NCA）。
- NCZ 前 `0x4000` 字节为加密 NCA 头原样保留；`0x4000` 起为 `NCZSECTN` 段表，
  可选 `NCZBLOCK` 块表；无块表时段数据整体是一条 zstd 流。
- 段密钥/计数器已内嵌段表，**解压重建标准 NSP 本身不需要** `prod.keys`/`title.keys`。
- 全程分块流式、内存有界（64 KiB 块），不把整包读入内存。
- 失败回退：删除半成品产物文件，保留源 NSZ，不产生半成品 NSP。

参考实现：nicoboss/nsz `IndependentNczDecompressor.py` / `BlockDecompressorReader.py`
（MIT，https://github.com/nicoboss/nsz）；本模块只保留解压重建所需的最小子集。
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from .errors import ApiError

#: 分块大小（解压/重加密/落盘统一缓冲）。
CHUNK_SIZE = 1 << 16
#: NCZ 保留的加密 NCA 头长度。
NCA_HEADER_SIZE = 0x4000
#: 段表每条记录长度（offset/size/cryptoType/padding/key[16]/counter[16]）。
SECTION_RECORD_SIZE = 64

# cryptoType 取值（nsz `Crypto` 枚举，见 docs/15 §14.2.2）。
_CRYPTO_NONE = 1
_CRYPTO_CTR = 3
_CRYPTO_CTR_EX = 4

_FORMAT_BY_SUFFIX = {
    ".nsp": "nsp",
    ".nsz": "nsz",
    ".xci": "xci",
    ".xcz": "xcz",
}


class ConvertError(ApiError):
    """转换器失败；携带稳定的 `TSB_CONVERT_*` 错误码与脱敏摘要。"""


def detect_format(name: str) -> str:
    """按扩展名识别容器格式：`nsp/nsz/xci/xcz/unknown`。"""
    return _FORMAT_BY_SUFFIX.get(Path(name).suffix.lower(), "unknown")


@dataclass(frozen=True)
class PfsEntry:
    name: str
    #: 相对 PFS0 数据区起始的偏移。
    offset: int
    size: int


@dataclass(frozen=True)
class _Section:
    offset: int
    size: int
    crypto_type: int
    key: bytes
    counter: bytes


@dataclass(frozen=True)
class _BlockHeader:
    exponent: int
    block_count: int
    decompressed_size: int
    compressed_sizes: tuple[int, ...]


@dataclass(frozen=True)
class ConvertResult:
    #: 产物 NSP 绝对路径。
    product_path: Path
    #: 相对数据根路径（供下载票据使用）。
    product_rel: str
    product_sha256: str
    source_sha256: str
    product_size: int
    elapsed_sec: float
    #: 每条 NCZ 重建 NCA 的文件名前缀哈希（用于校验留痕）。
    nca_hashes: dict[str, str] = field(default_factory=dict)


def _read_cstr(stream: BinaryIO) -> str:
    chars = bytearray()
    while True:
        chunk = stream.read(1)
        if not chunk or chunk == b"\x00":
            break
        chars += chunk
    return chars.decode("utf-8", "replace")


def parse_pfs0(stream: BinaryIO) -> tuple[list[PfsEntry], int]:
    """解析 PFS0 外层容器，返回条目列表与数据区起始偏移。

    非 PFS0 容器抛 `TSB_CONVERT_FORMAT_UNSUPPORTED`。
    """
    header = stream.read(0x10)
    if len(header) < 0x10 or header[:4] != b"PFS0":
        raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "源文件不是标准 PFS0 容器（NSP/NSZ）")
    file_count, strtab_size, _reserved = struct.unpack_from("<III", header, 4)
    entry_table_off = 0x10
    strtab_off = entry_table_off + file_count * 0x18
    data_off = strtab_off + strtab_size
    entries: list[PfsEntry] = []
    for i in range(file_count):
        stream.seek(entry_table_off + i * 0x18)
        raw = stream.read(0x18)
        if len(raw) < 0x18:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "PFS0 条目表截断")
        offset, size, name_off = struct.unpack_from("<QQI", raw, 0)
        stream.seek(strtab_off + name_off)
        entries.append(PfsEntry(name=_read_cstr(stream), offset=offset, size=size))
    return entries, data_off


def _parse_ncz(stream: BinaryIO) -> tuple[bytes, list[_Section], bool, _BlockHeader | None]:
    """解析 NCZ 头/段表/可选块表，返回保留头、段列表、是否块压缩、块表头。"""
    header = stream.read(NCA_HEADER_SIZE)
    if len(header) != NCA_HEADER_SIZE:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ 头部截断")
    magic = stream.read(8)
    if magic != b"NCZSECTN":
        raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "未找到 NCZSECTN 段表（NCZ 结构不受支持）")
    (section_count,) = struct.unpack("<Q", stream.read(8))
    sections: list[_Section] = []
    for _ in range(section_count):
        record = stream.read(SECTION_RECORD_SIZE)
        if len(record) < SECTION_RECORD_SIZE:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ 段表截断")
        offset, size, crypto_type, _padding = struct.unpack_from("<QQQQ", record, 0)
        key = record[32:48]
        counter = record[48:64]
        sections.append(_Section(offset, size, crypto_type, key, counter))
    pos = stream.tell()
    block_magic = stream.read(8)
    stream.seek(pos)
    use_block = block_magic == b"NCZBLOCK"
    block_header: _BlockHeader | None = None
    if use_block:
        version = stream.read(1)
        if len(version) != 1:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 表头截断")
        _type = stream.read(1)
        _unused = stream.read(1)
        exponent_raw = stream.read(1)
        if len(exponent_raw) != 1:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 表头截断")
        exponent = exponent_raw[0]
        if exponent < 14 or exponent > 32:
            raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "NCZBLOCK 块大小指数不在 14–32 范围")
        (block_count,) = struct.unpack("<I", stream.read(4))
        (decompressed_size,) = struct.unpack("<Q", stream.read(8))
        sizes = tuple(
            struct.unpack("<I", stream.read(4))[0] for _ in range(block_count)
        )
        block_header = _BlockHeader(exponent, block_count, decompressed_size, sizes)
    return header, sections, use_block, block_header


class _CtrCipher:
    """AES-CTR 重加密；nonce 取段计数器前 8 字节，初始计数器 = 偏移 >> 4（16 字节粒度）。"""

    def __init__(self, key: bytes, counter: bytes) -> None:
        self._key = key
        self._nonce = counter

    def seek(self, offset: int) -> None:
        from Crypto.Cipher import AES
        from Crypto.Util import Counter

        self._ctr = Counter.new(64, prefix=self._nonce[0:8], initial_value=offset >> 4)
        self._aes = AES.new(self._key, AES.MODE_CTR, counter=self._ctr)

    def transform(self, data: bytes) -> bytes:
        return self._aes.encrypt(data)


class _BlockDecompressorReader:
    """NCZBLOCK 块表随机读（端口自 nsz `BlockDecompressorReader`，单块缓存）。"""

    def __init__(self, stream: BinaryIO, header: _BlockHeader) -> None:
        self._stream = stream
        self._header = header
        self._block_size = 2 ** header.exponent
        self._offsets: list[int] = [stream.tell()]
        for size in header.compressed_sizes[:-1]:
            self._offsets.append(self._offsets[-1] + size)
        self._position = 0
        self._cache_block = -1
        self._cache_data = b""

    def _decompress_block(self, block_id: int) -> bytes:
        if block_id == self._cache_block:
            return self._cache_data
        if block_id >= len(self._offsets):
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 块编号越界")
        decomp_size = self._block_size
        if block_id == len(self._offsets) - 1:
            remainder = self._header.decompressed_size % self._block_size
            if remainder:
                decomp_size = remainder
        self._stream.seek(self._offsets[block_id])
        compressed_size = self._header.compressed_sizes[block_id]
        if compressed_size < decomp_size:
            from zstandard import ZstdDecompressor

            self._cache_data = ZstdDecompressor().decompress(self._stream.read(compressed_size))
        else:
            self._cache_data = self._stream.read(decomp_size)
        self._cache_block = block_id
        return self._cache_data

    def read(self, length: int) -> bytes:
        buffer = b""
        block_id = self._position // self._block_size
        block_off = self._position % self._block_size
        while len(buffer) - block_off < length:
            if block_id >= len(self._offsets):
                break
            buffer += self._decompress_block(block_id)
            block_id += 1
        result = buffer[block_off : block_off + length]
        self._position += length
        return result


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _expected_nca_hash(entry_name: str) -> str | None:
    """NCZ 条目文件名前缀的 32 hex（nsz 既有 `VERIFIED` 口径）；非 32 hex 返回 None。"""
    stem = Path(entry_name).stem.lower()
    if len(stem) == 32 and all(ch in "0123456789abcdef" for ch in stem):
        return stem
    return None


def _decompress_ncz(
    stream: BinaryIO,
    out_handle: BinaryIO,
    header: bytes,
    sections: Sequence[_Section],
    use_block: bool,
    block_header: _BlockHeader | None,
) -> str:
    """把单个 NCZ 重建为标准 NCA，流式写入 out_handle；返回整条 NCA 的 SHA-256。"""
    from zstandard import ZstdDecompressor, ZstdError

    for section in sections:
        if section.crypto_type not in (_CRYPTO_NONE, _CRYPTO_CTR, _CRYPTO_CTR_EX):
            raise ConvertError(
                400,
                "TSB_CONVERT_FORMAT_UNSUPPORTED",
                f"NCZ 段加密类型 {section.crypto_type} 暂不支持（XTS/未识别变体需显式拒绝）",
            )
    if use_block and block_header is None:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "块压缩 NCZ 缺少块表头")

    digest = hashlib.sha256()
    digest.update(header)
    out_handle.write(header)

    reader: BinaryIO | _BlockDecompressorReader
    if use_block:
        reader = _BlockDecompressorReader(stream, block_header)
    else:
        reader = ZstdDecompressor().stream_reader(stream)

    for section in sections:
        cipher: _CtrCipher | None = None
        if section.crypto_type in (_CRYPTO_CTR, _CRYPTO_CTR_EX):
            cipher = _CtrCipher(section.key, section.counter)
        pos = section.offset
        end = section.offset + section.size
        while pos < end:
            if cipher is not None:
                cipher.seek(pos)
            try:
                chunk = reader.read(min(CHUNK_SIZE, end - pos))
            except ZstdError as exc:
                raise ConvertError(
                    500,
                    "TSB_CONVERT_DECOMPRESS_ERROR",
                    "NCZ zstd 解压失败（文件损坏或结构不受支持）",
                ) from exc
            if not chunk:
                raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ zstd 流提前结束（文件损坏或结构不受支持）")
            if cipher is not None:
                chunk = cipher.transform(chunk)
            out_handle.write(chunk)
            digest.update(chunk)
            pos += len(chunk)
    return digest.hexdigest()


def _decompressed_size(header: bytes, sections: Sequence[_Section]) -> int:
    return NCA_HEADER_SIZE + sum(section.size for section in sections)


def convert_nsz_to_nsp(
    src: Path,
    product_dir: Path,
    rel_base: Path,
    *,
    job_id: int,
) -> ConvertResult:
    """把 NSZ 源文件转换为标准 NSP，写入 `product_dir`。

    - 产物先写 `.part`，全部条目重建且 NCA 哈希校验通过后原子改名；
    - 任意失败删除 `.part`，保留源 NSZ；
    - `product_rel` 相对 `rel_base`（通常为数据根，供下载票据使用）。
    """
    started = time.monotonic()
    if not src.is_file():
        raise ConvertError(404, "TSB_CONVERT_DECOMPRESS_ERROR", "源 NSZ 文件不存在")

    source_sha256 = _sha256_file(src)

    with src.open("rb") as stream:
        entries, data_off = parse_pfs0(stream)
        if not entries:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NSZ 容器内没有条目")

        # 第一遍：解析每条 NCZ 的段表，确定解压后体积与校验口径。
        plans: list[dict[str, object]] = []
        product_size = 0
        for entry in entries:
            suffix = Path(entry.name).suffix.lower()
            if suffix == ".ncz":
                stream.seek(data_off + entry.offset)
                header, sections, use_block, block_header = _parse_ncz(stream)
                expected_hash = _expected_nca_hash(entry.name)
                plans.append(
                    {
                        "entry": entry,
                        "kind": "ncz",
                        "header": header,
                        "sections": sections,
                        "use_block": use_block,
                        "block_header": block_header,
                        "expected_hash": expected_hash,
                        "size": _decompressed_size(header, sections),
                    }
                )
            else:
                plans.append({"entry": entry, "kind": "plain", "size": entry.size})
            product_size += int(plans[-1]["size"])

    # 磁盘水位检查：产物体积 + 10% 余量；不足直接失败，不留半成品。
    check_dir = product_dir
    while not check_dir.exists() and check_dir.parent != check_dir:
        check_dir = check_dir.parent
    free_bytes = shutil.disk_usage(check_dir).free
    if free_bytes < product_size * 1.1:
        raise ConvertError(
            507,
            "TSB_CONVERT_INSUFFICIENT_SPACE",
            "暂存目录空间不足，无法写入转换产物",
        )

    product_dir.mkdir(parents=True, exist_ok=True)
    product_name = src.stem + ".nsp"
    product_path = product_dir / product_name
    part_path = product_path.with_suffix(product_path.suffix + ".part")

    nca_hashes: dict[str, str] = {}
    try:
        # 字符串表：NCZ 条目在产物 NSP 中改回 `.nca`；名称 + NUL 分隔。
        strtab = bytearray()
        name_offsets: list[int] = []
        for plan in plans:
            entry: PfsEntry = plan["entry"]
            product_name = (
                Path(entry.name).stem + ".nca" if plan["kind"] == "ncz" else entry.name
            )
            name_offsets.append(len(strtab))
            strtab += product_name.encode("utf-8") + b"\x00"

        entry_table = bytearray()
        data_cursor = 0
        for index, plan in enumerate(plans):
            entry_table += struct.pack("<QQII", data_cursor, int(plan["size"]), name_offsets[index], 0)
            data_cursor += int(plan["size"])

        with part_path.open("wb") as out:
            out.write(struct.pack("<4sIII", b"PFS0", len(plans), len(strtab), 0))
            out.write(entry_table)
            out.write(strtab)

            with src.open("rb") as stream:
                for plan in plans:
                    entry: PfsEntry = plan["entry"]
                    if plan["kind"] == "ncz":
                        stream.seek(data_off + entry.offset)
                        # 重新解析头部/段表/可选块表，把流定位到 zstd 数据流起点。
                        _header, _sections, use_block, block_header = _parse_ncz(stream)
                        digest = _decompress_ncz(
                            stream,
                            out,
                            plan["header"],
                            plan["sections"],
                            use_block,
                            block_header,
                        )
                        expected_hash = plan["expected_hash"]
                        if expected_hash is not None and digest[:32] != expected_hash:
                            raise ConvertError(
                                409,
                                "TSB_CONVERT_NCZ_HASH_MISMATCH",
                                "重建 NCA SHA-256 与文件名前缀不符，产物不予采用",
                            )
                        nca_hashes[Path(entry.name).stem + ".nca"] = digest
                    else:
                        stream.seek(data_off + entry.offset)
                        remaining = entry.size
                        while remaining > 0:
                            chunk = stream.read(min(CHUNK_SIZE, remaining))
                            if not chunk:
                                raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "直通条目读取截断")
                            out.write(chunk)
                            remaining -= len(chunk)

        product_sha256 = _sha256_file(part_path)
        part_path.replace(product_path)
        # 票据/安装口径用磁盘文件实际大小（含 PFS0 头部与字符串表），不是条目体之和。
        product_size = product_path.stat().st_size
    except Exception:
        # 失败清理：删掉半成品；源 NSZ 原样保留。
        if part_path.exists():
            part_path.unlink()
        raise

    rel_base_resolved = rel_base.resolve()
    product_resolved = product_path.resolve()
    if rel_base_resolved not in product_resolved.parents:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "产物路径越出数据根")
    product_rel = product_resolved.relative_to(rel_base_resolved).as_posix()
    return ConvertResult(
        product_path=product_path,
        product_rel=product_rel,
        product_sha256=product_sha256,
        source_sha256=source_sha256,
        product_size=product_size,
        elapsed_sec=round(time.monotonic() - started, 3),
        nca_hashes=nca_hashes,
    )
