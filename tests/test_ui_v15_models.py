"""1.5 view-model acceptance: state honesty, repeat protection and grouping."""
import json
from pathlib import Path
import sys,tempfile,time,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.ui_models import (ActionGate,clock_text,playback_view,recording_badge,
    recording_progress,group_cached_recordings,guide_rows)
from resources.lib.core import Store
from resources.lib.date_models import local_timestamp

class PlaybackStateTests(unittest.TestCase):
 def test_live_capture_range_is_not_presented_as_a_player_position(self):
  view=playback_view({'mode':'live','buffer_seconds':90,'position':0,'total':0,'seekable':False,'updated':100},now=101)
  self.assertFalse(view['timeline_visible']);self.assertEqual(view['percent'],0);self.assertEqual(view['captured'],'01:30');self.assertEqual(view['label'],'LIVE')
 def test_replay_distance_is_explicitly_approximate_and_missing_distance_not_invented(self):
  view=playback_view({'mode':'replay','buffer_seconds':80,'position':10,'total':40,'behind_live':50,'updated':100},now=100)
  self.assertIn('About 00:50 behind live',view['detail']);self.assertEqual(view['percent'],25)
  view=playback_view({'mode':'replay','buffer_seconds':80,'position':10,'total':40,'behind_live':None,'updated':100},now=100)
  self.assertNotIn('behind live',view['detail'])
 def test_stale_or_invalid_snapshot_never_promises_seeking(self):
  for value in ({'updated':1,'mode':'recorded','seekable':True},{'updated':100,'mode':'other','position':float('nan'),'total':float('inf')},None):
   view=playback_view(value,now=100)
   self.assertTrue(0<=view['percent']<=100)
   if not value or value.get('updated')==1:self.assertFalse(view['seekable']);self.assertTrue(view['stale'])
 def test_recording_progress_clamps_and_long_event_clock_has_hours(self):
  row={'position':40000,'total':10800,'watched':True,'keep':True}
  self.assertEqual(recording_progress(row)['percent'],100);self.assertIn('Keep forever',recording_progress(row)['label'])
  self.assertEqual(clock_text(10801),'3:00:01');self.assertEqual(clock_text(-1),'00:00')

class RecordingDateTests(unittest.TestCase):
 def test_leap_day_and_minute_values_round_trip_in_local_timezone(self):
  stamp=local_timestamp(2028,2,29,23,59)
  self.assertEqual(time.localtime(stamp)[:5],(2028,2,29,23,59))
 def test_invalid_date_or_time_is_rejected_before_a_timer_can_be_written(self):
  for args in ((2027,2,29,20,0),(2028,13,1,20,0),(2028,1,1,24,0),(2028,1,1,20,60)):
   with self.assertRaises(ValueError):local_timestamp(*args)

class StorageBadgeTests(unittest.TestCase):
 def test_queued_or_uploaded_unverified_never_appears_backed_up(self):
  row={'state':'complete','available':True,'cloud_status':'queued','cloud_progress':{'files':3,'verified':2}}
  self.assertEqual(recording_badge(row),'On USB · Upload pending')
  self.assertNotIn('Backed up',recording_badge(dict(row,cloud_status='uploading')))
  self.assertEqual(recording_badge(dict(row,cloud_verified=True)),'Backed up · On USB')
 def test_cloud_only_missing_drive_and_failed_video_are_distinct(self):
  self.assertEqual(recording_badge({'state':'cloud-only'}),'Cloud only · verified')
  self.assertEqual(recording_badge({'state':'complete','available':False,'bytes':100}),'Drive unavailable')
  self.assertEqual(recording_badge({'state':'failed','bytes':0}),'Failed · no playable video')
 def test_keep_flag_alone_is_not_cloud_verification(self):
  self.assertEqual(recording_badge({'state':'complete','available':True,'keep':True}),'On USB')

class InteractionTests(unittest.TestCase):
 def test_held_action_is_ignored_but_another_action_and_later_press_work(self):
  gate=ActionGate(.7)
  self.assertTrue(gate.accept('delete',now=0));self.assertFalse(gate.accept('delete',now=.2))
  self.assertTrue(gate.accept('back',now=.3));self.assertTrue(gate.accept('delete',now=.8))
  gate.busy=True;self.assertFalse(gate.accept('save',now=10))
 def test_cloud_groups_use_exact_titles_and_do_not_invent_episode_numbers(self):
  rows=[{'id':'a','title':'The Show','event_start':1},{'id':'b','title':' the   SHOW ','event_start':2},
        {'id':'c','title':'The Show 2','event_start':3}]
  groups=group_cached_recordings(rows)
  self.assertEqual(len(groups),2);self.assertEqual(groups[1]['count'],2);self.assertFalse(groups[1]['series'])
  self.assertFalse(any('episode_id' in row for group in groups for row in group['rows']))
 def test_metadata_can_identify_a_series_without_parsing_title_suffixes(self):
  groups=group_cached_recordings([{'title':'Episode title','series_title':'A series','episode_id':'1.2','event_start':1}])
  self.assertEqual(groups[0]['title'],'A series');self.assertTrue(groups[0]['series'])

class GuideBusyTests(unittest.TestCase):
 def test_busy_budget_is_a_warning_and_existing_recording_still_has_rec_badge(self):
  with tempfile.TemporaryDirectory() as folder:
   store=Store(folder)
   with store.connect() as db:db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('one',100,300,'Programme',''))
   channels=[{'id':'1','epg_id':'one','name':'One'}]
   timers=[{'channel_id':'2','event_start':100,'event_stop':300,'start':90,'stop':310,'state':'recording'}]
   self.assertEqual(guide_rows(store,channels,100,timers,connections=1)[0]['cells'][0]['badge'],'BUSY')
   self.assertEqual(guide_rows(store,channels,100,timers,connections=2)[0]['cells'][0]['badge'],'')
   timers[0]['channel_id']='1'
   self.assertEqual(guide_rows(store,channels,100,timers,connections=1)[0]['cells'][0]['badge'],'REC')

if __name__=='__main__':unittest.main()
