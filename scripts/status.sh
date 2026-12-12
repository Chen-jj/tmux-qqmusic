#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if [[ ! -f "$ROOT/build/python-path" ]]; then
  printf '♫ QQ音乐插件未构建\n'
  exit 0
fi
source "$ROOT/scripts/common.sh"
qqmusic_python status.py "$@"
