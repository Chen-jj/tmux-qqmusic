"""Behavior checks for persistent metadata, held lyrics and stable terminal cells."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from layout import MediaClock, Timeline, cell_width, field


class TimelineTests(unittest.TestCase):
    def test_instrumental_gap_holds_until_exact_next_start(self):
        timeline = Timeline([(1000, 200, '第一句'), (10000, 100, '第二句')])
        self.assertEqual(timeline.at(999), '')
        self.assertEqual(timeline.at(1200), '第一句')
        self.assertEqual(timeline.at(9999), '第一句')
        self.assertEqual(timeline.at(10000), '第二句')
        self.assertEqual(timeline.at(999999), '第二句')

    def test_blank_instrumental_markers_do_not_erase_previous_lyric(self):
        timeline = Timeline([(0, 200, '一句'), (1000, 9000, ''), (10000, 500, '下一句')])
        self.assertEqual(timeline.at(9000), '一句')
        self.assertEqual(timeline.next_start(2000), 10000)
        self.assertIsNone(timeline.next_start(10000))

    def test_backwards_seek_selects_the_correct_previous_line(self):
        timeline = Timeline([(1000, 50, '第一句'), (2000, 50, '第二句')])
        self.assertEqual(timeline.at(2100), '第二句')
        self.assertEqual(timeline.at(1100), '第一句')
        self.assertEqual(timeline.at(float('nan')), '')


class ClockTests(unittest.TestCase):
    def metadata(self, **updates):
        return dict(contentItemIdentifier='track', title='曲名', artist='歌手', album='专辑',
                    elapsedTimeMicros=0, timestampEpochMicros=100000000, playing=True, **updates)

    def test_native_timestamp_continues_with_monotonic_time(self):
        clock = MediaClock()
        clock.update(self.metadata(), 105, 1)
        self.assertEqual(clock.at(2), 6000)
        clock.update(self.metadata(), 5000, 3)
        self.assertEqual(clock.at(4), 8000)

    def test_stale_pause_and_resume_metadata_does_not_jump(self):
        clock = MediaClock()
        data = self.metadata()
        clock.update(data, 105, 1)
        clock.update(dict(data, playing=False), 106, 2)
        self.assertEqual(clock.at(100), 6000)
        clock.update(data, 999, 101)
        self.assertEqual(clock.at(102), 7000)

    def test_native_seek_and_new_track_reset_the_anchor(self):
        clock = MediaClock()
        data = self.metadata()
        clock.update(data, 105, 1)
        clock.update(dict(data, elapsedTimeMicros=2000000, timestampEpochMicros=1000000000), 1000, 10)
        self.assertEqual(clock.at(10), 2000)
        clock.update(dict(data, contentItemIdentifier='other', timestampEpochMicros=1001000000), 1001, 11)
        self.assertEqual(clock.at(11), 0)

    def test_missing_clock_does_not_invent_a_position(self):
        clock = MediaClock()
        clock.update({'title': '缺失时钟', 'playing': True}, 100, 1)
        self.assertIsNone(clock.at(1000))


class LayoutTests(unittest.TestCase):
    def test_title_and_artist_keep_the_same_number_of_cells(self):
        for text in ['陈奕迅', 'A very long English singer name', '名字很长很长很长很长', '李遐怡 (LeeHi)']:
            self.assertEqual(cell_width(field(text, 18)), 18)
        self.assertEqual(field('甲乙丙', 5), '甲乙…')

    def test_combining_marks_and_format_characters_are_safe(self):
        self.assertEqual(cell_width(field('e\u0301', 8)), 8)
        self.assertEqual(field('#[fg=red]', 20, False), '##[fg=red]')
        self.assertNotIn('\x1b', field('\x1b[31mhello', 20))


if __name__ == '__main__':
    unittest.main()
