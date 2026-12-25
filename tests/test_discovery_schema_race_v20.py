"""Concurrent Kodi interpreters must share one recoverable discovery migration."""
import contextlib
import fcntl
import json
import os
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
from resources.lib.core import Store
from resources.lib.discovery import Discovery
import resources.lib.discovery as discovery_module

INDEXES={'discovery_programmes':'programmes','discovery_recordings':'recordings',
         'discovery_provider':'provider_items','discovery_cloud':'cloud_library_summary'}

WORKER=r'''
import json,os,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from resources.lib.core import Store
from resources.lib.discovery import Discovery
store=Store(sys.argv[2]);root=Path(sys.argv[3]);number=sys.argv[4]
(root/('ready-'+number)).write_text('ready')
deadline=time.monotonic()+15
while not (root/'go').exists():
    if time.monotonic()>deadline:raise RuntimeError('test start barrier timed out')
    time.sleep(.005)
Discovery(store)
with store.connect() as db:
    names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts={name:db.execute('SELECT COUNT(*) FROM '+name).fetchone()[0] for name in
        ('discovery_programmes','discovery_recordings','discovery_provider','discovery_cloud') if name in names}
print(json.dumps(counts))
'''

CRASH_WORKER=r'''
import os,sys
sys.path.insert(0,sys.argv[1])
from resources.lib.core import Store
from resources.lib.discovery import Discovery
class PowerCut(Discovery):
    def _build_index(self,db,spec):
        super()._build_index(db,spec)
        os._exit(71)
PowerCut(Store(sys.argv[2]))
raise RuntimeError('the migration did not exercise the crash hook')
'''


class ConnectionProxy:
    def __init__(self,db,owner):self.db=db;self.owner=owner
    def execute(self,sql,*args,**kwargs):
        self.owner.statements.append(sql)
        if 'CREATE VIRTUAL TABLE' in sql.upper():
            self.owner.virtual_attempts+=1
            if self.owner.failure:raise sqlite3.OperationalError(self.owner.failure)
        return self.db.execute(sql,*args,**kwargs)
    def executescript(self,sql,*args,**kwargs):
        self.owner.statements.append(sql)
        if 'CREATE VIRTUAL TABLE' in sql.upper():
            self.owner.virtual_attempts+=1
            if self.owner.failure:raise sqlite3.OperationalError(self.owner.failure)
        return self.db.executescript(sql,*args,**kwargs)
    def set_progress_handler(self,callback,instructions):
        if callback is None:return self.db.set_progress_handler(None,instructions)
        def counted():
            self.owner.budget_calls+=1
            return callback()
        return self.db.set_progress_handler(counted,instructions)
    def __getattr__(self,key):return getattr(self.db,key)


class StoreProxy:
    def __init__(self,store,failure=''):
        self.store=store;self.failure=failure;self.virtual_attempts=0;self.budget_calls=0;self.statements=[]
    @contextlib.contextmanager
    def connect(self):
        with self.store.connect() as db:yield ConnectionProxy(db,self)
    def __getattr__(self,key):return getattr(self.store,key)


class DiscoverySchemaRaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');now=int(time.time())
        self.store.replace_catalog([('1','News')],[('1','News','1','epg',1)])
        with self.store.connect() as db:
            db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('epg',now,now+3600,'Coastal programme','A synthetic guide event'))
    def tearDown(self):self.temp.cleanup()

    def media(self):
        with self.store.connect() as db:
            db.executescript('''CREATE TABLE recordings(id TEXT PRIMARY KEY,title TEXT,channel_name TEXT);
                CREATE TABLE provider_items(id TEXT PRIMARY KEY,title TEXT,plot TEXT);
                CREATE TABLE cloud_library_summary(recording TEXT PRIMARY KEY,data TEXT);''')
            db.execute('INSERT INTO recordings VALUES(?,?,?)',('local','Coastal local','News'))
            db.execute('INSERT INTO provider_items VALUES(?,?,?)',('provider','Coastal provider','Film'))
            db.execute('INSERT INTO cloud_library_summary VALUES(?,?)',('cloud',json.dumps({'title':'Coastal cloud','channel_name':'News'})))

    def assert_ready(self,expected):
        with self.store.connect() as db:
            for name,count in expected.items():
                self.assertEqual(db.execute('SELECT COUNT(*) FROM '+name).fetchone()[0],count,name)
                triggers={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE ?",(name+'_%',))}
                self.assertTrue({name+'_ai',name+'_ad',name+'_au'}<=triggers,(name,triggers))
                matches=db.execute('SELECT rowid FROM '+name+' WHERE '+name+' MATCH ?',('"Coastal"',)).fetchall()
                self.assertEqual(len(matches),count,name)

    def concurrent(self,expected):
        barrier=self.root/('barrier-'+str(time.time_ns()));barrier.mkdir();children=[]
        try:
            for number in range(4):
                children.append(subprocess.Popen([sys.executable,'-c',WORKER,str(ADDON),str(self.store.directory),str(barrier),str(number)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True))
            deadline=time.monotonic()+15
            while len(list(barrier.glob('ready-*')))<4:
                if time.monotonic()>deadline:self.fail('concurrent discovery children did not become ready')
                if any(child.poll() is not None for child in children):
                    self.fail('a child exited before the discovery start barrier')
                time.sleep(.005)
            (barrier/'go').write_text('go')
            for child in children:
                out,error=child.communicate(timeout=20)
                self.assertEqual(child.returncode,0,error)
                self.assertEqual(json.loads(out),expected)
        finally:
            for child in children:
                if child.poll() is None:child.kill();child.communicate(timeout=5)
        self.assert_ready(expected)

    def test_four_processes_initialize_complete_cold_schema_without_races(self):
        self.media();self.concurrent({name:1 for name in INDEXES})

    def test_optional_media_tables_added_after_initial_ready_schema_initialize_concurrently(self):
        Discovery(self.store);self.assert_ready({'discovery_programmes':1})
        self.media();self.concurrent({name:1 for name in INDEXES})

    def test_existing_legacy_fts_tables_without_triggers_or_backfill_are_repaired(self):
        self.media()
        with self.store.connect() as db:
            for name in ('discovery_programmes','discovery_provider'):
                db.execute('CREATE VIRTUAL TABLE '+name+" USING fts5(title,description,tokenize='trigram')")
                db.execute('INSERT INTO '+name+'(rowid,title,description) VALUES(999,?,?)',('Stale orphan','not in the source'))
        Discovery(self.store);self.assert_ready({name:1 for name in INDEXES})
        with self.store.connect() as db:
            db.execute("UPDATE provider_items SET title='Updated provider'")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM discovery_provider WHERE discovery_provider MATCH 'Updated'").fetchone()[0],1)
            db.execute('DELETE FROM provider_items')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM discovery_provider').fetchone()[0],0)

    def test_ready_schema_with_a_removed_trigger_is_repaired_including_missed_rows(self):
        self.media();Discovery(self.store)
        with self.store.connect() as db:
            db.execute('DROP TRIGGER discovery_provider_ai')
            db.execute('INSERT INTO provider_items VALUES(?,?,?)',('second','Coastal later','Film'))
        Discovery(self.store)
        expected={name:1 for name in INDEXES};expected['discovery_provider']=2;self.assert_ready(expected)

    def test_process_exit_inside_migration_rolls_back_fts_triggers_and_backfill(self):
        self.media()
        child=subprocess.run([sys.executable,'-c',CRASH_WORKER,str(ADDON),str(self.store.directory)],capture_output=True,text=True,timeout=20)
        self.assertEqual(child.returncode,71,child.stderr)
        # The file lock is released by process exit, and no partly built index
        # becomes visible before a subsequent initializer completes the migration.
        with self.store.connect() as db:
            names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertFalse(set(INDEXES)&names,names)
        Discovery(self.store);self.assert_ready({name:1 for name in INDEXES})

    def test_ready_constructor_needs_neither_a_writer_lock_nor_file_lock(self):
        self.media();Discovery(self.store);proxy=StoreProxy(self.store)
        writer=sqlite3.connect(self.store.database,timeout=.1)
        try:
            writer.execute('BEGIN IMMEDIATE')
            with patch.object(discovery_module.fcntl,'flock',side_effect=AssertionError('ready discovery took a file lock')):
                Discovery(proxy)
        finally:writer.rollback();writer.close()
        self.assertTrue(proxy.statements)
        mutations=[s for s in proxy.statements if s.lstrip().split(None,1)[0].upper() not in ('SELECT','PRAGMA','WITH')]
        self.assertEqual(mutations,[])

    def test_missing_fts_uses_durable_bounded_fallback_and_does_not_retry_ddl(self):
        proxy=StoreProxy(self.store,'no such module: fts5');Discovery(proxy)
        attempts=proxy.virtual_attempts;self.assertGreater(attempts,0)
        Discovery(proxy);self.assertEqual(proxy.virtual_attempts,attempts)
        now=int(time.time())
        with self.store.connect() as db:
            db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',(('epg',now+n+1,now+n+3601,'Synthetic event','Ordinary description') for n in range(250000)))
        class Experience:
            @staticmethod
            def channels(**kwargs):return []
            @staticmethod
            def _query():return 'SELECT * FROM channels',[]
            @staticmethod
            def _escape(q):return '%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
            @staticmethod
            def _cloud_account():return None
        result=Discovery(proxy).search(Experience(),'unfindable title',limit=200)
        self.assertEqual(result['programmes'],[]);self.assertTrue(result['truncated'])
        self.assertLessEqual(proxy.budget_calls,2001)

    def test_unrelated_sqlite_failure_is_not_mistaken_for_missing_fts(self):
        proxy=StoreProxy(self.store,'database is locked')
        with self.assertRaisesRegex(sqlite3.OperationalError,'locked'):Discovery(proxy)
        # A transient write failure must not disable search indexing permanently.
        Discovery(self.store);self.assert_ready({'discovery_programmes':1})

if __name__=='__main__':unittest.main()
