"""Protocol and clock regressions for QQ's millisecond UI progress stream."""
import json
from pathlib import Path
import selectors
import socket
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from daemon import Service
from layout import MediaClock, Timeline
from transport import QQTransport


def packet(**value):
    return (json.dumps(value, ensure_ascii=False)+'\n').encode()


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.transport = QQTransport(Mock(), 19443)

    def login(self):
        self.transport.feed(packet(reply='login', code=0))

    def song(self, title='曲名'):
        return packet(notify='song', data=dict(title=title, singer='歌手', album='专辑'))

    def test_login_only_subscribes_and_closes_on_write_failure(self):
        sock = Mock()
        with patch('transport.socket.create_connection', return_value=sock):
            QQTransport.connect(19443)
        sent = json.loads(sock.sendall.call_args.args[0])
        self.assertEqual(sent['cmd'], 'login')
        self.assertTrue(sock.sendall.call_args.args[0].endswith(b'\n'))
        sock.sendall.side_effect = OSError('closed')
        with patch('transport.socket.create_connection', return_value=sock):
            with self.assertRaises(OSError):
                QQTransport.connect(19443)
        sock.close.assert_called_once()

    def test_fragmented_unicode_and_coalesced_initial_notifications(self):
        data = packet(reply='login', code=0)+self.song()+packet(notify='status', data={'value':3})+packet(
            notify='progress', data={'playtime':216949, 'duration':294693})
        changed = set()
        for byte in data:
            changed |= self.transport.feed(bytes([byte]))
        self.assertEqual(changed, {'song', 'status', 'progress'})
        self.assertTrue(self.transport.active)
        self.assertEqual(self.transport.position, 216949)
        self.assertEqual(self.transport.metadata['durationMicros'], 294693000)

    def test_new_song_discards_old_progress_and_karaoke(self):
        self.login()
        self.transport.feed(self.song()+packet(notify='progress', data={'playtime':7001, 'duration':9000})+
                            packet(notify='lyric', data={'text':'第一句', 'karaoke':[]}))
        serial = self.transport.song_serial
        self.transport.feed(self.song('下一首'))
        self.assertFalse(self.transport.active)
        self.assertIsNone(self.transport.position)
        self.assertEqual(self.transport.lyric, {})
        self.assertEqual(self.transport.song_serial, serial+1)

    def test_only_real_playing_status_advances(self):
        self.login()
        for status in [2, 4, 5, 3]:
            self.transport.feed(packet(notify='status', data={'value':status}))
            self.assertEqual(self.transport.metadata['playing'], status == 3)

    def test_invalid_progress_does_not_replace_valid_clock(self):
        self.login()
        self.transport.feed(packet(notify='progress', data={'playtime':1234, 'duration':5000}))
        for invalid in [True, -1, float('nan'), float('inf'), '1234', 10**400, 1.1e308]:
            self.assertEqual(self.transport.feed(packet(notify='progress', data={'playtime':invalid, 'duration':5000})), set())
            self.assertEqual(self.transport.position, 1234)

    def test_deep_json_is_a_rejected_protocol_message(self):
        self.login()
        with self.assertRaises(ValueError):
            self.transport.feed(b'['*1100+b'0'+b']'*1100+b'\n')

    def test_oversized_word_times_are_discarded(self):
        self.login()
        for field in ('start','duration'):
            for invalid in (10**400,10**308):
                word={'text':'test','start':0,'duration':1000}
                word[field]=invalid
                self.transport.feed(packet(notify='lyric',data={'text':'test','karaoke':[word]}))
                self.assertEqual(self.transport.lyric['karaoke'],[])

    def test_deep_info_request_closes_only_the_request(self):
        service=Service.__new__(Service)
        connection=Mock()
        connection.recv.return_value=b'['*1100+b'0'+b']'*1100+b'\n'
        service.request_buffers={connection:b''}
        service.response_buffers={}
        service.close_request=Mock()
        service.request_event(connection)
        service.close_request.assert_called_once_with(connection)

    def test_untrusted_notifications_and_failed_login_are_rejected(self):
        self.transport.feed(self.song())
        self.assertNotIn('title', self.transport.metadata)
        with self.assertRaises(ValueError):
            self.transport.feed(packet(reply='login', code=1))


class ExactClockTests(unittest.TestCase):
    def test_duplicate_tick_after_new_line_does_not_restore_previous_line(self):
        clock=MediaClock()
        timeline=Timeline([(0,10000,'上一句'),(1090,10000,'下一句')])
        clock.update_transport(1000,True,0)
        self.assertEqual(timeline.at(clock.at(.095)),'下一句')
        clock.update_transport(1000,True,.1)
        self.assertEqual(timeline.at(clock.at(.1)),'下一句')
        self.assertAlmostEqual(clock.at(100),1096)
        clock.update_transport(1060,True,.2)
        self.assertEqual(timeline.at(clock.at(.2)),'下一句')

    def test_small_backwards_tick_holds_without_extending_prediction(self):
        clock=MediaClock()
        clock.update_transport(1000,True,0)
        projected=clock.at(.1)
        clock.update_transport(998,True,.1)
        self.assertEqual(clock.at(.1),projected)
        self.assertEqual(clock.at(100),projected)
        self.assertFalse(clock.can_advance(.1))
        self.assertEqual(clock.held_corrections,1)
        clock.update_transport(1020,True,.12)
        self.assertGreaterEqual(clock.at(.12),projected)
        self.assertEqual(clock.at(100),1116)

    def test_cumulative_backwards_seek_resets_instead_of_holding_forever(self):
        clock=MediaClock()
        clock.update_transport(2000,True,0)
        clock.update_transport(1900,True,.1)
        clock.update_transport(1800,True,.2)
        self.assertEqual(clock.at(.2),2096)
        clock.update_transport(1700,True,.3)
        self.assertEqual(clock.at(.3),1700)

    def test_subsecond_anchor_and_bounded_extrapolation(self):
        clock = MediaClock()
        clock.update_transport(216949, True, 10)
        self.assertAlmostEqual(clock.at(10.016), 216965)
        self.assertEqual(clock.at(100), 217045)
        self.assertFalse(clock.can_advance(10.1))
        self.assertFalse(clock.can_reach(217046))

    def test_socket_jitter_uses_observed_delay_without_exceeding_cap(self):
        clock = MediaClock()
        clock.update_transport(1000, True, 10)
        clock.update_transport(1100, True, 10.12)
        self.assertAlmostEqual(clock.at(10.12), 1120)
        self.assertAlmostEqual(clock.at(100), 1196)
        clock.update_transport(1200, True, 10.2)
        self.assertAlmostEqual(clock.at(10.2), 1200)

    def test_pause_resume_and_seek_reset_jitter_baseline(self):
        clock = MediaClock()
        clock.update_transport(1000, True, 10)
        clock.transport_status(False, 10.05)
        self.assertAlmostEqual(clock.at(100), 1050)
        clock.transport_status(True, 100)
        clock.update_transport(1050, True, 100.01)
        self.assertAlmostEqual(clock.at(100.01), 1050)
        clock.update_transport(200, True, 100.1)
        self.assertEqual(clock.at(100.1), 200)
        clock.update_transport(40000, True, 100.2)
        self.assertEqual(clock.at(100.2), 40000)


class ServiceClockTests(unittest.TestCase):
    def setUp(self):
        self.service = Service.__new__(Service)
        self.service.transport = QQTransport(Mock(), 19443)
        self.service.transport.feed(packet(reply='login', code=0))
        self.service.clock = MediaClock()
        self.service.clock.update_transport(9999, True, 1)
        self.service.song_key = ('old',)
        self.service.lines = [(0, 9000, '旧歌词')]
        self.service.timeline = Timeline(self.service.lines)
        self.service.karaoke = None
        self.service.stats = {}
        self.service.metadata = {}
        self.service.load_lyrics = Mock()
        self.service.publish = Mock()
        self.service.configure_hover = Mock()

    def test_song_before_progress_clears_old_clock_and_waits_for_exact_anchor(self):
        changed = self.service.transport.feed(packet(notify='song', data=dict(title='新曲', singer='歌手', album='专辑')))
        self.service.transport_events(changed, 2)
        self.assertIsNone(self.service.clock.at(2))
        self.assertEqual(self.service.lines, [])
        self.service.load_lyrics.assert_not_called()
        changed = self.service.transport.feed(packet(notify='status', data={'value':3})+
                    packet(notify='progress', data={'playtime':1234, 'duration':9000}))
        self.service.transport_events(changed, 2.01)
        self.assertEqual(self.service.clock.at(2.01), 1234)
        self.service.load_lyrics.assert_called_once()

    def test_mediaremote_cannot_override_transport_after_login(self):
        self.service.native_event(dict(bundleIdentifier='com.tencent.QQMusicMac', title='旧曲',
                                       elapsedTimeMicros=1000000, playing=True))
        self.assertEqual(self.service.clock.source, 'qq-transport')
        self.assertEqual(self.service.clock.position, 9999)
        self.service.publish.assert_not_called()

    def test_repeated_playing_status_does_not_reset_clock_at_a_line_boundary(self):
        service=self.service
        initial=service.transport.feed(packet(notify='song', data=dict(title='歌曲', singer='歌手', album='专辑'))+
            packet(notify='status',data={'value':3})+packet(notify='progress',data={'playtime':1000,'duration':9000}))
        service.transport_events(initial,0)
        timeline=Timeline([(0,10000,'上一句'),(1090,10000,'下一句')])
        self.assertEqual(timeline.at(service.clock.at(.095)),'下一句')
        changed=service.transport.feed(packet(notify='status',data={'value':3})+
            packet(notify='progress',data={'playtime':1000,'duration':9000}))
        service.transport_events(changed,.1)
        self.assertEqual(timeline.at(service.clock.at(.1)),'下一句')
        previous=service.clock.transport_previous
        changed=service.transport.feed(packet(notify='status',data={'value':3}))
        service.transport_events(changed,.11)
        self.assertEqual(service.clock.transport_previous,previous)

    def test_snapshot_reply_uses_current_clock_without_disk_writes(self):
        service = self.service
        service.selector = selectors.DefaultSelector()
        service.request_buffers = {}
        service.response_buffers = {}
        service.request_deadlines = {}
        service.current_snapshot = Mock(return_value={'diagnostic':{'position_ms':1234}})
        server, client = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(service.selector.close)
        server.setblocking(False)
        service.request_buffers[server] = b''
        service.selector.register(server, selectors.EVENT_READ, 'request')
        client.sendall(b'{"type":"snap')
        service.request_event(server)
        service.current_snapshot.assert_not_called()
        client.sendall(b'shot"}\n')
        service.request_event(server)
        service.request_event(server)
        self.assertEqual(json.loads(client.recv(4096))['diagnostic']['position_ms'], 1234)
        self.assertEqual(service.request_buffers, {})


if __name__ == '__main__':
    unittest.main()
