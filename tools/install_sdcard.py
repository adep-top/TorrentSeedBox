#!/usr/bin/env python3
"""把 TorrentSeedBox 设备端产物一键部署到 Switch 的 SD 卡（跨平台，零第三方依赖）。

做什么：
  - 把后台服务写入 ``atmosphere/contents/010000000000bda2/exefs.nsp``
  - 把伴生程序写入 ``switch/tseed-bridge.nro``
  - 写空的 ``flags/boot2.flag``（开机自启）与 ``switch/agent/awake.flag``（关休眠保活，可关）
  - 若源目录带 ``remote.conf``（平台「设备接入」下载的部署包），复制到 ``switch/agent/remote.conf``
  - 复制前后核对 sha256；覆盖已有文件前自动留 ``.bak`` 备份；不删除卡上任何其他文件

用法：
  # 自动探测插在电脑上的 Switch SD 卡，源产物默认取 device-agent/dist/
  python3 tools/install_sdcard.py

  # 指定 SD 卡根目录与产物目录
  python3 tools/install_sdcard.py --sd /Volumes/SDCARD --source device-agent/dist

  # 不写 awake.flag（不开机自愈保活）；只打印将要做什么，不落盘
  python3 tools/install_sdcard.py --no-awake --dry-run

  # 列出探测到的候选 SD 卡
  python3 tools/install_sdcard.py --list-disks

源产物来自 Release 下载或 ``tools/package_device_assets.sh`` 打包；脚本不随仓库分发二进制。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SYS_ID = "010000000000bda2"

# 源文件名（打包产物名）→ 卡上相对路径
SYS_SRC_NAMES = ["tseed-sysmodule.nsp", "exefs.nsp"]
BRIDGE_SRC_NAMES = ["tseed-bridge.nro", "tseed-bridge-v2.nro"]
SYS_DST = Path("atmosphere") / "contents" / SYS_ID / "exefs.nsp"
BRIDGE_DST = Path("switch") / "tseed-bridge.nro"
BOOT_FLAG_DST = Path("atmosphere") / "contents" / SYS_ID / "flags" / "boot2.flag"
AWAKE_FLAG_DST = Path("switch") / "agent" / "awake.flag"
REMOTE_CONF_DST = Path("switch") / "agent" / "remote.conf"

DEFAULT_SOURCE = REPO_ROOT / "device-agent" / "dist"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_source(source: Path, names: list[str]) -> Path | None:
    for name in names:
        candidate = source / name
        if candidate.is_file():
            return candidate
    # 兜底：按通配名找（如 sym-v26.nsp）
    if names[0].endswith(".nsp"):
        for candidate in sorted(source.glob("*.nsp")):
            return candidate
    return None


def candidate_sd_roots() -> list[Path]:
    """列出看起来像 Switch SD 卡的挂载根目录（含 atmosphere/ 或 switch/）。"""
    roots: list[Path] = []
    if sys.platform == "darwin":
        volumes = Path("/Volumes")
        if volumes.is_dir():
            roots += [p for p in volumes.iterdir() if p.is_dir()]
    elif sys.platform.startswith("linux"):
        for base in ("/media", "/run/media"):
            base_dir = Path(base)
            if base_dir.is_dir():
                for user_dir in base_dir.iterdir():
                    if user_dir.is_dir():
                        roots += [p for p in user_dir.iterdir() if p.is_dir()]
    elif sys.platform == "win32":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:\\")
            if os.path.exists(drive):
                roots.append(drive)
    seen: set[Path] = set()
    out: list[Path] = []
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        if (root / "atmosphere").is_dir() or (root / "switch").is_dir():
            out.append(root)
    return sorted(out)


def parse_sums(source: Path) -> dict[str, str]:
    """读取 SHA256SUMS.txt（若存在），返回 {文件名: 哈希}。"""
    sums: dict[str, str] = {}
    sums_file = source / "SHA256SUMS.txt"
    if not sums_file.is_file():
        return sums
    for line in sums_file.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            sums[parts[1].lstrip("*")] = parts[0]
    return sums


def backup_if_exists(dst: Path, dry_run: bool) -> None:
    if not dst.exists() or dry_run:
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = dst.with_name(f"{dst.name}.bak-{stamp}")
    shutil.copy2(dst, backup)
    print(f"  · 已备份旧文件 → {backup.name}")


def deploy_copy(src: Path, dst: Path, dry_run: bool) -> None:
    backup_if_exists(dst, dry_run)
    if dry_run:
        print(f"  · [dry-run] {src.name} → {dst}")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def main() -> int:
    ap = argparse.ArgumentParser(description="把 TorrentSeedBox 设备端产物部署到 Switch SD 卡")
    ap.add_argument("--sd", help="SD 卡根目录（不填则自动探测）")
    ap.add_argument("--source", help="产物目录；不填则先找脚本同目录，再找 device-agent/dist/")
    ap.add_argument("--no-awake", action="store_true", help="不写 awake.flag（不开机自愈保活）")
    ap.add_argument("--yes", action="store_true", help="跳过交互确认（脚本/管道环境用）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要执行的操作，不落盘")
    ap.add_argument("--list-disks", action="store_true", help="只列出探测到的候选 SD 卡后退出")
    args = ap.parse_args()

    if args.list_disks:
        disks = candidate_sd_roots()
        if not disks:
            print("未探测到含 atmosphere/ 或 switch/ 的存储卡。")
            return 1
        for d in disks:
            print(f"  {d}")
        return 0

    # 1) 定位源产物：显式 --source > 脚本同目录 > 仓库 device-agent/dist/
    if args.source:
        source_candidates = [Path(args.source).expanduser().resolve()]
    else:
        source_candidates = [Path(__file__).resolve().parent, DEFAULT_SOURCE]

    source: Path | None = None
    sys_src: Path | None = None
    bridge_src: Path | None = None
    for cand in source_candidates:
        s = find_source(cand, SYS_SRC_NAMES)
        b = find_source(cand, BRIDGE_SRC_NAMES)
        if s and b:
            source, sys_src, bridge_src = cand, s, b
            break

    if source is None or sys_src is None or bridge_src is None:
        print("未找到完整设备端产物。已尝试以下目录：", file=sys.stderr)
        for cand in source_candidates:
            print(f"  · {cand}", file=sys.stderr)
        print("请先从 GitHub Release 下载 tseed-sysmodule.nsp 与 tseed-bridge.nro，", file=sys.stderr)
        print("放到上述任一目录，或用 --source 指定下载目录。", file=sys.stderr)
        return 2

    sums = parse_sums(source)
    for src in (sys_src, bridge_src):
        expect = sums.get(src.name)
        if expect and sha256_file(src) != expect:
            print(f"校验失败：{src.name} 的 sha256 与 SHA256SUMS.txt 不一致，已中止。", file=sys.stderr)
            return 3

    # 2) 定位 SD 卡根目录
    if args.sd:
        sd_root = Path(args.sd).expanduser().resolve()
        if not sd_root.is_dir():
            print(f"SD 卡目录不存在：{sd_root}", file=sys.stderr)
            return 2
    else:
        disks = candidate_sd_roots()
        if not disks:
            print("未自动探测到 Switch SD 卡。请插好卡后重试，或用 --sd 指定卡根目录。", file=sys.stderr)
            return 2
        if len(disks) == 1:
            sd_root = disks[0]
        else:
            print("探测到多张存储卡：")
            for i, d in enumerate(disks, 1):
                print(f"  {i}. {d}")
            if not sys.stdin.isatty():
                print("非交互环境，请用 --sd 指定其中一张。", file=sys.stderr)
                return 2
            choice = input("选择编号：").strip()
            try:
                sd_root = disks[int(choice) - 1]
            except (ValueError, IndexError):
                print("编号无效，已取消。", file=sys.stderr)
                return 2

    if not (sd_root / "atmosphere").is_dir() and not (sd_root / "switch").is_dir():
        print(f"警告：{sd_root} 下没有 atmosphere/ 或 switch/ 目录，可能不是 Switch SD 卡。", file=sys.stderr)
        return 2

    # 3) 汇总将要执行的操作（remote.conf 可选：平台预配设备的部署包会带上）
    plan = [
        (sys_src, sd_root / SYS_DST),
        (bridge_src, sd_root / BRIDGE_DST),
    ]
    remote_src = source / "remote.conf"
    if remote_src.is_file():
        plan.append((remote_src, sd_root / REMOTE_CONF_DST))
    print(f"SD 卡根目录：{sd_root}")
    print(f"产物目录：{source}")
    print("将要部署：")
    for src, dst in plan:
        print(f"  · {src.name} → {dst.relative_to(sd_root)}")
    print(f"  · 空文件 {BOOT_FLAG_DST}（开机自启）")
    if not args.no_awake:
        print(f"  · 空文件 {AWAKE_FLAG_DST}（开机关休眠保活）")
    if args.dry_run:
        print("（dry-run，不落盘）")

    if (
        not args.yes
        and not args.dry_run
        and sys.stdin.isatty()
        and input("确认写入？输入 y 继续：").strip().lower() != "y"
    ):
        print("已取消。")
        return 0

    # 4) 执行部署
    for src, dst in plan:
        deploy_copy(src, dst, args.dry_run)

    # 空 flag 文件
    boot_flag = sd_root / BOOT_FLAG_DST
    awake_flag = sd_root / AWAKE_FLAG_DST
    if args.dry_run:
        print(f"  · [dry-run] 写空文件 {BOOT_FLAG_DST}")
        if not args.no_awake:
            print(f"  · [dry-run] 写空文件 {AWAKE_FLAG_DST}")
    else:
        boot_flag.parent.mkdir(parents=True, exist_ok=True)
        boot_flag.touch(exist_ok=True)
        if not args.no_awake:
            awake_flag.parent.mkdir(parents=True, exist_ok=True)
            awake_flag.touch(exist_ok=True)

    # 5) 部署后哈希校验
    if not args.dry_run:
        print("部署后校验：")
        for src, dst in plan:
            if sha256_file(dst) != sha256_file(src):
                print(f"  ✗ {dst.name} 复制后哈希不一致，请重新插拔卡后再试。", file=sys.stderr)
                return 4
            print(f"  ✓ {dst.name} 哈希一致（{dst.stat().st_size} B）")

    print("\n完成。下一步：")
    print("  1. 安全弹出 SD 卡，插回 Switch 并正常开机。")
    print("  2. 进相册 hbmenu，能看到 tseed-bridge 图标即伴生程序在位。")
    if remote_src.is_file():
        print("  3. 约 15 秒后回到平台「设备接入」页面，设备会自动变为「已连接」。")
    else:
        print("  3. 在电脑 Web 控制台添加这台 Switch（见 GUIDE.md §5）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
