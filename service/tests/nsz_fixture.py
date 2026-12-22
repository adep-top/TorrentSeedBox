"""合成 NSZ/NCZ 测试夹具：不把大二进制样本入库，用最小构造覆盖转换器口径。

NCZ 布局（见 docs/15 §14.2.2）：0x4000 保留头 + `NCZSECTN` 段表 + 可选 `NCZBLOCK` + zstd 流。
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from zstandard import ZstdCompressor

NCA_HEADER_SIZE = 0x4000


def _pfs0(entries: list[tuple[str, bytes]]) -> bytes:
    strtab = bytearray()
    offsets: list[int] = []
    for name, _ in entries:
        offsets.append(len(strtab))
        strtab += name.encode("utf-8") + b"\x00"
    header = struct.pack("<4sIII", b"PFS0", len(entries), len(strtab), 0)
    table = bytearray()
    cursor = 0
    for index, (_name, data) in enumerate(entries):
        # 条目记录 24B：offset:u64, size:u64, nameOffset:u32, reserved:u32（对齐 switchbrew PFS0）。
        table += struct.pack("<QQII", cursor, len(data), offsets[index], 0)
        cursor += len(data)
    body = b"".join(data for _name, data in entries)
    return header + table + strtab + body


def build_ncz(
    plaintext: bytes,
    *,
    crypto_type: int = 1,
    key: bytes | None = None,
    counter: bytes | None = None,
    header: bytes | None = None,
) -> tuple[bytes, str]:
    """构造单个 NCZ 字节流；返回 (NCZ 字节, 预期 NCA 文件名前缀 32 hex)。

    `crypto_type=1` 明文直通；`crypto_type=3/4` 按 AES-CTR 重加密（段偏移 0x4000 起）。
    """
    from Crypto.Cipher import AES
    from Crypto.Util import Counter

    header = header or bytes(NCA_HEADER_SIZE)
    key = key or bytes(16)
    counter = counter or bytes(16)
    offset = NCA_HEADER_SIZE

    if crypto_type in (3, 4):
        ctr = Counter.new(64, prefix=counter[0:8], initial_value=offset >> 4)
        cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
        section = cipher.encrypt(plaintext)
    else:
        section = plaintext

    compressed = ZstdCompressor().compress(plaintext)
    out = bytearray(header)
    out += b"NCZSECTN"
    out += struct.pack("<Q", 1)
    out += struct.pack("<QQQQ", offset, len(plaintext), crypto_type, 0)
    out += key
    out += counter
    out += compressed

    expected_nca = header + section
    expected_hash = hashlib.sha256(expected_nca).hexdigest()[:32]
    return bytes(out), expected_hash


def build_nsz(
    plaintext: bytes,
    *,
    crypto_type: int = 1,
    tik_body: bytes = b"tik-body",
    key: bytes | None = None,
    counter: bytes | None = None,
) -> tuple[bytes, str]:
    """构造一个含直通 `.tik` 与一个 NCZ 条目的 NSZ 容器。返回 (NSZ 字节, NCZ 预期 NCA 哈希前缀)。"""
    ncz, expected_hash = build_ncz(
        plaintext, crypto_type=crypto_type, key=key, counter=counter
    )
    entries = [(f"{expected_hash}.ncz", ncz), ("demo.tik", tik_body)]
    return _pfs0(entries), expected_hash


def write_nsz(path: Path, plaintext: bytes, **kwargs: object) -> str:
    data, expected_hash = build_nsz(plaintext, **kwargs)  # type: ignore[arg-type]
    path.write_bytes(data)
    return expected_hash


def build_ncz_block(
    plaintext: bytes,
    *,
    crypto_type: int = 1,
    key: bytes | None = None,
    counter: bytes | None = None,
    header: bytes | None = None,
    exponent: int = 14,
) -> tuple[bytes, str, dict[str, int]]:
    """构造带 `NCZBLOCK` 块表的单个 NCZ 字节流（D28 夹具）。

    按 2**exponent 切块：可压缩块存 zstd 压缩流（压缩后 < 原块），
    不可压缩块按原样存（compressed_size == decompressed_size），覆盖
    `_BlockDecompressorReader` 的压缩/原样两条分支。

    返回 `(NCZ 字节, 预期 NCA 文件名前缀 32 hex, 块统计)`。
    """
    from Crypto.Cipher import AES
    from Crypto.Util import Counter

    header = header or bytes(NCA_HEADER_SIZE)
    key = key or bytes(16)
    counter = counter or bytes(16)
    offset = NCA_HEADER_SIZE
    if crypto_type in (3, 4):
        ctr = Counter.new(64, prefix=counter[0:8], initial_value=offset >> 4)
        cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
        section = cipher.encrypt(plaintext)
    else:
        section = plaintext

    block_size = 1 << exponent
    compressed_sizes: list[int] = []
    blocks: list[bytes] = []
    compressed_blocks = 0
    raw_blocks = 0
    for start in range(0, len(plaintext), block_size):
        chunk = plaintext[start : start + block_size]
        compressed = ZstdCompressor().compress(chunk)
        if len(compressed) < len(chunk):
            blocks.append(compressed)
            compressed_sizes.append(len(compressed))
            compressed_blocks += 1
        else:
            # 不可压缩块按原样存储：compressed_size == decompressed_size，读取端走原样分支。
            blocks.append(chunk)
            compressed_sizes.append(len(chunk))
            raw_blocks += 1

    out = bytearray(header)
    out += b"NCZSECTN"
    out += struct.pack("<Q", 1)
    out += struct.pack("<QQQQ", offset, len(plaintext), crypto_type, 0)
    out += key
    out += counter
    out += b"NCZBLOCK"
    out += bytes([1, 0, 0, exponent])
    out += struct.pack("<I", len(blocks))
    out += struct.pack("<Q", len(plaintext))
    out += b"".join(struct.pack("<I", size) for size in compressed_sizes)
    out += b"".join(blocks)

    expected_nca = header + section
    expected_hash = hashlib.sha256(expected_nca).hexdigest()[:32]
    return bytes(out), expected_hash, {
        "blocks": len(blocks),
        "compressed": compressed_blocks,
        "raw": raw_blocks,
    }


def build_nsz_block(
    plaintext: bytes,
    *,
    crypto_type: int = 1,
    tik_body: bytes = b"tik-body",
    key: bytes | None = None,
    counter: bytes | None = None,
    exponent: int = 14,
) -> tuple[bytes, str, dict[str, int]]:
    """构造带 `NCZBLOCK` 块表条目的 NSZ 容器（D28 夹具）。"""
    ncz, expected_hash, stats = build_ncz_block(
        plaintext,
        crypto_type=crypto_type,
        key=key,
        counter=counter,
        exponent=exponent,
    )
    entries = [(f"{expected_hash}.ncz", ncz), ("demo.tik", tik_body)]
    return _pfs0(entries), expected_hash, stats
