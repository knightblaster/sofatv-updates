from pathlib import Path
import sys,tempfile,time,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.library import Library
from resources.lib.recording import Timers,account_id
from resources.lib.dvr import Rules
from resources.lib.cloud import Cloud,identity
CONFIG={'server':'https://example.test','username':'demo','password':'synthetic','format':'ts'}

class LibraryV15Tests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=Store(self.root/'profile');self.store.save_config(CONFIG)
  self.timers=Timers(self.store);self.library=Library(self.store,self.timers);self.rules=Rules(self.store,self.timers)
  drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
  self.store.replace_catalog([('1','News')],[('1','Channel','1','epg',1)])
  self.now=int(time.time())
 def tearDown(self):self.temp.cleanup()
 def add(self,n,title='Programme',account=None,rule_id=''):
  ident=('%032x'%n)
  with self.store.connect() as db:
   db.execute("INSERT INTO recordings(id,title,channel_id,channel_name,account,event_start,event_stop,start,stop,state,bytes,folder,volume,created,rule_id) VALUES(?,?,?,?,?,?,?,?,?,'complete',188,?,?,?,?)",
     (ident,title,'1','Channel',account or account_id(CONFIG),self.now+n*100,self.now+n*100+90,self.now+n*100,self.now+n*100+90,self.timers.options()['folder'],self.timers.options()['volume'],self.now,rule_id))
  return ident
 def test_groups_are_global_and_members_page_independently(self):
  for n in range(1,241):self.add(n,'World News' if n%2 else 'Nature')
  groups=self.library.groups('recorded',limit=1)
  self.assertEqual(groups[0]['count'],120)
  first=self.library.items('recorded',group_title=groups[0]['key'],limit=7)
  second=self.library.items('recorded',group_title=groups[0]['key'],offset=7,limit=7)
  self.assertEqual(len(first),7);self.assertFalse({x['id'] for x in first}&{x['id'] for x in second})
 def test_grouping_preserves_accounts_and_does_not_guess_series(self):
  self.add(1,'ÉDITION  spéciale');self.add(2,'édition spéciale');self.add(3,'édition spéciale',account='other')
  groups=self.library.groups();self.assertEqual(sorted(g['count'] for g in groups),[1,2]);self.assertTrue(all(not g['series'] for g in groups))
  self.assertEqual(len(self.library.items(search='ÉDITION')),3)
 def test_series_rule_and_episode_metadata_must_match_recording_account(self):
  rule=self.rules.add('series','A series',CONFIG);ident=self.add(1,'Episode title',rule_id=rule)
  self.add(2,'Other recording',account='other',rule_id=rule)
  with self.store.connect() as db:db.execute('INSERT INTO programme_metadata VALUES(?,?,?,?,?)',('epg',self.now+100,'s1e2',1,'Drama'))
  rows={r['id']:r for r in self.library.items()}
  self.assertEqual(rows[ident]['series_title'],'A series');self.assertEqual(rows[ident]['episode_id'],'s1e2')
  self.assertEqual(rows['%032x'%2]['series_title'],'');self.assertEqual(rows['%032x'%2]['episode_id'],'')
 def test_episode_metadata_uses_the_explicit_guide_mapping(self):
  from resources.lib.experience import Experience
  ident=self.add(1);Experience(self.store).set_channel('1',epg_id='mapped')
  with self.store.connect() as db:
   db.execute('INSERT INTO programme_metadata VALUES(?,?,?,?,?)',('epg',self.now+100,'wrong-episode',1,'Drama'))
   db.execute('INSERT INTO programme_metadata VALUES(?,?,?,?,?)',('mapped',self.now+100,'right-episode',1,'Drama'))
  self.assertEqual(self.library.items()[0]['episode_id'],'right-episode')
 def test_continue_filters_before_limit_and_uses_last_resume_time(self):
  first=self.add(1)
  for n in range(2,151):self.add(n)
  self.library.set_progress(first,10,100)
  rows=self.library.items('continue',limit=5)
  self.assertEqual([r['id'] for r in rows],[first])
 def test_deleted_entries_are_filtered_before_paging(self):
  for n in range(1,6):self.add(n)
  with self.store.connect() as db:db.execute('INSERT INTO recording_library(id,local_deleted) VALUES(?,1)',('%032x'%5,))
  self.assertEqual(len(self.library.items('recorded',limit=3)),3)
  self.assertNotIn('%032x'%5,[r['id'] for r in self.library.items()])
 def test_cloud_verification_is_linked_account_scoped(self):
  cloud=Cloud(self.store,self.timers);cloud.set_config({'host':'api.pcloud.com','token':'synthetic','token_type':'auth','userid':42},verify=False)
  ident=self.add(1)
  with self.store.connect() as db:
   db.execute("INSERT INTO cloud_uploads(recording,filename,account,size,mtime_ns,state,verified) VALUES(?,?,?,188,0,'uploaded',1)",(ident,'part-0001.ts','api.pcloud.com:999'))
  self.assertFalse(self.library.items()[0]['cloud_verified']);self.assertFalse(self.library.is_verified(ident))
  with self.store.connect() as db:db.execute('UPDATE cloud_uploads SET account=?',(identity(cloud.config()),))
  self.assertTrue(self.library.items()[0]['cloud_verified']);self.assertTrue(self.library.is_verified(ident))
 def test_inventory_uses_one_database_connection_for_page(self):
  for n in range(1,30):self.add(n)
  with patch.object(self.store,'connect',wraps=self.store.connect) as connect:
   self.assertEqual(len(self.library.items(limit=20)),20);self.assertEqual(connect.call_count,1)
 def test_repeated_record_now_reuses_current_timer_without_extending(self):
  ident=self.timers.record_now(self.store.channel('1'),CONFIG,120)
  first=self.timers.get(ident)
  self.assertEqual(self.timers.record_now(self.store.channel('1'),CONFIG,3600),ident)
  self.assertEqual(self.timers.get(ident)['event_stop'],first['event_stop']);self.assertEqual(len(self.timers.list()),1)
 def test_duplicate_pending_operations_and_update_requests_are_coalesced(self):
  self.store.take_commands()
  self.store.command('record-now','1');self.store.command('record-now','1')
  self.store.command('install-update');self.store.command('install-update');self.store.command('rollback-update')
  rows=self.store.take_commands();self.assertEqual([r['kind'] for r in rows],['record-now','rollback-update'])
if __name__=='__main__':unittest.main()

class CloudPageV15Tests(unittest.TestCase):
 def test_group_header_metadata_never_probes_usb_and_member_enrichment_is_batched(self):
  import json
  from resources.lib.cloud_library import CloudLibrary
  with tempfile.TemporaryDirectory() as folder:
   store=Store(Path(folder)/'profile');cloud=Cloud(store,Timers(store))
   cloud.set_config({'host':'api.pcloud.com','token':'synthetic','token_type':'auth','userid':42},verify=False)
   account=identity(cloud.config())
   with store.connect() as db:
    for n in range(250):
     ident='%032x'%n;data={'id':ident,'title':'Programme','channel_name':'Channel','state':'complete','event_start':n}
     db.execute('INSERT INTO cloud_library_summary(recording,account,data,refreshed) VALUES(?,?,?,?)',(ident,account,json.dumps(data),n))
   library=CloudLibrary(cloud)
   with patch.object(cloud.timers,'files',side_effect=AssertionError('Group headers must not probe USB')):
    with patch.object(store,'connect',wraps=store.connect) as connect:
     rows=library.items(limit=2000,local_state=False);self.assertEqual(len(rows),250);self.assertEqual(connect.call_count,1)
   with patch.object(store,'connect',wraps=store.connect) as connect:
    page=library.page_states(rows[:20]);self.assertEqual(len(page),20);self.assertEqual(connect.call_count,1)
   self.assertTrue(all(row['state']=='cloud-only' for row in page))

class RescheduleSafetyTests(unittest.TestCase):
 setUp=LibraryV15Tests.setUp
 tearDown=LibraryV15Tests.tearDown
 def test_cancelled_empty_airing_can_be_explicitly_rescheduled_with_same_id(self):
  channel=self.store.channel('1');first=self.timers.schedule(channel,'Future event',self.now+600,self.now+900,CONFIG,before=0,after=0)
  self.timers.cancel(first)
  again=self.timers.schedule(channel,'Future event',self.now+600,self.now+900,CONFIG,before=30,after=60)
  self.assertEqual(again,first);self.assertEqual(len(self.timers.list()),1)
  self.assertEqual(self.timers.get(first)['state'],'scheduled');self.assertEqual(self.timers.get(first)['start'],self.now+570)
 def test_unflushed_real_video_is_protected_even_if_database_byte_count_is_zero(self):
  from resources.lib.recording import RecordingError
  channel=self.store.channel('1');first=self.timers.schedule(channel,'Future',self.now+600,self.now+900,CONFIG,before=0,after=0);self.timers.cancel(first)
  folder=self.root/'drive'/('SofaTV-'+first);folder.mkdir();(folder/'part-0001.ts').write_bytes(b'video')
  with self.assertRaises(RecordingError):self.timers.schedule(channel,'Future',self.now+600,self.now+900,CONFIG,before=0,after=0)
  self.assertEqual((folder/'part-0001.ts').read_bytes(),b'video');self.assertEqual(self.timers.get(first)['state'],'cancelled')
 def test_transfer_history_prevents_rearming_an_old_cloud_job(self):
  from resources.lib.recording import RecordingError
  channel=self.store.channel('1');first=self.timers.schedule(channel,'Future',self.now+600,self.now+900,CONFIG,before=0,after=0);self.timers.cancel(first)
  cloud=Cloud(self.store,self.timers)
  with self.store.connect() as db:db.execute("INSERT INTO cloud_uploads(recording,filename,account,size,mtime_ns,state,verified) VALUES(?,?,?,188,0,'uploaded',1)",(first,'part-0001.ts','test:1'))
  with self.assertRaises(RecordingError):self.timers.schedule(channel,'Future',self.now+600,self.now+900,CONFIG,before=0,after=0)
  self.assertEqual(self.timers.get(first)['state'],'cancelled')
