#!/usr/bin/env bash
# 在 devkitPro 容器里交叉编译设备端产物（替代 build_in_chroot.sh）。
#
# 前置：本机 Docker 可用（Docker Desktop / Docker Engine）；首次运行自动拉取 devkitPro 镜像。
# 容器内已含 devkitA64（GCC）、libnx 与常用 portlibs（curl/mbedtls/zlib/zstd）。
#
# 用法：
#   bash tools/build_in_docker.sh [bridge|sysmodule|agent|probe|all]
#
# 环境变量：
#   DKP_IMAGE  devkitPro 容器镜像（默认走国内 SWR 同步源；有 Docker Hub 网络时可换
#              devkitpro/devkita64:latest）
#   TSNX_ROOT 上游 TorrentShopNX 源码树（默认 ../works/TorrentShopNX，相对 device-agent）
#
# 产物：
#   bridge/   → tseed-bridge.nro（纯 C，仅链 libnx）
#   sysmodule/→ tseed-sys.nsp（C++，仅链 libnx）
#   agent/    → tseed-agent.nro（需上游 TSNX 树 + borealis 头 + portlibs）
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
TSNX_ROOT="${TSNX_ROOT:-$(cd "$HERE/../works/TorrentShopNX" 2>/dev/null || echo "")}"
DKP_IMAGE="${DKP_IMAGE:-swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/devkitpro/devkita64:20260219}"
TARGET="${1:-all}"

# 容器内固定布局（对齐各 Makefile 的 ../works 相对路径）：
#   /app/agent                 ← device-agent
#   /app/works/TorrentShopNX   ← 上游源码树（仅 agent 目标需要）
#   /app/works/_external/borealis ← borealis 编译期头文件（仅 agent 目标需要）
CONTAINER_AGENT=/app/agent
CONTAINER_WORKS=/app/works

build_bridge() {
  echo "==> 构建 bridge（tseed-bridge.nro）"
  docker run --rm \
    -v "$HERE:$CONTAINER_AGENT" \
    -w "$CONTAINER_AGENT/bridge" \
    "$DKP_IMAGE" bash -lc '
      source /opt/devkitpro/devkita64.sh
      make -j4'
}

build_sysmodule() {
  echo "==> 构建 sysmodule（tseed-sys.nsp）"
  docker run --rm \
    -v "$HERE:$CONTAINER_AGENT" \
    -w "$CONTAINER_AGENT/sysmodule" \
    "$DKP_IMAGE" bash -lc '
      source /opt/devkitpro/devkita64.sh
      make -f Makefile.sysmodule -j4'
}

build_probe() {
  echo "==> 构建截图探针 sshots（probe/sshots）"
  docker run --rm \
    -v "$HERE:$CONTAINER_AGENT" \
    -w "$CONTAINER_AGENT/probe/sshots" \
    "$DKP_IMAGE" bash -lc '
      source /opt/devkitpro/devkita64.sh
      make -j4'
}

build_agent() {
  if [ -z "$TSNX_ROOT" ] || [ ! -d "$TSNX_ROOT/source" ]; then
    echo "agent 目标需要上游 TorrentShopNX 源码树（TSNX_ROOT=$TSNX_ROOT），跳过。" >&2
    return 1
  fi
  local borealis_src="$TSNX_ROOT/_external/borealis"
  if [ ! -d "$borealis_src/library/include" ]; then
    echo "找不到 borealis 头文件：$borealis_src/library/include" >&2
    return 1
  fi
  echo "==> 构建 agent（tseed-agent.nro）"
  docker run --rm \
    -v "$HERE:$CONTAINER_AGENT" \
    -v "$TSNX_ROOT:$CONTAINER_WORKS/TorrentShopNX" \
    -v "$borealis_src:$CONTAINER_WORKS/_external/borealis" \
    -w "$CONTAINER_AGENT" \
    "$DKP_IMAGE" bash -lc '
      source /opt/devkitpro/devkita64.sh
      make -j4'
}

case "$TARGET" in
  bridge) build_bridge ;;
  sysmodule) build_sysmodule ;;
  agent) build_agent ;;
  probe) build_probe ;;
  all)
    build_bridge
    build_sysmodule
    build_agent
    build_probe
    ;;
  *)
    echo "未知目标：$TARGET（可选 bridge|sysmodule|agent|probe|all）" >&2
    exit 2
    ;;
esac

echo "完成：$TARGET"
