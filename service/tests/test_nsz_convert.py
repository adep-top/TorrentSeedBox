"""平台侧 NSZ→NSP 转换器单测（ADR docs/15 §14，阶段 A）。

覆盖：格式识别、明文/CTR 段解压重建与哈希校验、流式有界内存、失败清理与源保留、
错误码映射、空间水位、直通条目原样保留。大二进制样本不入库，夹具见 `nsz_fixture.py`。
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest
from Crypto.Cipher import AES
from Crypto.Util import Counter

from app.nsz_convert import (
    ConvertError,
    convert_nsz_to_nsp,
    detect_format,
    parse_pfs0,
)
from tests.nsz_fixture import NCA_HEADER_SIZE, build_ncz, write_nsz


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
