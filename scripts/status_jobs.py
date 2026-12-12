"""Cache shell status components so lyric redraws do not restart their jobs."""
import hashlib
from pathlib import Path
import shlex
import time

KNOWN_SCRIPTS = {
    'cpu_percentage.sh': ('c356ee2759548ee5383b4625539437057acf0a1f5b0b1a231aa05c41ced16721', 'cpu'),
    'ram.sh': ('f71cc2df44260457721ce3f06ebcf40e32e5954aff15f7341c4e053bac3f12cd', 'memory'),
    'weather.sh': ('5f21dcd3fc57a19d2ff1e81675ab0e9051c0ab7dce670f91a8e08e77ce95995e', 'weather'),
    'battery_percentage.sh': ('9c9aea69ad0e8268951e41d27df67b16bc14151235ffa9d78acabfa44f149df3', 'battery'),
    'pomodoro.sh': ('51a9841fa3bdac26194ba886d5f5b2b85e9f55b296646ceebe79f5fb59783954', 'pomodoro'),
    'continuum_save.sh': ('08d1e7269c552a0914499d40f2305346559d22285d7ea79fd9b8e6818f79a647', 'continuum'),
}


def standard_provider(command):
    """Only bypass verified standard scripts; custom commands keep their behavior."""
    try:
        arguments=shlex.split(command)
        if len(arguments)!=1:return None
        path=Path(arguments[0])
        signature,provider=KNOWN_SCRIPTS.get(path.name,(None,None))
        if signature and hashlib.sha256(path.read_bytes()).hexdigest()==signature:
            return provider
    except (OSError,ValueError):
        pass
    return None


def extract_jobs(template):
    out, jobs, index, format_depth = [], {}, 0, 0
    while index < len(template):
        if template.startswith('##', index):
            out.append('##'); index += 2
            continue
        if template.startswith('#{', index):
            format_depth += 1
            out.append('#{'); index += 2
            continue
        if format_depth and template.startswith('#}', index):
            out.append('#}'); index += 2
            continue
        if format_depth and template[index] == '}':
            format_depth -= 1
        if not template.startswith('#(', index):
            out.append(template[index]); index += 1
            continue
        start, cursor, depth = index, index+2, 1
        while cursor < len(template) and depth:
            if template[cursor] == '\\' and cursor+1 < len(template):
                cursor += 2
                continue
            if template[cursor] == '(':
                depth += 1
            elif template[cursor] == ')':
                depth -= 1
            cursor += 1
        if depth:
            out.append(template[start:]); break
        command = template[index+2:cursor-1]
        # Tmux expands formats inside commands in each client's context.
        # Keep these commands native instead of sharing a global shell cache.
        if format_depth or '#' in command:
            out.append(template[index:cursor])
            index = cursor
            continue
        name = 'QQMUSIC_STATUS_'+hashlib.sha256(command.encode()).hexdigest()[:12].upper()
        jobs[name] = command
        out.append('#{'+name+'}')
        index = cursor
    return ''.join(out), jobs


def restore_jobs(template, jobs):
    for name, command in jobs.items():
        template = template.replace('#{'+name+'}', '#('+command+')')
    return template


class StatusJobsMixin:
    """Status cache updates used by the resident service event loop."""
    def update_status_job(self, name):
        variable = name.removeprefix('status:')
        lines = self.buffers[name].decode('utf-8', errors='replace').splitlines()
        value = lines[-1] if lines else ''
        if getattr(self,'status_providers',{}).get(variable)=='weather':
            self.status_job_due[variable]=time.monotonic()+self.status_job_interval
        if self.status_outputs.get(variable) != value:
            self.status_outputs[variable] = value
            self.control(['set-environment -g '+variable+' '+shlex.quote(value)]+self.redraw_commands())

    def configure_weather(self, stamp, minutes, text=None):
        try:
            last=int(stamp or 0)
            interval=max(self.status_job_interval,60*max(0,int(15 if minutes in (None,'') else minutes)))
        except (ValueError,TypeError):return
        deadline=time.monotonic()+max(0,last+interval-time.time())
        commands=[]
        for variable,provider in self.status_providers.items():
            if provider!='weather':continue
            self.status_job_intervals[variable]=interval
            self.status_job_due[variable]=deadline
            if text is not None and self.status_outputs.get(variable)!=text:
                self.status_outputs[variable]=text
                commands.append('set-environment -g '+variable+' '+shlex.quote(text))
        if commands:self.control(commands+self.redraw_commands())

    def update_status_metrics(self, value):
        commands=[]
        for variable,provider in self.native_status_jobs.items():
            text=None
            if provider=='cpu' and isinstance(value.get('cpu_percent'),(int,float)):
                try:text=self.cpu_percentage_format % value['cpu_percent']
                except (ValueError,TypeError):text='%.1f%%' % value['cpu_percent']
                if len(text)>80:text='%.1f%%' % value['cpu_percent']
            elif provider=='memory' and isinstance(value.get('memory_used_bytes'),int):
                text=str(round(value['memory_used_bytes']/1073741824))+'G'
            elif provider=='battery' and isinstance(value.get('battery_percent'),(int,float)):
                text=str(round(value['battery_percent']))+'%'
            if text is not None and self.status_outputs.get(variable)!=text:
                self.status_outputs[variable]=text
                commands.append('set-environment -g '+variable+' '+shlex.quote(text))
        self.stats['native_status_samples']=self.stats.get('native_status_samples',0)+1
        if commands:self.control(commands+self.redraw_commands())
