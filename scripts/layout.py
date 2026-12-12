"""Terminal cell layout and lyric scheduling, independent of media/IO."""
from __future__ import annotations

import bisect
from functools import lru_cache
import math
import re
import unicodedata

SWEEP_COLORS = tuple('#%02x%02x%02x' % tuple(round(a+(b-a)*step/8) for a,b in
                     zip((135,135,135),(80,220,130))) for step in range(9))
SWEEP_TAGS = tuple('#[fg='+color+']' for color in SWEEP_COLORS)


def normalize_lyric_width(value):
    """Use at least 30 cells and round up to a whole two-cell Han character."""
    try:
        width=float(value)
        if not math.isfinite(width):
            return 30
        return math.ceil(max(30,min(500,width))/2)*2
    except (TypeError,ValueError,OverflowError):
        return 30


def clean_text(value: object) -> str:
    text = " ".join(str(value or "").split())
    return "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cs", "Cf"})


@lru_cache(maxsize=1024)
def cell_width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) or c in "\ufe0e\ufe0f" else
               2 if unicodedata.east_asian_width(c) in {"W", "F"} else 1 for c in text)


def field(value: object, width: int, pad: bool = True) -> str:
    return _field(clean_text(value),width,pad)


@lru_cache(maxsize=256)
def _field(text, width, pad):
    if cell_width(text) > width:
        out, used = [], 0
        for c in text:
            cells = cell_width(c)
            if used + cells > width - 1:
                break
            out.append(c)
            used += cells
        text = "".join(out) + "…"
    if pad:
        text += " " * max(0, width - cell_width(text))
    return text.replace("#", "##")


def singing_lines(lines, title='', artist=''):
    """Keep sung text in the bar; title/artist and credit headers belong in info."""
    normalize=lambda value:unicodedata.normalize('NFKC',clean_text(value)).casefold()
    title=normalize(title)
    titles={title,re.sub(r'\([^)]*\)$','',title).strip()}
    artists={normalize(artist),re.sub(r'\([^)]*\)','',normalize(artist)).strip()}
    result=[]
    for index,line in enumerate(lines):
        text=normalize(line[2])
        if re.match(r'^(词|曲|作词|作曲|编曲|词曲|制作人|演唱|主唱|lyrics|composer)\s*[:：]',text):
            continue
        header=False
        if index==0 and line[0]<5000:
            for name in titles:
                if name and text.startswith(name):
                    tail=text[len(name):].lstrip()
                    if tail.startswith(('-', '—', '–')) and any(a and a in tail for a in artists):
                        header=True
        if not header:
            result.append(line)
    return result


class Timeline:
    """Keep the preceding lyric until the next line, including instrumental gaps."""
    def __init__(self, lines):
        self.lines = [line for line in lines if line[2].strip()]
        self.starts = [line[0] for line in self.lines]

    def at(self, position_ms: float) -> str:
        if not math.isfinite(position_ms):
            return ""
        index = bisect.bisect_right(self.starts, position_ms) - 1
        return self.lines[index][2] if index >= 0 else ""

    def next_start(self, position_ms: float):
        index = bisect.bisect_right(self.starts, position_ms)
        return self.starts[index] if index < len(self.starts) else None

    def index(self, position_ms: float):
        return bisect.bisect_right(self.starts, position_ms) - 1


class Karaoke:
    """A fixed cell viewport with QRC word sweeping and horizontal scrolling."""
    def __init__(self, line, words, width=44):
        self.text = clean_text(line[2])
        self.start = line[0]
        self.width = width
        self.glyphs = []
        self.words = []
        self.total = cell_width(self.text)
        times = [None] * len(self.text)
        cursor = 0
        for start, duration, word in words:
            word = clean_text(word)
            found = self.text.find(word, cursor)
            if found < 0 or not word:
                continue
            size = max(1, cell_width(word))
            prefix=cell_width(self.text[:found])
            self.words.append((prefix,size,start,duration))
            for index, char in enumerate(word):
                length = cell_width(char)
                times[found+index] = (start,duration)
            cursor = found + len(word)
        cells = 0
        last_end = line[0]
        for char, timing in zip(self.text, times):
            length = cell_width(char)
            if timing:
                last_end = timing[0] + timing[1]
            self.glyphs.append((char, cells, length, timing or (last_end, 0)))
            cells += length
        self.has_words = bool(words)
        self.end = max((start+duration for start, duration, _ in words), default=line[0])
        self.final_fill=max(max((start for _,_,start,_ in self.words),default=self.end),self.end-22)
        self.last_sweep = 0.0
        self.cell_starts = tuple(glyph[1] for glyph in self.glyphs)
        self.escaped_chars = tuple(glyph[0].replace('#','##') for glyph in self.glyphs)
        self.frame_key = None
        self.last_frame = None
        self.last_offset = None

    def sweep(self, position):
        if not self.has_words:
            return 0.0
        if position>=self.final_fill:
            return float(self.total)
        result = 0.0
        for cell, width, start, duration in self.words:
            if position >= start + duration:
                result = cell + width
            elif position >= start:
                # REA: QQ uses a 1.3 progress coefficient and finishes the mask
                # when less than 22 ms remains in the current word.
                ratio = 1 if start+duration-position<22 else min(1,1.3*(position-start)/duration) if duration else 1
                result = cell + width * ratio
                break
            else:
                break
        return result

    def viewport(self, position, played=None):
        if self.total <= self.width:
            return 0
        # Keep the singing edge near the middle once the line exceeds the view.
        if self.has_words:
            desired = max(0, min(self.total-self.width, (self.sweep(position) if played is None else played)-self.width/2))
        else:
            desired = max(0, min(self.total-self.width, (position-self.start-800)/150))
        if self.has_words and position>=self.final_fill:
            desired=self.total-self.width
        # Wide glyphs move as whole cells; the viewport never cuts a Han glyph.
        # At the right edge, round up instead of down: rounding down can leave
        # a final double-width glyph outside an otherwise full viewport.
        if desired>=self.total-self.width:
            index=bisect.bisect_left(self.cell_starts,desired)
        else:
            index=max(0,bisect.bisect_right(self.cell_starts,desired)-1)
        return self.cell_starts[min(index,len(self.cell_starts)-1)]

    def frame(self, position):
        sweep=max(self.last_sweep,self.sweep(position))
        offset = self.viewport(position,sweep)
        if self.last_frame is not None and sweep==self.last_sweep and offset==self.last_offset:
            return self.last_frame
        self.last_sweep=sweep
        left_pad = max(0,(self.width-self.total)//2)
        used=left_pad
        visible=[]
        start=bisect.bisect_left(self.cell_starts,offset)
        for index in range(start,len(self.glyphs)):
            _,cell,width,_=self.glyphs[index]
            if used + width > self.width:
                break
            step=(8 if sweep>=cell+width else 0 if sweep<=cell else round((sweep-cell)*8/width)) if self.has_words and width else 0
            visible.append((index,step))
            used+=width
        key=(offset,tuple(step for _,step in visible))
        self.last_offset=offset
        if self.last_frame is not None and key==self.frame_key:
            return self.last_frame
        out,previous=[' '*left_pad],None
        for index,step in visible:
            # Blend the active glyph between grey and QQ's green in eight steps.
            if step!=previous:
                out.append(SWEEP_TAGS[step])
                previous=step
            out.append(self.escaped_chars[index])
        out.append('#[fg=default]'+' '*max(0,self.width-used))
        self.frame_key=key
        self.last_frame=(''.join(out),offset)
        return self.last_frame

    def moving(self, position):
        if not self.has_words:
            return self.total>self.width and self.viewport(position)<self.total-self.width
        if self.sweep(position)>self.last_sweep:
            return True # Flush a final changed frame before stopping the timer.
        if position>=self.final_fill:return False
        for _,_,start,duration in self.words:
            if position<start:return False
            if position<start+duration:
                return position<start+min(duration/1.3,max(0,duration-22))
        return False

    def next_change(self, position):
        """Wake at word onsets and the final fill, even between animation ticks."""
        cues=[start for _,_,start,_ in self.words if start>position]
        if self.has_words and self.final_fill>position:
            cues.append(self.final_fill)
        return min(cues) if cues else None


class MediaClock:
    """Project the native media timestamp with a monotonic local clock."""
    def __init__(self):
        self.position = None
        self.anchor = 0.0
        self.rate = 0.0
        self.identity = None
        self.native_clock = None
        self.source='mediaremote'
        self.extrapolation=None
        self.transport_origin=None
        self.transport_previous=None
        self.transport_previous_time=None
        self.transport_high_water=None
        self.held_corrections=0

    @staticmethod
    def key(metadata):
        return tuple(metadata.get(k) for k in
                     ("contentItemIdentifier", "title", "artist", "album", "durationMicros"))

    def update(self, metadata, wall: float, monotonic: float):
        self.source='mediaremote'
        self.extrapolation=None
        identity = self.key(metadata)
        native_clock = (metadata.get("elapsedTimeMicros"), metadata.get("timestampEpochMicros"))
        playing = bool(metadata.get("playing"))
        rate = metadata.get("playbackRate", 1)
        rate = float(rate) if isinstance(rate, (int, float)) and math.isfinite(rate) and rate > 0 else 1.0
        current = self.at(monotonic)
        if identity == self.identity and native_clock == self.native_clock and current is not None:
            position = current
        else:
            elapsed, stamp = native_clock
            if not isinstance(elapsed, (int, float)) or not math.isfinite(elapsed):
                position = None
            elif playing and (not isinstance(stamp, (int, float)) or not math.isfinite(stamp)):
                position = None
            else:
                position = elapsed / 1000
                if playing:
                    position += max(0, wall * 1000 - stamp / 1000) * rate
        self.position, self.anchor = position, monotonic
        self.rate = rate if playing else 0.0
        self.identity, self.native_clock = identity, native_clock

    def update_transport(self,position,playing,monotonic,reset=False):
        """Keep native milliseconds and remove only observed socket queue jitter."""
        current=self.at(monotonic)
        restart=reset or self.source!='qq-transport' or self.transport_previous is None
        seek=not restart and (
            position<self.transport_high_water-250 or
            position-self.transport_previous>(monotonic-self.transport_previous_time)*1000+500)
        origin=monotonic-position/1000
        if restart or seek:
            self.transport_origin=origin
            self.transport_high_water=position
        else:
            self.transport_origin=min(self.transport_origin,origin)
            self.transport_high_water=max(self.transport_high_water,position)
        delay=max(0,min(96,(origin-self.transport_origin)*1000)) if playing else 0
        self.position=position+delay
        # Duplicate and small backwards native ticks are corrections, not a
        # seek. Hold the already projected position until the source catches up.
        # This also keeps the selected lyric from going B -> A -> B at a cue.
        if playing and self.rate>0 and not restart and not seek and current is not None and self.position<current:
            self.position=current
            self.held_corrections+=1
        self.anchor=monotonic
        self.rate=1.0 if playing else 0.0
        self.source='qq-transport'
        self.extrapolation=max(0,position+96-self.position)
        self.transport_previous=position
        self.transport_previous_time=monotonic

    def transport_status(self,playing,monotonic):
        self.position=self.at(monotonic)
        self.anchor=monotonic
        self.rate=1.0 if playing else 0.0
        self.extrapolation=96 if playing else 0
        self.transport_origin=None
        self.transport_previous=None

    def can_advance(self,monotonic):
        return self.position is not None and self.rate>0 and (
            self.extrapolation is None or (monotonic-self.anchor)*1000<self.extrapolation)

    def can_reach(self,position):
        return self.extrapolation is None or position<=self.position+self.extrapolation*self.rate

    def at(self, monotonic: float):
        if self.position is None:
            return None
        elapsed=max(0.0,monotonic-self.anchor)*1000
        if self.extrapolation is not None:elapsed=min(elapsed,self.extrapolation)
        return max(0.0,self.position+elapsed*self.rate)


class FrameTicker:
    """Keep animation deadlines independent of unrelated selector events."""
    def __init__(self):
        self.deadline = None
        self.interval = None

    def update(self, now, interval):
        if interval is None:
            self.deadline = self.interval = None
        elif self.deadline is None or interval != self.interval:
            self.interval = interval
            self.deadline = now + interval
        return self.deadline

    def consume(self, now):
        if self.deadline is None or now < self.deadline:
            return False
        self.deadline += (int((now-self.deadline)/self.interval)+1)*self.interval
        return True
