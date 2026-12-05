import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.telemetry import EventLog,playback_timeline

class TelemetryTests(unittest.TestCase):
 def setUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.log=EventLog(self.root,4096)
 def tearDown(self):self.temp.cleanup()
 def test_only_schema_fields_and_enum_values_are_retained(self):
  secret='https://user:secret@example.test/stream?auth=secret'
  self.assertTrue(self.log.emit('tune_started',elapsed_ms=150,buffered=True,retry=1,url=secret,password=secret))
  self.assertFalse(self.log.emit(secret,message=secret))
  self.log.emit('cloud_state',state=secret,attempts=float('nan'),verified='secret')
  self.assertNotIn('secret',self.log.path.read_text())
  self.assertEqual(self.log.recent()[0]['fields'],{'elapsed_ms':150,'buffered':True,'retry':1})
 def test_logs_rotate_with_bounded_disk_usage_and_private_modes(self):
  for n in range(300):self.log.emit('tune_started',elapsed_ms=n,buffered=True,retry=0)
  for file in (self.log.path,self.log.previous):
   self.assertLessEqual(file.stat().st_size,4096);self.assertEqual(file.stat().st_mode&0o777,0o600)
  self.assertLessEqual(len(self.log.recent(20)),20)
 def test_busy_lock_never_blocks_a_playback_or_ui_thread(self):
  with (self.root/'.events.lock').open('a+b') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   self.assertFalse(self.log.emit('startup',version='1.4.91'))
 def test_export_refilters_tampered_log_text(self):
  self.log.path.write_text(json.dumps({'event':'startup','time':2,'fields':{'version':'https://secret','token':'secret'}})+'\nnot json\n')
  self.assertEqual(self.log.recent(),[{'event':'startup','time':2,'fields':{}}])
 def test_symlink_log_is_not_followed(self):
  other=self.root/'other';other.write_text('unchanged');self.log.path.symlink_to(other)
  self.assertFalse(self.log.emit('startup',version='1.4.91'));self.assertEqual(other.read_text(),'unchanged')
 def test_replay_distance_includes_time_since_frozen_snapshot(self):
  row=playback_timeline('replay',position=20,total=100,buffer_seconds=130,replay_total=100,replay_captured_at=1000,now=1030)
  self.assertEqual(row['behind_live'],110);self.assertTrue(row['seekable'])
 def test_malformed_oversized_numbers_cannot_break_diagnostics_or_timeline(self):
  self.log.emit('tune_started',elapsed_ms=10**1000,retry=float('inf'),buffered=True)
  self.assertEqual(self.log.recent()[0]['fields'],{'buffered':True})
  row=playback_timeline('recorded',position=10**1000,total=10**1000,now=1000)
  self.assertEqual(row['position'],0);self.assertFalse(row['seekable'])
 def test_direct_live_paused_does_not_invent_timeline_or_live_distance(self):
  row=playback_timeline('live',position=float('nan'),total=-200,paused=True,now=1000)
  self.assertIsNone(row['behind_live']);self.assertFalse(row['seekable']);self.assertEqual(row['total'],0)
 def test_recorded_and_cloud_positions_are_bounded(self):
  for mode in ('recorded','cloud'):
   row=playback_timeline(mode,position=500,total=200,now=1000)
   self.assertEqual(row['position'],200);self.assertTrue(row['seekable']);self.assertEqual(row['behind_live'],0)
if __name__=='__main__':unittest.main()
