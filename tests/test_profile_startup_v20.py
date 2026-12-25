"""Profile reads must not wait behind recording/checkpoint writers at startup."""
import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ADDON=Path(__file__).resolve().parents[1]/'addons/script.sofatv'
sys.path.insert(0,str(ADDON))
from resources.lib.core import Store,atomic_json
from resources.lib.profiles import Profiles,account_key
from resources.lib.experience import Experience
from resources.lib.recording import Timers
from resources.lib.library import Library
import resources.lib.profiles as profiles_module

CONFIG={'server':'https://synthetic.invalid','username':'synthetic','password':'synthetic-password'}

WORKER=r'''
import json,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from resources.lib.core import Store
from resources.lib.profiles import Profiles,account_key
store=Store(sys.argv[2]);root=Path(sys.argv[3]);number=sys.argv[4]
(root/('ready-'+number)).write_text('ready')
deadline=time.monotonic()+15
while not (root/'go').exists():
    if time.monotonic()>deadline:raise RuntimeError('profile test start barrier timed out')
    time.sleep(.005)
profiles=Profiles(store)
with store.connect() as db:
    value={'profiles':db.execute('SELECT COUNT(*) FROM household_profiles').fetchone()[0],
           'migrations':db.execute('SELECT COUNT(*) FROM profile_migrations WHERE account=?',(account_key(store),)).fetchone()[0],
           'favourites':[r[0] for r in db.execute("SELECT id FROM profile_favourites WHERE account=? AND profile='default' ORDER BY id",(account_key(store),))]}
print(json.dumps(value))
'''


class LowBusyStore:
    """Keep real SQLite semantics but expose any unwanted writer wait promptly."""
    def __init__(self,store):self.store=store;self.statements=[]
    @contextlib.contextmanager
    def connect(self):
        db=sqlite3.connect(self.store.database,timeout=.05);db.row_factory=sqlite3.Row
        db.set_trace_callback(self.statements.append)
        try:
            yield db;db.commit()
        except BaseException:db.rollback();raise
        finally:db.close()
    def __getattr__(self,key):return getattr(self.store,key)


class ProfileStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.store.save_config(CONFIG)
        self.store.replace_catalog([('1','News')],[('1','One','1','one',1),('2','Two','1','two',2),('3','Three','1','three',3)])
        with self.store.connect() as db:db.executemany('INSERT INTO favourites VALUES(?)',[('1',),('2',)])
    def tearDown(self):self.temp.cleanup()

    def initialized(self):
        atomic_json(self.store.directory/'experience.json',{'large_text':True})
        timers=Timers(self.store);Experience(self.store);Library(self.store,timers)
        return timers

    def writer(self):
        writer=sqlite3.connect(self.store.database,timeout=.05);writer.execute('BEGIN IMMEDIATE')
        return writer

    def test_ready_profiles_use_no_sql_mutations_or_file_lock_with_a_writer_held(self):
        self.initialized();proxy=LowBusyStore(self.store);writer=self.writer()
        started=time.monotonic()
        try:
            with patch.object(profiles_module.fcntl,'flock',side_effect=AssertionError('initialized profiles took a file lock')):
                Profiles(proxy)
        finally:writer.rollback();writer.close()
        self.assertLess(time.monotonic()-started,1)
        self.assertTrue(proxy.statements)
        mutations=[s for s in proxy.statements if s.lstrip().split(None,1)[0].upper() not in ('SELECT','PRAGMA','WITH')]
        self.assertEqual(mutations,[])

    def test_initialized_experience_and_library_start_while_another_connection_writes(self):
        timers=self.initialized();proxy=LowBusyStore(self.store);writer=self.writer()
        started=time.monotonic()
        try:
            with patch.object(profiles_module.fcntl,'flock',side_effect=AssertionError('initialized profiles took a file lock')):
                experience=Experience(proxy)
                library=Library(proxy,timers)
        finally:writer.rollback();writer.close()
        self.assertLess(time.monotonic()-started,1)
        self.assertTrue(experience.prefs()['large_text']);self.assertIs(library.timers,timers)
        profile_names=('household_profiles','profile_favourites','profile_migrations','content_labels')
        profile_writes=[s for s in proxy.statements if s.lstrip().split(None,1)[0].upper() not in ('SELECT','PRAGMA','WITH') and any(name in s for name in profile_names)]
        self.assertEqual(profile_writes,[])

    def test_four_processes_migrate_legacy_favourites_exactly_once(self):
        barrier=self.root/'barrier';barrier.mkdir();children=[]
        expected={'profiles':1,'migrations':1,'favourites':['1','2']}
        try:
            for number in range(4):
                children.append(subprocess.Popen([sys.executable,'-c',WORKER,str(ADDON),str(self.store.directory),str(barrier),str(number)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
            deadline=time.monotonic()+15
            while len(list(barrier.glob('ready-*')))<4:
                if time.monotonic()>deadline:self.fail('profile migration children did not become ready')
                if any(child.poll() is not None for child in children):self.fail('profile child exited before the start barrier')
                time.sleep(.005)
            (barrier/'go').write_text('go')
            for child in children:
                out,error=child.communicate(timeout=20)
                self.assertEqual(child.returncode,0,error);self.assertEqual(json.loads(out),expected)
        finally:
            for child in children:
                if child.poll() is None:child.kill();child.communicate(timeout=5)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM profile_favourites').fetchone()[0],2)
            self.assertEqual([r[0] for r in db.execute('SELECT id FROM favourites ORDER BY id')],['1','2'])

    def test_new_provider_account_migrates_its_own_legacy_rows_without_changing_previous_account(self):
        Profiles(self.store);first=account_key(self.store)
        self.store.save_config(dict(CONFIG,username='other-account'));second=account_key(self.store)
        self.assertNotEqual(first,second)
        with self.store.connect() as db:db.execute("INSERT INTO favourites VALUES('3')")
        Profiles(self.store);Profiles(self.store)
        # Once marked, stale legacy rows must not be copied again on every read.
        with self.store.connect() as db:db.execute("INSERT INTO favourites VALUES('1')")
        Profiles(self.store)
        with self.store.connect() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT id FROM profile_favourites WHERE account=? ORDER BY id',(first,))],['1','2'])
            self.assertEqual([r[0] for r in db.execute('SELECT id FROM profile_favourites WHERE account=? ORDER BY id',(second,))],['3'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM household_profiles').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM profile_migrations').fetchone()[0],2)

    def test_missing_default_profile_is_repaired_without_losing_existing_favourites(self):
        profiles=Profiles(self.store);who=account_key(self.store)
        with self.store.connect() as db:db.execute("DELETE FROM household_profiles WHERE id='default'")
        repaired=Profiles(self.store)
        self.assertEqual(repaired.active()['id'],'default')
        with self.store.connect() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT id FROM profile_favourites WHERE account=? ORDER BY id',(who,))],['1','2'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM profile_migrations').fetchone()[0],1)

if __name__=='__main__':unittest.main()
