"""Guards and evidence aggregation for bounded synthetic native endurance."""
from pathlib import Path
import json,sys,tempfile,unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.qa.bridge import atomic,PURPOSE
from tools.qa.fixtures import seed
from tools.qa.soak import guard,duration_seconds,summary,Events,command_snapshot,Soak
from tools.qa.fixtures import Store
from unittest.mock import patch


class SoakTests(unittest.TestCase):
 def test_duration_is_bounded_and_seven_days_is_not_the_smoke_default(self):
  self.assertEqual(duration_seconds(5),300)
  self.assertEqual(duration_seconds(10080),7*24*3600)
  for bad in (0,-1,10081,float('inf'),float('nan')):
   with self.subTest(value=bad),self.assertRaises(ValueError):duration_seconds(bad)
 def test_only_marked_synthetic_loopback_profiles_can_run(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);work=root/'work';work.mkdir();runtime=root/'portable_data';profile=runtime/'userdata/addon_data/script.sofatv';profile.mkdir(parents=True)
   (profile/'.sofatv-qa-profile').touch();atomic(work/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
   atomic(work/'prepare-result.json',{'runtime':str(runtime)})
   seed(profile,work,channels=1,recordings=0,at=1800000000)
   self.assertEqual(guard(work)[1],profile)
   values=json.loads((profile/'provider.json').read_text());values['username']='another-account';atomic(profile/'provider.json',values)
   with self.assertRaises(ValueError):guard(work)
   values['username']='qa';atomic(profile/'provider.json',values);atomic(profile/'pcloud.json',{})
   with self.assertRaises(ValueError):guard(work)
 def test_resource_summary_reports_actual_trend_without_leak_claim(self):
  result=summary([{'elapsed_seconds':0,'rss_mib':100,'temperature_c':55},
                  {'elapsed_seconds':3600,'rss_mib':120,'temperature_c':60}])
  self.assertEqual(result['rss_trend_mib_per_hour'],20)
  self.assertEqual(result['rss_max_mib'],120);self.assertEqual(result['maximum_temperature_c'],60)
  self.assertIn('not_established',result['memory_leak_conclusion'])
 def test_event_rotation_and_partial_lines_do_not_duplicate_or_lose_observed_records(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);path=root/'events.jsonl'
   line=lambda event,fields:json.dumps({'event':event,'time':1800000000,'fields':fields})+'\n'
   path.write_text(line('startup',{'version':'1.4.91'}));events=Events(root);events.scan(prime=True)
   with path.open('a') as stream:stream.write(line('tune_started',{'elapsed_ms':150,'buffered':False,'retry':0}))
   self.assertEqual(events.scan()['tune_started'],1)
   path.rename(root/'events.previous.jsonl');path.write_text(line('recording_state',{'state':'complete','bytes':188}))
   self.assertEqual(events.scan()['recording_state:complete'],1)
   self.assertEqual(events.scan()['tune_started'],1)
   raw=line('tune_started',{'elapsed_ms':200,'buffered':True,'retry':0})
   with path.open('a') as stream:stream.write(raw[:20])
   self.assertEqual(events.scan()['tune_started'],1)
   with path.open('a') as stream:stream.write(raw[20:])
   self.assertEqual(events.scan()['tune_started'],2);self.assertEqual(events.tune,[150,200])
 def test_first_run_fixture_has_no_synthetic_account_or_recordings(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);profile=root/'profile';profile.mkdir();(profile/'.sofatv-qa-profile').touch()
   result=seed(profile,root,scenario='first-run',at=1800000000)
   self.assertEqual(result['channels'],0);self.assertEqual(result['recordings'],0)
   self.assertFalse((profile/'provider.json').exists());self.assertFalse((profile/'recording-options.json').exists())
 def test_command_sequence_survives_consumption_and_snapshot_does_not_log_payload_secrets(self):
  with tempfile.TemporaryDirectory() as d:
   store=Store(Path(d)/'profile');store.command('play','1')
   before=command_snapshot(store.directory);self.assertGreater(before['last_command_sequence'],0)
   self.assertEqual(before['pending_playback_commands'][0]['channel'],'1')
   store.take_commands();after=command_snapshot(store.directory)
   self.assertEqual(after['last_command_sequence'],before['last_command_sequence']);self.assertEqual(after['pending_playback_commands'],[])
   store.command('play-recording','opaque-private-payload');store.command('play','http://private.example/token')
   snapshot=command_snapshot(store.directory)
   self.assertNotIn('private',json.dumps(snapshot));self.assertIsNone(snapshot['pending_playback_commands'][0]['channel'])
 def test_failure_evidence_keeps_phase_state_and_intent_when_metrics_are_unavailable(self):
  with tempfile.TemporaryDirectory() as d:
   obj=Soak.__new__(Soak);obj.profile=Path(d);Store(obj.profile);obj.fixture={'port':18776};obj.phase='live_wait_start';obj.events=Events(obj.profile)
   state={'screen':'SofaTV.xml','window_id':13000,'focus':1101,'selected_label':'World News','controls':{'1101':{'size':6,'selected':0}},'properties':{'running':'true'}}
   class FakeBridge:
    def request(inner,command,**kwargs):
     if command['op']=='state':return state
     raise TimeoutError('No metrics response')
   obj.bridge=FakeBridge()
   with patch('tools.qa.soak.urllib.request.urlopen',side_effect=TimeoutError):value=obj.failure_evidence()
   self.assertEqual(value['phase'],'live_wait_start');self.assertEqual(value['native_state']['focus'],1101)
   self.assertEqual(value['command_intent']['last_command_sequence'],0)
   self.assertEqual(value['failure_metrics_unavailable'],'TimeoutError');self.assertEqual(value['provider_stats_unavailable'],'TimeoutError')


if __name__=='__main__':unittest.main()
