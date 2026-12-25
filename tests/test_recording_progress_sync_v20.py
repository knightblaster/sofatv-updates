"""One viewer's recording progress must survive local/cloud and box changes."""
import contextlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ADDON=Path(__file__).resolve().parents[1]/'addons/script.sofatv'
sys.path.insert(0,str(ADDON))
from resources.lib.core import Store
from resources.lib.experience import Experience
from resources.lib.household import Household
from resources.lib.library import Library
from resources.lib.profiles import Profiles,account_key
from resources.lib.recording import Timers

CONFIG={'server':'https://synthetic.invalid','username':'viewer','password':'synthetic-password'}


class RecordingProgressSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.a=self.box('a');self.b=self.box('b')
        self.a.household.add_peer(self.b.household.device_id,'http://127.0.0.1:8766','b'*40)
        self.b.household.add_peer(self.a.household.device_id,'http://127.0.0.1:8765','a'*40)
        now=int(time.time())
        self.ident=self.a.timers.schedule(self.a.store.channel('1'),'Shared recording',now+10,now+110,CONFIG,before=0,after=0)
        self.a.timers.update(self.ident,state='complete',bytes=1880)
        original=self.a.timers.get(self.ident)
        second=dict(original,folder=str(self.b.drive),volume=self.b.timers.options()['volume'])
        with self.b.store.connect() as db:
            db.execute('INSERT INTO recordings('+','.join(second)+') VALUES('+','.join('?' for _ in second)+')',list(second.values()))
        for box in (self.a,self.b):
            folder=box.drive/('SofaTV-'+self.ident);folder.mkdir()
            for part in ('part-0001.ts','part-0002.ts'):(folder/part).write_bytes((b'G'+b'\0'*187)*5)
            box.store.take_commands()

    def tearDown(self):self.temp.cleanup()

    def box(self,name):
        store=Store(self.root/name);store.save_config(CONFIG)
        store.replace_catalog([('1','News')],[('1','News','1','epg',1)])
        timers=Timers(store);drive=self.root/(name+'-drive');drive.mkdir();timers.set_folder(drive)
        library=Library(store,timers);experience=Experience(store);household=Household(store)
        return SimpleNamespace(store=store,timers=timers,drive=drive,library=library,experience=experience,household=household)

    def sync(self,source,target):
        return target.household.import_state(source.household.export_state(),source.household.device_id)

    def progress_stamp(self,box,profile='default'):
        scope=account_key(box.store) if profile=='default' else account_key(box.store)+':'+profile
        with box.store.connect() as db:
            row=db.execute("SELECT updated FROM media_progress WHERE account=? AND kind='recording' AND id=?",(scope,self.ident)).fetchone()
        return row[0]

    def set_state_stamp(self,box,stamp,profile='default'):
        scope=account_key(box.store) if profile=='default' else account_key(box.store)+':'+profile
        with box.store.connect() as db:db.execute('UPDATE recording_profile_state SET updated=? WHERE account=? AND id=?',(stamp,scope,self.ident))

    def test_local_recording_progress_resumes_as_cloud_after_real_household_sync(self):
        self.a.library.set_progress(self.ident,37,100,part=1)
        self.sync(self.a,self.b)
        cloud=self.b.experience.media_progress('cloud',self.ident)
        self.assertEqual(cloud['position'],37);self.assertEqual(cloud['total'],100)
        self.assertEqual(self.b.library.progress(self.ident)['position'],37)
        self.assertEqual([r['id'] for r in self.b.library.items('continue')],[self.ident])

    def test_newer_cloud_completion_updates_local_watched_continue_and_old_part(self):
        self.a.library.set_progress(self.ident,10,100,part=1)
        self.sync(self.a,self.b)
        self.b.experience.set_media_progress('cloud',self.ident,96,100)
        # Make the relative order explicit for old databases whose state stamps
        # use seconds, and retain the real write API and real peer merge.
        latest=self.progress_stamp(self.b)
        self.set_state_stamp(self.b,max(0,latest-1))
        self.sync(self.b,self.a)
        progress=self.a.library.progress(self.ident)
        self.assertEqual(progress['position'],96);self.assertTrue(progress['watched']);self.assertEqual(progress['part'],0)
        row=self.a.library.items('recorded')[0]
        self.assertTrue(row['watched']);self.assertEqual(row['position'],96)
        self.assertEqual(self.a.library.items('continue'),[])

    def test_newer_mark_unwatched_overrides_completion_until_progress_advances(self):
        self.a.experience.set_media_progress('cloud',self.ident,96,100)
        self.a.library.set_watched(self.ident,False)
        stamp=self.progress_stamp(self.a);self.set_state_stamp(self.a,stamp+1000)
        self.assertFalse(self.a.library.progress(self.ident)['watched'])
        self.assertEqual([r['id'] for r in self.a.library.items('continue')],[self.ident])
        self.sync(self.a,self.b)
        self.assertFalse(self.b.library.progress(self.ident)['watched'])
        self.assertEqual([r['id'] for r in self.b.library.items('continue')],[self.ident])
        self.b.experience.set_media_progress('cloud',self.ident,97,100)
        with self.b.store.connect() as db:
            db.execute("UPDATE media_progress SET updated=? WHERE account=? AND kind='recording' AND id=?",(stamp+2000,account_key(self.b.store),self.ident))
        self.assertTrue(self.b.library.progress(self.ident)['watched']);self.assertEqual(self.b.library.items('continue'),[])

    def test_legacy_aliases_choose_latest_without_writes_or_writer_wait(self):
        scope=account_key(self.a.store)
        with self.a.store.connect() as db:
            db.executemany('INSERT INTO media_progress VALUES(?,?,?,?,?,?)',[(scope,'recording',self.ident,12,100,1700000000000000000),(scope,'cloud',self.ident,45,100,1800000000)])
        statements=[]
        @contextlib.contextmanager
        def readonly():
            db=sqlite3.connect(self.a.store.database,timeout=.05);db.row_factory=sqlite3.Row;db.set_trace_callback(statements.append)
            try:yield db;db.commit()
            except BaseException:db.rollback();raise
            finally:db.close()
        writer=sqlite3.connect(self.a.store.database,timeout=.05);writer.execute('BEGIN IMMEDIATE')
        try:
            with patch.object(self.a.store,'connect',readonly):
                self.assertEqual(self.a.experience.media_progress('recording',self.ident)['position'],45)
                self.assertEqual(self.a.experience.media_progress('cloud',self.ident)['position'],45)
                self.assertEqual(self.a.library.progress(self.ident)['position'],45)
                self.assertEqual(self.a.library.items('continue')[0]['position'],45)
        finally:writer.rollback();writer.close()
        mutations=[s for s in statements if s.lstrip().split(None,1)[0].upper() not in ('SELECT','PRAGMA','WITH')]
        self.assertEqual(mutations,[])
        with self.a.store.connect() as db:
            db.execute("UPDATE media_progress SET updated=1900000000000000000 WHERE kind='recording'")
        self.assertEqual(self.a.experience.media_progress('cloud',self.ident)['position'],12)

    def test_new_cloud_write_uses_canonical_row_and_removes_legacy_alias(self):
        scope=account_key(self.a.store)
        with self.a.store.connect() as db:
            db.execute('INSERT INTO media_progress VALUES(?,?,?,?,?,?)',(scope,'cloud',self.ident,5,100,100))
            db.execute('INSERT INTO media_progress VALUES(?,?,?,?,?,?)',(scope,'provider','vod:7',22,100,100))
        self.a.experience.set_media_progress('cloud',self.ident,62,100)
        with self.a.store.connect() as db:
            rows=db.execute('SELECT kind,position FROM media_progress WHERE account=? AND id=?',(scope,self.ident)).fetchall()
            provider=db.execute("SELECT position FROM media_progress WHERE kind='provider'").fetchone()[0]
        self.assertEqual([(r['kind'],r['position']) for r in rows],[('recording',62)])
        self.assertEqual(provider,22)
        self.assertEqual(self.a.experience.media_progress('recording',self.ident)['position'],62)

    def test_new_progress_beats_a_future_dated_legacy_alias_retained_by_peer(self):
        future=int(time.time())+86400;scope=account_key(self.a.store)
        with self.a.store.connect() as db:
            db.execute('INSERT INTO media_progress VALUES(?,?,?,?,?,?)',(scope,'cloud',self.ident,5,100,future))
        self.sync(self.a,self.b)
        self.a.experience.set_media_progress('cloud',self.ident,62,100)
        self.assertGreater(self.progress_stamp(self.a),future*10**9)
        self.sync(self.a,self.b)
        self.assertEqual(self.b.experience.media_progress('cloud',self.ident)['position'],62)
        self.assertEqual(self.b.library.progress(self.ident)['position'],62)

    def test_profile_progress_remains_separate_after_real_peer_merge(self):
        other=Profiles(self.a.store).create('Other viewer')['id']
        self.a.library.set_progress(self.ident,20,100)
        self.a.library.for_profile(other).set_progress(self.ident,55,100)
        self.sync(self.a,self.b)
        self.assertEqual(Experience(self.b.store,'default').media_progress('cloud',self.ident)['position'],20)
        self.assertEqual(Experience(self.b.store,other).media_progress('cloud',self.ident)['position'],55)
        self.assertEqual(self.b.library.for_profile('default').progress(self.ident)['position'],20)
        self.assertEqual(self.b.library.for_profile(other).progress(self.ident)['position'],55)

    def test_pinned_library_saves_original_viewer_after_active_profile_changes(self):
        other=Profiles(self.a.store).create('Other viewer')['id']
        pinned=self.a.library.for_profile('default')
        Profiles(self.a.store).activate(other)
        pinned.set_progress(self.ident,42,100,part=1)
        self.assertEqual(pinned.progress(self.ident)['position'],42)
        self.assertEqual(self.a.library.progress(self.ident)['position'],0)
        self.assertEqual(Experience(self.a.store,'default').media_progress('cloud',self.ident)['position'],42)
        self.assertEqual(Experience(self.a.store,other).media_progress('recording',self.ident)['position'],0)
        self.assertEqual([r['id'] for r in pinned.items('continue')],[self.ident])
        self.assertEqual(self.a.library.items('continue'),[])

    def test_profile_activation_queues_stop_only_for_an_actual_switch(self):
        profiles=Profiles(self.a.store);other=profiles.create('Other viewer')['id'];self.a.store.take_commands()
        profiles.activate('default');self.assertEqual(self.a.store.take_commands(),[])
        profiles.activate(other);self.assertEqual([r['kind'] for r in self.a.store.take_commands()],['stop'])
        profiles.activate(other);self.assertEqual(self.a.store.take_commands(),[])

    def test_failed_profile_switch_authentication_keeps_viewer_and_queues_no_stop(self):
        profiles=Profiles(self.a.store);self.a.experience.set_pin('1234')
        child=profiles.create('Child',{'blocked_channels':['missing']},pin='1234')['id']
        profiles.activate(child);self.a.store.take_commands()
        with self.assertRaises(ValueError):profiles.activate('default',pin='0000')
        self.assertEqual(profiles.active()['id'],child);self.assertEqual(self.a.store.take_commands(),[])
        profiles.activate('default',pin='1234')
        self.assertEqual([r['kind'] for r in self.a.store.take_commands()],['stop'])

if __name__=='__main__':unittest.main()
