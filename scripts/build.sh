#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ "$(uname -s)" != Darwin ]]; then
  printf 'tmux-qqmusic: native build requires macOS\n' >&2
  exit 1
fi
python3 - <<'PY'
import shutil, subprocess, sys
if sys.version_info < (3, 9):
    raise SystemExit('tmux-qqmusic: Python 3.9+ is required')
node = shutil.which('node')
if not node or int(subprocess.check_output([node, '--version'], text=True).strip().lstrip('v').split('.')[0]) < 18:
    raise SystemExit('tmux-qqmusic: Node.js 18+ is required')
PY
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
BUILD="$ROOT/build"
SOURCE="$ROOT/vendor/mediaremote-adapter"
mkdir -p "$BUILD/MediaRemoteAdapter.framework"
QQMUSIC_BUILD_SIGNATURE=$(python3 - "$ROOT" <<'PY'
import hashlib,pathlib,sys
root=pathlib.Path(sys.argv[1])
files=sorted((root/'vendor/mediaremote-adapter').rglob('*.m'))+sorted((root/'vendor/mediaremote-adapter').rglob('*.h'))+[root/'scripts/media_watch.m',root/'scripts/hover_watch.m',root/'scripts/system_metrics.m',root/'scripts/build.sh']
h=hashlib.sha256()
for p in files:
    h.update(str(p.relative_to(root)).encode())
    h.update(p.read_bytes())
print(h.hexdigest())
PY
)
QQMUSIC_PREVIOUS_SIGNATURE=""
if [[ -f "$BUILD/native-signature" ]]; then
  IFS= read -r QQMUSIC_PREVIOUS_SIGNATURE < "$BUILD/native-signature"
fi
if [[ ! -x "$BUILD/MediaRemoteAdapter.framework/MediaRemoteAdapter" ]] || [[ "$QQMUSIC_BUILD_SIGNATURE" != "$QQMUSIC_PREVIOUS_SIGNATURE" ]] || [[ "${1:-}" == --force ]]; then
  /usr/bin/clang -O2 -dynamiclib -fobjc-arc -fblocks -fvisibility=default \
    -framework Foundation -framework AppKit -framework UniformTypeIdentifiers -framework ApplicationServices -framework IOKit \
    -I "$SOURCE/src" \
    "$SOURCE"/src/adapter/*.m "$SOURCE"/src/private/*.m "$SOURCE"/src/utility/*.m \
    "$ROOT/scripts/media_watch.m" \
    "$ROOT/scripts/hover_watch.m" \
    "$ROOT/scripts/system_metrics.m" \
    -o "$BUILD/MediaRemoteAdapter.framework/MediaRemoteAdapter"
  printf '%s\n' "$QQMUSIC_BUILD_SIGNATURE" > "$BUILD/native-signature"
fi
if [[ -f "$BUILD/runtime.json" ]]; then
  chmod 600 "$BUILD/runtime.json"
fi
python3 - "$BUILD/runtime.json" <<'PY'
import json, pathlib, shutil, sys
node = shutil.which('node')
if not node:
    raise SystemExit('tmux-qqmusic: Node.js 18+ is required (node was not found in PATH)')
target = pathlib.Path(sys.argv[1])
target.write_text(json.dumps({'python': sys.executable, 'node': node}))
(target.parent / 'python-path').write_text(sys.executable + '\n')
PY
