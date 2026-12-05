import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers, Capture, Recorder, RecordingError, ConflictError, TransportClock, probe_transport_duration
from resources.lib.dvr import Rules
from resources.lib.library import Library

CONFIG={'server':'https://example.test','username':'synthetic','password':'synthetic','format':'ts'}


class DVRTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.store.save_config(CONFIG)
        self.store.replace_catalog([('1','News')],[('1','Channel One','1','one',1),('2','Channel Two','1','two',2)])
        self.channel=self.store.channel('1');self.timers=Timers(self.store)
        self.drive=self.root/'drive';self.drive.mkdir();self.timers.set_folder(self.drive)
        self.rules=Rules(self.store,self.timers);self.library=Library(self.store,self.timers)
        self.now=int(time.time())
    def tearDown(self):self.temp.cleanup()
    def programme(self,start,title='World News',episode=None,is_new=None,channel='one'):
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO programmes(channel,start,stop,title,description) VALUES(?,?,?,?,?)',
                       (channel,start,start+600,title,'A synthetic programme'))
            db.execute('CREATE TABLE IF NOT EXISTS programme_metadata(channel TEXT,start INTEGER,episode_id TEXT,is_new INTEGER,category TEXT,PRIMARY KEY(channel,start))')
            db.execute('INSERT OR REPLACE INTO programme_metadata VALUES(?,?,?,?,?)',(channel,start,episode,is_new,'News'))
    def add(self,first=100,last=200,priority=0):
        return self.timers.schedule(self.channel,'Recording',self.now+first,self.now+last,CONFIG,before=0,after=0,priority=priority)
    def video(self,ident):
        folder=self.drive/('SofaTV-'+ident);folder.mkdir()
        (folder/'part-0001.ts').write_bytes((b'G'+b'\0'*187)*50)
        (folder/'programme.json').write_text('{}')
        self.timers.update(ident,state='complete',bytes=9400)
        return folder

    def test_series_rule_reexpands_new_guide_and_survives_restart(self):
        self.programme(self.now+1000);rule=self.rules.add('series','World News',CONFIG,before=0,after=0)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],1)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],0)
        self.programme(self.now+3000)
        reopened=Rules(Store(self.root/'profile'))
        self.assertEqual(reopened.expand(CONFIG,now=self.now)['scheduled'],1)
        self.assertEqual(len(self.timers.list()),2)
        self.assertEqual(reopened.list()[0]['id'],rule)
        self.assertEqual(reopened.expand(dict(CONFIG,username='other'),now=self.now)['scheduled'],0)

    def test_identified_episode_tracks_guide_time_change_without_creating_duplicate(self):
        self.programme(self.now+1000,episode='s1e1',is_new=1)
        self.rules.add('series','World News',CONFIG,before=0,after=0)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],1)
        first=self.timers.list()[0]
        with self.store.connect() as db:db.execute('DELETE FROM programmes')
        self.programme(self.now+1600,episode='s1e1',is_new=1)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['rescheduled'],1)
        self.assertEqual(len(self.timers.list()),1)
        self.assertEqual(self.timers.get(first['id'])['event_start'],self.now+1600)

    def test_new_only_requires_metadata_and_deduplicates_episode_across_channels(self):
        self.timers.set_connections(2)
        self.programme(self.now+1000,episode='s1e1',is_new=1)
        self.programme(self.now+2000,episode='s1e1',is_new=1,channel='two')
        self.programme(self.now+3000,episode='s1e2',is_new=0)
        self.programme(self.now+4000)
        self.rules.add('series','World News',CONFIG,new_only=True,before=0,after=0)
        result=self.rules.expand(CONFIG,now=self.now)
        self.assertEqual(result['scheduled'],1)
        self.assertEqual(result['metadata_pending'],1)
        self.assertIn('metadata',self.rules.list()[0]['message'])
        self.assertEqual(len(self.timers.list()),1)

    def test_weekly_rule_uses_box_local_dates_and_can_pause(self):
        local=dt.datetime.fromtimestamp(self.now)
        minute=(local.hour*60+local.minute+20)%1440
        day=local.weekday() if minute>local.hour*60+local.minute else (local.weekday()+1)%7
        rule=self.rules.add('weekly','Weekly match',CONFIG,channel_id='1',weekdays=[day],minute=minute,
                            duration=300,before=0,after=0)
        result=self.rules.expand(CONFIG,now=self.now,days=7)
        self.assertGreaterEqual(result['scheduled'],1)
        for row in self.timers.list():
            stamp=dt.datetime.fromtimestamp(row['event_start'])
            self.assertEqual(stamp.weekday(),day);self.assertEqual(stamp.hour*60+stamp.minute,minute)
        self.rules.set_enabled(rule,False)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now,days=14)['scheduled'],0)
        self.rules.remove(rule,cancel_timers=True)
        self.assertTrue(all(r['state']=='cancelled' for r in self.timers.list()))

    def test_keyword_rule_and_conflict_report_are_persistent(self):
        self.programme(self.now+1000,'Blue Team match')
        self.programme(self.now+1000,'Red Team match',channel='two')
        self.rules.add('keyword','Blue matches',CONFIG,keyword='blue',priority=10,before=0,after=0)
        self.rules.add('keyword','All matches',CONFIG,keyword='match',priority=0,before=0,after=0)
        result=self.rules.expand(CONFIG,now=self.now)
        self.assertEqual(len(self.timers.list()),1)
        self.assertGreaterEqual(result['conflicts'],1)
        self.assertIn('conflict',self.rules.list()[1]['message'])

    def test_explicit_priority_can_replace_future_lower_timer_but_not_active(self):
        low=self.add(priority=0)
        with self.assertRaises(ConflictError) as result:
            self.timers.schedule(self.channel,'Preferred',self.now+110,self.now+210,CONFIG,before=0,after=0,priority=5)
        self.assertEqual(result.exception.conflicts[0]['id'],low)
        high=self.timers.schedule(self.channel,'Preferred',self.now+110,self.now+210,CONFIG,before=0,after=0,priority=5,prefer=True)
        self.assertEqual(self.timers.get(low)['state'],'cancelled')
        self.timers.update(high,state='recording')
        with self.assertRaises(ConflictError):
            self.timers.schedule(self.channel,'Still higher',self.now+120,self.now+220,CONFIG,before=0,after=0,priority=10,prefer=True)
        self.assertEqual(self.timers.get(high)['state'],'recording')

    def test_edit_is_transactional_and_extend_respects_overlap(self):
        first=self.add();second=self.add(300,400)
        with self.assertRaises(ConflictError):self.timers.edit(first,stop=self.now+350)
        self.assertEqual(self.timers.get(first)['stop'],self.now+200)
        self.timers.edit(first,title='New title',before=10,priority=4)
        self.assertEqual(self.timers.get(first)['title'],'New title')
        self.timers.update(first,state='recording')
        with self.assertRaises(RecordingError):self.timers.edit(first,title='Blocked')
        self.timers.extend(first,50)
        self.assertEqual(self.timers.get(first)['stop'],self.now+250)
        with self.assertRaises(ConflictError):self.timers.extend(first,100)

    def test_capture_rolls_parts_without_opening_another_provider_stream(self):
        packet=b'G'+b'\0'*187;opened=[]
        class Stream:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def geturl(self):return 'https://example.test/stream'
            def read(self,n):time.sleep(.02);return packet*100
        def opener(*a,**kw):opened.append(True);return Stream()
        ident=self.timers.record_now(self.channel,CONFIG,duration=2)
        self.timers.update(ident,state='recording')
        with patch('resources.lib.recording.SEGMENT_BYTES',18800):
            worker=Capture(self.timers,self.timers.get(ident),CONFIG,opener);worker.start();worker.join(6)
        self.assertFalse(worker.is_alive());self.assertEqual(len(opened),1)
        files=self.timers.files(self.timers.get(ident));self.assertGreater(len(files),1)
        self.assertTrue(all(p.stat().st_size==18800 for p in files))
        self.assertEqual(sum(p.stat().st_size for p in files),self.timers.get(ident)['bytes'])

    def test_record_now_and_source_url_only_accept_internal_matching_channel(self):
        ident=self.timers.record_now(self.channel,CONFIG,duration=300)
        row=self.timers.get(ident)
        config=dict(CONFIG,_source_url='http://127.0.0.1:1234/live.m3u8',_source_channel='1',format='m3u8')
        self.assertEqual(Capture(self.timers,row,config).source_url('m3u8'),config['_source_url'])
        with self.assertRaises(RecordingError):Capture(self.timers,row,dict(config,_source_url='https://evil.test')).source_url('m3u8')
        self.assertIn('example.test',Capture(self.timers,row,dict(config,_source_channel='2')).source_url('ts'))

    def test_one_connection_same_capture_keeps_live_but_other_channel_stops_it(self):
        import io
        import threading
        for shared in ('1','2'):
            ident=self.timers.record_now(self.channel,CONFIG,duration=5)
            events=[];opened=threading.Event()
            class Wrong(io.BytesIO):
                def geturl(self):return 'https://example.test/'
            def opener(*a,**kw):events.append('open');opened.set();return Wrong(b'not transport stream')
            manager=Recorder(self.timers,opener)
            manager.tick(CONFIG,True,lambda:events.append('stop'),shared_live_channel=shared)
            self.assertTrue(opened.wait(2));manager.shutdown()
            self.assertEqual(events,['open'] if shared=='1' else ['stop','open'])
            # Preserve the failed audit row; next iteration uses a fresh future end.
            with self.store.connect() as db:db.execute('DELETE FROM recordings WHERE id=?',(ident,))

    def test_library_resume_keep_and_safe_local_deletion(self):
        ident=self.add();folder=self.video(ident)
        self.library.set_progress(ident,25,100,0)
        self.assertEqual(self.library.items('recorded')[0]['position'],25)
        self.library.set_keep(ident,True)
        with self.assertRaises(RecordingError):self.library.delete(ident)
        self.library.set_keep(ident,False)
        result=self.library.delete(ident)
        self.assertTrue(result['local_deleted']);self.assertFalse(folder.exists())
        self.assertEqual(self.library.items('recorded'),[])
        self.assertEqual(len(self.timers.list()),1)

    def test_active_and_uploading_records_cannot_be_deleted(self):
        ident=self.add()
        with self.assertRaises(RecordingError):self.library.delete(ident)
        self.video(ident)
        with self.store.connect() as db:
            db.execute('CREATE TABLE cloud_uploads(recording TEXT,filename TEXT,state TEXT,verified INTEGER)')
            db.execute('INSERT INTO cloud_uploads VALUES(?,?,?,?)',(ident,'part-0001.ts','uploading',0))
        with self.assertRaises(RecordingError):self.library.delete(ident)

    def test_verified_retention_preserves_keep_and_unverified_files(self):
        ids=[self.add(100+1000*i,200+1000*i) for i in range(3)]
        for ident in ids:self.video(ident);self.library.set_watched(ident,True)
        self.library.set_keep(ids[1],True)
        with self.store.connect() as db:
            db.execute('CREATE TABLE cloud_uploads(recording TEXT,filename TEXT,state TEXT,verified INTEGER)')
            for ident in ids[:2]:db.execute('INSERT INTO cloud_uploads VALUES(?,?,?,?)',(ident,'part-0001.ts','uploaded',1))
        result=self.library.cleanup(1,now=self.now+10*86400)
        self.assertEqual(result['deleted'],[ids[0]])
        self.assertTrue((self.drive/('SofaTV-'+ids[1])).exists())
        self.assertTrue((self.drive/('SofaTV-'+ids[2])).exists())
        self.assertEqual(next(r for r in self.library.items('recorded') if r['id']==ids[0])['storage'],'pCloud only')

    def test_episode_identifiers_do_not_deduplicate_different_series(self):
        self.programme(self.now+1000,title='World News',episode='s1e1',is_new=1)
        self.programme(self.now+3000,title='Science News',episode='s1e1',is_new=1)
        self.rules.add('series','World News',CONFIG,before=0,after=0)
        self.rules.add('series','Science News',CONFIG,before=0,after=0)
        self.assertEqual(self.rules.expand(CONFIG,now=self.now)['scheduled'],2)

    def test_library_queries_are_bounded_before_scanning_recording_files(self):
        for i in range(5):self.video(self.add(100+i*1000,200+i*1000))
        with patch.object(self.timers,'files',wraps=self.timers.files) as scan:
            values=self.library.items('recorded',limit=2,offset=1)
            self.assertEqual(len(values),2);self.assertEqual(scan.call_count,2)
        self.assertEqual(self.library.items('recorded',search='%'),[])

    def test_cancellation_does_not_allow_deleting_files_still_being_written(self):
        ident=self.add();self.video(ident);self.timers.update(ident,state='recording')
        self.timers.cancel(ident)
        self.assertEqual(self.timers.get(ident)['state'],'cancelling')
        with self.assertRaises(RecordingError):self.library.delete(ident)
        # On restart, a cancelled capture must never be resumed.
        self.timers.recover()
        self.assertEqual(self.timers.get(ident)['state'],'cancelled')
        self.assertTrue(self.library.delete(ident)['local_deleted'])

    def test_active_chase_can_freeze_closed_start_segments_as_seekable_vod(self):
        ident=self.add();folder=self.video(ident)
        (folder/'part-0002.ts').write_bytes(b'current growing file')
        (folder/'parts.json').write_text(json.dumps({'parts':[{'filename':'part-0001.ts','duration':15.0,'closed':True,'estimated':False}]}))
        self.timers.update(ident,state='recording')
        frozen=self.library.chase_manifest(ident,force_end=True)
        self.assertIn('#EXT-X-PLAYLIST-TYPE:VOD',frozen);self.assertIn('#EXT-X-ENDLIST',frozen)
        self.assertIn('part-0001.ts',frozen);self.assertNotIn('part-0002.ts',frozen)
        self.assertNotIn('#EXT-X-ENDLIST',self.library.chase_manifest(ident))

    def test_failed_shared_capture_falls_back_to_original_format_once_without_leaking_checker_error(self):
        import threading
        ident=self.add();row=self.timers.get(ident);healthy=[True];disabled=threading.Event()
        config=dict(CONFIG,format='m3u8',_source_url='http://127.0.0.1:1234/live.m3u8',
                    _source_channel='1',_original_format='ts',_source_checker=lambda:healthy[0],_source_disabled=disabled)
        worker=Capture(self.timers,row,config)
        self.assertEqual(worker.source_url('m3u8'),config['_source_url'])
        healthy[0]=False;fallback=worker.source_url('m3u8')
        self.assertTrue(fallback.endswith('/1.ts'));self.assertIn('example.test',fallback)
        self.assertTrue(worker.config['_source_fallback']);self.assertTrue(disabled.is_set())
        healthy[0]=True;self.assertEqual(worker.source_url('m3u8'),fallback)
        def broken():raise OSError('synthetic-secret http://private.example')
        other=Capture(self.timers,row,dict(CONFIG,format='m3u8',_source_url=config['_source_url'],
                    _source_channel='1',_original_format='m3u8',_source_checker=broken))
        self.assertTrue(other.source_url('m3u8').endswith('/1.m3u8'))
        self.assertTrue(other.config['_source_fallback'])

    def test_hls_restarts_stagnant_shared_process_using_original_provider_url(self):
        import os
        ident=self.add();row=self.timers.get(ident);row['stop']=int(time.time())+30
        checks=[0];processes=[];urls=[]
        def healthy():checks[0]+=1;return checks[0]==1
        worker=Capture(self.timers,row,dict(CONFIG,format='m3u8',_source_url='http://127.0.0.1:1234/live.m3u8',
                    _source_channel='1',_original_format='ts',_source_checker=healthy))
        class Process:
            def __init__(self,active):self.active=active;self.terminated=False;self.polls=0
            def poll(self):
                self.polls+=1
                return None if self.active and self.polls<10 else 0
            def terminate(self):self.terminated=True;self.active=False
            def wait(self,timeout=None):self.active=False;return 0
        def launch(args,**kwargs):
            urls.append(args[args.index('-i')+1]);process=Process(not processes);processes.append(process)
            if len(processes)>1:worker.stop_event.set()
            return process
        directory=self.root/'hls-recovery';directory.mkdir()
        with patch.dict(os.environ,{'SOFATV_FFMPEG':'/bin/true'}), \
             patch('resources.lib.recording.subprocess.Popen',side_effect=launch), \
             patch.object(worker.stop_event,'wait',return_value=False):
            total,gaps,cancelled=worker.hls(directory,0,False)
        self.assertEqual(len(urls),2)
        self.assertEqual(urls[0],'http://127.0.0.1:1234/live.m3u8')
        self.assertTrue(urls[1].endswith('/1.ts'))
        self.assertTrue(processes[0].terminated)
        self.assertTrue(gaps);self.assertFalse(cancelled)

    def test_capacity_tracks_reserve_and_pending_estimates(self):
        self.add()
        value=self.library.capacity(10,now=self.now)
        self.assertTrue(value['available']);self.assertEqual(value['pending_estimated_bytes'],125000000)
        self.assertGreater(value['estimated_hours'],0)
        (self.drive/'.sofatv-volume.json').unlink()
        self.assertFalse(self.library.capacity()['available'])

    def test_pcr_clock_handles_packet_boundaries_wrap_and_real_media_duration(self):
        def packet(seconds):
            base=int(seconds*90000)%(1<<33);p=bytearray(188);p[0]=0x47;p[1]=1;p[2]=0;p[3]=0x20;p[4]=183;p[5]=0x10
            p[6]=(base>>25)&255;p[7]=(base>>17)&255;p[8]=(base>>9)&255;p[9]=(base>>1)&255;p[10]=((base&1)<<7)|126;p[11]=0
            return bytes(p)
        data=packet((1<<33)/90000-1)+packet(.5)+packet(1)
        clock=TransportClock();clock.feed(data[:77]);clock.feed(data[77:400]);clock.feed(data[400:])
        self.assertAlmostEqual(clock.duration(),2,places=4)
        p=self.root/'probe.ts';p.write_bytes(packet(100)+packet(102.5))
        self.assertAlmostEqual(probe_transport_duration(p),2.5,places=4)

    def test_chase_manifest_uses_only_closed_parts_and_marks_discontinuities(self):
        ident=self.add();folder=self.video(ident)
        (folder/'part-0002.ts').write_bytes((b'G'+b'\0'*187)*20)
        (folder/'parts.json').write_text(json.dumps({'parts':[{'filename':'part-0001.ts','duration':14.75,'closed':True,'estimated':False}]}))
        self.timers.update(ident,state='recording')
        manifest=self.library.chase_manifest(ident)
        self.assertIn('#EXTINF:14.750000',manifest)
        self.assertNotIn('part-0002.ts',manifest);self.assertNotIn('#EXT-X-ENDLIST',manifest)
        self.timers.update(ident,state='complete')
        manifest=self.library.chase_manifest(ident)
        self.assertIn('part-0002.ts',manifest);self.assertIn('#EXT-X-DISCONTINUITY',manifest)
        self.assertIn('#EXT-X-ENDLIST',manifest)



if __name__=='__main__':unittest.main()
