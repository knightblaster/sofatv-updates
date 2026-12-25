"""Profiles, direct-ID enforcement, authenticated phone and two-box LAN faults."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store,atomic_json
from resources.lib.experience import Experience
from resources.lib.profiles import Profiles,account_key
from resources.lib.household import Household,HouseholdRuntime,lan_address
from resources.lib.companion import Companion,Sessions
from resources.lib.pairing import PairingGate,make_server
from resources.lib.recording import Timers,Recorder

CONFIG={'server':'https://synthetic-provider.invalid','username':'synthetic-user','password':'SYNTHETIC_PROVIDER_SECRET'}
WEB=Path(__file__).resolve().parents[1]/'addons/script.sofatv/resources/web/index.html'


def seed(folder):
    store=Store(folder);store.save_config(CONFIG)
    store.replace_catalog([('news','News'),('adult','Restricted')],[('1','Daily News','news','one',1),('2','Restricted Show','adult','two',2)])
    return store


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=seed(self.temp.name);self.ex=Experience(self.store);self.profiles=Profiles(self.store)
    def tearDown(self):self.temp.cleanup()

    def test_legacy_migration_default_favourites_and_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            s=seed(folder)
            with s.connect() as db:db.execute('INSERT INTO favourites VALUES(?)',('1',))
            atomic_json(s.directory/'experience.json',{'large_text':True})
            ex=Experience(s)
            self.assertEqual(ex.channels(favourite=True)[0]['id'],'1');self.assertTrue(ex.prefs()['large_text'])
            self.assertEqual(Profiles(s).active()['id'],'default')

    def test_profile_favourites_progress_preferences_channel_edits_and_watchlist_are_isolated(self):
        other=self.profiles.create('Other')
        self.ex.toggle_favourite('1');self.ex.set_media_progress('cloud','abc',90,100)
        self.ex.set_prefs(large_text=True);self.ex.set_channel('1',name='My news',hidden=True)
        self.ex.set_watchlist('channel','2','My show')
        second=Experience(self.store,other['id'])
        self.assertEqual(second.channels(favourite=True),[]);self.assertEqual(second.media_progress('cloud','abc')['position'],0)
        self.assertFalse(second.prefs()['large_text']);self.assertEqual(second.channel('1')['name'],'Daily News');self.assertEqual(second.watchlist(),[])
        self.assertEqual(len(self.ex.watchlist()),1)
        second.toggle_favourite('2');self.assertEqual(self.ex.channels(favourite=True),[])

    def test_restrictions_apply_to_channels_search_recents_watchlist_and_direct_ids(self):
        self.ex.set_pin('1234');profile=self.profiles.create('Children',{'blocked_categories':['adult']},pin='1234')
        child=Experience(self.store,profile['id']);child.remember('2')
        self.assertEqual([r['id'] for r in child.channels()],['1']);self.assertIsNone(child.channel('2'))
        self.assertEqual(child.recent(),[]);self.assertEqual(child.search('Restricted')['channels'],[])
        self.assertFalse(child.allow_play('channel','2'))
        with self.assertRaises(ValueError):child.assert_playable('channel','2')
        with self.assertRaises(ValueError):child.set_watchlist('channel','2','Hidden')
        self.profiles.set_label('channel','1',rating=16,pin='1234')
        self.profiles.update(profile['id'],restrictions={'max_rating':12},pin='1234')
        self.assertFalse(child.allow_play('channel','1'))

    def test_restrictions_cannot_be_enabled_without_a_household_pin(self):
        with self.assertRaises(ValueError):self.profiles.create('Child',{'blocked_channels':['2']})
        with self.assertRaises(ValueError):self.profiles.update('default',restrictions={'max_rating':12})
        self.assertFalse(self.profiles.restricted(self.profiles.active()))

    def test_household_pin_cannot_be_removed_while_any_profile_is_restricted(self):
        self.ex.set_pin('1234')
        child=self.profiles.create('Child',{'blocked_channels':['2']},pin='1234')
        original=(self.store.directory/'parental-pin.json').read_bytes()
        with self.assertRaises(ValueError):self.ex.set_pin('')
        self.assertTrue(self.ex.pin_enabled());self.assertTrue(self.ex.check_pin('1234'))
        self.assertEqual((self.store.directory/'parental-pin.json').read_bytes(),original)
        self.profiles.update(child['id'],restrictions={},pin='1234')
        self.ex.set_pin('');self.assertFalse(self.ex.pin_enabled())

    def test_switching_out_of_restricted_profile_requires_household_pin(self):
        self.ex.set_pin('1234');child=self.profiles.create('Children',{'blocked_channels':['2']},pin='1234')
        self.profiles.activate(child['id'])
        with self.assertRaises(ValueError):self.profiles.activate('default')
        self.assertEqual(self.profiles.active()['id'],child['id'])
        self.profiles.activate('default','1234');self.assertEqual(self.profiles.active()['id'],'default')

    def test_collection_order_and_settings_survive_catalogue_refresh(self):
        ident=self.ex.set_collection('Weekend',['2','1'])
        self.assertEqual([r['id'] for r in self.ex.collection_channels(ident)],['2','1'])
        self.ex.set_channel('2',name='My sport',number=42,position=0)
        self.store.replace_catalog([('news','News'),('adult','Restricted')],[('1','Changed','news','one',1),('2','Changed','adult','two',2)])
        self.assertEqual(self.ex.channels()[0]['name'],'My sport');self.assertEqual(self.ex.channel('2')['num'],42)
        self.ex.delete_collection(ident);self.assertEqual(self.ex.collections(),[])

    def test_layout_lists_validated_and_watchlist_search_literal(self):
        self.ex.set_prefs(home_shortcuts=['home','live','search'],home_rows=['live','watchlist'])
        with self.assertRaises(ValueError):self.ex.set_prefs(home_rows=['live','live'])
        self.ex.set_watchlist('channel','1','Evening news');self.ex.set_watchlist('channel','2','Sport')
        self.assertEqual(len(self.ex.watchlist(search='news')),1);self.assertEqual(self.ex.watchlist(search='%'),[])

    def test_cached_provider_cloud_and_recordings_share_restrictions_and_discovery(self):
        from resources.lib.cloud import Cloud
        from resources.lib.cloud_library import CloudLibrary
        timers=Timers(self.store);cloud=Cloud(self.store,timers)
        cloud.set_config({'host':'api.pcloud.com','token':'SYNTHETIC_CLOUD_SECRET','token_type':'auth','userid':7},verify=False)
        CloudLibrary(cloud)
        with self.store.connect() as db:
            db.execute('CREATE TABLE provider_items(account TEXT,kind TEXT,id TEXT,title TEXT,category TEXT,plot TEXT,year TEXT)')
            db.execute('INSERT INTO provider_items VALUES(?,?,?,?,?,?,?)',(account_key(self.store),'vod','44','Daily film','news','A film','2026'))
            db.execute('INSERT INTO cloud_library_summary VALUES(?,?,?,?)',('a'*32,'api.pcloud.com:7',json.dumps({'id':'a'*32,'title':'Daily archive','channel_name':'News','event_start':1,'event_stop':2,'state':'complete'}),int(time.time())))
        results=self.ex.search('Daily')
        self.assertEqual(results['provider'][0]['media_id'],'vod:44');self.assertEqual(results['cloud'][0]['title'],'Daily archive')
        self.ex.set_pin('1234');child=self.profiles.create('Child',{'allowed_categories':['news']},pin='1234');child_ex=Experience(self.store,child['id'])
        self.assertTrue(child_ex.allow_play('provider','vod:44'));self.assertFalse(child_ex.allow_play('cloud','a'*32))
        self.profiles.set_label('provider','vod:44',rating=18,pin='1234')
        self.profiles.update(child['id'],restrictions={'max_rating':12},pin='1234')
        self.assertFalse(child_ex.allow_play('provider','vod:44'))

    def test_provider_episode_cannot_bypass_parent_series_age_or_category(self):
        from resources.lib.provider_media import ProviderMedia
        ProviderMedia(self.store)
        who=account_key(self.store)
        with self.store.connect() as db:
            db.execute('INSERT INTO provider_items(account,kind,id,title,category,series_id) VALUES(?,?,?,?,?,?)',(who,'series','9','Series','news',''))
            db.execute('INSERT INTO provider_items(account,kind,id,title,category,series_id) VALUES(?,?,?,?,?,?)',(who,'episode','99','Episode','news','9'))
        self.ex.set_pin('1234');profile=self.profiles.create('Child',{'max_rating':12},pin='1234');child=Experience(self.store,profile['id'])
        self.assertTrue(child.allow_play('provider','episode:99'))
        self.profiles.set_label('provider','series:9',rating=18,pin='1234')
        self.assertFalse(child.allow_play('provider','episode:99'))
        self.profiles.set_label('provider','series:9',rating=8,pin='1234')
        self.profiles.update(profile['id'],restrictions={'max_rating':12,'block_unrated':True},pin='1234')
        self.assertTrue(child.allow_play('provider','episode:99'))

    def test_epg_index_tracks_delete_update_and_literal_punctuation(self):
        now=int(time.time())
        with self.store.connect() as db:db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('one',now,now+600,'Coastal Stories','Landscape'))
        self.assertEqual(len(self.ex.search('oastal')['programmes']),1)
        with self.store.connect() as db:db.execute('UPDATE programmes SET title=?',('New title',))
        self.assertEqual(self.ex.search('Coastal')['programmes'],[])
        with self.store.connect() as db:db.execute('DELETE FROM programmes')
        self.assertEqual(self.ex.search('New title')['programmes'],[])


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.servers=[];self.schedules=[]
        self.store,self.gate,self.companion,self.base=self.start('one')
    def start(self,name):
        store=seed(self.root/name);Experience(store);gate=PairingGate();companion=Companion(store,gate,schedule=lambda value:self.schedules.append(value) or {'id':'timer','state':'scheduled'},health=lambda:{'ready':True,'token':'SYNTHETIC_SHOULD_NOT_LEAK','decoder':'hardware'})
        class Auth:
            def __init__(self,config):pass
            def authenticate(self):return {}
        server=make_server(('127.0.0.1',0),store,gate,WEB,store.save_config,Auth,companion=companion)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();self.servers.append((server,thread))
        return store,gate,companion,'http://127.0.0.1:'+str(server.server_port)
    def tearDown(self):
        for server,thread in self.servers:server.shutdown();server.server_close();thread.join()
        self.temp.cleanup()
    def request(self,path,body=None,cookie='',csrf='',origin=None,base=None,headers=None):
        base=base or self.base;parts=base.rsplit(':',1);connection=http.client.HTTPConnection('127.0.0.1',int(parts[1]),timeout=3)
        h={'Origin':origin or base,'Content-Type':'application/json'}
        if cookie:h['Cookie']=cookie
        if csrf:h['X-SofaTV-CSRF']=csrf
        h.update(headers or {})
        try:
            connection.request('POST' if body is not None else 'GET',path,json.dumps(body).encode() if body is not None else None,h)
            response=connection.getresponse();raw=response.read();rh=dict(response.getheaders())
            return response.status,json.loads(raw) if response.getheader('Content-Type','').startswith('application/json') else raw,rh
        finally:connection.close()
    def pair(self):
        code=self.gate.arm();status,value,headers=self.request('/api/companion/pair',{'code':code});self.assertEqual(status,200)
        return headers['Set-Cookie'].split(';')[0],value['csrf']

    def test_authentication_csrf_origin_host_and_revocation(self):
        self.assertEqual(self.request('/api/companion/guide')[0],401)
        cookie,csrf=self.pair();self.assertFalse(self.gate.active())
        self.assertEqual(self.request('/api/companion/favourite',{'id':'1'},cookie)[0],403)
        self.assertEqual(self.request('/api/companion/favourite',{'id':'1'},cookie,csrf,origin='http://attacker.invalid')[0],403)
        self.assertEqual(self.request('/api/companion/status',cookie=cookie,headers={'Host':'127.0.0.2:'+self.base.rsplit(':',1)[1]})[0],403)
        self.assertEqual(self.request('/api/companion/favourite',{'id':'1'},cookie,csrf)[0],200)
        self.assertEqual(self.request('/api/companion/logout',{},cookie,csrf)[0],200)
        self.assertEqual(self.request('/api/companion/status',cookie=cookie)[0],401)

    def test_phone_persists_across_controller_restart_but_never_returns_credentials(self):
        cookie,csrf=self.pair();token=cookie.split('=',1)[1]
        self.assertIsNotNone(Sessions(Store(self.store.directory)).get(token))
        for route in ('status','guide','search?q=Daily','profiles'):
            status,value,_=self.request('/api/companion/'+route,cookie=cookie)
            self.assertEqual(status,200);raw=json.dumps(value)
            self.assertNotIn(CONFIG['password'],raw);self.assertNotIn('SYNTHETIC_SHOULD_NOT_LEAK',raw);self.assertNotIn(CONFIG['server'],raw)
        for route in ('config','credentials','pcloud.json'):
            self.assertEqual(self.request('/api/companion/'+route,cookie=cookie)[0],404)
        listing=Sessions(self.store).list();self.assertEqual(len(listing),1);self.assertNotIn(token,json.dumps(listing))
        Sessions(self.store).revoke_id(listing[0]['token_id']);self.assertEqual(self.request('/api/companion/status',cookie=cookie)[0],401)

    def test_phone_session_stays_restricted_even_when_tv_profile_changes(self):
        profiles=Profiles(self.store);Experience(self.store).set_pin('1234');child=profiles.create('Child',{'blocked_categories':['adult']},pin='1234');profiles.activate(child['id'])
        cookie,csrf=self.pair();profiles.activate('default','1234')
        status,value,_=self.request('/api/companion/channels',cookie=cookie);self.assertEqual(status,200);self.assertEqual([r['id'] for r in value['items']],['1'])
        now=int(time.time())
        self.assertEqual(self.request('/api/companion/schedule',{'channel_id':'2','start':now,'stop':now+100},cookie,csrf)[0],400)
        self.assertEqual(self.schedules,[])
        self.assertEqual(self.request('/api/companion/schedule',{'channel_id':'1','start':now,'stop':now+100},cookie,csrf)[0],200)
        self.assertEqual(self.schedules[0]['profile_id'],child['id'])

    def test_two_boxes_pair_mutually_sync_metadata_and_refuse_phone_peer_access(self):
        other_store,other_gate,other,other_base=self.start('two')
        code=other_gate.arm();household=Household(self.store);household.pair(other_base,code,self.base)
        Experience(self.store).set_channel('1',name='Shared name');Experience(self.store).set_watchlist('channel','1','Daily')
        household.sync()
        self.assertEqual(Experience(other_store).channel('1')['name'],'Shared name');self.assertEqual(len(Experience(other_store).watchlist()),1)
        self.assertEqual(len(Household(other_store).peers()),1)
        raw=json.dumps(household.export_state());self.assertNotIn(CONFIG['password'],raw);self.assertNotIn('provider.json',raw)
        cookie,csrf=self.pair();self.assertEqual(self.request('/api/companion/household/state',cookie=cookie)[0],403)
        self.assertEqual(self.request('/api/companion/household/state',{},cookie,csrf)[0],403)

    def test_progress_merges_per_item_without_overwriting_newer_channel_settings(self):
        other_store,other_gate,other,other_base=self.start('two')
        code=other_gate.arm();household=Household(self.store);household.pair(other_base,code,self.base)
        mine=Experience(self.store);theirs=Experience(other_store)
        mine.set_channel('1',name='Keep my edit')
        mine.set_media_progress('recording','mine',10,100)
        theirs.set_media_progress('recording','theirs',20,100)
        # Background catalogue/cache revisions do not become settings revisions.
        other_store.set_meta('revision',time.time_ns()+10**12)
        household.sync()
        self.assertEqual(mine.channel('1')['name'],'Keep my edit')
        self.assertEqual(theirs.channel('1')['name'],'Keep my edit')
        self.assertEqual(mine.media_progress('recording','theirs')['position'],20)
        self.assertEqual(theirs.media_progress('recording','mine')['position'],10)

    def test_body_bounds_pair_expiry_and_rate(self):
        self.gate.arm();self.gate.close();self.assertEqual(self.request('/api/companion/pair',{'code':'000000'})[0],403)
        cookie,csrf=self.pair()
        self.assertEqual(self.request('/api/companion/preferences',{'preferences':{'value':'x'*17000}},cookie,csrf)[0],413)
        self.assertFalse(self.companion.rate('test',0))
        for _ in range(90):self.assertTrue(self.companion.rate('bounded'))
        self.assertFalse(self.companion.rate('bounded'))
        for n in range(300):self.companion.rate('client'+str(n))
        self.assertLessEqual(len(self.companion.rates),256)


class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=seed(self.temp.name);Experience(self.store);self.clock=[1000];self.h=Household(self.store,lambda:self.clock[0])
    def tearDown(self):self.temp.cleanup()

    def test_lease_capacity_owner_dedupe_and_expiry(self):
        self.assertTrue(self.h.claim('provider','first','a',seconds=30)['ok'])
        self.assertFalse(self.h.claim('provider','second','b',seconds=30)['ok'])
        self.assertFalse(self.h.claim('provider','first','b',seconds=30)['ok'])
        self.h.release('provider','first','b');self.assertFalse(self.h.claim('provider','second','b')['ok'])
        self.clock[0]+=31;self.assertTrue(self.h.claim('provider','second','b')['ok'])
        self.assertTrue(self.h.claim('recording','same-show','a')['ok']);self.assertFalse(self.h.claim('recording','same-show','b')['ok'])

    def test_remote_requested_capacity_cannot_override_coordinator_allowance(self):
        self.assertEqual(self.h.provider_limit(),1)
        self.assertTrue(self.h.claim('provider','one','a',capacity=4)['ok'])
        self.assertFalse(self.h.claim('provider','two','b',capacity=4)['ok'])
        atomic_json(self.store.directory/'recording-options.json',{'connections':2})
        self.assertTrue(self.h.claim('provider','two','b',capacity=4)['ok'])
        self.assertFalse(self.h.claim('provider','three','c',capacity=4)['ok'])

    def test_invalid_lan_targets_and_sync_table_injection_rejected(self):
        for address in ('http://169.254.169.254','https://192.168.1.1','http://8.8.8.8','http://localhost','http://user:pass@192.168.1.1','http://192.168.1.1/path'):
            with self.subTest(address=address),self.assertRaises(ValueError):lan_address(address)
        peer='a'*32 if self.h.device_id!='a'*32 else 'b'*32;self.h.add_peer(peer,'http://127.0.0.1:8765','x'*40)
        value=self.h.export_state();value['device']=peer;value['profiles'][0]['tables']['provider.json']=[]
        with self.assertRaises(ValueError):self.h.import_state(value,peer)
        self.assertEqual(self.store.config()['password'],CONFIG['password'])

    def fake_peer(self,owner='remote'):
        coordinator=self.h
        class Peer:
            device_id=owner
            online=True
            def peers(self):return [{'device':'other'}]
            def claim_provider(self,key,seconds=60,capacity=1):
                if not self.online:raise ValueError('offline')
                return coordinator.claim('provider',key,owner,seconds,capacity=capacity)
            def release_provider(self,key):return coordinator.release('provider',key,owner)
            def claim_recording(self,key,seconds=60,data=None):
                if not self.online:raise ValueError('offline')
                return coordinator.claim('recording',key,owner,seconds,data)
            def release_recording(self,key):return coordinator.release('recording',key,owner)
            def sync(self):return {}
        return Peer()

    def test_async_runtime_pending_shared_source_renewal_loss_and_deadline(self):
        monotonic=[0];peer=self.fake_peer();runtime=HouseholdRuntime(self.store,threading.Event(),peer,lambda:monotonic[0])
        self.assertEqual(runtime.request_live('channel:1')['state'],'pending');self.assertFalse(runtime.live_allowed('channel:1'))
        runtime.step();self.assertTrue(runtime.live_allowed('channel:1'))
        row={'id':'one','account':'a','channel_id':'1','event_start':1000,'event_stop':2000,'title':'Show','content_key':''}
        runtime.request_recording(row,shared_live_key='channel:1');runtime.step();self.assertTrue(runtime.recording_allowed('one'))
        with self.store.connect() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM household_claims WHERE kind='provider'").fetchone()[0],1)
        peer.online=False;monotonic[0]=31;runtime.step();self.assertTrue(runtime.live_allowed('channel:1'))
        monotonic[0]=101;self.assertFalse(runtime.live_allowed('channel:1'));self.assertFalse(runtime.recording_allowed('one'))
        runtime.request_live('new');runtime.step();self.assertFalse(runtime.live_allowed('new'))

    def test_two_runtimes_cannot_capture_same_programme_and_source_reuse_works(self):
        first=HouseholdRuntime(self.store,threading.Event(),self.fake_peer('first'),lambda:0)
        second=HouseholdRuntime(self.store,threading.Event(),self.fake_peer('second'),lambda:0)
        row={'id':'one','account':'a','channel_id':'1','event_start':1000,'event_stop':2000,'title':'Show','content_key':'episode:1'}
        first.request_recording(row);first.step();self.assertTrue(first.recording_allowed('one'))
        other=dict(row,id='two',account='different-household-login');second.request_recording(other);second.step();self.assertFalse(second.recording_allowed('two'))
        self.assertEqual(first.request_live('saved',shared_recording_id='one')['state'],'pending');first.step();self.assertTrue(first.live_allowed('saved'))
        with self.store.connect() as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM household_claims WHERE kind='provider'").fetchone()[0],1)

    def test_recorder_waits_for_async_approval_then_stops_before_expiry(self):
        monotonic=[0];peer=self.fake_peer();runtime=HouseholdRuntime(self.store,threading.Event(),peer,lambda:monotonic[0]);timers=Timers(self.store)
        drive=Path(self.temp.name)/'drive';drive.mkdir();timers.set_folder(drive);now=int(time.time())
        ident=timers.schedule(self.store.channel('1'),'Show',now,now+200,CONFIG,before=0,after=0)
        class Worker:
            def __init__(self,timers,row,*args):self.row=row;self.stop_event=threading.Event();self.alive=False
            def start(self):self.alive=True
            def is_alive(self):return self.alive
            def join(self,*args):pass
        with patch('resources.lib.recording.Capture',Worker):
            recorder=Recorder(timers,household=runtime);recorder.tick(CONFIG,now=now);self.assertEqual(recorder.workers,{})
            runtime.step();recorder.tick(CONFIG,now=now);self.assertIn(ident,recorder.workers)
            monotonic[0]=101;recorder.tick(CONFIG,now=now+10);self.assertTrue(recorder.workers[ident].stop_event.is_set())

if __name__=='__main__':unittest.main()
