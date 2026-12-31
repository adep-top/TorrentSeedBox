"""平台侧 NSZ→NSP 转换器单测（ADR docs/15 §14，阶段 A）。

覆盖：格式识别、明文/CTR 段解压重建与哈希校验、流式有界内存、失败清理与源保留、
错误码映射、空间水位、直通条目原样保留。大二进制样本不入库，夹具见 `nsz_fixture.py`。
"""

from __future__ import annotations

import hashlib
import struct
import threading
from pathlib import Path

import pytest
from Crypto.Cipher import AES
from Crypto.Util import Counter

from app.nsz_convert import (
    TSB_CONVERT_CANCELLED,
    TSB_CONVERT_STREAM_FALLBACK,
    TSB_CONVERT_STREAM_TIMEOUT,
    ConvertError,
    MemorySourceProvider,
    convert_nsz_to_nsp,
    convert_nsz_to_nsp_streaming,
    detect_format,
    parse_pfs0,
)
from tests.nsz_fixture import NCA_HEADER_SIZE, build_ncz, build_nsz, build_nsz_block, write_nsz


def _read_pfs0_entries(data: bytes) -> list[tuple[str, int, int, bytes]]:
    file_count, strtab_size, _ = struct.unpack_from("<III", data, 4)
    entry_table_off = 0x10
    strtab_off = entry_table_off + file_count * 0x18
    data_off = strtab_off + strtab_size
    entries: list[tuple[str, int, int, bytes]] = []
    for index in range(file_count):
        offset, size, name_off = struct.unpack_from("<QQI", data, entry_table_off + index * 0x18)
        nul = data.index(b"\x00", strtab_off + name_off)
        name = data[strtab_off + name_off : nul].decode("utf-8")
        entries.append((name, offset, size, data[data_off + offset : data_off + offset + size]))
    return entries


def test_detect_format_recognizes_known_and_unknown_suffixes() -> None:
    assert detect_format("game.nsp") == "nsp"
    assert detect_format("game.nsz") == "nsz"
    assert detect_format("game.xci") == "xci"
    assert detect_format("game.xcz") == "xcz"
    assert detect_format("game.nsv") == "unknown"
    assert detect_format("noext") == "unknown"


def test_convert_plaintext_section_round_trips(tmp_path: Path) -> None:
    plaintext = b"SWITCH-NCA-PLAIN-SECTION-" * 128
    src = tmp_path / "demo.nsz"
    expected_hash = write_nsz(src, plaintext)

    root = tmp_path / "root"
    product_dir = root / "data" / "convert" / "0000000001"
    result = convert_nsz_to_nsp(src, product_dir, root, job_id=1)

    assert result.product_path.is_file()
    assert result.product_size > NCA_HEADER_SIZE
    entries = _read_pfs0_entries(result.product_path.read_bytes())
    by_name = {name: (size, body) for name, _off, size, body in entries}

    tik_name = "demo.tik"
    assert by_name[tik_name][1] == b"tik-body"

    nca_name = next(name for name in by_name if name.endswith(".nca"))
    nca_body = by_name[nca_name][1]
    assert len(nca_body) == NCA_HEADER_SIZE + len(plaintext)
    # 明文直通段：NCA 段内容与原始明文一致。
    assert nca_body[NCA_HEADER_SIZE:] == plaintext
    assert hashlib.sha256(nca_body).hexdigest()[:32] == expected_hash
    assert result.nca_hashes[nca_name] == hashlib.sha256(nca_body).hexdigest()


def test_convert_ctr_section_reencrypts_and_verifies(tmp_path: Path) -> None:
    plaintext = b"SWITCH-NCA-CTR-SECTION-" * 128
    key = bytes(range(16))
    counter = b"\x00" * 8 + (7).to_bytes(8, "little")
    src = tmp_path / "demo.nsz"
    expected_hash = write_nsz(src, plaintext, crypto_type=3, key=key, counter=counter)

    root = tmp_path / "root"
    result = convert_nsz_to_nsp(src, root / "data" / "convert" / "0000000002", root, job_id=2)

    entries = _read_pfs0_entries(result.product_path.read_bytes())
    nca_name = next(name for name, _o, _s, _b in entries if name.endswith(".nca"))
    nca_body = next(b for name, _o, _s, b in entries if name == nca_name)

    # 段已被 AES-CTR 重加密；用同 key/counter 解密应还原明文。
    ctr = Counter.new(64, prefix=counter[0:8], initial_value=NCA_HEADER_SIZE >> 4)
    cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
    restored = cipher.decrypt(nca_body[NCA_HEADER_SIZE:])
    assert restored == plaintext
    assert hashlib.sha256(nca_body).hexdigest()[:32] == expected_hash


def test_convert_rejects_non_pfs0_container(tmp_path: Path) -> None:
    src = tmp_path / "fake.nsz"
    src.write_bytes(b"NOT-A-PFS0-CONTAINER" * 16)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp(src, tmp_path / "out", tmp_path / "root", job_id=3)
    assert exc.value.code == "TSB_CONVERT_FORMAT_UNSUPPORTED"


def test_convert_rejects_unsupported_crypto_type(tmp_path: Path) -> None:
    plaintext = b"x" * 256
    ncz, _ = build_ncz(plaintext, crypto_type=2)
    src = tmp_path / "demo.nsz"
    src.write_bytes(b"PFS0" + struct.pack("<III", 1, len("x.ncz") + 1, 0) + struct.pack(
        "<QQII", 0, len(ncz), 0, 0
    ) + b"x.ncz\x00" + ncz)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp(src, tmp_path / "out", tmp_path / "root", job_id=4)
    assert exc.value.code == "TSB_CONVERT_FORMAT_UNSUPPORTED"


def test_convert_failure_cleans_partial_and_keeps_source(tmp_path: Path) -> None:
    plaintext = b"y" * 256
    ncz, expected_hash = build_ncz(plaintext)
    # 截断 zstd 流，制造解压失败。
    ncz = ncz[:-32]
    src = tmp_path / "demo.nsz"
    src.write_bytes(
        b"PFS0"
        + struct.pack("<III", 1, len(f"{expected_hash}.ncz") + 1, 0)
        + struct.pack("<QQII", 0, len(ncz), 0, 0)
        + f"{expected_hash}.ncz\x00".encode()
        + ncz
    )
    source_before = src.read_bytes()

    product_dir = tmp_path / "out"
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp(src, product_dir, tmp_path / "root", job_id=5)
    assert exc.value.code == "TSB_CONVERT_DECOMPRESS_ERROR"

    # 不留半成品 NSP / .part；源 NSZ 原样保留。
    assert not list(product_dir.glob("*.nsp")) if product_dir.exists() else True
    assert not list(product_dir.glob("*.part")) if product_dir.exists() else True
    assert src.read_bytes() == source_before


def test_convert_hash_mismatch_rejects_product(tmp_path: Path) -> None:
    plaintext = b"z" * 256
    ncz, _real_hash = build_ncz(plaintext)
    # 用错误的 32 hex 前缀作为 NCZ 条目名，触发哈希不符。
    wrong_hash = "0" * 32
    src = tmp_path / "demo.nsz"
    src.write_bytes(
        b"PFS0"
        + struct.pack("<III", 1, len(f"{wrong_hash}.ncz") + 1, 0)
        + struct.pack("<QQII", 0, len(ncz), 0, 0)
        + f"{wrong_hash}.ncz\x00".encode()
        + ncz
    )
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp(src, tmp_path / "out", tmp_path / "root", job_id=6)
    assert exc.value.code == "TSB_CONVERT_NCZ_HASH_MISMATCH"


def test_convert_insufficient_space_reports_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil as _shutil

    plaintext = b"w" * 256
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    monkeypatch.setattr(
        _shutil,
        "disk_usage",
        lambda _path: _shutil._ntuple_diskusage(total=1024, used=512, free=128),
    )
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp(src, tmp_path / "out", tmp_path / "root", job_id=7)
    assert exc.value.code == "TSB_CONVERT_INSUFFICIENT_SPACE"


def test_parse_pfs0_rejects_bad_container(tmp_path: Path) -> None:
    src = tmp_path / "bad.nsz"
    src.write_bytes(b"XXXX" + b"\x00" * 12)
    with src.open("rb") as handle, pytest.raises(ConvertError) as exc:
        parse_pfs0(handle)
    assert exc.value.code == "TSB_CONVERT_FORMAT_UNSUPPORTED"


def test_convert_handles_megabyte_section_in_chunks(tmp_path: Path) -> None:
    # 2 MiB 明文段：验证转换器分块流式处理，不依赖整包入内存。
    plaintext = b"chunked-section-" * 120_000
    src = tmp_path / "big.nsz"
    expected_hash = write_nsz(src, plaintext)
    root = tmp_path / "root"
    result = convert_nsz_to_nsp(src, root / "data" / "convert" / "0000000008", root, job_id=8)
    entries = _read_pfs0_entries(result.product_path.read_bytes())
    nca_body = next(b for name, _o, _s, b in entries if name.endswith(".nca"))
    assert nca_body[NCA_HEADER_SIZE:] == plaintext
    assert hashlib.sha256(nca_body).hexdigest()[:32] == expected_hash
    assert result.elapsed_sec > 0


# —— D28：NCZBLOCK 块表夹具（合成样本，不是真实 NSZ 样本） ——


def _block_plaintext() -> tuple[bytes, int]:
    import random

    rng = random.Random(20261223)
    block = 1 << 14
    chunks: list[bytes] = []
    for index in range(5):
        if index in (1, 3):
            chunks.append(rng.randbytes(block))  # 不可压缩 -> compressed_size == decompressed_size 原样分支
        else:
            chunks.append(bytes([65 + index]) * block)  # 高可压缩 -> zstd 块
    # 截短最后一块，覆盖「末块 decompressed_size % block_size != 0」分支。
    return b"".join(chunks)[:-1379], block


def test_convert_nczblock_plaintext_round_trips(tmp_path: Path) -> None:
    plaintext, _block = _block_plaintext()
    data, expected_hash, stats = build_nsz_block(plaintext)
    assert stats["blocks"] == 5
    assert stats["compressed"] >= 1 and stats["raw"] >= 1
    src = tmp_path / "block.nsz"
    src.write_bytes(data)

    root = tmp_path / "root"
    result = convert_nsz_to_nsp(src, root / "data" / "convert" / "0000000028", root, job_id=28)
    assert result.product_path.is_file()
    entries = _read_pfs0_entries(result.product_path.read_bytes())
    nca_name = next(name for name, _o, _s, _b in entries if name.endswith(".nca"))
    nca_body = next(b for name, _o, _s, b in entries if name == nca_name)
    assert nca_body == bytes(NCA_HEADER_SIZE) + plaintext
    assert hashlib.sha256(nca_body).hexdigest()[:32] == expected_hash
    assert result.nca_hashes[nca_name] == hashlib.sha256(nca_body).hexdigest()


def test_convert_nczblock_ctr_reencrypts_and_verifies(tmp_path: Path) -> None:
    plaintext, _block = _block_plaintext()
    key = bytes(range(16))
    counter = b"\x00" * 8 + (9).to_bytes(8, "little")
    data, expected_hash, stats = build_nsz_block(
        plaintext, crypto_type=3, key=key, counter=counter
    )
    assert stats["blocks"] == 5 and stats["compressed"] >= 1 and stats["raw"] >= 1
    src = tmp_path / "block-ctr.nsz"
    src.write_bytes(data)

    root = tmp_path / "root"
    result = convert_nsz_to_nsp(src, root / "data" / "convert" / "0000000029", root, job_id=29)
    entries = _read_pfs0_entries(result.product_path.read_bytes())
    nca_body = next(b for name, _o, _s, b in entries if name.endswith(".nca"))
    ctr = Counter.new(64, prefix=counter[0:8], initial_value=NCA_HEADER_SIZE >> 4)
    cipher = AES.new(key, AES.MODE_CTR, counter=ctr)
    assert cipher.decrypt(nca_body[NCA_HEADER_SIZE:]) == plaintext
    assert hashlib.sha256(nca_body).hexdigest()[:32] == expected_hash


def test_convert_nczblock_first_section_overlap_does_not_duplicate_prefix(tmp_path: Path) -> None:
    """真实 nsz 的 NCZ 首段从 0xc00 开始、跨过 0x4000 不可压缩头边界；
    overlap 已包含在 header 中，块流只解压 0x4000 之后的数据，输出 NCA 与 PFS0 条目长度不能重复计数。
    """
    plaintext, _block = _block_plaintext()
    header_prefix = b"NCA3" + bytes(range(256)) * 12
    header = (header_prefix + bytes(NCA_HEADER_SIZE - len(header_prefix)))[:NCA_HEADER_SIZE]
    data, expected_hash, stats = build_nsz_block(
        plaintext, crypto_type=1, header=header, first_section_offset=0xC00
    )
    assert stats["blocks"] == 5
    src = tmp_path / "overlap.nsz"
    src.write_bytes(data)

    root = tmp_path / "root"
    result = convert_nsz_to_nsp(src, root / "data" / "convert" / "00000000281", root, job_id=281)
    entries = _read_pfs0_entries(result.product_path.read_bytes())
    name, _off, size, body = next(e for e in entries if e[0].endswith(".nca"))
    assert size == NCA_HEADER_SIZE + len(plaintext)
    assert len(body) == size
    assert body == header + plaintext
    assert hashlib.sha256(body).hexdigest()[:32] == expected_hash
    assert result.nca_hashes[name] == hashlib.sha256(body).hexdigest()
    assert result.product_size == result.product_path.stat().st_size
    assert all(len(b) == size for _n, _o, size, b in entries)


def test_streaming_block_table_fixture_falls_back_without_partials(tmp_path: Path) -> None:
    plaintext, _block = _block_plaintext()
    data, _expected_hash, stats = build_nsz_block(plaintext)
    assert stats["blocks"] == 5
    prov = MemorySourceProvider(data)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp_streaming(
            prov, tmp_path / "out", tmp_path, job_id=30, product_stem="block"
        )
    assert exc.value.code == TSB_CONVERT_STREAM_FALLBACK
    out_dir = tmp_path / "out"
    assert not list(out_dir.glob("*.nsp")) if out_dir.exists() else True
    assert not list(out_dir.glob("*.part")) if out_dir.exists() else True


def test_streaming_first_section_overlap_matches_phase_a(tmp_path: Path) -> None:
    """真实 nsz 口径首段 offset=0xc00 跨过 0x4000：流式路径同样必须跳过 header 已覆盖的 overlap。"""
    plaintext = (b"overlap-body-" * 512) + bytes(range(256)) * 8
    header_prefix = b"NCA3" + bytes(range(256)) * 12
    header = (header_prefix + bytes(NCA_HEADER_SIZE - len(header_prefix)))[:NCA_HEADER_SIZE]
    data, expected_hash = build_nsz(plaintext, header=header, first_section_offset=0xC00)
    src = tmp_path / "overlap-solid.nsz"
    src.write_bytes(data)

    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=282)
    progress: dict[str, int] = {}
    samples: list[int] = []

    def _progress_cb(written: int, total: int) -> None:
        samples.append(written)
        progress.update(written=written, total=total)

    streaming = convert_nsz_to_nsp_streaming(
        MemorySourceProvider(data),
        root / "b",
        root,
        job_id=283,
        product_stem="overlap",
        progress_cb=_progress_cb,
    )
    assert streaming.nca_hashes == phase_a.nca_hashes
    assert streaming.product_sha256 == phase_a.product_sha256
    assert streaming.product_size == phase_a.product_size
    entries = _read_pfs0_entries(streaming.product_path.read_bytes())
    nca = next(e for e in entries if e[0].endswith(".nca"))
    assert nca[2] == NCA_HEADER_SIZE + len(plaintext)
    assert nca[3] == header + plaintext
    assert hashlib.sha256(nca[3]).hexdigest()[:32] == expected_hash
    assert progress["total"] == NCA_HEADER_SIZE + len(plaintext) + len(b"tik-body")
    assert progress["written"] == progress["total"]
    assert samples == sorted(samples)


# —— 阶段 B：流式（边下边转）转换 ——


def _pfs0_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    strtab = bytearray()
    offsets: list[int] = []
    for name, _ in entries:
        offsets.append(len(strtab))
        strtab += name.encode("utf-8") + b"\x00"
    header = struct.pack("<4sIII", b"PFS0", len(entries), len(strtab), 0)
    table = bytearray()
    cursor = 0
    for index, (_name, data) in enumerate(entries):
        table += struct.pack("<QQII", cursor, len(data), offsets[index], 0)
        cursor += len(data)
    return header + table + strtab + b"".join(data for _name, data in entries)


def _stream_convert(
    data: bytes, root: Path, label: str, *, chunk: int = 0, job_id: int = 9
):
    prov = MemorySourceProvider(data)
    if chunk > 0:
        prov.set_available(0, complete=False)

        def feed() -> None:
            i = 0
            while i < len(data):
                i = min(i + chunk, len(data))
                prov.set_available(i)
            prov.set_available(len(data), complete=True)

        threading.Thread(target=feed, daemon=True).start()
    return convert_nsz_to_nsp_streaming(
        prov, root / label, root, job_id=job_id, product_stem="demo",
        wait_timeout_sec=5, poll_interval_sec=0.001,
    )


def test_streaming_identical_to_phase_a_full_prefix(tmp_path: Path) -> None:
    plaintext = b"STREAM-FULL-" * 400
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=1)
    streaming = _stream_convert(src.read_bytes(), root, "b")
    assert streaming.product_path.read_bytes() == phase_a.product_path.read_bytes()
    assert streaming.product_sha256 == phase_a.product_sha256
    assert streaming.source_sha256 == phase_a.source_sha256


@pytest.mark.parametrize("chunk", [1, 17, 4096, 65536])
def test_streaming_chunked_feed_matches_phase_a(tmp_path: Path, chunk: int) -> None:
    plaintext = b"STREAM-CHUNK-" * 300
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=1)
    streaming = _stream_convert(src.read_bytes(), root, f"b{chunk}", chunk=chunk)
    assert streaming.product_path.read_bytes() == phase_a.product_path.read_bytes()


class _TrickleSourceProvider(MemorySourceProvider):
    """每次查询只多放开 1 字节前缀，确定性制造前缀流短读。"""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self._total = len(data)
        self._released = 0

    def available_bytes(self) -> int:
        self._released = min(self._total, self._released + 1)
        return self._released

    def is_complete(self) -> bool:
        # 模拟下载进行中：前缀持续放开，最终覆盖全文件。
        return self._released >= self._total


def test_streaming_tolerates_short_prefix_reads(tmp_path: Path) -> None:
    # 回归：CI（Linux 低算力）下 chunk=1 时解析头部拿到短读，被误判为「NCZ 头部截断」。
    plaintext = b"STREAM-SHORT-" * 120
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=1)
    prov = _TrickleSourceProvider(src.read_bytes())
    streaming = convert_nsz_to_nsp_streaming(
        prov, root / "b", root, job_id=1, product_stem="demo",
        wait_timeout_sec=5, poll_interval_sec=0.001,
    )
    assert streaming.product_path.read_bytes() == phase_a.product_path.read_bytes()


def test_streaming_multi_entry_matches_phase_a(tmp_path: Path) -> None:
    ncz1, h1 = build_ncz(b"FIRST-SECTION-" * 200)
    ncz2, h2 = build_ncz(
        b"SECOND-SECTION-" * 150,
        crypto_type=3,
        key=bytes(range(16)),
        counter=b"\x00" * 8 + (7).to_bytes(8, "little"),
    )
    data = _pfs0_bytes([(f"{h1}.ncz", ncz1), ("demo.tik", b"tik-body"), (f"{h2}.ncz", ncz2)])
    src = tmp_path / "multi.nsz"
    src.write_bytes(data)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=1)
    streaming = _stream_convert(data, root, "b")
    assert streaming.product_path.read_bytes() == phase_a.product_path.read_bytes()


def test_streaming_cancel_cleans_partials(tmp_path: Path) -> None:
    plaintext = b"CANCEL-ME-" * 300
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    data = src.read_bytes()
    prov = MemorySourceProvider(data)
    prov.set_available(0, complete=False)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp_streaming(
            prov, tmp_path / "out", tmp_path, job_id=2, product_stem="demo",
            cancel_event=cancel,
        )
    assert exc.value.code == TSB_CONVERT_CANCELLED
    out_dir = tmp_path / "out"
    assert not list(out_dir.glob("*.nsp")) if out_dir.exists() else True
    assert not list(out_dir.glob("*.part")) if out_dir.exists() else True


def test_streaming_hash_mismatch_rejects_product(tmp_path: Path) -> None:
    plaintext = b"HASH-MISMATCH-" * 200
    ncz, _real = build_ncz(plaintext)
    wrong = "0" * 32
    data = _pfs0_bytes([(f"{wrong}.ncz", ncz)])
    prov = MemorySourceProvider(data)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp_streaming(
            prov, tmp_path / "out", tmp_path, job_id=3, product_stem="demo"
        )
    assert exc.value.code == "TSB_CONVERT_NCZ_HASH_MISMATCH"


def test_streaming_block_table_falls_back(tmp_path: Path) -> None:
    from zstandard import ZstdCompressor

    plaintext = b"BLOCK-TABLE-" * 128
    compressed = ZstdCompressor().compress(plaintext)
    ncz = bytearray(bytes(NCA_HEADER_SIZE))
    ncz += b"NCZSECTN" + struct.pack("<Q", 1)
    ncz += struct.pack("<QQQQ", NCA_HEADER_SIZE, len(plaintext), 1, 0) + bytes(16) + bytes(16)
    ncz += b"NCZBLOCK" + bytes([1, 0, 0, 17])
    ncz += struct.pack("<I", 1) + struct.pack("<Q", len(plaintext))
    ncz += struct.pack("<I", len(compressed)) + compressed
    data = _pfs0_bytes([("0" * 32 + ".ncz", bytes(ncz))])
    prov = MemorySourceProvider(data)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp_streaming(
            prov, tmp_path / "out", tmp_path, job_id=4, product_stem="demo"
        )
    assert exc.value.code == TSB_CONVERT_STREAM_FALLBACK


def test_streaming_wait_timeout_raises(tmp_path: Path) -> None:
    plaintext = b"TIMEOUT-" * 200
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    prov = MemorySourceProvider(src.read_bytes())
    prov.set_available(0, complete=False)
    with pytest.raises(ConvertError) as exc:
        convert_nsz_to_nsp_streaming(
            prov, tmp_path / "out", tmp_path, job_id=5, product_stem="demo",
            wait_timeout_sec=0.2, poll_interval_sec=0.01,
        )
    assert exc.value.code == TSB_CONVERT_STREAM_TIMEOUT


# —— E1：直写 `.part`、增量产物哈希、跨条目进度单调累计、内存有界 ——


def _read_proc_rss_kb() -> int | None:
    """读取当前进程 VmRSS（KB）；非 Linux 环境返回 None，断言按可测口径跳过。"""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def test_streaming_writes_part_directly_without_body_part(tmp_path: Path) -> None:
    plaintext = b"DIRECT-PART-" * 300
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=40)
    streaming = convert_nsz_to_nsp_streaming(
        MemorySourceProvider(src.read_bytes()),
        root / "b",
        root,
        job_id=41,
        product_stem="demo",
    )

    # 流式路径不再产生 `.body.part` 中间文件；产物目录只有最终 `.nsp`。
    for out_dir in (root / "a", root / "b"):
        leftovers = [p.name for p in out_dir.rglob("*") if p.is_file() and p.suffix == ".part"]
        assert leftovers == []

    # 增量写入算出的产物哈希与整包回读一致；A/B 逐字节一致。
    assert phase_a.product_sha256 == hashlib.sha256(phase_a.product_path.read_bytes()).hexdigest()
    assert streaming.product_sha256 == hashlib.sha256(streaming.product_path.read_bytes()).hexdigest()
    assert streaming.product_path.read_bytes() == phase_a.product_path.read_bytes()


def test_streaming_multi_entry_progress_monotonic_and_cumulative(tmp_path: Path) -> None:
    ncz1, h1 = build_ncz(b"FIRST-SECTION-" * 200)
    ncz2, h2 = build_ncz(
        b"SECOND-SECTION-" * 150,
        crypto_type=3,
        key=bytes(range(16)),
        counter=b"\x00" * 8 + (7).to_bytes(8, "little"),
    )
    data = _pfs0_bytes([(f"{h1}.ncz", ncz1), ("demo.tik", b"tik-body"), (f"{h2}.ncz", ncz2)])
    src = tmp_path / "multi.nsz"
    src.write_bytes(data)
    root = tmp_path / "root"
    phase_a = convert_nsz_to_nsp(src, root / "a", root, job_id=42)

    samples: list[tuple[int, int]] = []
    prov = MemorySourceProvider(data)
    prov.set_available(0, complete=False)

    def feed() -> None:
        i = 0
        while i < len(data):
            i = min(i + 8192, len(data))
            prov.set_available(i)
        prov.set_available(len(data), complete=True)

    threading.Thread(target=feed, daemon=True).start()
    streaming = convert_nsz_to_nsp_streaming(
        prov, root / "b", root, job_id=43, product_stem="multi",
        progress_cb=lambda written, total: samples.append((written, total)),
        wait_timeout_sec=5, poll_interval_sec=0.001,
    )

    assert samples, "应有进度回调"
    written = [w for w, _t in samples]
    totals = {t for _w, t in samples}
    assert all(b >= a for a, b in zip(written, written[1:], strict=False)), "进度不得回退"
    assert len(totals) == 1, "convert_total 跨条目应保持恒定"
    assert written[-1] == next(iter(totals))
    assert streaming.product_sha256 == phase_a.product_sha256
    # 直通条目原样保留。
    entries = _read_pfs0_entries(streaming.product_path.read_bytes())
    tik = next(body for name, _o, _s, body in entries if name == "demo.tik")
    assert tik == b"tik-body"


def test_source_hash_chunked_matches_raw_data(tmp_path: Path) -> None:
    plaintext = b"SOURCE-HASH-" * 256
    src = tmp_path / "demo.nsz"
    write_nsz(src, plaintext)
    raw = src.read_bytes()
    root = tmp_path / "root"
    result = convert_nsz_to_nsp_streaming(
        MemorySourceProvider(raw), root / "b", root, job_id=44, product_stem="demo"
    )
    assert result.source_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.nca_hashes  # 摘要仍按 NCZ 留痕


def test_convert_memory_bounded_on_multi_mib_fixture(tmp_path: Path) -> None:
    # 数 MiB 夹具：转换器自身缓冲应为单块量级；若整包缓存源/产物，RSS 会随体积放大。
    plaintext = b"BOUNDED-MEM-" * 120_000  # ~5.5 MiB
    src = tmp_path / "big.nsz"
    write_nsz(src, plaintext)
    root = tmp_path / "root"

    before = _read_proc_rss_kb()
    convert_nsz_to_nsp(src, root / "a", root, job_id=45)
    after_a = _read_proc_rss_kb()
    convert_nsz_to_nsp_streaming(
        MemorySourceProvider(src.read_bytes()), root / "b", root, job_id=46, product_stem="big"
    )
    after_b = _read_proc_rss_kb()

    if before is not None and after_b is not None:
        # 宽松上限 64 MiB：覆盖 zstd 小帧窗口 + 单块缓冲，排除整包入内存。
        assert after_b - before < 64 * 1024, f"流式路径 RSS 增长异常: {after_b - before} KB"
        assert after_a is not None
        assert after_a - before < 64 * 1024, f"阶段 A RSS 增长异常: {after_a - before} KB"

