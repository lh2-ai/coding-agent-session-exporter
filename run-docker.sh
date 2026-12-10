#!/usr/bin/env bash
# Build the image and export this machine's sessions through Docker.
#
#   ./run-docker.sh                      # zip lands in ./output
#   ./run-docker.sh --list               # show what would be copied
#   OUT=~/exports ./run-docker.sh --only claude_code,codex
#
# The home folder is mounted read-only at its real path, so the folders that
# sessions ran in resolve inside the container and git can look them up.
# Repos outside the home folder are not visible and get no repo fields.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${IMAGE:-agent-session-exporter}"
OUT="${OUT:-$PWD/output}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"

docker build --quiet -t "$IMAGE" . >/dev/null

exec docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e HOME="$HOME" \
  -e USER="$(id -un)" \
  -e EXPORT_HOST_OS="$(uname -s)" \
  -e EXPORT_HOST_NAME="$(hostname)" \
  -e CODEX_HOME -e CLAUDE_CONFIG_DIR \
  -e XDG_CONFIG_HOME -e XDG_DATA_HOME -e XDG_STATE_HOME \
  -v "$HOME:$HOME:ro" \
  -v "$OUT:/out" \
  "$IMAGE" --out /out "$@"
