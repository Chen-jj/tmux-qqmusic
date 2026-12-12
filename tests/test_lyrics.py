"""Behavior tests for offline lyrics; fixtures never read a user's QQ account."""

from pathlib import Path
import plistlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from lyrics import LyricReader, parse_lyrics, parse_word_timings, resolve_archive, select_line


def archived_string(text):
    return plistlib.dumps({"$archiver": "NSKeyedArchiver", "$version": 100000,
                          "$objects": ["$null", text], "$top": {"root": plistlib.UID(1)}},
                         fmt=plistlib.FMT_BINARY)


def playlist_bytes(songs, current=0):
    objects = ["$null"]

    def add(value):
        objects.append(value)
        return plistlib.UID(len(objects) - 1)

    entries = []
    for song_id, title, artists, duration in songs:
        singers = [add({"name": add(artist)}) for artist in artists]
        entries.append(add({"songId": song_id, "songName": add(title),
                            "song_Duration": add(duration),
                            "singerList": add({"NS.objects": singers})}))
    playlist = add({"ListData": add({"NS.objects": entries})})
    return plistlib.dumps({"$objects": objects, "$top": {"PlayingList": playlist,
                                                          "LastPlayingIndex": current}},
                         fmt=plistlib.FMT_BINARY)


class TestArchive(unittest.TestCase):
    def test_resolve_archive_collections_and_inert_classes(self):
        data = {"$objects": ["$null", {"NS.keys": [plistlib.UID(2)],
                                       "NS.objects": [plistlib.UID(3)],
                                       "$class": plistlib.UID(9999)},
                             "song", {"NS.objects": [plistlib.UID(4), plistlib.UID(0)]},
                             {"NS.string": "稻香", "$class": plistlib.UID(9999)}],
                "$top": {"root": plistlib.UID(1)}}
        assert resolve_archive(data) == {"song": ["稻香", None]}
        assert resolve_archive(archived_string("歌词")) == "歌词"

    def test_resolve_archive_rejects_bad_references(self):
        cases = [(["$null"], plistlib.UID(2), "outside"),
                 (["$null", {"self": plistlib.UID(1)}], plistlib.UID(1), "cyclic")]
        for objects, root, error in cases:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                resolve_archive({"$objects": objects, "$top": {"root": root}})

    def test_small_binary_archive_cannot_expand_without_bound(self):
        value='leaf'
        for _ in range(20):
            value=[value,value]
        archive=plistlib.dumps({'$objects':['$null'], '$top':{'root':value}},fmt=plistlib.FMT_BINARY)
        self.assertLess(len(archive),1024)
        with self.assertRaisesRegex(ValueError,'expansion limit'):
            resolve_archive(archive)


class TestDecoderLimits(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'),'Node.js is required for encrypted QRC')
    def test_compressed_large_output_is_rejected_without_echoing_data(self):
        root=Path(__file__).resolve().parents[1]
        producer="const {encryptQrc}=require('./vendor/qrc-decoder.cjs'); process.stdout.write(encryptQrc('x'.repeat(8*1024*1024+1)));"
        encrypted=subprocess.check_output(['node','-e',producer],cwd=root,timeout=8)
        self.assertLess(len(encrypted),100_000)
        result=subprocess.run(['node',str(root/'scripts/decode.js')],input=encrypted,capture_output=True,timeout=8)
        self.assertEqual(result.returncode,1)
        self.assertEqual(result.stdout,b'')
        self.assertEqual(result.stderr,b'QRC decode failed: malformed data or unavailable decoder\n')


class TestParsing(unittest.TestCase):
    def test_oversized_local_line_and_word_times_are_rejected(self):
        for value in (10**308,10**400):
            with self.assertRaises(ValueError):
                parse_lyrics('['+str(value)+',1000]test')
            with self.assertRaises(ValueError):
                parse_word_timings('[0,1000]test(0,'+str(value)+')')

    def test_parse_qrc_preserves_lines_and_word_text(self):
        cases = [
            '<QrcInfos><Lyric_1 LyricContent="[0,3000]歌曲 - 歌手\n[3200,500]你(3200,100)好(3300,200) &amp; 世界\n[9000,800]再见(9000,800)"/></QrcInfos>',
            "<Lyric_1 LyricContent='[0,3000]歌曲 - 歌手\x01\n[3200,500]你(3200,100)好(3300,200) &amp; 世界\n[9000,800]再见(9000,800)'/>",
            '[0,3000]歌曲 - 歌手\n[3200,500]你(3200,100)好(3300,200) &amp; 世界\n[9000,800]再见(9000,800)',
        ]
        for content in cases:
            with self.subTest(content=content[:35]):
                lines = parse_lyrics(content)
                assert len(lines) == 3
                assert lines[1:] == [(3200, 500, "你好 & 世界"), (9000, 800, "再见")]

    def test_parse_lrc_repeated_tags_fraction_offset_and_blank_line(self):
        text = '[ti:歌名]\n[offset:+250]\n[00:01.2][00:04.025]你好\n[00:05.00]\n[01:02:35]最后一句'
        assert parse_lyrics(text, 65000) == [
            (1450, 2825, "你好"), (4275, 975, "你好"),
            (5250, 57350, ""), (62600, 2400, "最后一句")]
        assert parse_lyrics('[offset:-1500]\n[00:01.00]开始')[0][0] == 0
        assert parse_lyrics("只有未同步歌词") == []

    def test_select_line_intro_gaps_end_and_seek(self):
        lines = [(1000, 500, "第一句"), (3000, 1000, "第二句"), (5000, 0, "")]
        cases = [(0, ""), (1000, "第一句"), (1499, "第一句"), (1500, ""),
                 (2500, ""), (3000, "第二句"), (4000, ""), (1000, "第一句"),
                 (999999, ""), (float("nan"), "")]
        for position, expected in cases:
            with self.subTest(position=position):
                assert select_line(lines, position) == expected


class TestLyricReader(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "iTemp").mkdir()
        (self.root / "iRRCache").mkdir()
        self.writer = sqlite3.connect(self.root / "iRRCache/rrdbcache.sqlite")
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.execute("CREATE TABLE Cache(keyId TEXT PRIMARY KEY, data BLOB)")
        self.writer.commit()
        self.addCleanup(self.writer.close)
        self.reader = LyricReader(self.root, self.root / "decoded")
        self.addCleanup(self.reader.close)
        self.metadata = {"title": "稻香", "artist": "周杰伦", "duration": 240}

    def test_disk_cache_rejects_oversized_word_times(self):
        self.reader._pending_words={}
        self.reader._disk_cache('song','digest',1000,[(0,1000,'test')])
        path=self.reader.cache_root/'song.json'
        cached=json.loads(path.read_text())
        cached['words']={'0':[[0,10**400,'test']]}
        path.write_text(json.dumps(cached))
        self.assertIsNone(self.reader._disk_cache('song','digest',1000))

    def write_playlist(self, songs, name="PlayingList.archive", current=0):
        (self.root / "iTemp" / name).write_bytes(playlist_bytes(songs, current))

    def put(self, key, data):
        self.writer.execute("INSERT OR REPLACE INTO Cache VALUES(?, ?)", (key, data))
        self.writer.commit()

    def test_match_song_ignores_stale_current_index(self):
        self.write_playlist([(1, "别的歌", ["周杰伦"], 240), (2, "稻香", ["翻唱者"], 240)])
        self.write_playlist([(3, "稻香", ["周杰伦"], 240)], "normalPlayingList.archive")
        assert self.reader.match_song(self.metadata)["songId"] == 3
        self.put("1.lrc", archived_string("[00:00]错误歌词"))
        self.put("3.lrc", archived_string("[00:01]正确歌词"))
        assert self.reader.get_lines(self.metadata) == [(1000, 239000, "正确歌词")]

    def test_match_song_checks_versions_artists_and_duration(self):
        self.write_playlist([(1, "稻香 (Live)", ["周杰伦"], 240),
                             (2, "稻香", ["翻唱者"], 240),
                             (3, "稻香", ["周杰伦"], 300)])
        assert self.reader.match_song(self.metadata) is None
        assert self.reader.get_lines(self.metadata) == []
        assert self.reader.last_error
        assert self.reader.match_song({"title": "稻香（Live）", "artist": "周杰伦", "duration": 240})["songId"] == 1
        assert self.reader.match_song({"title": "稻香", "duration": 300}) is None

    def test_match_song_duets_and_ambiguous_versions(self):
        self.write_playlist([(1, "合唱", ["歌手甲", "歌手乙"], 240),
                             (2, "同名", ["歌手甲"], 240),
                             (3, "同名", ["歌手甲"], 300)], current=1)
        assert self.reader.match_song({"title": "合唱", "artist": "歌手乙 / 歌手甲", "duration": 240})["songId"] == 1
        assert self.reader.match_song({"title": "合唱", "artist": "歌手甲", "duration": 240}) is None
        assert self.reader.match_song({"title": "同名", "artist": "歌手甲"}) is None
        assert self.reader.match_song({"title": "同名", "artist": "歌手甲", "duration": 300})["songId"] == 3

    def test_get_lines_reads_committed_wal_and_refreshes_cipher_hash(self):
        self.write_playlist([(1, "稻香", ["周杰伦"], 240)])
        assert self.reader.get_lines(self.metadata) == []
        self.put("1.lrc", archived_string("[00:01.00]旧歌词"))
        assert (self.root / "iRRCache/rrdbcache.sqlite-wal").exists()
        assert self.reader.get_lines(self.metadata) == [(1000, 239000, "旧歌词")]
        self.put("1.lrc", archived_string("[00:02.00]新歌词"))
        assert self.reader.get_lines(self.metadata) == [(2000, 238000, "新歌词")]
        with self.assertRaises(sqlite3.OperationalError):
            self.reader._connection.execute("DELETE FROM Cache")
        self.reader.close()
        assert self.reader.get_lines(self.metadata) == [(2000, 238000, "新歌词")]

    def test_get_lines_handles_plain_xml_qrc(self):
        self.write_playlist([(1, "稻香", ["周杰伦"], 240)])
        self.put("1.qrc", b'<?xml version="1.0"?><QrcInfos><Lyric_1 LyricContent="[1000,500]hello(1000,500)"/></QrcInfos>')
        assert self.reader.get_lines(self.metadata) == [(1000, 500, "hello")]

    def test_get_lines_refreshes_rewritten_playlist_and_handles_corruption(self):
        self.write_playlist([(1, "旧歌", ["周杰伦"], 240)])
        assert self.reader.get_lines(self.metadata) == []
        self.write_playlist([(2, "稻香", ["周杰伦"], 240)])
        self.put("2.qrc", b"not encrypted lyric data")
        self.put("2_trans.lrc", archived_string("[00:01]translated"))
        assert self.reader.get_lines(self.metadata) == [(1000, 239000, "translated")]
        assert self.reader.last_error == ""
        (self.root / "iTemp/PlayingList.archive").write_bytes(b"corrupt")
        assert self.reader.get_lines(self.metadata) == []
        assert self.reader.last_error

    def test_match_song_fallback_checks_singers_distinct_ids_and_wal(self):
        self.write_playlist([(99, "别的歌", ["别的歌手"], 240)])
        metadata_db = sqlite3.connect(self.root / "qqmusic.sqlite")
        self.addCleanup(metadata_db.close)
        metadata_db.execute("PRAGMA journal_mode=WAL")
        metadata_db.execute("PRAGMA wal_autocheckpoint=0")
        metadata_db.execute("CREATE TABLE SONGS(id INTEGER, name TEXT, singer TEXT)")
        metadata_db.executemany("INSERT INTO SONGS VALUES(?, ?, ?)",
                                [(1, "稻香", "周杰伦"), (2, "稻香", "翻唱者"),
                                 (3, "合唱", "歌手甲\n歌手乙"), (1, "稻香", "周杰伦")])
        metadata_db.commit()
        self.put("1.lrc", archived_string("[00:02]fallback"))
        assert self.reader.get_lines(self.metadata) == [(2000, 238000, "fallback")]
        assert self.reader.match_song({"title": "合唱", "artist": "歌手甲 / 歌手乙"})["songId"] == 3
        assert self.reader.match_song({"title": "合唱", "artist": "歌手甲"}) is None
        metadata_db.execute("INSERT INTO SONGS VALUES(4, '稻香', '周杰伦')")
        metadata_db.commit()
        assert self.reader.get_lines(self.metadata) == []
        assert "ambiguous" in self.reader.last_error

    @unittest.skipUnless(shutil.which("node"), "Node decoder is unavailable")
    def test_get_lines_real_encrypted_qrc_and_persisted_cache(self):
        self.write_playlist([(1, "稻香", ["周杰伦"], 240)])
        vendor = Path(__file__).resolve().parents[1] / "vendor/qrc-decoder.cjs"
        encrypted = subprocess.run(["node", "-e", "process.stdout.write(require(process.argv[1]).encryptQrc('[1000,800]你好(1000,800)'))", str(vendor)],
                                   capture_output=True, text=True, check=True).stdout
        self.put("1.qrc", archived_string(encrypted))
        assert self.reader.get_lines(self.metadata) == [(1000, 800, "你好")]
        second = LyricReader(self.root, self.root / "decoded", node="missing-node-runtime")
        self.addCleanup(second.close)
        assert second.get_lines(self.metadata) == [(1000, 800, "你好")]
        assert second.last_error == ""
        self.put("1.qrc", archived_string("00"))
        assert second.get_lines(self.metadata) == []
        assert "runtime unavailable" in second.last_error

    @unittest.skipUnless(shutil.which("node"), "Node decoder is unavailable")
    def test_get_lines_decrypts_translation_lrc_envelope(self):
        self.write_playlist([(1, "稻香", ["周杰伦"], 240)])
        vendor = Path(__file__).resolve().parents[1] / "vendor/qrc-decoder.cjs"
        encrypted = subprocess.run(["node", "-e", "process.stdout.write(require(process.argv[1]).encryptQrc('[00:01.50]translated'))", str(vendor)],
                                   capture_output=True, text=True, check=True).stdout
        self.put("1_trans.lrc", archived_string(encrypted))
        assert self.reader.get_lines(self.metadata) == [(1500, 238500, "translated")]

    @unittest.skipUnless(shutil.which("node"), "Node decoder is unavailable")
    def test_decoder_diagnostics_do_not_echo_payload(self):
        decoder = Path(__file__).resolve().parents[1] / "scripts/decode.js"
        process = subprocess.run(["node", str(decoder)], input="private-account-data", capture_output=True, text=True)
        assert process.returncode == 1
        assert process.stdout == ""
        assert "private-account-data" not in process.stderr
        assert "QRC decode failed" in process.stderr


if __name__ == "__main__":
    unittest.main()
