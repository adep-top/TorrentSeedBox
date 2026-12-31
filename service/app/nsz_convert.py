"""平台侧 NSZ/NCZ -> 标准 NSP 转换器（ADR docs/15 §14，阶段 A 预转换保底）。

口径与边界（见 docs/15 §14.2/§14.7）：

- 外层 NSZ 是标准 PFS0 容器；未压缩条目（`.tik/.cert/.cnmt.xml/.nca`）原样直通，
  压缩条目为 `.ncz`（压缩 NCA）。
- NCZ 前 `0x4000` 字节为加密 NCA 头原样保留；`0x4000` 起为 `NCZSECTN` 段表，
  可选 `NCZBLOCK` 块表；无块表时段数据整体是一条 zstd 流。
- 段密钥/计数器已内嵌段表，**解压重建标准 NSP 本身不需要** `prod.keys`/`title.keys`。

内存口径（E1）：

- 转换器自身缓冲为单块 `CHUNK_SIZE`；不把整包源 NSZ 或产物 NSP 读入内存。
- zstd 解压窗口跟随帧内 `window_size`（本批真实样本为 128 MiB），逐 NCZ 释放；
  同一时刻只处理一个 NCZ，不做解压并发。
- 失败回退：删除半成品产物文件，保留源 NSZ，不产生半成品 NSP。

参考实现：nicoboss/nsz `IndependentNczDecompressor.py` / `BlockDecompressorReader.py`
（MIT，https://github.com/nicoboss/nsz）；本模块只保留解压重建所需的最小子集。
"""

from __future__ import annotations

import hashlib
import shutil
import struct
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Literal, Protocol, TypedDict

from .errors import ApiError

#: 分块大小（解压/重加密/落盘统一缓冲）。
CHUNK_SIZE = 1 << 16
#: NCZ 保留的加密 NCA 头长度。
NCA_HEADER_SIZE = 0x4000
#: 段表每条记录长度（offset/size/cryptoType/padding/key[16]/counter[16]）。
SECTION_RECORD_SIZE = 64
#: zstd 解压上下文复用实例数上限：同一时刻仅一个 NCZ 处于解压状态。
MAX_CONCURRENT_NCZ = 1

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


#: 流式转换等待下载前缀超时（回退整包转换或由流水线置失败）。
TSB_CONVERT_STREAM_TIMEOUT = "TSB_CONVERT_STREAM_TIMEOUT"
#: 流式转换被取消（取消事件触发/任务撤销）。
TSB_CONVERT_CANCELLED = "TSB_CONVERT_CANCELLED"
#: 流式路径暂不支持的变体（如 NCZBLOCK 块表），流水线应回退 Phase A 整包转换。
TSB_CONVERT_STREAM_FALLBACK = "TSB_CONVERT_STREAM_FALLBACK"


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


class _NczPlan(TypedDict):
    """NCZ 条目计划：段表/可选块表解析结果与解压口径（kind 用于区分计划类型）。"""

    entry: PfsEntry
    kind: Literal["ncz"]
    header: bytes
    sections: list[_Section]
    use_block: bool
    block_header: _BlockHeader | None
    expected_hash: str | None
    size: int
    #: zstd 数据流在源文件中的起始偏移（段表/块表之后）。
    stream_off: int


class _PlainPlan(TypedDict):
    """非 NCZ 条目计划：直通条目，按原始大小写入。"""

    entry: PfsEntry
    kind: Literal["plain"]
    size: int


class _Reader(Protocol):
    """按 read/seek/tell 使用的最小读接口：文件句柄、zstd 流读者与可增长前缀流都满足。

    read 的 size 带默认值以兼容 zstandard `_Readable`（stream_reader 的入参协议）；
    seek 返回 int | None：文件 seek 返回新位置，前缀流忽略返回值。
    """

    def read(self, size: int = -1) -> bytes: ...

    def seek(self, pos: int) -> int | None: ...

    def tell(self) -> int: ...


class _Writer(Protocol):
    """按 write 使用的最小写接口：真实文件句柄与哈希包装器都满足。"""

    def write(self, data: bytes) -> int: ...


def _read_exact(stream: _Reader, size: int) -> bytes:
    """读满 `size` 字节；兼容会短读的可增长前缀流（`_PrefixReader`），EOF 时返回已读部分。"""
    chunks = bytearray()
    while len(chunks) < size:
        chunk = stream.read(size - len(chunks))
        if not chunk:
            break
        chunks += chunk
    return bytes(chunks)


def _read_cstr(stream: _Reader) -> str:
    chars = bytearray()
    while True:
        chunk = stream.read(1)
        if not chunk or chunk == b"\x00":
            break
        chars += chunk
    return chars.decode("utf-8", "replace")


def parse_pfs0(stream: _Reader) -> tuple[list[PfsEntry], int]:
    """解析 PFS0 外层容器，返回条目列表与数据区起始偏移。

    非 PFS0 容器抛 `TSB_CONVERT_FORMAT_UNSUPPORTED`。
    """
    header = _read_exact(stream, 0x10)
    if len(header) < 0x10 or header[:4] != b"PFS0":
        raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "源文件不是标准 PFS0 容器（NSP/NSZ）")
    file_count, strtab_size, _reserved = struct.unpack_from("<III", header, 4)
    entry_table_off = 0x10
    strtab_off = entry_table_off + file_count * 0x18
    data_off = strtab_off + strtab_size
    entries: list[PfsEntry] = []
    for i in range(file_count):
        stream.seek(entry_table_off + i * 0x18)
        raw = _read_exact(stream, 0x18)
        if len(raw) < 0x18:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "PFS0 条目表截断")
        offset, size, name_off = struct.unpack_from("<QQI", raw, 0)
        stream.seek(strtab_off + name_off)
        entries.append(PfsEntry(name=_read_cstr(stream), offset=offset, size=size))
    return entries, data_off


def _parse_ncz(stream: _Reader) -> tuple[bytes, list[_Section], bool, _BlockHeader | None]:
    """解析 NCZ 头/段表/可选块表，返回保留头、段列表、是否块压缩、块表头。"""
    header = _read_exact(stream, NCA_HEADER_SIZE)
    if len(header) != NCA_HEADER_SIZE:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ 头部截断")
    magic = _read_exact(stream, 8)
    if magic != b"NCZSECTN":
        raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "未找到 NCZSECTN 段表（NCZ 结构不受支持）")
    count_raw = _read_exact(stream, 8)
    if len(count_raw) != 8:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ 段表截断")
    (section_count,) = struct.unpack("<Q", count_raw)
    sections: list[_Section] = []
    for _ in range(section_count):
        record = _read_exact(stream, SECTION_RECORD_SIZE)
        if len(record) < SECTION_RECORD_SIZE:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZ 段表截断")
        offset, size, crypto_type, _padding = struct.unpack_from("<QQQQ", record, 0)
        key = record[32:48]
        counter = record[48:64]
        sections.append(_Section(offset, size, crypto_type, key, counter))
    pos = stream.tell()
    block_magic = _read_exact(stream, 8)
    use_block = block_magic == b"NCZBLOCK"
    block_header: _BlockHeader | None = None
    if use_block:
        stream.seek(pos + 8)
        version = _read_exact(stream, 1)
        if len(version) != 1:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 表头截断")
        _type = _read_exact(stream, 1)
        _unused = _read_exact(stream, 1)
        exponent_raw = _read_exact(stream, 1)
        if len(exponent_raw) != 1:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 表头截断")
        exponent = exponent_raw[0]
        if exponent < 14 or exponent > 32:
            raise ConvertError(400, "TSB_CONVERT_FORMAT_UNSUPPORTED", "NCZBLOCK 块大小指数不在 14–32 范围")
        block_count_raw = _read_exact(stream, 4)
        decompressed_raw = _read_exact(stream, 8)
        if len(block_count_raw) != 4 or len(decompressed_raw) != 8:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 表头截断")
        (block_count,) = struct.unpack("<I", block_count_raw)
        (decompressed_size,) = struct.unpack("<Q", decompressed_raw)
        sizes: list[int] = []
        for _ in range(block_count):
            size_raw = _read_exact(stream, 4)
            if len(size_raw) != 4:
                raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NCZBLOCK 块表截断")
            sizes.append(struct.unpack("<I", size_raw)[0])
        block_header = _BlockHeader(exponent, block_count, decompressed_size, tuple(sizes))
    else:
        stream.seek(pos)
    return header, sections, use_block, block_header


class _Cipher(Protocol):
    """AES-CTR 加密器的最小接口：pycryptodome 的 Cipher 对象结构满足（encrypt 原地分块调用）。"""

    def encrypt(self, data: bytes) -> bytes: ...


class _CtrCipher:
    """AES-CTR 重加密；nonce 取段计数器前 8 字节，初始计数器 = 偏移 >> 4（16 字节粒度）。

    连续分块加密时不重建 AES 上下文：`seek` 仅在偏移发生变化时重置计数器，
    避免每块都新建 Counter/AES 对象的 CPU 与内存开销。
    """

    def __init__(self, key: bytes, counter: bytes) -> None:
        self._key = key
        self._nonce = counter
        self._aes: _Cipher | None = None
        self._offset: int | None = None

    def seek(self, offset: int) -> None:
        if self._aes is not None and self._offset == offset:
            return
        from Crypto.Cipher import AES
        from Crypto.Util import Counter

        self._ctr = Counter.new(64, prefix=self._nonce[0:8], initial_value=offset >> 4)
        self._aes = AES.new(self._key, AES.MODE_CTR, counter=self._ctr)
        self._offset = offset

    def transform(self, data: bytes) -> bytes:
        assert self._aes is not None
        out = self._aes.encrypt(data)
        self._offset = (self._offset or 0) + len(data)
        return out


class _BlockDecompressorReader:
    """NCZBLOCK 块表随机读（端口自 nsz `BlockDecompressorReader`，单块缓存）。

    解压上下文在单读者内复用；单次读窗口最多拼接当前块与下一块，
    缓冲不超过两个解压块。
    """

    def __init__(self, stream: _Reader, header: _BlockHeader) -> None:
        from zstandard import ZstdDecompressor

        self._stream = stream
        self._header = header
        self._block_size = 2 ** header.exponent
        self._offsets: list[int] = [stream.tell()]
        for size in header.compressed_sizes[:-1]:
            self._offsets.append(self._offsets[-1] + size)
        self._position = 0
        self._cache_block = -1
        self._cache_data = b""
        self._dctx = ZstdDecompressor()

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
            self._cache_data = self._dctx.decompress(self._stream.read(compressed_size))
        else:
            self._cache_data = self._stream.read(decomp_size)
        self._cache_block = block_id
        return self._cache_data

    def read(self, length: int) -> bytes:
        block_id = self._position // self._block_size
        block_off = self._position % self._block_size
        buffer = self._decompress_block(block_id)
        while len(buffer) - block_off < length:
            block_id += 1
            if block_id >= len(self._offsets):
                break
            buffer += self._decompress_block(block_id)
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


class _HashingWriter:
    """写入真实文件的同时增量更新 SHA-256，避免收尾再整包回读产物算哈希。"""

    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle
        self._digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        self._digest.update(data)
        return self._handle.write(data)

    @property
    def digest(self) -> hashlib._Hash:
        return self._digest


def _make_ncz_reader(stream: _Reader, plan: _NczPlan) -> BinaryIO | _BlockDecompressorReader:
    """按 plan 构造块表随机读或 zstd 顺序流读者。"""
    from zstandard import ZstdDecompressor

    if plan["use_block"]:
        block_header: _BlockHeader | None = plan["block_header"]
        if block_header is None:
            raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "块压缩 NCZ 缺少块表头")
        return _BlockDecompressorReader(stream, block_header)
    return ZstdDecompressor().stream_reader(stream)


def _decompress_ncz_body(
    reader: _Reader | _BlockDecompressorReader,
    out_handle: _Writer,
    plan: _NczPlan,
    *,
    progress_base: int = 0,
    convert_total: int = 0,
    progress_cb: Callable[[int, int], None] | None = None,
) -> str:
    """把单个 NCZ 重建为标准 NCA body，流式写入 out_handle；返回整条 NCA 的 SHA-256。

    阶段 A / 阶段 B 共用同一口径：段加密类型校验、首段 overlap 跳过、CTR 重加密、
    逐块摘要；进度回调上报已重建 body 字节（含 base 偏移，跨条目累计不回退）。
    """
    from zstandard import ZstdError

    sections: Sequence[_Section] = plan["sections"]
    for section in sections:
        if section.crypto_type not in (_CRYPTO_NONE, _CRYPTO_CTR, _CRYPTO_CTR_EX):
            raise ConvertError(
                400,
                "TSB_CONVERT_FORMAT_UNSUPPORTED",
                f"NCZ 段加密类型 {section.crypto_type} 暂不支持（XTS/未识别变体需显式拒绝）",
            )

    header: bytes = plan["header"]
    digest = hashlib.sha256()
    digest.update(header)
    out_handle.write(header)
    written = len(header)
    if progress_cb is not None:
        progress_cb(progress_base + written, convert_total)

    first_section = True
    for section in sections:
        cipher: _CtrCipher | None = None
        if section.crypto_type in (_CRYPTO_CTR, _CRYPTO_CTR_EX):
            cipher = _CtrCipher(section.key, section.counter)
        pos = section.offset
        end = section.offset + section.size
        if first_section:
            first_section = False
            # 与 nsz 的 __decompressNcz 对齐：前 0x4000 字节是不可压缩头原样输出，
            # 第一条 section 可能从 NCA 偏移 0xc00 开始（跨过 0x4000 边界），
            # 它落在 0x4000 之前的 overlap 已在 header 中写好，不能再从块流读取。
            if pos < NCA_HEADER_SIZE:
                skip = NCA_HEADER_SIZE - pos
                if skip >= end - pos:
                    continue
                pos += skip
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
            written += len(chunk)
            if progress_cb is not None:
                progress_cb(progress_base + written, convert_total)
    return digest.hexdigest()


def _decompressed_size(header: bytes, sections: Sequence[_Section]) -> int:
    # sections 的 offset/size 是相对整个 NCA 的绝对布局，可能从 0xc00 开始并跨过
    # 0x4000 的不可压缩头边界。输出 NCA 长度取 header 与各段末尾的最大值，
    # 不能简单用 NCA_HEADER_SIZE + sum(section.size)，否则会重复计算 overlap。
    end = NCA_HEADER_SIZE
    for section in sections:
        end = max(end, section.offset + section.size)
    return end


def _build_plans(
    stream: _Reader, entries: list[PfsEntry], data_off: int
) -> list[_NczPlan | _PlainPlan]:
    """第一遍扫描：解析每条 NCZ 段表/可选块表，确定解压后体积与校验口径。

    流式与整包转换共用同一套 plan，保证两条路径产物口径一致。
    """
    plans: list[_NczPlan | _PlainPlan] = []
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
                    # zstd 数据流在源文件中的起始偏移（段表/块表之后）。
                    "stream_off": stream.tell(),
                }
            )
        else:
            plans.append({"entry": entry, "kind": "plain", "size": entry.size})
    return plans


def _container_prefix(plans: Sequence[_NczPlan | _PlainPlan]) -> bytes:
    """重建 PFS0 容器头部：magic + 条目表 + 字符串表（产物 body 接在其后）。"""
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
    return struct.pack("<4sIII", b"PFS0", len(plans), len(strtab), 0) + entry_table + strtab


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
        plans = _build_plans(stream, entries, data_off)
        product_size = sum(int(plan["size"]) for plan in plans)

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
        prefix = _container_prefix(plans)
        with part_path.open("wb") as out:
            writer = _HashingWriter(out)
            writer.write(prefix)

            with src.open("rb") as stream:
                for plan in plans:
                    entry: PfsEntry = plan["entry"]
                    if plan["kind"] == "ncz":
                        # 直接定位到首遍扫描记录的 zstd 数据流起点，不再重复解析 NCZ 前缀。
                        stream.seek(int(plan["stream_off"]))
                        reader = _make_ncz_reader(stream, plan)
                        digest = _decompress_ncz_body(reader, writer, plan)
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
                            writer.write(chunk)
                            remaining -= len(chunk)

        product_sha256 = writer.digest.hexdigest()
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


# —— 阶段 B：流式（边下边转）转换 ——
#
# 口径：源字节按连续前缀顺序到达（引擎开启顺序下载 + 优先选中文件），转换器边喂 zstd
# 增量解压器、边重建 NCA body；条目解析与校验逻辑与阶段 A 共用 `_build_plans`，保证两条
# 路径产物逐字节一致。下载中出现缺口/乱序/格式异常/等待超时，抛 ConvertError，由流水线
# 回退到下载完成后的阶段 A 整包转换；任何失败都不留半成品 NSP。


class SourceProvider(Protocol):
    """源文件可读前缀提供器：真实引擎句柄 / 内存回放分别实现。"""

    def available_bytes(self) -> int:
        """连续可读前缀长度（从源文件 0 字节起算）。"""
        ...

    def read_at(self, offset: int, size: int) -> bytes:
        """从已落盘前缀读取；调用方须保证 `offset + size <= available_bytes()`。"""
        ...

    def is_complete(self) -> bool:
        """源是否已完整下载（后续不再增长）。"""
        ...


class MemorySourceProvider:
    """内存提供器：单测与本地真实样本回放用，可分批放开前缀模拟顺序到达。"""

    def __init__(self, data: bytes = b"") -> None:
        self._data = bytearray(data)
        self._available = len(data)
        self._complete = bool(data)

    def feed(self, chunk: bytes, *, complete: bool = False) -> None:
        self._data += chunk
        self._available = len(self._data)
        self._complete = complete

    def set_available(self, available: int, *, complete: bool = False) -> None:
        self._available = max(0, min(available, len(self._data)))
        self._complete = complete

    def available_bytes(self) -> int:
        return self._available

    def read_at(self, offset: int, size: int) -> bytes:
        return bytes(self._data[offset : offset + size])

    def is_complete(self) -> bool:
        return self._complete

    @property
    def data(self) -> bytes:
        return bytes(self._data)


class _PrefixReader:
    """按连续前缀顺序读源；前缀未到则等待（带超时与取消）。"""

    def __init__(
        self,
        provider: SourceProvider,
        *,
        wait_timeout_sec: float,
        poll_sec: float,
        cancel_event: object | None = None,
    ) -> None:
        self._p = provider
        self._pos = 0
        self._timeout = wait_timeout_sec
        self._poll = poll_sec
        self._cancel = cancel_event

    def seek(self, pos: int) -> None:
        self._pos = pos

    def tell(self) -> int:
        return self._pos

    def _wait(self, need: int) -> None:
        deadline = time.monotonic() + self._timeout
        while True:
            if self._cancel is not None and getattr(self._cancel, "is_set", lambda: False)():
                raise ConvertError(499, TSB_CONVERT_CANCELLED, "转换被取消（任务撤销或重试）")
            if self._p.available_bytes() >= need:
                return
            if self._p.is_complete():
                raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "源文件前缀不足（下载中断或损坏）")
            if time.monotonic() >= deadline:
                raise ConvertError(504, TSB_CONVERT_STREAM_TIMEOUT, "等待下载前缀超时，未能继续流式转换")
            time.sleep(self._poll)

    def read(self, size: int = -1) -> bytes:
        # 至少可读 1 字节即可返回；接近源尾时按可用前缀短读（对齐 stream_reader 语义）。
        # size 省略/为负时按「读到前缀尾」处理（与文件 read(-1) 口径对齐）；现有调用点均传正数。
        self._wait(self._pos + 1)
        avail = self._p.available_bytes()
        if size is None or size < 0:
            size = max(0, avail - self._pos)
        else:
            size = min(size, max(0, avail - self._pos))
        data = self._p.read_at(self._pos, size)
        self._pos += size
        return data


def convert_nsz_to_nsp_streaming(
    provider: SourceProvider,
    product_dir: Path,
    rel_base: Path,
    *,
    job_id: int,
    product_stem: str,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: object | None = None,
    wait_timeout_sec: float = 600.0,
    poll_interval_sec: float = 0.05,
) -> ConvertResult:
    """阶段 B 流式转换：按连续前缀增量重建标准 NSP；产物口径与 `convert_nsz_to_nsp` 一致。

    - 先写 `.part`（前缀在前、条目 body 顺序追加），全部条目重建且 NCA 哈希校验通过后原子改名；
    - 任意失败删除 `.part`，保留源 NSZ，不产生半成品 NSP；
    - `product_stem` 为产物文件名主干（通常为源 NSZ 文件名去掉扩展名）；
    - 源未完整到达时 `source_sha256` 留空，由流水线在下载收尾后回填。
    """
    started = time.monotonic()
    reader = _PrefixReader(
        provider,
        wait_timeout_sec=wait_timeout_sec,
        poll_sec=poll_interval_sec,
        cancel_event=cancel_event,
    )

    entries, data_off = parse_pfs0(reader)
    if not entries:
        raise ConvertError(500, "TSB_CONVERT_DECOMPRESS_ERROR", "NSZ 容器内没有条目")
    plans = _build_plans(reader, entries, data_off)

    # NCZBLOCK 块表需按块偏移随机读，前缀顺序流不支持：显式回退整包转换（阶段 A 覆盖）。
    for plan in plans:
        if plan["kind"] == "ncz" and plan["use_block"]:
            raise ConvertError(
                400,
                TSB_CONVERT_STREAM_FALLBACK,
                "NCZBLOCK 块表 NCZ 不支持流式转换，回退整包转换",
            )

    convert_total = sum(int(plan["size"]) for plan in plans)

    check_dir = product_dir
    while not check_dir.exists() and check_dir.parent != check_dir:
        check_dir = check_dir.parent
    free_bytes = shutil.disk_usage(check_dir).free
    if free_bytes < convert_total * 1.1:
        raise ConvertError(
            507, "TSB_CONVERT_INSUFFICIENT_SPACE", "暂存目录空间不足，无法写入转换产物"
        )

    product_dir.mkdir(parents=True, exist_ok=True)
    product_path = product_dir / f"{product_stem}.nsp"
    part_path = product_path.with_suffix(product_path.suffix + ".part")

    nca_hashes: dict[str, str] = {}
    progress_written = 0
    writer: _HashingWriter | None = None
    try:
        prefix = _container_prefix(plans)
        with part_path.open("wb") as out:
            writer = _HashingWriter(out)
            writer.write(prefix)

            for plan in plans:
                entry: PfsEntry = plan["entry"]
                if plan["kind"] == "ncz":
                    reader.seek(int(plan["stream_off"]))
                    ncz_reader = _make_ncz_reader(reader, plan)
                    digest = _decompress_ncz_body(
                        ncz_reader,
                        writer,
                        plan,
                        convert_total=convert_total,
                        progress_base=progress_written,
                        progress_cb=progress_cb,
                    )
                    expected_hash = plan["expected_hash"]
                    if expected_hash is not None and digest[:32] != expected_hash:
                        raise ConvertError(
                            409,
                            "TSB_CONVERT_NCZ_HASH_MISMATCH",
                            "重建 NCA SHA-256 与文件名前缀不符，产物不予采用",
                        )
                    nca_hashes[Path(entry.name).stem + ".nca"] = digest
                    progress_written += int(plan["size"])
                else:
                    reader.seek(data_off + entry.offset)
                    remaining = entry.size
                    while remaining > 0:
                        chunk = reader.read(min(CHUNK_SIZE, remaining))
                        if not chunk:
                            raise ConvertError(
                                500, "TSB_CONVERT_DECOMPRESS_ERROR", "直通条目读取截断"
                            )
                        writer.write(chunk)
                        remaining -= len(chunk)
                        progress_written += len(chunk)
                        if progress_cb is not None:
                            progress_cb(progress_written, convert_total)

        product_sha256 = writer.digest.hexdigest()
        part_path.replace(product_path)
        product_size = product_path.stat().st_size
    except Exception:
        if part_path.exists():
            part_path.unlink()
        raise

    source_sha256 = ""
    if provider.is_complete():
        # 分块回读源文件算摘要，不把整包 NSZ 一次读入内存。
        source_digest = hashlib.sha256()
        remaining = provider.available_bytes()
        off = 0
        while remaining > 0:
            chunk = provider.read_at(off, min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            source_digest.update(chunk)
            off += len(chunk)
            remaining -= len(chunk)
        source_sha256 = source_digest.hexdigest()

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
