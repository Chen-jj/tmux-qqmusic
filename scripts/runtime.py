"""Shared runtime paths, configuration and private snapshot storage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

from layout import normalize_lyric_width

ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = Path.home() / 'Library/Containers/com.tencent.QQMusicMac/Data/Library/Application Support/QQMusicMac'
CACHE = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache'))) / 'tmux-qqmusic'
DEFAULTS = {'title_width': 24, 'artist_width': 18, 'lyric_width': 30, 'offset_ms': 0, 'prefix': '♫'}
SUBSCRIPTION = '#{@qqmusic-title-width}|#{@qqmusic-artist-width}|#{@qqmusic-max-width}|#{@qqmusic-offset-ms}|#{@qqmusic-prefix}'


def settings(value):
    result = dict(DEFAULTS)
    for key, low, high in [('title_width', 8, 80), ('artist_width', 8, 60), ('offset_ms', -5000, 5000)]:
        try:
            result[key] = max(low, min(high, int(value.get(key, result[key]))))
        except (TypeError, ValueError):
            pass
    result['lyric_width'] = normalize_lyric_width(value.get('lyric_width', result['lyric_width']))
    result['prefix'] = str(value.get('prefix') or result['prefix'])
    return result


def read_runtime():
    return json.loads((ROOT / 'build/runtime.json').read_text())


def current_socket(runtime):
    return os.environ.get('TMUX', '').split(',')[0] or runtime.get(
        'socket_path', '/private/tmp/tmux-' + str(os.getuid()) + '/default')


def tmux_command(socket, *args):
    return ['tmux', '-S', socket, *args]


def namespace(socket):
    return hashlib.sha256(socket.encode()).hexdigest()[:12]


def atomic_json(path, value):
    """Publish complete JSON with mode 0600, including when replacing old files."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.' + path.name + '-', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
