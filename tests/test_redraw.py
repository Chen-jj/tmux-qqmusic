"""Visible clients receive every changed frame; callbacks cannot postpone frames."""
from pathlib import Path
import hashlib
import json
import os
import selectors
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from daemon import Service, DEFAULTS
from layout import FrameTicker, MediaClock, Timeline, Karaoke
from status_jobs import extract_jobs, restore_jobs, standard_provider


class StatusJobTests(unittest.TestCase):
    def test_status_script_receives_eof_and_finishes(self):
        service=Service.__new__(Service)
        service.selector=selectors.DefaultSelector()
        service.processes={}
        service.buffers={}
        self.addCleanup(service.selector.close)
        self.addCleanup(service.close_process,'status:test')
        process=service.launch('status:test',['/bin/sh','-c','cat; printf EOF'])
        output,_=process.communicate(timeout=1)
        self.assertEqual(output,b'EOF')

    def test_native_restart_resends_unchanged_hover_configuration(self):
        service=Service.__new__(Service)
        service.clients={'client':{'name':'client'}}
        service.options=dict(DEFAULTS)
        service.metadata={'playing':True,'title':'song','artist':'artist'}
        service.transport=None
        process=Mock()
        process.poll.return_value=None
        service.processes={'native':process}
        service.configure_hover()
        process.stdin.write.reset_mock()
        service.launch=Mock()
        service.connect_native()
        messages=[json.loads(call.args[0]) for call in process.stdin.write.call_args_list]
        self.assertEqual([message['type'] for message in messages],['hover_config','media_mode'])
        self.assertTrue(messages[0]['enabled'])

    def test_weather_uses_the_existing_cache_expiry(self):
        service=Service.__new__(Service)
        service.status_job_interval=5;service.status_providers={'WEATHER':'weather'}
        service.status_job_intervals={};service.status_job_due={};service.status_outputs={}
        service.control=Mock(return_value=True);service.clients={'/dev/ttys001':{}}
        with patch('daemon.time.time',return_value=1100),patch('daemon.time.monotonic',return_value=10):
            service.configure_weather(1000,15,'sunny')
        self.assertEqual(service.status_job_due['WEATHER'],810)
        self.assertEqual(service.status_job_intervals['WEATHER'],900)
        self.assertIn('set-environment -g WEATHER sunny',service.control.call_args.args[0])
        with patch('daemon.time.time',return_value=1100),patch('daemon.time.monotonic',return_value=10):
            service.configure_weather(1000,0)
        self.assertEqual(service.status_job_due['WEATHER'],10)
    def test_custom_status_scripts_keep_their_original_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'ram.sh';path.write_text('echo custom\n')
            self.assertIsNone(standard_provider(str(path)))
            signature=hashlib.sha256(path.read_bytes()).hexdigest()
            with patch.dict('status_jobs.KNOWN_SCRIPTS',{'ram.sh':(signature,'memory')}):
                self.assertEqual(standard_provider(str(path)),'memory')
                self.assertIsNone(standard_provider(str(path)+' --custom'))
                path.write_text('echo changed\n')
                self.assertIsNone(standard_provider(str(path)))

    def test_native_metrics_update_status_values_in_one_redraw(self):
        service=Service.__new__(Service)
        service.native_status_jobs={'CPU':'cpu','RAM':'memory','BATTERY':'battery'}
        service.cpu_percentage_format='%3.1f%%';service.status_outputs={};service.stats={}
        service.clients={'/dev/ttys001':{}};service.control=Mock(return_value=True)
        data={'cpu_percent':12.5,'memory_used_bytes':46*1073741824,'battery_percent':53}
        service.update_status_metrics(data)
        commands=service.control.call_args.args[0]
        self.assertIn('set-environment -g CPU 12.5%',commands)
        self.assertIn('set-environment -g RAM 46G',commands)
        self.assertIn('set-environment -g BATTERY 53%',commands)
        self.assertEqual(sum(command.startswith('refresh-client') for command in commands),1)
        service.update_status_metrics(data)
        self.assertEqual(service.control.call_count,1)

    def test_media_queries_only_change_mode_once(self):
        service=Service.__new__(Service)
        process=Mock();process.poll.return_value=None
        service.processes={'native':process}
        self.assertTrue(service.configure_media_mode(True))
        self.assertTrue(service.configure_media_mode(True))
        self.assertEqual(process.stdin.write.call_count,1)
        self.assertTrue(service.configure_media_mode(False))
        self.assertEqual(json.loads(process.stdin.write.call_args.args[0]),{'type':'media_mode','transport':False})
    def test_shell_jobs_are_cached_but_lyric_and_date_remain_dynamic(self):
        original = '#[fg=red]#(/weather.sh) #{QQMUSIC_WIDGET}%a #(echo $(date))'
        cached, jobs = extract_jobs(original)
        self.assertEqual(len(jobs), 2)
        self.assertNotIn('#(', cached)
        self.assertIn('#{QQMUSIC_WIDGET}%a', cached)
        self.assertEqual(restore_jobs(cached, jobs), original)

    def test_duplicate_jobs_share_cache_and_escaped_jobs_stay_literal(self):
        original = '##(literal) #(echo OK) #(echo OK)'
        cached, jobs = extract_jobs(original)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(cached.startswith('##(literal) '))
        self.assertEqual(restore_jobs(cached, jobs), original)

    def test_commands_using_tmux_context_keep_native_format_expansion(self):
        for command in ['echo "#{session_name}"', 'echo "#S:#W:#D"']:
            original='#('+command+') #(echo static)'
            cached,jobs=extract_jobs(original)
            self.assertTrue(cached.startswith('#('+command+') '))
            self.assertEqual(list(jobs.values()),['echo static'])
            self.assertEqual(restore_jobs(cached,jobs),original)

    def test_conditional_status_commands_do_not_run_outside_their_branch(self):
        for expression in ['#{?0,#(echo hidden),visible}',
                           '#{?#{==:#{session_name},work},#(echo work),other}']:
            original=expression+' #(echo static)'
            cached,jobs=extract_jobs(original)
            self.assertTrue(cached.startswith(expression+' '))
            self.assertEqual(list(jobs.values()),['echo static'])
            self.assertEqual(restore_jobs(cached,jobs),original)

    def test_status_output_changes_redraw_without_restarting_jobs(self):
        service = Service.__new__(Service)
        service.buffers = {'status:QQMUSIC_STATUS_TEST': b'first\nlast\n'}
        service.status_outputs = {}
        service.clients = {'/dev/ttys001':{}}
        service.control = Mock(return_value=True)
        service.legacy_lyric=False
        service.update_status_job('status:QQMUSIC_STATUS_TEST')
        self.assertEqual(service.control.call_args.args[0],
                         ['set-environment -g QQMUSIC_STATUS_TEST last', 'refresh-client -S -t /dev/ttys001'])
        service.update_status_job('status:QQMUSIC_STATUS_TEST')
        self.assertEqual(service.control.call_count, 1)


class FrameTickerTests(unittest.TestCase):
    def test_stop_request_wakes_an_idle_selector(self):
        service=Service.__new__(Service)
        service.stopping=False
        service.stop_reader,service.stop_writer=os.pipe()
        self.addCleanup(os.close,service.stop_reader)
        self.addCleanup(os.close,service.stop_writer)
        selector=selectors.DefaultSelector();self.addCleanup(selector.close)
        selector.register(service.stop_reader,selectors.EVENT_READ,'stop')
        service.request_stop()
        self.assertTrue(service.stopping)
        self.assertEqual(selector.select(.01)[0][0].data,'stop')
        self.assertEqual(os.read(service.stop_reader,1),b'x')
    def test_static_word_gaps_stop_animation_but_finish_the_last_frame(self):
        karaoke=Karaoke((1000,3000,'甲乙'),[[1000,1000,'甲'],[3000,1000,'乙']],30)
        karaoke.frame(1700)
        self.assertTrue(karaoke.moving(1800))
        karaoke.frame(1800)
        self.assertFalse(karaoke.moving(1800))
        self.assertFalse(karaoke.moving(2500))
        self.assertEqual(karaoke.next_change(2500),3000)
        self.assertTrue(karaoke.moving(3050))

    def test_unchanged_quantized_colors_reuse_the_frame(self):
        karaoke=Karaoke((1000,1000,'甲乙'),[[1000,1000,'甲乙']],30)
        first=karaoke.frame(1000)
        self.assertIs(karaoke.frame(1001),first)
        self.assertNotEqual(karaoke.frame(1500),first)
    def test_frequent_io_does_not_postpone_the_frame(self):
        ticker = FrameTicker()
        self.assertAlmostEqual(ticker.update(0, .016), .016)
        for now in [.001, .005, .010, .015]:
            self.assertAlmostEqual(ticker.update(now, .016), .016)
            self.assertFalse(ticker.consume(now))
        self.assertTrue(ticker.consume(.016))
        self.assertAlmostEqual(ticker.update(.017, .016), .032)

    def test_late_frames_are_skipped_without_a_busy_catchup_loop(self):
        ticker = FrameTicker()
        ticker.update(0, .016)
        self.assertTrue(ticker.consume(.1))
        self.assertAlmostEqual(ticker.deadline, .112)
        self.assertFalse(ticker.consume(.1))
        self.assertIsNone(ticker.update(.101, None))
        self.assertAlmostEqual(ticker.update(1, .016), 1.016)


class VisibleRedrawTests(unittest.TestCase):
    def test_changed_frame_redraws_each_visible_client(self):
        service = Service.__new__(Service)
        service.legacy_lyric=False
        service.clients = {'/dev/ttys001':{}, '/dev/ttys002':{}}
        service.options = dict(DEFAULTS)
        service.clock = MediaClock()
        service.clock.update_transport(1000, True, 1)
        service.timeline = Timeline([(0, 10000, '真实歌词')])
        service.lines = service.timeline.lines
        service.metadata = {'playing':True, 'title':'歌名', 'artist':'歌手'}
        service.transport = None
        service.using_transport_line = False
        service.hover_available = False
        service.reader = Mock(last_error='')
        service.word_timings = {}
        service.karaoke = None
        service.karaoke_key = None
        service.last_fields = {}
        service.stats = {'render_updates':0}
        service.last_snapshot = 0
        service.last_snapshot_line = None
        service.song_key = ('song',)
        service.control = Mock(return_value=True)
        service.current_snapshot = Mock(return_value={})
        service.snapshot = Path('/unused')
        with patch('daemon.time.monotonic', return_value=1), patch('daemon.atomic_json'):
            service.publish()
        commands = service.control.call_args.args[0]
        redraws = [command for command in commands if command.startswith('refresh-client')]
        self.assertEqual(redraws, ['refresh-client -S -t /dev/ttys001', 'refresh-client -S -t /dev/ttys002'])
        self.assertEqual(service.stats['render_updates'], 1)
        self.assertFalse(any(command.startswith('set-environment -g QQMUSIC_LYRIC ') for command in commands))
        self.assertTrue(any(command.startswith('set-environment -g QQMUSIC_WIDGET ') for command in commands))
        with patch('daemon.time.monotonic', return_value=1), patch('daemon.atomic_json'):
            service.publish()
        self.assertEqual(service.control.call_count, 1)
        with patch('daemon.time.monotonic', return_value=11), patch('daemon.atomic_json') as write:
            service.publish()
            write.assert_not_called()
        with patch('daemon.time.monotonic', return_value=31), patch('daemon.atomic_json') as write:
            service.publish()
            write.assert_called_once()


if __name__ == '__main__':
    unittest.main()
