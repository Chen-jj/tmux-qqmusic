#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
"$ROOT/scripts/build.sh" > "$ROOT/build.log" 2>&1
source "$ROOT/scripts/common.sh"
qqmusic_python bootstrap.py "$@"
