"""Read cached QQ Music lyrics without changing the app's archives or database.

Only the standard library is needed. Encrypted QRC uses the bundled Node decoder.
Line tuples contain (start milliseconds, duration milliseconds, plain text).
"""

from __future__ import annotations

import bisect
import hashlib
import html
import json
import math
import os
from pathlib import Path
import plistlib
import re
import sqlite3
import subprocess
import tempfile
import time
import unicodedata
from timing import valid_time


Line = tuple[int, int, str]
_MAX_BYTES = 8 * 1024 * 1024
_CACHE_VERSION = 2
_QRC_LINE = re.compile(r"\[(\d+),(\d+)\](.*?)(?=\[\d+,\d+\]|\Z)", re.S)
_WORD_TIME = re.compile(r"\(\d+,\d+(?:,\d+)?\)")
_LRC_TIME = re.compile(r"\[(\d+):([0-5]?\d)(?:[.:](\d{1,3}))?\]")
_OFFSET = re.compile(r"\[offset\s*:\s*([+-]?\d+)\]", re.I)


def resolve_archive(data: bytes | dict) -> object:
    """Resolve NSKeyedArchiver UID references as inert Python data.

    No archived class is imported or instantiated. Malformed references, cycles,
    excessive depth and oversized inputs are rejected instead of being executed.
    """
    if isinstance(data, bytes):
        if len(data) > _MAX_BYTES:
            raise ValueError("archive exceeds size limit")
        archive = plistlib.loads(data)
    else:
        archive = data
    if not isinstance(archive, dict):
        return archive
    if "$objects" not in archive:
        return archive
    objects = archive["$objects"]
    if not isinstance(objects, list) or len(objects) > 100_000:
        raise ValueError("invalid archive object table")
    active: set[int] = set()
    memo: dict[int, object] = {}
    remaining = 100_000

    def resolve(value: object, depth: int = 0) -> object:
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError("archive exceeds expansion limit")
        if depth > 128:
            raise ValueError("archive exceeds depth limit")
        if isinstance(value, plistlib.UID):
            index = value.data
            if not 0 <= index < len(objects):
                raise ValueError("archive UID outside object table")
            if index in active:
                raise ValueError("cyclic archive reference")
            if index not in memo:
                active.add(index)
                memo[index] = None if index == 0 and objects[0] == "$null" else resolve(objects[index], depth + 1)
                active.remove(index)
            return memo[index]
        if isinstance(value, list):
            return [resolve(item, depth + 1) for item in value]
        if not isinstance(value, dict):
            return value
        if "NS.keys" in value and "NS.objects" in value:
            keys = resolve(value["NS.keys"], depth + 1)
            values = resolve(value["NS.objects"], depth + 1)
            if not isinstance(keys, list) or not isinstance(values, list) or len(keys) != len(values):
                raise ValueError("invalid archived dictionary")
            if not all(isinstance(key, (str, int, float, bool)) for key in keys):
                raise ValueError("invalid archived dictionary key")
            return dict(zip(keys, values))
        if "NS.objects" in value and set(value) <= {"NS.objects", "$class"}:
            return resolve(value["NS.objects"], depth + 1)
        for key in ("NS.string", "NS.data", "NS.intval", "NS.floatval", "NS.doubleval", "NS.boolval"):
            if key in value and set(value) <= {key, "$class"}:
                return resolve(value[key], depth + 1)
        return {key: resolve(item, depth + 1) for key, item in value.items() if key != "$class"}

    top = resolve(archive.get("$top", {}))
    if isinstance(top, dict) and set(top) == {"root"}:
        return top["root"]
    return top


def parse_lyrics(text: str, duration_ms: int = 0) -> list[Line]:
    """Parse QRC XML, bare QRC or LRC including repeated tags and offsets."""
    if not isinstance(text, str) or len(text) > _MAX_BYTES:
        return []
    if not valid_time(duration_ms):
        raise ValueError("lyric duration outside supported range")
    # Read attributes directly: XML parsers replace literal newlines with spaces.
    # QQ also caches QRC wrappers with invalid XML control characters.
    content = re.search(r"\bLyricContent\s*=\s*([\"'])(.*?)\1\s*(?:/?>|\w+\s*=)", text, re.S)
    if content:
        text = html.unescape(content.group(2))
    else:
        text = html.unescape(text)
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    qrc = list(_QRC_LINE.finditer(text))
    if qrc:
        result: list[Line] = []
        for match in qrc:
            body = _WORD_TIME.sub("", match[3])
            body = re.sub(r"\s*</(?:Lyric_1|LyricInfo|QrcInfos|QrcHead)>.*\Z", "", body, flags=re.S)
            body = " ".join(body.split())
            start, duration = int(match[1]), int(match[2])
            if not all(valid_time(value) for value in (start, duration)):
                raise ValueError("lyric time outside supported range")
            result.append((start, duration, body))
        return sorted(set(result), key=lambda line: line[0])

    offsets = _OFFSET.findall(text)
    offset = int(offsets[-1]) if offsets else 0
    if not valid_time(abs(offset)):
        raise ValueError("lyric offset outside supported range")
    timed: list[tuple[int, str]] = []
    for raw in text.splitlines():
        tags = list(_LRC_TIME.finditer(raw))
        if not tags:
            continue
        body = _LRC_TIME.sub("", _OFFSET.sub("", raw)).strip()
        body = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", body)
        for tag in tags:
            fraction = int((tag[3] or "").ljust(3, "0") or "0")
            start = (int(tag[1]) * 60 + int(tag[2])) * 1000 + fraction + offset
            if not valid_time(abs(start)):
                raise ValueError("lyric time outside supported range")
            timed.append((max(0, start), body))
    timed = sorted(set(timed), key=lambda line: line[0])
    starts = sorted({start for start, _ in timed})
    result = []
    for start, body in timed:
        next_index = bisect.bisect_right(starts, start)
        # LRC has no explicit duration; bound the final line even without song duration.
        end = starts[next_index] if next_index < len(starts) else (duration_ms or start + 5000)
        result.append((start, max(0, end - start), body))
    return result


def select_line(lines: list[Line], position_ms: int | float) -> str:
    """Return the active line, or an empty string during instrumental gaps."""
    if not lines or not isinstance(position_ms, (int, float)) or not math.isfinite(position_ms):
        return ""
    index = bisect.bisect_right([line[0] for line in lines], position_ms) - 1
    if index < 0:
        return ""
    start, duration, text = lines[index]
    return text if start <= position_ms < start + duration else ""


def parse_word_timings(text: str) -> dict[str, list[list]]:
    """Keep original QRC word timestamps; never infer word timing from LRC."""
    content = re.search(r"\bLyricContent\s*=\s*([\"'])(.*?)\1\s*(?:/?>|\w+\s*=)", text, re.S)
    body = html.unescape(content.group(2) if content else text)
    result = {}
    for line in _QRC_LINE.finditer(body):
        words, cursor = [], 0
        for tag in re.finditer(r"\((\d+),(\d+)(?:,\d+)?\)", line[3]):
            value = " ".join(line[3][cursor:tag.start()].split())
            if value:
                start, duration = int(tag[1]), int(tag[2])
                if not all(valid_time(time) for time in (start, duration)):
                    raise ValueError("lyric word time outside supported range")
                words.append([start, duration, value])
            cursor = tag.end()
        if words:
            result[line[1]] = words
    return result


def _name(value: object) -> str:
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _artists(value: object) -> frozenset[str]:
    if isinstance(value, str):
        values = re.split(r"[/&、,，;；\n]", value)
    elif isinstance(value, list):
        values = [part for item in value for part in _artists(item.get("name", "") if isinstance(item, dict) else item)]
    else:
        values = []
    return frozenset(_name(item) for item in values if _name(item))


def _seconds(value: object) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else 0
    except (TypeError, ValueError):
        return 0


def _album(song: dict) -> str:
    value = song.get("albumInfo", {})
    return _name(value.get("name")) if isinstance(value, dict) else _name(value)


class LyricReader:
    """Keep one read-only connection and memoize archives / decoded lyrics.

    metadata uses title, artist, duration (seconds). last_error contains a short
    diagnostic without archived account data, file paths or lyric ciphertext.
    """

    def __init__(self, data_root: Path, cache_root: Path, node: str = "node"):
        self.data_root = Path(data_root).expanduser()
        self.cache_root = Path(cache_root).expanduser()
        self.node = node
        self.last_error = ""
        self._archive_signatures: dict[Path, tuple[int, int] | None] = {}
        self._archives: dict[Path, list[dict]] = {}
        self._connection: sqlite3.Connection | None = None
        self._db_identity: tuple[int, int] | None = None
        self._song_connection: sqlite3.Connection | None = None
        self._song_db_identity: tuple[int, int] | None = None
        self._song_queries: dict[str, tuple[tuple, float, list[dict]]] = {}
        self._decoded: dict[tuple[str, str, int], list[Line]] = {}
        self._failed: dict[tuple[str, str, int], str] = {}
        self._timed: dict[tuple[str, str, int], dict] = {}
        self.word_timings = {}
        self._pending_words = {}

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._song_connection is not None:
            self._song_connection.close()
            self._song_connection = None

    def _songs(self) -> list[dict]:
        songs: list[dict] = []
        for filename in ("PlayingList.archive", "normalPlayingList.archive"):
            path = self.data_root / "iTemp" / filename
            try:
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_size)
                if self._archive_signatures.get(path) != signature:
                    # Remove stale entries before reading a file being rewritten.
                    self._archives[path] = []
                    if stat.st_size > _MAX_BYTES:
                        raise ValueError("archive exceeds size limit")
                    top = resolve_archive(path.read_bytes())
                    if not isinstance(top, dict):
                        raise ValueError("invalid playlist archive")
                    playlist = top.get("PlayingList", {})
                    entries = playlist.get("ListData", []) if isinstance(playlist, dict) else []
                    current = top.get("LastPlayingIndex")
                    if isinstance(entries, list):
                        self._archives[path] = [dict(song, _current=filename == "PlayingList.archive" and index == current)
                                                for index, song in enumerate(entries)
                                                if isinstance(song, dict) and song.get("songId") and song.get("songName")]
                    self._archive_signatures[path] = signature
                songs.extend(self._archives.get(path, []))
            except FileNotFoundError:
                self._archives.pop(path, None)
                self._archive_signatures.pop(path, None)
            except (OSError, ValueError, plistlib.InvalidFileException, OverflowError, RecursionError):
                self._archives.pop(path, None)
                self._archive_signatures.pop(path, None)
                self.last_error = "playlist archive unavailable or invalid"
        return songs

    def match_song(self, metadata: dict) -> dict | None:
        """Match title, artists and available album data before selecting a song ID."""
        title, artists = _name(metadata.get("title")), _artists(metadata.get("artist"))
        album = _name(metadata.get("album"))
        if not title or not artists:
            self.last_error = "live title or artist missing"
            return None
        duration = _seconds(metadata.get("duration"))
        candidates: dict[str, dict] = {}
        for song in self._songs():
            if _name(song.get("songName")) != title or _artists(song.get("singerList")) != artists:
                continue
            if album and _album(song) and _album(song) != album:
                continue
            cached_duration = _seconds(song.get("song_Duration"))
            if duration and cached_duration and abs(duration - cached_duration) > 2:
                continue
            key = str(song["songId"])
            if key not in candidates or song.get("_current"):
                candidates[key] = song
        album_matches = {key: song for key, song in candidates.items() if album and _album(song) == album}
        if album_matches:
            candidates = album_matches
        if len(candidates) == 1:
            song = next(iter(candidates.values()))
            if str(song["songId"]).isdigit():
                return song
        # A verified current index can resolve duplicates only with duration evidence.
        current = [song for song in candidates.values() if song.get("_current") and duration and _seconds(song.get("song_Duration"))]
        if len(current) == 1 and str(current[0]["songId"]).isdigit():
            return current[0]
        if not candidates:
            fallback = [song for song in self._fallback_songs(str(metadata.get("title", "")).strip())
                        if _name(song.get("songName")) == title and _artists(song.get("singerList")) == artists]
            if album:
                exact = [song for song in fallback if _album(song) == album]
                fallback = exact or [song for song in fallback if not _album(song)]
            unique = {str(song["songId"]): song for song in fallback if str(song["songId"]).isdigit()}
            if len(unique) == 1:
                return next(iter(unique.values()))
        if not self.last_error:
            self.last_error = "song identity missing or ambiguous in local metadata"
        return None

    def _fallback_songs(self, title: str) -> list[dict]:
        """Use the small SONGS metadata table only after playlists fail to match.

        SONGS has no name index in the inspected database. Within one reader,
        positive queries are memoized and missing titles retried after five seconds.
        Main DB and WAL stat changes invalidate both, so a newly cached song is
        visible without a blob scan.
        """
        path = self.data_root / "qqmusic.sqlite"
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            signatures = []
            for candidate in (path, Path(str(path) + "-wal")):
                try:
                    item = candidate.stat()
                    signatures.append((item.st_ino, item.st_mtime_ns, item.st_size))
                except FileNotFoundError:
                    signatures.append(None)
            signature = tuple(signatures)
            cached = self._song_queries.get(title)
            now = time.monotonic()
            if cached and cached[0] == signature and (cached[2] or now - cached[1] < 5):
                return cached[2]
            if self._song_connection is None or self._song_db_identity != identity:
                if self._song_connection is not None:
                    self._song_connection.close()
                self._song_connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
                self._song_connection.execute("PRAGMA query_only=ON")
                self._song_db_identity = identity
            columns = {row[1] for row in self._song_connection.execute("PRAGMA table_info(SONGS)")}
            album_column = "album" if "album" in columns else "NULL"
            rows = self._song_connection.execute("SELECT id, name, singer, " + album_column + " FROM SONGS WHERE name = ?", (title,)).fetchmany(501)
            songs = [{"songId": song_id, "songName": name, "singerList": singer,
                      "albumInfo": {"name": album or ""}, "song_Duration": 0,
                      "_current": False} for song_id, name, singer, album in rows] if len(rows) <= 500 else []
            if len(self._song_queries) >= 128:
                self._song_queries.pop(next(iter(self._song_queries)))
            self._song_queries[title] = (signature, now, songs)
            return songs
        except FileNotFoundError:
            return []
        except (OSError, sqlite3.Error):
            if self._song_connection is not None:
                self._song_connection.close()
                self._song_connection = None
            self.last_error = "song metadata database unavailable or busy"
            return []

    def _connect(self) -> sqlite3.Connection:
        path = self.data_root / "iRRCache" / "rrdbcache.sqlite"
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if self._connection is None or self._db_identity != identity:
            self.close()
            # mode=ro sees committed WAL changes. immutable=1 would miss those.
            self._connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
            self._connection.execute("PRAGMA query_only=ON")
            self._db_identity = identity
        return self._connection

    def _decode(self, data: bytes, suffix: str, duration_ms: int) -> list[Line]:
        is_plist = data.startswith(b"bplist") or b"<plist" in data[:256]
        payload = resolve_archive(data) if is_plist else data
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        if not isinstance(payload, str):
            raise ValueError("unsupported lyric payload")
        payload = payload.strip()
        if re.fullmatch(r"[0-9a-fA-F\s]+", payload):
            decoder = Path(__file__).with_name("decode.js")
            process = subprocess.run([self.node, str(decoder)], input=payload, text=True, encoding="utf-8",
                                     capture_output=True, timeout=8, check=False)
            if process.returncode:
                raise ValueError("QRC decoder rejected payload")
            payload = process.stdout
        self._pending_words = parse_word_timings(payload)
        lines = parse_lyrics(payload, duration_ms)
        if not lines:
            raise ValueError("lyric payload has no timestamped lines")
        return lines

    def _disk_cache(self, key: str, digest: str, duration_ms: int, lines: list[Line] | None = None) -> list[Line] | None:
        path = self.cache_root / (key + ".json")
        if lines is None:
            try:
                if path.stat().st_size > _MAX_BYTES:
                    return None
                cached = json.loads(path.read_text(encoding="utf-8"))
                if (cached.get("version"), cached.get("sha256"), cached.get("duration_ms")) != (_CACHE_VERSION, digest, duration_ms):
                    return None
                rows = cached.get("lines")
                if not isinstance(rows, list) or not rows:
                    return None
                if not all(isinstance(row, list) and len(row) == 3 and type(row[0]) is int and type(row[1]) is int
                           and valid_time(row[0]) and valid_time(row[1]) and isinstance(row[2], str) for row in rows):
                    return None
                words = cached.get('words', {})
                if not isinstance(words, dict) or not all(isinstance(values, list) and all(
                        isinstance(row, list) and len(row) == 3 and type(row[0]) is int and type(row[1]) is int
                        and valid_time(row[0]) and valid_time(row[1]) and isinstance(row[2], str) for row in values)
                        for values in words.values()):
                    return None
                self._pending_words = words
                return sorted((tuple(row) for row in rows), key=lambda line: line[0])
            except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                return None
        try:
            self.cache_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.cache_root, prefix=".lyrics-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"version": _CACHE_VERSION, "sha256": digest, "duration_ms": duration_ms,
                           "lines": lines, "words": self._pending_words}, stream, ensure_ascii=False)
            os.replace(temporary, path)
        except OSError:
            self.last_error = "decoded lyric cache is not writable"
            if "temporary" in locals():
                temporary.unlink(missing_ok=True)
        return lines

    def get_lines(self, metadata: dict) -> list[Line]:
        self.last_error = ""
        self.word_timings = {}
        song = self.match_song(metadata)
        if song is None:
            return []
        song_id = str(song["songId"])
        duration_ms = round((_seconds(metadata.get("duration")) or _seconds(song.get("song_Duration"))) * 1000)
        keys = [song_id + suffix for suffix in (".qrc", ".lrc", "_trans.lrc")]
        try:
            rows = self._connect().execute("SELECT keyId, data FROM Cache WHERE keyId IN (?, ?, ?)", keys).fetchall()
        except (OSError, sqlite3.Error):
            self.close()
            self.last_error = "lyric database unavailable or busy"
            return []
        by_key = dict(rows)
        for key in keys:
            data = by_key.get(key)
            if not data:
                continue
            if not isinstance(data, bytes) or len(data) > _MAX_BYTES:
                self.last_error = "lyric payload invalid or exceeds size limit"
                continue
            digest = hashlib.sha256(data).hexdigest()
            identity = (key, digest, duration_ms)
            if identity in self._decoded:
                self.last_error = ""
                self.word_timings = self._timed.get(identity, {})
                return self._decoded[identity]
            if identity in self._failed:
                self.last_error = self._failed[identity]
                continue
            self.last_error = ""
            self._pending_words = {}
            lines = self._disk_cache(key, digest, duration_ms)
            if lines is None:
                try:
                    lines = self._decode(data, key.rsplit(".", 1)[1], duration_ms)
                except subprocess.TimeoutExpired:
                    self.last_error = "QRC decoder timed out"
                except OSError:
                    self.last_error = "QRC decoder runtime unavailable"
                except (ValueError, UnicodeError, plistlib.InvalidFileException, OverflowError, RecursionError):
                    self.last_error = "lyric payload could not be decoded"
                if lines is None:
                    self._failed[identity] = self.last_error
                    continue
                self._disk_cache(key, digest, duration_ms, lines)
            # Bound memory after prolonged playback; on-disk entries remain available.
            if len(self._decoded) >= 128:
                oldest = next(iter(self._decoded))
                self._decoded.pop(oldest)
                self._timed.pop(oldest, None)
            if len(self._failed) >= 128:
                self._failed.pop(next(iter(self._failed)))
            self._decoded[identity] = lines
            self._timed[identity] = self._pending_words
            self.word_timings = self._pending_words
            return lines
        if not self.last_error:
            self.last_error = "lyrics not cached for this song"
        return []
