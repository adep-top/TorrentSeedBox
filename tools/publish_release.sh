#!/usr/bin/env bash
# 本地发版脚本：打包设备端产物 → 打 tag → 创建 GitHub Release 并上传资产。
#
# 用法：
#   bash tools/publish_release.sh v0.2.0            # 打 tag 并创建 Release（资产本地上传）
#   bash tools/publish_release.sh v0.2.0 --push     # 同时把 tag 推送到 origin 与 github
#   bash tools/publish_release.sh v0.2.0 --notes CHANGELOG.md
#   bash tools/publish_release.sh v0.2.0 --skip-test
#
# 前置：
#   - 已 `gh auth login`（账号需有仓库 contents 写权限）；
#   - 设备端产物已按真机验证放到 device-agent/sysmodule 与 device-agent/bridge
#     （打包脚本的默认源路径，可用 SYS_SRC / BRIDGE_SRC 覆盖）。
#
# 说明：
#   - 设备端二进制不进 git；本脚本把本地已验证产物上传到 Release，源码归档由 GitHub 生成。
#   - 不加 --push 时 tag 只留在本地；加 --push 后推送到两个远端，会触发 release.yml 再跑一遍测试把关。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

TAG=""
PUSH=false
SKIP_TEST=false
NOTES_FILE=""

usage() {
  sed -n '2,18p' "${BASH_SOURCE[0]}"
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    --push)       PUSH=true; shift ;;
    --skip-test)  SKIP_TEST=true; shift ;;
    --notes)      NOTES_FILE="$2"; shift 2 ;;
    -h|--help)    usage ;;
    -*)           echo "未知参数：$1" >&2; usage ;;
    *)            [ -z "$TAG" ] && TAG="$1" || { echo "多余参数：$1" >&2; usage; }; shift ;;
  esac
done

[ -n "$TAG" ] || { echo "缺少版本 tag，如 v0.2.0" >&2; usage; }
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-].*)?$ ]] || { echo "tag 格式应为 vMAJOR.MINOR.PATCH：$TAG" >&2; exit 1; }

command -v gh >/dev/null 2>&1 || { echo "找不到 gh CLI，请先安装并 `gh auth login`" >&2; exit 1; }
gh auth status >/dev/null 2>&1 || { echo "gh 未登录，请先 `gh auth login`" >&2; exit 1; }

# 1) 可选：后端测试把关（本地有 .venv 才跑）
if [ "$SKIP_TEST" = false ] && [ -x service/.venv/bin/python ]; then
  echo "==> 运行后端测试…"
  ( cd service && .venv/bin/python -m pytest -q )
elif [ "$SKIP_TEST" = false ]; then
  echo "==> 未发现 service/.venv，跳过本地测试（CI 的 Release 工作流仍会把关）"
fi

# 2) 打包设备端产物
echo "==> 打包设备端产物…"
bash tools/package_device_assets.sh

# 3) 本地打 tag（已存在则不覆盖）
if git rev-parse "$TAG" >/dev/null 2>&1; then
  echo "==> tag $TAG 已存在，复用"
else
  echo "==> 打 annotated tag $TAG"
  git tag -a "$TAG" -m "Release $TAG"
fi

# 4) 创建 Release 并上传资产
DIST="device-agent/dist"
ARGS=("release" "create" "$TAG" "--title" "$TAG")
if [ -n "$NOTES_FILE" ]; then
  ARGS+=( "--notes-file" "$NOTES_FILE" )
else
  ARGS+=( "--generate-notes" )
fi
# 资产存在才上传（manifest / 校验和 / 二进制）
if [ -d "$DIST" ] && [ -n "$(ls -A "$DIST" 2>/dev/null)" ]; then
  ARGS+=( "$DIST"/* )
fi

echo "==> 创建 GitHub Release…"
gh "${ARGS[@]}"

# 5) 可选：推送 tag 到远端
if [ "$PUSH" = true ]; then
  echo "==> 推送 tag 到 origin / github"
  git push origin "$TAG"
  git push github "$TAG"
fi

echo "完成：https://github.com/adep-top/TorrentSeedBox/releases/tag/$TAG"
