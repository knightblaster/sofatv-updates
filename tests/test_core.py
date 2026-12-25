import contextlib
import datetime as dt
import gzip
import io
import json
import sqlite3
from unittest.mock import Mock, patch
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import concurrent.futures
from urllib.error import HTTPError
from urllib.request import Request,urlopen

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store,XtreamClient,ProviderError,validate_config,xmltv_time,import_epg
from resources.lib.pairing import PairingGate,make_server

CONFIG={'server':'https://example.test:8443','username':'user/a +','password':'secret/?&'}


class Response(io.BytesIO):
    def geturl(self):
        return 'https://example.test/'


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(self.temp.name)
    def tearDown(self):
        self.temp.cleanup()
    def seed(self):
        self.store.replace_catalog([('news','News')],[('11','One','news','one',1),('12','Two','news','two',2)])

    def test_idle_service_connection_preserves_wal_without_blocking_checkpoints(self):
        wal=Path(str(self.store.database)+'-wal')
        with self.store.catalog_session():
            self.store.set_meta('key','one')
            self.assertTrue(wal.exists())
            first=wal.stat().st_ino
            for i in range(20):
                self.store.set_meta('key',str(i))
                self.assertEqual(self.store.meta('key'),str(i))
                self.assertEqual(wal.stat().st_ino,first)
            with self.store.connect() as db:
                self.assertEqual(tuple(db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()),(0,0,0))
            self.assertEqual(wal.stat().st_size,0)
        self.assertFalse(wal.exists())
        self.assertEqual(self.store.meta('key'),'19')

    def test_concurrent_ui_and_service_metadata_during_stops(self):
        start=threading.Barrier(3)
        self.store.set_meta('viewer','restricted')
        def worker(role):
            start.wait()
            for i in range(90):
                if role=='stop':
                    self.store.set_meta('playback_status','Stopping playback…')
                    self.store.confirm_stopped()
                elif role=='ui':
                    self.assertEqual(self.store.meta('viewer'),'restricted')
                else:
                    self.store.set_meta('health',i)
        with self.store.catalog_session():
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(worker,['stop','ui','health']))
        with self.store.connect() as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertEqual(self.store.meta('playback_status'),'Stopped')
        self.assertEqual(self.store.meta('health'),'89')

    def test_catalog_session_closes_after_error(self):
        with self.assertRaisesRegex(RuntimeError,'abort'):
            with self.store.catalog_session():
                self.store.set_meta('committed','yes')
                raise RuntimeError('abort')
        self.assertFalse(Path(str(self.store.database)+'-wal').exists())
        self.assertEqual(self.store.meta('committed'),'yes')

    def test_stop_status_and_recording_guard_commit_together(self):
        self.store.set_meta('playing_recording','active')
        self.store.set_meta('playback_status','Stopping playback…')
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER reject_stop BEFORE INSERT ON meta
                WHEN NEW.key='playback_status' AND NEW.value='Stopped'
                BEGIN SELECT RAISE(ABORT,'reject'); END""")
        with self.assertRaises(sqlite3.IntegrityError):self.store.confirm_stopped()
        self.assertEqual(self.store.meta('playing_recording'),'active')
        self.assertEqual(self.store.meta('playback_status'),'Stopping playback…')
        with self.store.connect() as db:db.execute('DROP TRIGGER reject_stop')
        self.store.confirm_stopped()
        self.assertEqual(self.store.meta('playing_recording','missing'),'')
        self.assertEqual(self.store.meta('playback_status'),'Stopped')

    def test_transient_read_reopens_once_without_using_profile_default(self):
        self.store.set_meta('viewer','restricted')
        for name in ('SQLITE_IOERR_SHORT_READ','SQLITE_IOERR_SHMOPEN'):
            fault=sqlite3.OperationalError('disk I/O error');fault.sqlite_errorname=name
            connection=self.store.connect()
            with patch.object(self.store,'connect',side_effect=[fault,connection]) as access:
                self.assertEqual(self.store.meta('viewer','default'),'restricted')
                self.assertEqual(access.call_count,2)

    def test_persistent_errors_fail_closed_and_commands_are_never_replayed(self):
        for name in ('SQLITE_IOERR_SHORT_READ','SQLITE_IOERR','SQLITE_CORRUPT','SQLITE_FULL','SQLITE_READONLY'):
            fault=sqlite3.OperationalError('disk I/O error');fault.sqlite_errorname=name
            with patch.object(self.store,'connect',side_effect=fault) as access:
                with self.assertRaises(sqlite3.OperationalError):self.store.meta('viewer','default')
                self.assertEqual(access.call_count,2 if name=='SQLITE_IOERR_SHORT_READ' else 1)
            with patch.object(self.store,'connect',side_effect=fault) as access:
                with self.assertRaises(sqlite3.OperationalError):self.store.command('record-now','1')
                self.assertEqual(access.call_count,1)

    def test_cleanup_does_not_mask_commit_error_or_replay_a_write(self):
        db=Mock();original=sqlite3.OperationalError('commit failed')
        db.commit.side_effect=original
        db.rollback.side_effect=sqlite3.OperationalError('rollback failed')
        db.close.side_effect=sqlite3.OperationalError('close failed')
        with patch('sqlite3.connect',return_value=db) as connect:
            with self.assertRaises(sqlite3.OperationalError) as caught:self.store.confirm_stopped()
            self.assertIs(caught.exception,original)
            connect.assert_called_once();db.execute.assert_called_once()
            db.commit.assert_called_once();db.rollback.assert_called_once();db.close.assert_called_once()

    def test_concurrent_first_boot_schema_is_serialized(self):
        path=Path(self.temp.name)/'fresh-profile'
        barrier=threading.Barrier(4)
        def initialize(i):
            barrier.wait()
            store=Store(path)
            store.set_meta('worker-'+str(i),'ready')
            return store.count()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(initialize,range(4))),[0]*4)
        store=Store(path)
        self.assertEqual([store.meta('worker-'+str(i)) for i in range(4)],['ready']*4)

    def test_url_normalization_and_credential_encoding(self):
        c=validate_config(dict(CONFIG,server='example.test:8080/c/'))
        self.assertEqual(c['server'],'http://example.test:8080')
        client=XtreamClient(CONFIG)
        self.assertIn('username=user%2Fa+%2B',client.url('player_api.php'))
        self.assertEqual(client.stream_url('11'),'https://example.test:8443/live/user%2Fa%20%2B/secret%2F%3F%26/11.ts')
        with self.assertRaises(ValueError):client.stream_url('../secret')

    def test_reject_unsafe_addresses(self):
        for server in ['file:///etc/passwd','http://name:password@example.test','http://example.test/?x=1','http://example.test:bad','http://example.test/\r\nHeader:x']:
            with self.subTest(server=server),self.assertRaises(ValueError):
                validate_config(dict(CONFIG,server=server))

    def test_authentication_errors_do_not_leak_credentials(self):
        def fail(*args,**kwargs):raise OSError('secret/?& username=user/a')
        with self.assertRaises(ProviderError) as ctx:XtreamClient(CONFIG,fail).authenticate()
        self.assertNotIn('secret',str(ctx.exception))
        def denied(*args,**kwargs):return Response(b'{"user_info":{"auth":0}}')
        with self.assertRaises(ProviderError):XtreamClient(CONFIG,denied).authenticate()

    def test_catalog_transaction_preserves_offline_data(self):
        self.seed()
        with self.assertRaises(ProviderError):self.store.replace_catalog([],[])
        self.assertEqual(self.store.count(),2)
        self.assertEqual(self.store.categories()[0]['count'],2)

    def test_account_change_clears_other_account_data(self):
        self.store.save_config(CONFIG);self.seed();self.store.toggle_favourite('11')
        self.store.save_config(dict(CONFIG,username='different'))
        self.assertEqual(self.store.count(),0)
        self.assertEqual(self.store.channels(favourite=True),[])
        self.assertEqual(os.stat(self.store.config_file).st_mode&0o777,0o600)

    def test_same_account_format_change_preserves_favourites(self):
        self.store.save_config(CONFIG);self.seed();self.store.toggle_favourite('11')
        self.store.save_config(dict(CONFIG,format='m3u8'))
        self.assertEqual(self.store.channels(favourite=True)[0]['id'],'11')

    def test_search_and_favourites(self):
        self.seed();self.store.toggle_favourite('12')
        self.assertEqual(self.store.channels(favourite=True)[0]['name'],'Two')
        self.assertEqual(self.store.channels(search='o')[0]['id'],'11')
        self.assertEqual(self.store.channels(search='%'),[])
        self.store.toggle_favourite('12');self.assertEqual(self.store.channels(favourite=True),[])

    def test_quick_tuning_commands_are_coalesced(self):
        self.store.command('play','11');self.store.command('play','12')
        self.assertEqual([c['payload'] for c in self.store.take_commands()],['12'])
        self.assertEqual(self.store.take_commands(),[])
        self.assertFalse((self.store.directory/'command.wake').exists())

    def test_xmltv_offsets_and_now_next(self):
        self.assertEqual(xmltv_time('20261125120000 +0800'),xmltv_time('20261125040000 +0000'))
        self.assertEqual(xmltv_time('20261125040000'),xmltv_time('20261125040000 UTC'))
        self.seed();now=xmltv_time('20261125043000 +0000')
        xml=b'''<tv><programme channel="one" start="20261125120000 +0800" stop="20261125130000 +0800"><title>Morning [B]Show</title><desc>A &amp; B</desc></programme><programme channel="one" start="20261125130000 +0800" stop="20261125140000 +0800"><title>Next show</title></programme><programme channel="other" start="20261125120000 +0800" stop="20261125130000 +0800"><title>Ignore</title></programme></tv>'''
        self.assertEqual(import_epg(self.store,gzip.compress(xml),now),2)
        programmes=self.store.programmes('one',now)
        self.assertEqual(len(programmes),2)
        self.assertEqual(programmes[0]['title'],'Morning (B)Show')
        self.assertEqual(programmes[0]['description'],'A & B')
        with self.assertRaises(ProviderError):import_epg(self.store,b'<tv><broken>',now)
        self.assertEqual(len(self.store.programmes('one',now)),2)

    def test_xml_entities_are_rejected(self):
        with self.assertRaises(ProviderError):
            import_epg(self.store,b'<!DOCTYPE tv [<!ENTITY x "hello">]><tv/>')


class PairingTests(unittest.TestCase):
    def test_expiry_and_rate_limit(self):
        clock=[0]
        gate=PairingGate(lambda:clock[0]);code=gate.arm(120)
        self.assertTrue(gate.accept(code))
        for _ in range(4):self.assertFalse(gate.accept('bad'))
        self.assertFalse(gate.accept(code))
        clock[0]=61;self.assertTrue(gate.accept(code))
        clock[0]=121;self.assertFalse(gate.accept(code))

    def test_http_pairing_requires_code_origin_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(d);gate=PairingGate();code=gate.arm()
            class Auth:
                def __init__(self,values):pass
                def authenticate(self):return {'auth':1}
            page=Path(d)/'index.html';page.write_text('<h1>Setup</h1>')
            server=make_server(('127.0.0.1',0),store,gate,page,store.save_config,Auth)
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            base='http://127.0.0.1:%d'%server.server_port
            def post(code,origin=None,ctype='application/json',host=None):
                headers={'Content-Type':ctype}
                if origin:headers['Origin']=origin
                if host:headers['Host']=host
                req=Request(base+'/api/setup',json.dumps(dict(CONFIG,code=code)).encode(),headers,method='POST')
                try:
                    with urlopen(req,timeout=3) as response:return response.status,json.load(response)
                except HTTPError as exc:return exc.code,json.load(exc)
            try:
                self.assertEqual(post(code,origin='https://attacker.example')[0],403)
                self.assertEqual(post(code,ctype='text/plain')[0],415)
                self.assertEqual(post(code,host='attacker.example:%d'%server.server_port)[0],403)
                self.assertEqual(post('wrong')[0],403)
                self.assertEqual(post(code)[0],200)
                self.assertEqual(store.config()['username'],CONFIG['username'])
                self.assertFalse(gate.active())
                self.assertEqual(post(code)[0],403)
                with urlopen(base,timeout=3) as response:
                    self.assertNotIn(b'secret',response.read())
                    self.assertEqual(response.headers['Cache-Control'],'no-store')
            finally:
                server.shutdown();server.server_close();t.join()


if __name__=='__main__':unittest.main()
