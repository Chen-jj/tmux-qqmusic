"""Read-only newline JSON subscription to QQ's native millisecond UI clock."""
import json
import socket
import time
from timing import MAX_TIME_MS, valid_time

PORTS=(19443,19444,49200,59300)


class QQTransport:
    def __init__(self,sock,port):
        self.socket=sock
        self.port=port
        self.buffer=b''
        self.started=time.monotonic()
        self.logged_in=False
        self.metadata={'playing':False}
        self.position=None
        self.lyric={}
        self.status=None
        self.song_serial=0

    @classmethod
    def connect(cls,port):
        sock=socket.create_connection(('127.0.0.1',port),timeout=.1)
        try:
            # This only enables state notifications; no playback control is sent.
            sock.sendall((json.dumps({'cmd':'login','params':{'appName':'tmux-qqmusic','appKey':'tmux-qqmusic'}})+'\n').encode())
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        return cls(sock,port)

    @property
    def active(self):
        return self.logged_in and self.position is not None and bool(self.metadata.get('title'))

    def feed(self,data):
        self.buffer+=data
        if len(self.buffer)>262144:
            raise ValueError('QQ transport message too large')
        changed=set()
        while b'\n' in self.buffer:
            raw,self.buffer=self.buffer.split(b'\n',1)
            try:
                message=json.loads(raw)
            except RecursionError:
                raise ValueError('QQ transport JSON nesting too deep') from None
            if not isinstance(message,dict):
                raise ValueError('Invalid QQ transport message')
            if message.get('reply')=='login':
                if message.get('code')!=0:
                    raise ValueError('QQ transport login refused')
                self.logged_in=True
                continue
            if not self.logged_in:
                continue
            topic=message.get('notify')
            value=message.get('data',{})
            if not isinstance(value,dict):
                continue
            if topic=='song':
                title=value.get('title');artist=value.get('singer');album=value.get('album')
                if not all(isinstance(x,str) for x in (title,artist,album)):
                    continue
                if (title,artist,album)!=tuple(self.metadata.get(x) for x in ('title','artist','album')):
                    self.song_serial+=1
                    self.position=None
                    self.lyric={}
                    self.metadata.pop('durationMicros',None)
                self.metadata.update(title=title,artist=artist,album=album,
                                     contentItemIdentifier='qq-transport-'+str(self.song_serial))
                changed.add(topic)
            elif topic=='status' and type(value.get('value')) is int:
                self.status=value['value']
                self.metadata['playing']=self.status==3
                changed.add(topic)
            elif topic=='progress':
                position,duration=value.get('playtime'),value.get('duration')
                if not all(valid_time(x) for x in (position,duration)):
                    continue
                self.position=position
                self.metadata['durationMicros']=duration*1000
                changed.add(topic)
            elif topic=='lyric' and isinstance(value.get('text'),str):
                words=value.get('karaoke',[])
                if not isinstance(words,list):words=[]
                words=[x for x in words if isinstance(x,dict) and isinstance(x.get('text'),str)
                       and type(x.get('start')) is int and type(x.get('duration')) is int
                       and valid_time(x['start']) and valid_time(x['duration'])]
                self.lyric={'text':value['text'],'karaoke':words}
                changed.add(topic)
        return changed

    def receive(self):
        data=self.socket.recv(65536)
        if not data:
            raise ConnectionError('QQ transport disconnected')
        return self.feed(data)

    def close(self):
        self.socket.close()
