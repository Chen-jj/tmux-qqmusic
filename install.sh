#!/usr/bin/env bash
set -euo pipefail
SOURCE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
DEST="${1:-$HOME/.tmux/plugins/tmux-qqmusic}"
CONFIG="${2:-$HOME/.tmux.conf}"
mkdir -p "$DEST"
DEST=$(cd -- "$DEST" && pwd)
if [[ "$SOURCE" != "$DEST" ]]; then
  /usr/bin/rsync -a --exclude=.git --exclude=.github --exclude=build \
    --exclude='*.log' --exclude=__pycache__ --exclude='*.pyc' --exclude=.DS_Store \
    --exclude=.env --exclude='.env.*' --exclude=.agents --exclude=.codex \
    --exclude=.trae --exclude=.aws "$SOURCE/" "$DEST/"
fi
chmod +x "$DEST/qqmusic.tmux" "$DEST/scripts/"*.sh "$DEST/install.sh"
"$DEST/scripts/build.sh"
IFS= read -r QQMUSIC_PYTHON < "$DEST/build/python-path"
"$QQMUSIC_PYTHON" - "$CONFIG" "$DEST" <<'PY'
from datetime import datetime
from pathlib import Path
import re, shlex, shutil, sys
config, dest = Path(sys.argv[1]).expanduser(), Path(sys.argv[2])
config.parent.mkdir(parents=True,exist_ok=True)
original = config.read_text() if config.exists() else ''
start, end = '# BEGIN tmux-qqmusic', '# END tmux-qqmusic'
block = start + '\nrun-shell ' + shlex.quote(shlex.quote(str(dest / 'qqmusic.tmux'))) + '\n' + end + '\n'
pattern = re.compile(r'^# BEGIN tmux-qqmusic\n.*?^# END tmux-qqmusic\n?',re.M|re.S)
updated = pattern.sub(lambda _: block,original) if pattern.search(original) else original.rstrip('\n') + '\n\n' + block
if updated != original:
    if config.exists():
        backup = Path(str(config) + '.qqmusic-backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        shutil.copy2(config,backup)
        print('Original tmux config backed up to:',backup)
    config.write_text(updated)
print('Installed tmux-qqmusic in:',dest)
PY
if tmux list-sessions >/dev/null 2>&1; then
  "$DEST/qqmusic.tmux"
fi
