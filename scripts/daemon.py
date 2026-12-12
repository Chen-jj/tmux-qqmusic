#!/usr/bin/env python3
"""Persistent media events, in-memory lyrics, and boundary-driven tmux updates."""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import struct
import socket as unix_socket
import sqlite3
import subprocess
import sys
import time

from layout import MediaClock, Timeline, Karaoke, FrameTicker, field, singing_lines, normalize_lyric_width
from lyrics import LyricReader
from transport import QQTransport,PORTS

from runtime import ROOT, DATA_ROOT, CACHE, DEFAULTS, SUBSCRIPTION, settings, tmux_command, namespace, atomic_json, read_runtime
from status_jobs import StatusJobsMixin


def terminal_ancestor(pid):
    """Walk a client once; root-owned login needs ps's public PPID fallback."""
    lib=ctypes.CDLL('/usr/lib/libproc.dylib')
    seen=set()
    for _ in range(16):
        if pid<=1 or pid in seen:
            break
        seen.add(pid)
        path=ctypes.create_string_buffer(4096)
        lib.proc_pidpath(pid,path,len(path))
        if b'.app/Contents/MacOS/' in path.value:
            return pid
        info=ctypes.create_string_buffer(256)
        size=lib.proc_pidinfo(pid,3,0,info,len(info))
        if size>=20:
            pid=struct.unpack_from('I',info.raw,16)[0]
        else:
            try:
                value=subprocess.check_output(['/bin/ps','-p',str(pid),'-o','ppid='],text=True,timeout=.5).strip()
                pid=int(value)
            except (OSError,ValueError,subprocess.TimeoutExpired,subprocess.CalledProcessError):
                break
    return 0


class Service(StatusJobsMixin):
    def __init__(self, socket, initial):
        self.socket = socket
        self.options = settings(initial)
        self.selector = selectors.DefaultSelector()
        self.stop_reader,self.stop_writer=os.pipe()
        os.set_blocking(self.stop_reader,False)
        os.set_blocking(self.stop_writer,False)
        self.selector.register(self.stop_reader,selectors.EVENT_READ,'stop')
        self.processes = {}
        self.buffers = {}
        runtime = read_runtime()
        self.reader = LyricReader(DATA_ROOT, CACHE, runtime['node'])
        self.status_jobs = runtime.get('status_jobs', {})
        self.status_job_interval = runtime.get('status_job_interval', 5)
        self.next_status_jobs = 0.0
        self.status_outputs = {}
        self.native_status_jobs = runtime.get('native_status_jobs', {})
        self.status_job_intervals = runtime.get('status_job_intervals', {})
        self.status_providers = runtime.get('status_providers', {})
        self.autosave_interval = runtime.get('autosave_interval',15)
        self.autosave_last = runtime.get('autosave_last',0)
        self.status_job_due = {}
        self.configure_weather(runtime.get('weather_last',0),runtime.get('weather_interval',15))
        self.cpu_percentage_format = runtime.get('cpu_percentage_format', '%3.1f%%')
        self.legacy_lyric = runtime.get('legacy_lyric', True)
        self.metadata = {}
        self.clock = MediaClock()
        self.timeline = Timeline([])
        self.lines = []
        self.song_key = None
        self.last_fields = {}
        self.stopping = False
        self.next_cache_check = 0.0
        self.next_native_restart = 0.0
        self.next_control_restart = 0.0
        self.last_cache_version = None
        self.stats = {'native_events': 0, 'lyric_loads': 0, 'render_updates': 0, 'control_commands': 0,
                      'max_scheduler_late_ms': 0.0, 'last_scheduler_late_ms': 0.0}
        self.snapshot = CACHE / ('state-' + namespace(socket) + '.json')
        self.word_timings = {}
        self.karaoke = None
        self.karaoke_key = None
        self.clients = {}
        self.terminal_cache = {}
        self.next_client_check = 0.0
        self.hover_available = False
        self.last_snapshot = 0.0
        self.last_snapshot_line = None
        self.info_socket_path = CACHE / ('info-'+namespace(socket)+'.sock')
        self.info_listener = unix_socket.socket(unix_socket.AF_UNIX,unix_socket.SOCK_STREAM)
        if self.info_socket_path.exists():
            self.info_socket_path.unlink()
        self.info_listener.bind(str(self.info_socket_path))
        os.chmod(self.info_socket_path,0o600)
        self.info_listener.listen(4)
        self.info_listener.setblocking(False)
        self.selector.register(self.info_listener,selectors.EVENT_READ,'info')
        self.request_buffers = {}
        self.response_buffers = {}
        self.request_deadlines = {}
        self.transport=None
        self.transport_port_index=0
        self.next_transport=0.0
        self.native_metadata={}
        self.using_transport_line=False

    def request_stop(self):
        self.stopping=True
        try:os.write(self.stop_writer,b'x')
        except OSError:pass

    def launch(self, name, command):
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL if name.startswith('status:') else subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        os.set_blocking(process.stdout.fileno(), False)
        self.processes[name] = process
        self.buffers[name] = b''
        self.selector.register(process.stdout, selectors.EVENT_READ, name)
        return process

    def control(self, commands):
        process = self.processes.get('control')
        if process is None or process.poll() is not None:
            return False
        try:
            process.stdin.write(('\n'.join(commands) + '\n').encode())
            self.stats['control_commands'] += len(commands)
            return True
        except (BrokenPipeError, OSError):
            return False

    def redraw_commands(self):
        # A command issued by the control client otherwise redraws only itself.
        targets=tuple(self.clients)
        if targets!=getattr(self,'_redraw_targets',None):
            self._redraw_targets=targets
            self._redraw_commands=['refresh-client -S -t '+shlex.quote(name) for name in targets]
        return self._redraw_commands

    def connect_control(self):
        self.launch('control', tmux_command(self.socket, '-C', 'attach-session', '-f', 'no-output,ignore-size'))
        self.control(['refresh-client -B ' + shlex.quote('qqmusic-config::' + SUBSCRIPTION)])
        if 'continuum' in self.status_providers.values():
            self.control(['refresh-client -B '+shlex.quote('qqmusic-autosave::#{@continuum-save-interval}|#{@continuum-save-last-timestamp}')])
        if 'weather' in self.status_providers.values():
            self.control(['refresh-client -B '+shlex.quote('qqmusic-weather::#{@weather-previous-update-time}|#{@tmux-weather-interval}|#{@weather-previous-value}')])
        self.last_fields = {}

    def connect_native(self):
        self.launch('native', ['/usr/bin/perl', str(ROOT / 'scripts/media_watch.pl'), str(ROOT / 'build/MediaRemoteAdapter.framework')])
        self.native_mode=None
        self.hover_config=None
        self.configure_hover()
        self.configure_media_mode(bool(self.transport and self.transport.active))

    def configure_media_mode(self, transport):
        if getattr(self,'native_mode',None)==transport:return True
        process=getattr(self,'processes',{}).get('native')
        if not process or process.poll() is not None:return False
        try:
            process.stdin.write((json.dumps({'type':'media_mode','transport':transport})+'\n').encode())
            self.native_mode=transport
            return True
        except (OSError,BrokenPipeError):return False

    def connect_transport(self):
        for _ in range(1 if self.metadata else len(PORTS)):
            port=PORTS[self.transport_port_index%len(PORTS)]
            self.transport_port_index+=1
            try:
                self.transport=QQTransport.connect(port)
                self.selector.register(self.transport.socket,selectors.EVENT_READ,'transport')
                break
            except OSError:
                self.transport=None
        self.next_transport=time.monotonic()+(.5 if self.metadata else 5)

    def disconnect_transport(self):
        if self.transport:
            self.selector.unregister(self.transport.socket)
            self.transport.close()
            self.transport=None
        self.next_transport=time.monotonic()+.5
        if self.configure_media_mode(False):
            now=time.monotonic()
            self.clock.position=self.clock.at(now)
            self.clock.anchor=now
            self.clock.rate=0
            self.publish()
        else:
            self.native_event(self.native_metadata)

    def use_transport_line(self):
        if not self.transport or not self.transport.lyric.get('text'):
            return
        value=self.transport.lyric
        words=[[x['start'],x['duration'],x['text']] for x in value['karaoke']]
        start=min((x[0] for x in words),default=int(self.transport.position or 0))
        end=max((x[0]+x[1] for x in words),default=start+5000)
        self.lines=singing_lines([(start,end-start,value['text'])],self.metadata.get('title',''),self.metadata.get('artist',''))
        self.timeline=Timeline(self.lines)
        self.word_timings={str(start):words}
        self.karaoke=None
        self.using_transport_line=True

    def transport_events(self,changed,receipt):
        if not self.transport.logged_in or not self.transport.metadata.get('title'):return
        if 'progress' in changed:
            self.stats['transport_progress_events']=self.stats.get('transport_progress_events',0)+1
        metadata=dict(self.transport.metadata)
        key=MediaClock.key(metadata)
        new_song=key!=self.song_key
        playing_changed=bool(metadata.get('playing'))!=bool(self.metadata.get('playing'))
        if not self.transport.active:
            self.metadata=metadata
            if new_song:
                self.song_key=key
                self.lines=[]
                self.timeline=Timeline([])
                self.karaoke=None
                self.clock.position=None
                self.clock.rate=0
                self.clock.source='qq-transport'
            self.configure_hover()
            self.publish()
            return
        self.configure_media_mode(True)
        previous=self.clock.at(receipt)
        if 'progress' in changed:
            self.clock.update_transport(self.transport.position,metadata.get('playing'),receipt,
                                        reset=new_song or playing_changed)
            self.stats['clock_held_corrections']=self.clock.held_corrections
        elif 'status' in changed and playing_changed:
            self.clock.transport_status(metadata.get('playing'),receipt)
        current=self.clock.at(receipt)
        if previous is not None and current is not None and current<previous-250:self.karaoke=None
        self.metadata=metadata
        if new_song:
            self.song_key=key
            self.lines=[]
            self.timeline=Timeline([])
            self.load_lyrics(receipt)
        elif (not self.lines or self.using_transport_line) and 'lyric' in changed:
            self.use_transport_line()
        if new_song or 'status' in changed or 'song' in changed:self.configure_hover()
        self.publish()

    def configure_hover(self):
        process = self.processes.get('native')
        if process and process.poll() is None:
            try:
                value={'type':'hover_config','clients':list(self.clients.values()),
                                    'width':self.options['lyric_width']+2,'enabled':bool(self.metadata.get('playing')),
                                    'title':self.metadata.get('title',''),
                                    'artist':self.metadata.get('artist','')}
                if value==getattr(self,'hover_config',None):return
                process.stdin.write((json.dumps(value)+'\n').encode())
                self.hover_config=value
            except (BrokenPipeError,OSError):
                pass

    def show_info(self, request):
        client=self.clients.get(request.get('client'))
        process=self.processes.get('native')
        if not client or not process or process.poll() is not None:
            return
        value={'type':'hover_show','client':client,'title':self.metadata.get('title',''),
               'artist':self.metadata.get('artist','')}
        try:
            process.stdin.write((json.dumps(value)+'\n').encode())
        except (OSError,BrokenPipeError):
            pass

    def load_lyrics(self, now):
        if not self.metadata:
            self.lines = []
            self.timeline = Timeline([])
            return
        song = dict(self.metadata)
        song['duration'] = song.get('durationMicros', 0) / 1_000_000
        self.lines = singing_lines(self.reader.get_lines(song),song.get('title',''),song.get('artist',''))
        self.using_transport_line=False
        self.word_timings = self.reader.word_timings
        self.timeline = Timeline(self.lines)
        self.karaoke = None
        self.stats['lyric_loads'] += 1
        self.next_cache_check = now + (10 if self.lines else 2)
        if self.reader._connection:
            self.last_cache_version = self.reader._connection.execute('PRAGMA data_version').fetchone()[0]
        if not self.lines:self.use_transport_line()

    def native_event(self, metadata):
        if not isinstance(metadata, dict):
            return
        if metadata and metadata.get('bundleIdentifier') != 'com.tencent.QQMusicMac':
            return
        self.native_metadata=metadata
        if self.transport and self.transport.logged_in:return
        if metadata and not self.transport:
            self.next_transport=0
            self.transport_port_index=0
        now = time.monotonic()
        key = MediaClock.key(metadata)
        previous_position=self.clock.at(now)
        self.clock.update(metadata, time.time(), now)
        new_position=self.clock.at(now)
        if previous_position is not None and new_position is not None and new_position<previous_position-250:
            self.karaoke=None
        self.metadata = metadata
        self.configure_hover()
        self.stats['native_events'] += 1
        if key != self.song_key:
            self.song_key = key
            self.lines = []
            self.timeline = Timeline([])
            self.load_lyrics(now)
        self.publish()

    def consume(self, name, line):
        if name == 'native':
            try:
                value=json.loads(line)
                if value.get('type')=='status_metrics':
                    self.update_status_metrics(value)
                elif value.get('type')=='hover_enter':
                    self.stats['hover_popups']=self.stats.get('hover_popups',0)+1
                    self.stats['hover_panel_visible']=bool(value.get('panel_visible'))
                    self.stats['hover_visible']=True
                    self.stats['hover_trigger']=value.get('trigger','hover')
                    self.stats['hover_dwell_ms']=value.get('dwell_ms')
                    self.last_snapshot=0
                    self.publish()
                elif value.get('type')=='hover_leave':
                    self.stats['hover_visible']=False
                    self.last_snapshot=0
                    self.publish()
                elif value.get('type')=='hover_capability':
                    self.hover_available=bool(value.get('accessibility')) and bool(value.get('monitor'))
                    self.publish()
                elif value.get('type')=='hover_poll':
                    self.stats['hover_poll_ms']=value.get('poll_ms',1000)
                elif value.get('type')=='hover_geometry':
                    self.stats['hover_regions']=value.get('regions',0)
                    if 'poll_ms' in value:self.stats['hover_poll_ms']=value['poll_ms']
                    self.stats['hover_region_boxes']=value.get('boxes',[])
                    self.stats['hover_debug']=value.get('debug',[])
                    self.last_snapshot=0
                    self.publish()
                elif value.get('type')=='hover_status':
                    self.stats['hover_reason']=value.get('reason','unknown')
                    self.last_snapshot=0
                    self.publish()
                else:
                    self.native_event(value)
            except (ValueError, TypeError, OSError, sqlite3.Error):
                pass
        elif line.startswith('QQCLIENT|'):
            parts=line.split('|',7)
            if len(parts)==8:
                try:
                    client={'pid':int(parts[1]),'columns':int(parts[2]),'rows':int(parts[3]),
                            'cell_width':int(parts[4] or 0),'cell_height':int(parts[5] or 0),
                            'name':parts[6],'title':parts[7]}
                    if client['columns']>0 and client['rows']>0:
                        if client['pid'] not in self.terminal_cache:
                            if len(self.terminal_cache)>=32:self.terminal_cache.pop(next(iter(self.terminal_cache)))
                            self.terminal_cache[client['pid']]=terminal_ancestor(client['pid'])
                        client['terminal_pid']=self.terminal_cache[client['pid']]
                        self.clients[client['name']]=client
                        self.configure_hover()
                        self.control(['refresh-client -S -t '+shlex.quote(client['name'])])
                except ValueError:
                    pass
        elif line.startswith('%subscription-changed qqmusic-config ') and ' : ' in line:
            values = line.split(' : ', 1)[1].split('|', 4)
            if len(values) == 5:
                self.options = settings(dict(zip(('title_width', 'artist_width', 'lyric_width', 'offset_ms', 'prefix'), values)))
                self.karaoke = None
                self.configure_hover()
                self.publish()
        elif line.startswith('%subscription-changed qqmusic-autosave ') and ' : ' in line:
            values=line.split(' : ',1)[1].split('|')
            if len(values)==2:
                try:self.autosave_interval,self.autosave_last=int(values[0] or 15),int(values[1] or 0)
                except ValueError:self.autosave_interval=0
        elif line.startswith('%subscription-changed qqmusic-weather ') and ' : ' in line:
            values=line.split(' : ',1)[1].split('|',2)
            if len(values)==3:self.configure_weather(*values)

    def frame_state(self, position):
        metadata = self.metadata
        index=-1
        if not metadata:
            state, lyric = 'not_running', ''
        elif position is None:
            state, lyric = 'waiting_for_clock', '正在同步歌词'
        elif not self.lines:
            state, lyric = 'no_lyrics', '暂无歌词'
        else:
            state = 'playing' if metadata.get('playing') else 'paused'
            index=self.timeline.index(position+self.options['offset_ms'])
            lyric=self.timeline.lines[index][2] if index>=0 else '♪'
        return state,lyric,index

    def diagnostic(self, now):
        position=self.clock.at(now)
        metadata=self.metadata
        state,lyric,_=self.frame_state(position)
        return {'state': state, 'title': metadata.get('title', ''), 'artist': metadata.get('artist', ''),
                'album': metadata.get('album', ''), 'playing': bool(metadata.get('playing')),
                'position_ms': round(position) if position is not None else None, 'line': lyric,
                'line_count': len(self.lines), 'offset_ms': self.options['offset_ms'],
                'clock_source':self.clock.source,'transport_port':self.transport.port if self.transport else None,
                'lyrics_source':'transport-current-line' if self.using_transport_line else 'local-qrc',
                'hover_available': self.hover_available,'client_count':len(self.clients),
                'lyrics_error': self.reader.last_error, 'stats': dict(self.stats)}

    def current_snapshot(self, now=None, diagnostic=None, fields=None):
        now = time.monotonic() if now is None else now
        if diagnostic is None:
            diagnostic = self.diagnostic(now)
            diagnostic['word_timing'] = bool(self.karaoke and self.karaoke.has_words)
            diagnostic['viewport_cells'] = self.karaoke.viewport(
                (self.clock.at(now) or 0)+self.options['offset_ms']) if self.karaoke else 0
        remaining = self.clock.extrapolation
        if remaining is not None:
            remaining = max(0, remaining - max(0, now-self.clock.anchor)*1000)
        return {'pid': os.getpid(), 'root': str(ROOT), 'socket': self.socket,
                'updated_at': time.time(), 'anchor_wall': time.time(),
                'clock_position': self.clock.at(now), 'clock_rate': self.clock.rate,
                'clock_extrapolation': remaining,
                'info_socket': str(self.info_socket_path),
                'diagnostic': diagnostic,
                'fields': self.last_fields if fields is None else fields}

    def close_request(self, connection):
        try:
            self.selector.unregister(connection)
        except (KeyError, ValueError):
            pass
        self.request_buffers.pop(connection, None)
        self.response_buffers.pop(connection, None)
        self.request_deadlines.pop(connection, None)
        connection.close()

    def request_event(self, connection):
        try:
            if connection in self.response_buffers:
                response = self.response_buffers[connection]
                sent = connection.send(response)
                if not sent:
                    self.close_request(connection)
                elif sent == len(response):
                    self.close_request(connection)
                else:
                    self.response_buffers[connection] = response[sent:]
                return
            data = connection.recv(4096)
            buffer = self.request_buffers[connection] + data
            self.request_buffers[connection] = buffer
            if b'\n' not in buffer and data and len(buffer) <= 4096:
                return
            request = json.loads(buffer) if len(buffer) <= 4096 else None
            if isinstance(request, dict) and request.get('type') == 'snapshot':
                self.response_buffers[connection] = (json.dumps(self.current_snapshot(), ensure_ascii=False)+'\n').encode()
                self.selector.modify(connection, selectors.EVENT_WRITE, 'request')
            else:
                if isinstance(request, dict):
                    self.show_info(request)
                self.close_request(connection)
        except BlockingIOError:
            pass
        except (OSError, ValueError, TypeError, RecursionError):
            self.close_request(connection)

    def publish(self, deadline=None):
        now = time.monotonic()
        position=self.clock.at(now)
        state,lyric,index=self.frame_state(position)
        viewport=0
        if index>=0:
            line=self.timeline.lines[index]
            key=(line,self.options['lyric_width'])
            if self.karaoke is None or self.karaoke_key!=key:
                self.karaoke=Karaoke(line,self.word_timings.get(str(line[0]),[]),self.options['lyric_width'])
                self.karaoke_key=key
            lyric_frame,viewport=self.karaoke.frame(position+self.options['offset_ms'])
        else:
            lyric_frame=field(lyric,self.options['lyric_width'])
        if deadline is not None:
            late = max(0, (now - deadline) * 1000)
            self.stats['last_scheduler_late_ms'] = round(late, 3)
            self.stats['max_scheduler_late_ms'] = round(max(late, self.stats['max_scheduler_late_ms']), 3)
        static_key=(self.metadata.get('title'),self.metadata.get('artist'),bool(self.metadata),
                    bool(self.metadata.get('playing')),self.options['title_width'],self.options['artist_width'],self.options['prefix'])
        if static_key!=getattr(self,'_static_field_key',None):
            self._static_field_key=static_key
            mark='▶' if self.metadata.get('playing') else ('Ⅱ' if self.metadata else '·')
            self._static_fields={'@qqmusic-title':field(self.metadata.get('title') or 'QQ 音乐',self.options['title_width']),
                                 '@qqmusic-artist':field(self.metadata.get('artist',''),self.options['artist_width']),
                                 '@qqmusic-mark':field(self.options['prefix']+' '+mark,4),
                                 '@qqmusic-visible':'1' if self.metadata.get('playing') else '0'}
        values=dict(self._static_fields)
        values['@qqmusic-lyric']=lyric_frame
        values['@qqmusic-widget']=('#[range=user|qqmusic,nobold,fg=colour82]♫\u2007'+lyric_frame+
                                  '#[default,range=right,fg=colour241] │ ') if self.metadata.get('playing') else ''
        changes = {key: value for key, value in values.items() if self.last_fields.get(key) != value}
        if changes:
            # Environment updates do not trigger tmux's layout recalculation
            # and full-pane redraw, unlike changing user options per lyric.
            commands = ['set-environment -g ' + key.replace('@qqmusic-', 'QQMUSIC_').upper() + ' ' + shlex.quote(value)
                        for key, value in changes.items() if key!='@qqmusic-lyric' or getattr(self,'legacy_lyric',True)]
            if commands and self.control(commands + self.redraw_commands()):
                self.last_fields = values
                self.stats['render_updates'] += 1
            elif not commands:
                self.last_fields=values
        snapshot_key=(self.song_key,state,lyric,self.hover_available)
        if snapshot_key==self.last_snapshot_line and now-self.last_snapshot<30:
            return
        self.last_snapshot,self.last_snapshot_line=now,snapshot_key
        diagnostic=self.diagnostic(now)
        diagnostic['viewport_cells']=viewport
        diagnostic['word_timing']=bool(self.karaoke and self.karaoke.has_words)
        atomic_json(self.snapshot, self.current_snapshot(now, diagnostic, values))

    def close_process(self, name):
        process = self.processes.pop(name, None)
        if not process:
            return
        try:
            self.selector.unregister(process.stdout)
        except (KeyError, ValueError):
            pass
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)
        process.stdout.close()
        if process.stdin:
            process.stdin.close()

    def run(self):
        self.connect_control()
        self.connect_native()
        self.publish()
        frames = FrameTicker()
        try:
            while not self.stopping:
                now = time.monotonic()
                for connection, expiry in list(self.request_deadlines.items()):
                    if now >= expiry:
                        self.close_request(connection)
                if not self.transport and now>=self.next_transport:self.connect_transport()
                if self.transport and not self.transport.logged_in and now-self.transport.started>2:
                    self.disconnect_transport()
                if now>=self.next_client_check:
                    self.clients={}
                    self.control(['list-clients -F '+shlex.quote('QQCLIENT|#{client_pid}|#{client_width}|#{client_height}|#{client_cell_width}|#{client_cell_height}|#{client_name}|#{pane_title} - #{window_name}')])
                    self.next_client_check=now+5
                if now>=self.next_status_jobs:
                    native=self.processes.get('native')
                    if self.native_status_jobs and native and native.poll() is None:
                        try:native.stdin.write(b'{"type":"status_metrics"}\n')
                        except (BrokenPipeError,OSError):pass
                    for variable, command in self.status_jobs.items():
                        if variable in self.native_status_jobs and native and native.poll() is None:continue
                        provider=self.status_providers.get(variable)
                        if provider=='continuum' and (self.autosave_interval<=0 or time.time()<self.autosave_last+self.autosave_interval*60):
                            continue
                        if provider=='pomodoro' and not Path('/tmp/pomodoro/start_time.txt').exists():
                            if self.status_outputs.get(variable)!='':
                                self.status_outputs[variable]=''
                                self.control(['set-environment -g '+variable+" ''"]+self.redraw_commands())
                            continue
                        if now<self.status_job_due.get(variable,0):continue
                        name='status:'+variable
                        if name not in self.processes:
                            self.launch(name,['/bin/sh','-c',command])
                            self.stats['status_job_runs']=self.stats.get('status_job_runs',0)+1
                            self.status_job_due[variable]=now+self.status_job_intervals.get(variable,self.status_job_interval)
                    self.next_status_jobs=now+self.status_job_interval
                for name, retry in [('native', self.next_native_restart), ('control', self.next_control_restart)]:
                    if name not in self.processes and now >= retry:
                        try:
                            self.connect_native() if name == 'native' else self.connect_control()
                            self.publish()
                        except OSError:
                            if name == 'native':
                                self.next_native_restart = now + 5
                            else:
                                self.next_control_restart = now + 5
                if self.metadata and now >= self.next_cache_check:
                    changed = not self.lines
                    try:
                        if self.reader._connection:
                            version = self.reader._connection.execute('PRAGMA data_version').fetchone()[0]
                            changed |= version != self.last_cache_version
                        if changed:
                            self.load_lyrics(now)
                            self.publish()
                    except (OSError, ValueError, sqlite3.Error):
                        pass
                    self.next_cache_check = now + (10 if self.lines else 2)
                position = self.clock.at(now)
                deadline = None
                if position is not None and self.clock.can_advance(now):
                    next_start = self.timeline.next_start(position + self.options['offset_ms'])
                    if next_start is not None and self.clock.can_reach(next_start-self.options['offset_ms']):
                        deadline = now + (next_start - position - self.options['offset_ms']) / (1000 * self.clock.rate)
                    if self.karaoke:
                        cue=self.karaoke.next_change(position+self.options['offset_ms'])
                        if cue is not None and self.clock.can_reach(cue-self.options['offset_ms']):
                            word_deadline=now+(cue-position-self.options['offset_ms'])/(1000*self.clock.rate)
                            deadline=word_deadline if deadline is None else min(deadline,word_deadline)
                timeout = min(5.0, max(0.0, deadline - now)) if deadline is not None else 5.0
                timeout=min(timeout,max(0,self.next_client_check-now))
                if self.metadata:timeout=min(timeout,max(0,self.next_cache_check-now))
                for name,retry in [('native',self.next_native_restart),('control',self.next_control_restart)]:
                    if name not in self.processes:timeout=min(timeout,max(0,retry-now))
                frame_interval=None
                if position is not None and self.clock.can_advance(now) and self.karaoke and self.karaoke.moving(position+self.options['offset_ms']):
                    frame_interval=.016 if self.clock.source=='qq-transport' else 1/16
                animation=frames.update(now,frame_interval)
                if animation is not None:
                    timeout=min(timeout,max(0,animation-now))
                if self.request_deadlines:
                    timeout=min(timeout,max(0,min(self.request_deadlines.values())-now))
                if self.status_jobs:
                    timeout=min(timeout,max(0,self.next_status_jobs-now))
                if not self.transport:
                    timeout=min(timeout,max(0,self.next_transport-now))
                elif not self.transport.logged_in:
                    timeout=min(timeout,max(0,self.transport.started+2-now))
                events = self.selector.select(timeout)
                for key, _ in events:
                    name = key.data
                    if name=='stop':
                        os.read(self.stop_reader,65536)
                        continue
                    if name=='transport':
                        receipt=time.monotonic()
                        try:
                            changed=self.transport.receive()
                            self.transport_events(changed,receipt)
                        except (OSError,ValueError,ConnectionError):
                            self.disconnect_transport()
                        continue
                    if name=='info':
                        try:
                            connection,_=self.info_listener.accept()
                        except BlockingIOError:
                            continue
                        if len(self.request_buffers)>=16:
                            connection.close()
                            continue
                        connection.setblocking(False)
                        self.request_buffers[connection]=b''
                        self.request_deadlines[connection]=time.monotonic()+1
                        self.selector.register(connection,selectors.EVENT_READ,'request')
                        continue
                    if name=='request':
                        if key.fileobj in self.request_buffers:
                            self.request_event(key.fileobj)
                        continue
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        if name.startswith('status:'):
                            self.update_status_job(name)
                            self.close_process(name)
                            self.buffers.pop(name,None)
                            continue
                        self.close_process(name)
                        if name == 'native':
                            self.next_native_restart = time.monotonic() + 2
                        else:
                            if not Path(self.socket).exists():
                                self.stopping = True
                            self.next_control_restart = time.monotonic() + 2
                        continue
                    self.buffers[name] += data
                    if name.startswith('status:'):
                        self.buffers[name]=self.buffers[name][-65536:]
                        continue
                    chunks = self.buffers[name].split(b'\n')
                    self.buffers[name] = chunks.pop()
                    for line in chunks:
                        self.consume(name, line.decode('utf-8', errors='replace'))
                ready=time.monotonic()
                animation_due=frames.consume(ready)
                if deadline is not None and ready >= deadline:
                    self.publish(deadline)
                elif animation_due:
                    self.publish()
        finally:
            if self.transport:self.transport.close()
            for name in list(self.processes):
                self.close_process(name)
            self.reader.close()
            for connection in list(self.request_buffers):
                self.close_request(connection)
            self.info_listener.close()
            self.info_socket_path.unlink(missing_ok=True)
            os.close(self.stop_reader)
            os.close(self.stop_writer)
            self.selector.close()


def process_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError):
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start', 'run', 'stop'])
    parser.add_argument('--socket')
    parser.add_argument('--settings', default='{}')
    parser.add_argument('--replace', action='store_true')
    args = parser.parse_args()
    socket = args.socket or subprocess.check_output(['tmux', 'display-message', '-p', '#{socket_path}'], text=True).strip()
    os.umask(0o077)
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    CACHE.chmod(0o700)
    stem = 'daemon-' + namespace(socket)
    pid_path, lock_path = CACHE / (stem + '.json'), CACHE / (stem + '.lock')
    if args.action != 'run':
        try:
            old = json.loads(pid_path.read_text())
        except (OSError, ValueError):
            old = {}
        pid = old.get('pid')
        active = isinstance(pid, int) and process_alive(pid)
        if active and (args.action == 'stop' or args.replace or old.get('root') != str(ROOT)):
            # Only terminate the process whose command contains our exact daemon path.
            command = subprocess.check_output(['ps', '-p', str(pid), '-o', 'args='], text=True)
            if str(Path(old.get('root', '')) / 'scripts/daemon.py') not in command:
                raise SystemExit('Stored daemon PID no longer belongs to tmux-qqmusic')
            os.kill(pid, signal.SIGTERM)
            for _ in range(80):
                if not process_alive(pid):
                    break
                time.sleep(0.1)
            active = process_alive(pid)
            if active:raise SystemExit('Previous QQ music daemon did not stop in time')
        if args.action == 'stop' or active:
            return
        log = (CACHE / (stem + '.log')).open('ab')
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'run', '--socket', socket,
                                    '--settings', args.settings], stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True)
        log.close()
        for _ in range(40):
            try:
                ready = json.loads(pid_path.read_text())
                snapshot = json.loads((CACHE/('state-'+namespace(socket)+'.json')).read_text())
                if ready.get('pid') == process.pid and snapshot.get('pid') == process.pid:
                    return
            except (OSError, ValueError):
                pass
            if process.poll() is not None:
                raise SystemExit('QQ music daemon could not start; see ' + str(CACHE / (stem + '.log')))
            time.sleep(0.05)
        raise SystemExit('QQ music daemon startup timed out')
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        service = Service(socket, json.loads(args.settings))
        signal.signal(signal.SIGTERM, lambda *_: service.request_stop())
        signal.signal(signal.SIGINT, lambda *_: service.request_stop())
        atomic_json(pid_path, {'pid': os.getpid(), 'root': str(ROOT)})
        service.run()


if __name__ == '__main__':
    main()
