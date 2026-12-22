#!/usr/bin/env python3
"""把设备端产物打成「解压后直接拖到 SD 卡根目录」的一键安装包（零第三方依赖）。

为什么要有这个脚本：原来的分发方式是把 `tseed-sysmodule.nsp` / `tseed-bridge.nro`
单个下载下来，再改名成 `exefs.nsp`、自己建 `flags/boot2.flag` 等空文件、逐级摆目录。
只要有一级目录名敲错（16 位十六进制 TitleID），后台服务就会静默不起。
这里直接把 SD 卡上的最终目录结构打进 zip，用户解压后整目录拖到卡根目录即可。

包内结构（与 device-agent/GUIDE.md §1 的部署路径一一对应）：

    tseed-sdcard-v42/
    ├── 安装说明.txt                                  ← 三步安装说明（给小白看的）
    ├── atmosphere/
    │   └── contents/010000000000bda2/
    │       ├── exefs.nsp                             ← 后台服务本体（tseed-sysmodule.nsp）
    │       └── flags/boot2.flag                      ← 0 字节，存在即开机自启
    └── switch/
        ├── tseed-bridge.nro                          ← 伴生程序（远程启动游戏）
        └── agent/awake.flag                          ← 0 字节，存在即开机后关自动休眠

源目录里如果带 `remote.conf`（平台「设备接入」下载的部署包），会一并放进
`switch/agent/remote.conf`，这样平台侧也能复用同一套打包逻辑。

用法：
    python3 tools/package_sdcard_bundle.py                     # 默认读 device-agent/dist/
    python3 tools/package_sdcard_bundle.py --source /tmp/dist --out /tmp
    python3 tools/package_sdcard_bundle.py --sys-version v42 --no-awake

输出：`<out>/tseed-sdcard-<sys版本>.zip`，并打印包内条目清单与大小。
"""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SYS_ID = "010000000000bda2"

SYS_DST = Path("atmosphere") / "contents" / SYS_ID / "exefs.nsp"
BOOT_FLAG_DST = Path("atmosphere") / "contents" / SYS_ID / "flags" / "boot2.flag"
BRIDGE_DST = Path("switch") / "tseed-bridge.nro"
AWAKE_FLAG_DST = Path("switch") / "agent" / "awake.flag"
REMOTE_CONF_DST = Path("switch") / "agent" / "remote.conf"

SYS_SRC_NAMES = ["tseed-sysmodule.nsp", "exefs.nsp"]
BRIDGE_SRC_NAMES = ["tseed-bridge.nro", "tseed-bridge-v2.nro"]

README_NAME = "安装说明.txt"


def find_source(source: Path, names: list[str]) -> Path | None:
    for name in names:
        candidate = source / name
        if candidate.is_file():
            return candidate
    return None


def build_readme(sys_version: str, bridge_version: str, with_awake: bool, with_remote_conf: bool) -> str:
    awake_line = (
        "  · switch/agent/awake.flag 已带上（开机后自动关休眠，保活用），不想保活删掉它即可。\n"
        if with_awake
        else ""
    )
    remote_line = (
        "  · switch/agent/remote.conf 已带上（本机专属设备配置），不要分享给别人。\n"
        if with_remote_conf
        else ""
    )
    return (
        "TorrentSeedBox · Switch 一键安装包\n"
        f"后台服务 sysmodule {sys_version} / 伴生程序 bridge {bridge_version}\n"
        "\n"
        "怎么装（不用改名、不用自己找子目录，3 步搞定）：\n"
        "  1. 解压这个压缩包（Windows：右键 zip →「全部解压缩」；macOS：双击即可）。\n"
        "  2. 把解压出来的 atmosphere 和 switch 两个文件夹，整个拖到 SD 卡根目录\n"
        "     （就是能看到 Nintendo 文件夹的那一层，不是放进哪个子目录）。\n"
        "     · 卡上已经有 atmosphere / switch 时，系统会问「是否合并 / 是否替换」：\n"
        "       macOS 选「合并」，Windows 选「是 / 替换」；只会覆盖同名文件，\n"
        "       不会动你卡上其它插件的目录。\n"
        f"{awake_line}"
        f"{remote_line}"
        "  3. 把卡插回 Switch，正常开机（已经在跑的话重启一次）。\n"
        "     不需要看见任何界面，约 15 秒后后台服务自己起起来。\n"
        "\n"
        "装完是什么样：\n"
        "  · SD 卡根目录多出 atmosphere/contents/010000000000bda2/（后台服务）与\n"
        "    switch/tseed-bridge.nro（相册 hbmenu 里能看到 tseed-bridge 图标）。\n"
        "  · 电脑上启动 Web 控制台后，「设备」面板能查到这台机器在线，就说明装好了。\n"
        "\n"
        "想卸载：删掉 atmosphere/contents/010000000000bda2/ 与\n"
        "switch/tseed-bridge.nro、switch/agent/ 即可，卡上其它内容不受影响。\n"
        "\n"
        "手工核对（可选）：\n"
        "  · exefs.nsp 的 sha256 见 Release 里的 SHA256SUMS.txt。\n"
        "  · 目录名 010000000000bda2 必须是这 16 位字符，写错服务会静默不起。\n"
        "\n"
        "遇到问题：\n"
        "  · 相册里看不到 tseed-bridge：检查卡上是否有 switch/tseed-bridge.nro。\n"
        "  · 设备面板一直离线：确认 atmosphere/contents/010000000000bda2/flags/boot2.flag 存在且是 0 字节。\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包 Switch SD 卡一键安装包")
    parser.add_argument(
        "--source",
        default=str(REPO_ROOT / "device-agent" / "dist"),
        help="产物来源目录（默认 device-agent/dist）",
    )
    parser.add_argument("--out", default="", help="zip 输出目录（默认与 --source 相同）")
    parser.add_argument("--sys-version", default="v42", help="sysmodule 版本号，用于包名与说明（默认 v42）")
    parser.add_argument("--bridge-version", default="v2", help="bridge 版本号（默认 v2）")
    parser.add_argument("--root-name", default="", help="包根目录名（默认 tseed-sdcard-<sys版本>）")
    parser.add_argument("--no-awake", action="store_true", help="不写 awake.flag（不开启保活）")
    parser.add_argument("--zip-name", default="", help="zip 文件名（默认 tseed-sdcard-<sys版本>.zip）")
    args = parser.parse_args(argv)

    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        print(f"package_sdcard_bundle: 源目录不存在：{source}", file=sys.stderr)
        return 1
    out_dir = Path(args.out).expanduser().resolve() if args.out else source
    out_dir.mkdir(parents=True, exist_ok=True)

    sys_src = find_source(source, SYS_SRC_NAMES)
    bridge_src = find_source(source, BRIDGE_SRC_NAMES)
    missing = []
    if sys_src is None:
        missing.append("/".join(SYS_SRC_NAMES))
    if bridge_src is None:
        missing.append("/".join(BRIDGE_SRC_NAMES))
    if missing:
        print(
            "package_sdcard_bundle: 缺少产物 " + "、".join(missing) + f"（在 {source} 下没找到）",
            file=sys.stderr,
        )
        return 1

    remote_conf_src = source / "remote.conf"
    with_remote_conf = remote_conf_src.is_file()
    root_name = args.root_name or f"tseed-sdcard-{args.sys_version}"
    zip_name = args.zip_name or f"{root_name}.zip"
    zip_path = out_dir / zip_name

    readme = build_readme(
        args.sys_version, args.bridge_version, not args.no_awake, with_remote_conf
    )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{root_name}/{README_NAME}", readme)
        archive.writestr(f"{root_name}/{SYS_DST.as_posix()}", sys_src.read_bytes())
        archive.writestr(f"{root_name}/{BOOT_FLAG_DST.as_posix()}", b"")
        archive.writestr(f"{root_name}/{BRIDGE_DST.as_posix()}", bridge_src.read_bytes())
        if not args.no_awake:
            archive.writestr(f"{root_name}/{AWAKE_FLAG_DST.as_posix()}", b"")
        if with_remote_conf:
            archive.writestr(f"{root_name}/{REMOTE_CONF_DST.as_posix()}", remote_conf_src.read_bytes())

    size = zip_path.stat().st_size
    print(f"已生成 SD 卡一键安装包：{zip_path}（{size} 字节）")
    with zipfile.ZipFile(zip_path) as archive:
        for name in archive.namelist():
            info = archive.getinfo(name)
            print(f"  {info.file_size:>9} B  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
