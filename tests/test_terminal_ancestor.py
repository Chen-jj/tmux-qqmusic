import ctypes
import struct
import sys
from pathlib import Path
import unittest
from unittest.mock import patch,MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from daemon import terminal_ancestor

class TerminalAncestorTests(unittest.TestCase):
    def library(self):
        lib=MagicMock()
        paths={38923:b'/opt/homebrew/bin/tmux',1137:b'/bin/zsh',1118:b'/usr/bin/login',977:b'/Applications/Ghostty.app/Contents/MacOS/ghostty'}
        def path(pid,buffer,size):
            buffer.value=paths.get(pid,b'');return len(buffer.value)
        def info(pid,flavor,arg,buffer,size):
            parent={38923:1137,1137:1118}.get(pid)
            if parent is None:return 0
            ctypes.memmove(buffer,b'\x00'*16+struct.pack('I',parent),20)
            return 136
        lib.proc_pidpath.side_effect=path;lib.proc_pidinfo.side_effect=info
        return lib

    def test_root_owned_login_uses_public_parent_fallback(self):
        with patch('daemon.ctypes.CDLL',return_value=self.library()),patch('daemon.subprocess.check_output',return_value='977\n') as ps:
            self.assertEqual(terminal_ancestor(38923),977)
            ps.assert_called_once_with(['/bin/ps','-p','1118','-o','ppid='],text=True,timeout=.5)

    def test_missing_login_parent_does_not_pick_an_arbitrary_app(self):
        with patch('daemon.ctypes.CDLL',return_value=self.library()),patch('daemon.subprocess.check_output',return_value=''):
            self.assertEqual(terminal_ancestor(38923),0)

if __name__=='__main__':unittest.main()
