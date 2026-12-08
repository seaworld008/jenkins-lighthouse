#!/bin/bash
# prefetch-images.sh - 经可选 HTTP 代理，用 skopeo 流式将 GitLab CE 官方停靠镜像直接推入私仓
# 用法: HTTP_PROXY=http://10.0.0.20:7890 HTTPS_PROXY=http://10.0.0.20:7890 \
#         bash prefetch-images.sh <registry_repo> <tag1> [tag2 ...]
# 例如: bash prefetch-images.sh registry.example.com/ops/gitlab/gitlab-ce 17.8.7-ce.0 17.11.7-ce.0
# 注意: 不修改辅助机 Docker daemon 配置，凭据从 ~/.docker/config.json 读取，脚本绝不打印密码。
set -euo pipefail

if [ $# -lt 2 ]; then
  echo "Usage: $0 <target_repo_without_tag> <tag1> [tag2 ...]" >&2
  exit 2
fi

TARGET_REPO="$1"
shift
SOURCE_REPO="${SOURCE_REPO:-docker.io/gitlab/gitlab-ce}"
DEST_TLS_VERIFY="${DEST_TLS_VERIFY:-true}"
PARALLEL="${PARALLEL:-2}"

if ! command -v skopeo >/dev/null 2>&1; then
  echo "ERROR: skopeo not found. Install skopeo first so relay host Docker daemon stays untouched." >&2
  exit 1
fi

copy_one() {
  local tag="$1"
  local src="docker://${SOURCE_REPO}:${tag}"
  local dst="docker://${TARGET_REPO}:${tag}"
  echo "[$(date -Is)] Syncing ${src} -> ${dst} ..."
  skopeo copy \
    --dest-tls-verify="$DEST_TLS_VERIFY" \
    --retry-times 3 \
    "$src" "$dst"
  echo "[$(date -Is)] Done ${tag}"
}

pids=()
running=0
fail=0

for tag in "$@"; do
  copy_one "$tag" &
  pids+=("$!")
  running=$((running + 1))
  if [ "$running" -ge "$PARALLEL" ]; then
    for pid in "${pids[@]}"; do
      wait "$pid" || fail=1
    done
    pids=()
    running=0
  fi
done

for pid in "${pids[@]}"; do
  wait "$pid" || fail=1
done

if [ "$fail" -ne 0 ]; then
  echo "ERROR: One or more skopeo copy jobs failed." >&2
  exit 1
fi
echo "ALL_PREFETCH_COPIES_DONE"
