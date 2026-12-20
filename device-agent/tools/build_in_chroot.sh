#!/usr/bin/env bash
# 在 Linux 上用 devkitPro chroot 构建本 Agent。
#
# 之所以包一层：devkitA64 的 aarch64-none-elf-gcc 不在默认 PATH，
# 且 TorrentShopNX 的源码树必须和本工程并列（Makefile 用 TSNX_ROOT 找）。
#
# 用法：
#   DKP_ROOT=/home/user/dkp_root TSNX_ROOT=/home/user/tseed/works/TorrentShopNX \
#     bash tools/build_in_chroot.sh
#
# 前提：$DKP_ROOT 里已装好 devkitPro（/opt/devkitpro），且能 sudo chroot。
set -euo pipefail

DKP_ROOT="${DKP_ROOT:-/home/user/dkp_root}"
TSNX_ROOT="${TSNX_ROOT:-$(cd "$(dirname "$0")/.." && pwd)/../works/TorrentShopNX}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$DKP_ROOT/tmp/agentbuild"

[ -d "$DKP_ROOT/opt/devkitpro" ] || { echo "找不到 $DKP_ROOT/opt/devkitpro"; exit 1; }
[ -d "$TSNX_ROOT/source" ] || { echo "找不到 $TSNX_ROOT/source"; exit 1; }

# 工程 + 上游源码一起搬进 chroot，路径保持并列
sudo rm -rf "$STAGE" "$DKP_ROOT/tmp/works/TorrentShopNX"
sudo mkdir -p "$DKP_ROOT/tmp/works"
sudo cp -r "$HERE" "$STAGE"
sudo cp -r "$TSNX_ROOT" "$DKP_ROOT/tmp/works/TorrentShopNX"
# nlohmann/json.hpp 只要编译期头文件
if [ -d "$(dirname "$TSNX_ROOT")/_external/borealis/library/include" ]; then
  sudo mkdir -p "$DKP_ROOT/tmp/works/_external/borealis/library"
  sudo cp -r "$(dirname "$TSNX_ROOT")/_external/borealis/library/include" \
              "$DKP_ROOT/tmp/works/_external/borealis/library/"
fi
sudo chmod -R 777 "$STAGE" "$DKP_ROOT/tmp/works"

sudo chroot "$DKP_ROOT" /bin/bash -lc '
  export DEVKITPRO=/opt/devkitpro
  export DEVKITA64=/opt/devkitpro/devkitA64
  export PATH=$DEVKITPRO/tools/bin:$DEVKITA64/bin:$PATH
  cd /tmp/agentbuild && make -j4'

cp "$STAGE/tseed-agent.nro" "$HERE/tseed-agent.nro"
chmod 644 "$HERE/tseed-agent.nro"
echo "产物：$HERE/tseed-agent.nro"
