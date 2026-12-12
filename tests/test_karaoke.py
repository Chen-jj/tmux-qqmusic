import re
import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from lyrics import parse_word_timings
from layout import Karaoke,cell_width,singing_lines

def visible(text):return re.sub(r'#\[[^]]*\]','',text).replace('##','#')
class KaraokeTests(unittest.TestCase):
 def test_song_artist_and_credit_headers_are_not_in_the_lyric_bar(self):
  lines=[(0,1000,'今夜烟花灿烂 - 吴雨霏 (Kary Ng)'),(1000,1000,'词：陈咏谦'),(2000,1000,'真正的歌词')]
  self.assertEqual(singing_lines(lines,'今夜烟花灿烂','吴雨霏'),[lines[-1]])
 def test_title_words_in_sung_lyrics_are_kept(self):
  lines=[(0,1000,'今夜烟花灿烂'),(1000,1000,'唱给吴雨霏的歌')]
  self.assertEqual(singing_lines(lines,'今夜烟花灿烂','吴雨霏'),lines)
 def test_word_timestamps_preserved(self):
  words=parse_word_timings('<Lyric_1 LyricContent="[1000,500]甲(1000,200)乙(1200,300)\n[2000,300]下一句(2000,300)" />')
  self.assertEqual(words['1000'],[[1000,200,'甲'],[1200,300,'乙']])
  self.assertEqual(parse_word_timings('[00:01]LRC has no words'),{})
 def test_qq_progress_coefficient_and_word_tail(self):
  karaoke=Karaoke((1000,1000,'ABCD'),[[1000,1000,'ABCD']],8)
  self.assertAlmostEqual(karaoke.sweep(1500),2.6)
  self.assertEqual(karaoke.sweep(1980),4)
  short=Karaoke((0,50,'A'),[[0,50,'A']],8)
  self.assertEqual(short.sweep(29),1)
 def test_fixed_width_centering_and_monotonic_mask(self):
  karaoke=Karaoke((1000,1000,'甲乙'),[[1000,1000,'甲乙']],8)
  a,_=karaoke.frame(1500);b,_=karaoke.frame(1499)
  self.assertEqual(a,b)
  self.assertEqual(visible(a),'  甲乙  ')
  self.assertEqual(cell_width(visible(a)),8)
 def test_long_line_scroll_tracks_the_singing_edge(self):
  karaoke=Karaoke((0,2000,'ABCDEFGHIJKLMNOPQRST'),[[0,2000,'ABCDEFGHIJKLMNOPQRST']],8)
  first,off1=karaoke.frame(0);last,off2=karaoke.frame(2000)
  self.assertEqual(visible(first),'ABCDEFGH');self.assertEqual(off1,0)
  self.assertEqual(visible(last),'MNOPQRST');self.assertEqual(off2,12)
 def test_static_interlude_keeps_last_frame(self):
  karaoke=Karaoke((0,1000,'末句'),[[0,1000,'末句']],10)
  first,_=karaoke.frame(1001);last,_=karaoke.frame(99999)
  self.assertEqual(first,last);self.assertFalse(karaoke.moving(99999))
 def test_mixed_text_final_wide_character_is_visible(self):
  text='甲'*12+'A末'
  karaoke=Karaoke((0,2000,text),[[0,2000,text]],22)
  frame,offset=karaoke.frame(2000)
  self.assertEqual(offset,6)
  self.assertTrue(visible(frame).rstrip().endswith('A末'))
  self.assertEqual(cell_width(visible(frame)),22)
 def test_odd_width_tail_does_not_clip_a_han_glyph(self):
  text='甲乙丙丁末'
  karaoke=Karaoke((0,1000,text),[[0,1000,text]],7)
  frame,offset=karaoke.frame(1000)
  self.assertEqual(offset,4)
  self.assertEqual(visible(frame),'丙丁末 ')
 def test_unstamped_suffix_is_revealed_at_the_word_tail(self):
  text='A'*24+'无时间标签的句尾'
  karaoke=Karaoke((0,1000,text),[[0,1000,'A'*24]],22)
  frame,_=karaoke.frame(978)
  self.assertTrue(visible(frame).rstrip().endswith('无时间标签的句尾'))
  self.assertEqual(cell_width(visible(frame)),22)
 def test_word_and_tail_boundaries_are_scheduled_before_next_animation_frame(self):
  karaoke=Karaoke((0,150,'甲乙'),[[0,50,'甲'],[50,100,'乙']],22)
  self.assertEqual(karaoke.next_change(0),50)
  self.assertEqual(karaoke.next_change(50),128)
  self.assertIsNone(karaoke.next_change(128))
 def test_short_final_word_is_not_filled_before_its_start(self):
  karaoke=Karaoke((0,1010,'ABCDEFGHIJ末'),[[0,1000,'ABCDEFGHIJ'],[1000,10,'末']],7)
  self.assertEqual(karaoke.sweep(990),10)
  self.assertEqual(karaoke.sweep(1000),12)
  self.assertEqual(karaoke.next_change(990),1000)
if __name__=='__main__':unittest.main()
