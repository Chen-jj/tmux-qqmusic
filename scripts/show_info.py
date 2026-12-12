#!/usr/bin/env python3
"""Send a local info request; the native nonactivating panel owns the UI."""
import json
import socket
import sys
from status import read_snapshot

try:
    snapshot=read_snapshot()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(1)
        connection.connect(snapshot['info_socket'])
        connection.sendall((json.dumps({'type':'show_info','client':sys.argv[1]})+'\n').encode())
except (OSError,KeyError,ValueError,IndexError):
    pass
