#!/usr/bin/env python3
"""打包 service/ 构建上下文 tar（供 Hub build API 使用）。

- Hub/Agent 的 tar 解包器只接受未压缩 tar，且不接受 PAX / base-256 扩展头：
  使用 Python tarfile `GNU_FORMAT`、未压缩、uid/gid 归零、mtime 固定。
- 排除本地环境与测试残留（.venv、node_modules、dist、.pytest-tmp 等）；
- 若 `device-agent/dist/` 存在，把设备端部署文件打进 `device-assets/`，
  使镜像 `/app/device-assets` 自带 sysmodule / bridge / 安装脚本（`TSB_DEVICE_ASSETS_DIR`）。
"""

from __future__ import annotations

import argparse
import io
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "service"
DEVICE_DIST = ROOT / "device-agent" / "dist"

SKIP_DIRS = {
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".pytest-tmp",
    ".ruff_cache",
    ".mypy_cache",
    "tests",
    "data",
    "config",
    "cache",
    "exports",
    "state",
    "device-assets",
    ".vite",
    "dist",
    "node_modules",
    ".tmp-e2e",
}
SKIP_SUFFIXES = (".pyc", ".pyo", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".db")
SKIP_NAMES = {"bun.lock", "package-lock.json", ".DS_Store", "device-assets"}
ASSET_FILES = (
    "tseed-sysmodule.nsp",
    "tseed-bridge.nro",
    "install_sdcard.py",
    "SHA256SUMS.txt",
    "manifest.json",
)
FIXED_MTIME = 1734780000


def _include_service(rel: Path) -> bool:
    parts = rel.parts
    if any(part in SKIP_DIRS for part in parts[:-1]):
        return False
    if rel.name in SKIP_NAMES or rel.name.startswith("._"):
        return False
    if rel.name.endswith(SKIP_SUFFIXES):
        return False
    if len(parts) == 1 and rel.name not in {"Dockerfile", "requirements.txt", "pyproject.toml"}:
        return False
    return True


def _add_bytes(tar: tarfile.TarFile, arcname: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = FIXED_MTIME
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    tar.addfile(info, io.BytesIO(data))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", default="/tmp/tsb-service.tar")
    args = parser.parse_args()
    output = Path(args.output)

    files: list[tuple[str, Path]] = []
    for path in sorted(SERVICE.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(SERVICE)
        if _include_service(rel):
            files.append((rel.as_posix(), path))

    assets: list[tuple[str, Path]] = []
    if DEVICE_DIST.is_dir():
        for name in ASSET_FILES:
            candidate = DEVICE_DIST / name
            if candidate.is_file():
                assets.append((f"device-assets/{name}", candidate))
        # 版本号在文件名里的「SD 卡一键安装包」（tseed-sdcard-vXX.zip），按 glob 收
        for candidate in sorted(DEVICE_DIST.glob("tseed-sdcard-*.zip")):
            if candidate.is_file():
                assets.append((f"device-assets/{candidate.name}", candidate))

    with tarfile.open(output, "w", format=tarfile.GNU_FORMAT) as tar:
        for arcname, path in files:
            data = path.read_bytes()
            mode = 0o755 if path.suffix in {".sh", ".py"} or path.name == "Dockerfile" else 0o644
            _add_bytes(tar, arcname, data, mode)
        for arcname, path in assets:
            _add_bytes(tar, arcname, path.read_bytes(), 0o644)

    print(f"tar={output} size={output.stat().st_size} files={len(files)} assets={len(assets)}")
    for arcname, _ in assets:
        print(f"  + {arcname}")
    if not assets:
        print("  ! device-agent/dist 不存在或无产物：镜像内 device-assets 将为空", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
