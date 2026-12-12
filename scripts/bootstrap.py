#!/usr/bin/env python3
"""Configure tmux once, then start the resident lyric service."""
import json
import pathlib
import shlex
import subprocess

from runtime import ROOT as root, atomic_json, read_runtime
from status_jobs import extract_jobs,restore_jobs,standard_provider
from layout import normalize_lyric_width

def get(name):
    return subprocess.check_output(['tmux','show-option','-gqv',name],text=True).rstrip('\n')
def put(name,value):
    subprocess.run(['tmux','set-option','-gq',name,str(value)],check=True)

def main():
    # Remove only this plugin's old right-hand segment, preserving the rest of the bar.
    right,left=get('status-right'),get('status-left')
    try:
        old_jobs=json.loads(get('@qqmusic-status-jobs') or '{}')
    except ValueError:
        old_jobs={}
    right,left=restore_jobs(right,old_jobs),restore_jobs(left,old_jobs)
    if '#[range=user|qqmusic' in left:
        left=get('@qqmusic-base-left')
    for location in (root, pathlib.Path.home()/'.tmux/plugins/tmux-qqmusic'):
        command='#('+shlex.quote(str(location/'scripts/status.sh'))+')'
        right=right.replace('#[fg=colour82]'+command+'#[default] | ','').replace(command,'')
        left=left.replace(command,'')
    right=right.replace('#{qqmusic_lyric}','#{QQMUSIC_LYRIC}').replace('#{@qqmusic-lyric}','#{QQMUSIC_LYRIC}')
    left=left.replace('#{qqmusic_lyric}','#{QQMUSIC_LYRIC}').replace('#{@qqmusic-lyric}','#{QQMUSIC_LYRIC}')
    put('status-right',right)
    put('@qqmusic-base-left',left)
    if not get('@qqmusic-original-status'):
        put('@qqmusic-original-status',get('status'))
    put('status', 'on')
    put('status-position','bottom')
    subprocess.run(['tmux','set-option','-gu','status-format[1]'],check=False)
    width=normalize_lyric_width(get('@qqmusic-max-width') or 30)
    put('@qqmusic-max-width',width)
    put('status-left',left)
    put('status-left-length','32')
    right=right.replace('#{QQMUSIC_WIDGET}','')
    if '%a' in right:
        right=right.replace('%a','#{QQMUSIC_WIDGET}%a',1)
    else:
        right='#{QQMUSIC_WIDGET}'+right
    right,right_jobs=extract_jobs(right)
    left,left_jobs=extract_jobs(left)
    jobs={**left_jobs,**right_jobs}
    providers={name:standard_provider(command) for name,command in jobs.items()}
    put('@qqmusic-status-jobs',json.dumps(jobs,ensure_ascii=False))
    put('status-left',left)
    # Read each existing client's cached output once, without forcing its jobs.
    clients=subprocess.check_output(['tmux','list-clients','-F','#{client_name}|#{client_control_mode}'],text=True).splitlines()
    visible=next((line.rsplit('|',1)[0] for line in clients if line.endswith('|0')),None)
    if visible:
        for name,command in jobs.items():
            if providers[name] in ('cpu','memory','battery','continuum','pomodoro'):continue
            if providers[name]=='weather':
                output=get('@weather-previous-value')
                if output:subprocess.run(['tmux','set-environment','-g',name,output],check=True)
                continue
            output=subprocess.check_output(['tmux','display-message','-c',visible,'-p','#('+command+')'],text=True).rstrip('\n')
            if output:
                subprocess.run(['tmux','set-environment','-g',name,output],check=True)
    put('status-right',right)
    put('status-right-length',str(150+width+5))
    show_command=shlex.quote(str(root/'scripts/show_info.sh'))+' "#{client_name}" "#{mouse_x}"'
    binding=subprocess.run(['tmux','list-keys','-T','root','MouseDown1Status'],text=True,capture_output=True)
    old_binding=binding.stdout.strip()
    if not get('@qqmusic-old-click-binding'):
        put('@qqmusic-old-click-binding',old_binding)
    fallback='switch-client -t ='
    subprocess.run(['tmux','bind-key','-T','root','MouseDown1Status','if-shell','-F',
                   '#{==:#{mouse_status_range},qqmusic}', 'run-shell -b '+shlex.quote(show_command),fallback],check=True)
    # Lyrics redraw at their own boundaries. Restore the previous interval for system plugins.
    original_interval=get('@qqmusic-original-interval')
    interval=original_interval or get('status-interval') or '5'
    if original_interval and int(get('status-interval') or 0)==1:
        put('status-interval',original_interval)
    options={}
    for key,option in [('title_width','@qqmusic-title-width'),('artist_width','@qqmusic-artist-width'),
                       ('lyric_width','@qqmusic-max-width'),('offset_ms','@qqmusic-offset-ms'),('prefix','@qqmusic-prefix')]:
        value=get(option)
        if value:
            options[key]=value
    socket=subprocess.check_output(['tmux','display-message','-p','#{socket_path}'],text=True).strip()
    runtime_path=root/'build/runtime.json'
    runtime=read_runtime()
    runtime['socket_path']=socket
    runtime['status_jobs']=jobs
    runtime['status_job_interval']=max(1,int(get('status-interval') or interval))
    runtime['native_status_jobs']={name:provider for name,provider in providers.items() if provider in ('cpu','memory','battery')}
    runtime['status_providers']=providers
    runtime['autosave_interval']=int(get('@continuum-save-interval') or 15)
    runtime['autosave_last']=int(get('@continuum-save-last-timestamp') or 0)
    runtime['weather_last']=int(get('@weather-previous-update-time') or 0)
    runtime['weather_interval']=int(get('@tmux-weather-interval') or 15)
    runtime['status_job_intervals']={name:max(runtime['status_job_interval'],60*max(0,int(get('@tmux-weather-interval') or 15)))
                                   for name,provider in providers.items() if provider=='weather'}
    runtime['cpu_percentage_format']=get('@cpu_percentage_format') or '%3.1f%%'
    custom_formats=subprocess.check_output(['tmux','show-option','-g','status-format'],text=True)
    runtime['legacy_lyric']=any('#{QQMUSIC_LYRIC}' in template for template in (left,right,custom_formats))
    atomic_json(runtime_path,runtime)
    subprocess.run([runtime['python'],str(root/'scripts/daemon.py'),'start','--replace','--socket',socket,
                    '--settings',json.dumps(options)],check=True)
    subprocess.run(['tmux','refresh-client','-S'],check=False)

if __name__ == "__main__":
    main()
