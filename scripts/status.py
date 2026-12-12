#!/usr/bin/env python3
"""Read the resident service's last sample; no media query or decoder per render."""
from __future__ import annotations

import argparse
import json
import os
import socket as unix_socket
import time

from runtime import CACHE, current_socket, namespace, read_runtime


def live_snapshot(snapshot):
    """Fetch current state without increasing the resident service's disk writes."""
    path = snapshot.get('info_socket')
    if not path:
        return snapshot
    try:
        with unix_socket.socket(unix_socket.AF_UNIX, unix_socket.SOCK_STREAM) as connection:
            connection.settimeout(.2)
            connection.connect(path)
            connection.sendall(b'{"type":"snapshot"}\n')
            buffer = b''
            while b'\n' not in buffer:
                data = connection.recv(65536)
                if not data:
                    break
                buffer += data
                if len(buffer) > 262144:
                    return snapshot
        fresh = json.loads(buffer)
        if isinstance(fresh, dict) and fresh.get('pid') == snapshot['pid'] and isinstance(fresh.get('diagnostic'), dict):
            return fresh
    except (OSError, ValueError, TypeError):
        pass
    return snapshot


def read_snapshot():
    socket = current_socket(read_runtime())
    snapshot = json.loads((CACHE/('state-'+namespace(socket)+'.json')).read_text())
    os.kill(snapshot['pid'],0)
    snapshot = live_snapshot(snapshot)
    diagnostic = snapshot['diagnostic']
    position = snapshot.get('clock_position')
    if position is not None:
        # Python 3.9 on macOS has a per-process monotonic origin. Only the
        # resident scheduler uses that clock; diagnostic readers use epoch time.
        elapsed=max(0,time.time()-snapshot.get('anchor_wall',time.time()))*1000
        limit=snapshot.get('clock_extrapolation')
        if limit is not None:elapsed=min(elapsed,limit)
        diagnostic['position_ms'] = round(position+elapsed*snapshot['clock_rate'])
    return snapshot


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--json',action='store_true')
    args=parser.parse_args()
    try:
        snapshot=read_snapshot()
        if args.json:
            print(json.dumps(snapshot['diagnostic'],ensure_ascii=False))
        else:
            fields=snapshot['fields']
            print(fields['@qqmusic-mark']+' '+fields['@qqmusic-title']+' │ '+fields['@qqmusic-artist']+' │ '+fields['@qqmusic-lyric'])
    except (OSError,ValueError,KeyError):
        print(json.dumps({'state':'service_not_running'},ensure_ascii=False) if args.json else '♫ QQ音乐歌词未连接')


if __name__=='__main__':
    main()
