#!/usr/bin/env bash
# 把经过真机验证的 Switch 设备端产物整理成 Release 资产包。
#
# 设备端二进制不进源码仓库（见 .gitignore），本脚本在本地（或已放置产物的环境）
# 把指定的源文件复制到 device-agent/dist/，统一命名、生成 SHA256SUMS 与 manifest。
#
# 用法：
#   bash tools/package_device_assets.sh
#
# 可通过环境变量覆盖默认源产物与版本标注（发新版、换产物时改这里）：
#   SYS_SRC=device-agent/sysmodule/tseed-sys.nsp \
#   BRIDGE_SRC=device-agent/bridge/tseed-bridge.nro \
#   SYS_VERSION=v47 BRIDGE_VERSION=v2 \
#     bash tools/package_device_assets.sh
#
# 输出（device-agent/dist/）：
#   tseed-sdcard-v47.zip  SD 卡一键安装包（包内已是卡上最终目录结构，解压后整目录拖到卡根目录即可）
#   tseed-sysmodule.nsp   常驻后台服务（部署到 atmosphere/contents/010000000000bda2/exefs.nsp）
#   tseed-bridge.nro      applet 伴生程序（部署到 /switch/tseed-bridge.nro）
#   install_sdcard.py     一键 SD 卡部署脚本（脚本化兜底路径，自动探测卡并摆目录）
#   SHA256SUMS.txt        上述资产的 sha256 校验和
#   manifest.json         资产来源、大小、哈希与版本元信息

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SYS_SRC="${SYS_SRC:-device-agent/sysmodule/tseed-sys.nsp}"
BRIDGE_SRC="${BRIDGE_SRC:-device-agent/bridge/tseed-bridge.nro}"
DIST="device-agent/dist"

# 随附产物的版本标注（与源码 PING/界面串对应；更新产物时一并修改）。
# 也可用环境变量覆盖：自动发版流水线会从上一个 Release 的 manifest.json 读出实际版本再传入，
# 避免每次发版都要改脚本里的硬编码。
SYS_VERSION="${SYS_VERSION:-v47}"
BRIDGE_VERSION="${BRIDGE_VERSION:-v2}"

fail() { echo "package_device_assets: $*" >&2; exit 1; }

[ -f "$SYS_SRC" ] || fail "找不到后台服务产物：$SYS_SRC（把真机验证过的 nsp 放到该路径，或用 SYS_SRC 覆盖）"
[ -f "$BRIDGE_SRC" ] || fail "找不到伴生程序产物：$BRIDGE_SRC（把真机验证过的 nro 放到该路径，或用 BRIDGE_SRC 覆盖）"

rm -rf "$DIST"
mkdir -p "$DIST"

cp "$SYS_SRC"    "$DIST/tseed-sysmodule.nsp"
cp "$BRIDGE_SRC" "$DIST/tseed-bridge.nro"
# 一键安装脚本随资产分发：小白把 Release 里的脚本与产物放同一目录即可直接运行
cp "tools/install_sdcard.py" "$DIST/install_sdcard.py"

# SD 卡一键安装包：包内已经是卡上的最终目录结构，用户解压后整目录拖到卡根目录即可，
# 不用改名、不用自己建空 flag、不用猜目录层级（首选分发方式，脚本留作兜底）。
echo "==> 生成 SD 卡一键安装包…"
python3 tools/package_sdcard_bundle.py \
  --source "$DIST" \
  --sys-version "$SYS_VERSION" \
  --bridge-version "$BRIDGE_VERSION"

BUNDLE_NAME="tseed-sdcard-${SYS_VERSION}.zip"

# 校验和（在 dist 目录内生成，文件名不带路径前缀；二进制产物 + 一键安装包，脚本不纳入）
( cd "$DIST" && shasum -a 256 tseed-sysmodule.nsp tseed-bridge.nro "$BUNDLE_NAME" > SHA256SUMS.txt )

# manifest.json：记录来源与哈希，便于核对 Release 资产与本地产物一致
commit="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
generated_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

asset_entry() {
  local name="$1" src="$2" version="$3"
  local size sha
  size="$(wc -c < "$DIST/$name" | tr -d '[:space:]')"
  sha="$(shasum -a 256 "$DIST/$name" | awk '{print $1}')"
  python3 - "$name" "$src" "$version" "$size" "$sha" <<'PY'
import json, sys
name, src, version, size, sha = sys.argv[1:6]
print(json.dumps({
    "name": name,
    "source": src,
    "version": version,
    "size_bytes": int(size),
    "sha256": sha,
}, ensure_ascii=False))
PY
}

{
  echo "{"
  echo "  \"generated_at\": \"$generated_at\","
  echo "  \"commit\": \"$commit\","
  echo "  \"note\": \"设备端产物由本地 devkitPro 环境构建并经真机验证；源码仓库不随附二进制。\","
  echo "  \"assets\": ["
  echo "    $(asset_entry tseed-sysmodule.nsp    "$SYS_SRC"    "$SYS_VERSION"),"
  echo "    $(asset_entry tseed-bridge.nro "$BRIDGE_SRC" "$BRIDGE_VERSION"),"
  echo "    $(asset_entry "$BUNDLE_NAME"        "tools/package_sdcard_bundle.py" "$SYS_VERSION")"
  echo "  ],"
  echo "  \"sdcard_bundle\": {"
  echo "    \"name\": \"$BUNDLE_NAME\","
  echo "    \"root\": \"tseed-sdcard-${SYS_VERSION}\","
  echo "    \"note\": \"解压后把 atmosphere 与 switch 整个拖到 SD 卡根目录即可完成安装；空 flag 已随包带上。\","
  echo "    \"layout\": ["
  echo "      \"atmosphere/contents/010000000000bda2/exefs.nsp\","
  echo "      \"atmosphere/contents/010000000000bda2/flags/boot2.flag\","
  echo "      \"switch/tseed-bridge.nro\","
  echo "      \"switch/agent/awake.flag\""
  echo "    ]"
  echo "  }"
  echo "}"
} > "$DIST/manifest.json"

echo "已打包到 ${DIST}："
ls -la "$DIST"
echo
echo "校验和："
cat "$DIST/SHA256SUMS.txt"
