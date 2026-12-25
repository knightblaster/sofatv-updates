"""Safety and silent-start contracts for the isolated native UI harness."""
import json,sys,tempfile,unittest,xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.qa.bridge import Bridge,atomic,PURPOSE
from tools.qa.prepare import prepare
from tools.qa.run import Journey,CaptureWindow,silence_test_audio
from tools.qa.v20 import V20Journey,seed,catalogue,fixture_store,archive_fixture,restore_archive_fixture
from tools.qa.fixtures import Store,seed as seed_base
from resources.lib.provider_media import ProviderMedia
from resources.lib.experience import Experience


class SilentNativeHarnessTests(unittest.TestCase):
    def test_cold_qa_settings_mute_media_and_disable_navigation_sounds(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=root/'portable_data';work=root/'qa'
            prepare(runtime,work,scenario='empty',channels=0,recordings=0)
            xml=ET.parse(runtime/'userdata/guisettings.xml')
            self.assertIsNotNone(xml.find('./resolutions'),'Kodi rejects GUI settings without a resolutions element.')
            self.assertIsNotNone(xml.find('./viewstates'),'Kodi rejects GUI settings without a viewstates element.')
            self.assertEqual(xml.findtext('./audio/mute'),'true')
            self.assertEqual(xml.findtext('./audio/fvolumelevel'),'0.000000')
            self.assertIsNone(xml.find('./audio/volume'),'Unsupported volume element would not mute startup.')
            self.assertEqual(xml.find("./setting[@id='lookandfeel.soundskin']").text,None)
    def test_journey_mutes_before_any_navigation_or_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            work=Path(directory);atomic(work/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
            atomic(work/'fixture.json',{'scenario':'standard'})
            bridge=Mock();bridge.rpc.side_effect=[0,{'muted':False,'volume':0},False,True,{'muted':True,'volume':0},{'muted':True,'volume':0}]
            with patch('tools.qa.run.Bridge',return_value=bridge),patch('tools.qa.run.time.sleep',return_value=None):Journey(work,work/'results')
            self.assertEqual(bridge.method_calls[:4],[('rpc',('Application.SetVolume',{'volume':0}),{}),('rpc',('Application.GetProperties',{'properties':['muted','volume']}),{}),('rpc',('Application.SetMute',{'mute':False}),{}),('rpc',('Application.SetMute',{'mute':True}),{})])
            self.assertEqual(bridge.rpc.call_count,6)
            bridge.key.assert_not_called();bridge.builtin.assert_not_called()
    def test_late_volume_unmute_is_repaired_and_two_new_samples_are_required(self):
        bridge=Mock();states=iter([{'volume':0,'muted':False},{'volume':0,'muted':True},{'volume':0,'muted':False},{'volume':0,'muted':True},{'volume':0,'muted':True}])
        def rpc(method,params):return next(states) if method=='Application.GetProperties' else True
        bridge.rpc.side_effect=rpc
        with patch('tools.qa.run.time.sleep',return_value=None):result=silence_test_audio(bridge)
        self.assertEqual(result,{'volume':0,'muted':True})
        self.assertEqual(sum(call.args[0]=='Application.SetMute' for call in bridge.rpc.call_args_list),4)
    def test_unconfirmed_audio_aborts_within_the_confirmation_budget(self):
        bridge=Mock();bridge.rpc.return_value={'volume':50,'muted':False}
        with patch('tools.qa.run.time.monotonic',side_effect=[0,0,3.1]),patch('tools.qa.run.time.sleep',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'stable silent'):silence_test_audio(bridge)
        bridge.key.assert_not_called();bridge.builtin.assert_not_called()
    def test_collection_capture_wait_requires_actual_native_focus_and_no_foreign_modal(self):
        state={'screen':'SofaTVBrowse.xml','window_id':13004,'dialog_id':9999,'window_topmost_modal':False,'focus':900,'focus_visible':True,'focus_enabled':True}
        window=CaptureWindow();self.assertFalse(window.observe(state,0));self.assertTrue(window.observe(state,.6))
        state['dialog_id']=10103;self.assertFalse(window.observe(state,.7))


class PersonalHomeReadinessTests(unittest.TestCase):
    @staticmethod
    def home(**changes):
        state={'screen':'SofaTV.xml','window_id':13000,'dialog_id':9999,'section':'home','setup':'',
            'focus':419,'focus_visible':True,'focus_enabled':True,'selected_label':'',
            'controls':{str(ident):{'visible':True,'size':1} for ident in (1100,1101,1102,1103)}}
        state.update(changes);return state
    def actor(self,samples):
        class FakeBridge:
            def __init__(inner):inner.samples=list(samples);inner.calls=[];inner.current=None
            def state(inner,controls=()):
                inner.calls.append(('state',));inner.current=inner.samples.pop(0);return inner.current[0]
            def rpc(inner,method,params):
                self.assertEqual(method,'XBMC.GetInfoLabels');inner.calls.append(('labels',))
                if len(params['labels'])==1:return {params['labels'][0]:'17'}
                return dict(zip(params['labels'],inner.current[1:]))
            def builtin(inner,value):inner.calls.append(('builtin',value))
            def wait(inner,predicate,**kwargs):
                self.assertEqual(kwargs['stable'],2)
                return Bridge.wait(inner,predicate,**kwargs)
        actor=V20Journey.__new__(V20Journey);actor.bridge=FakeBridge();actor.windows={};return actor
    def run_home(self,actor):
        with patch('tools.qa.bridge.time.sleep',return_value=None),patch('tools.qa.v20.time.monotonic_ns',return_value=200):return actor.request_home()
    def test_existing_home_still_sends_once_and_waits_for_fresh_matching_completion(self):
        home=self.home();actor=self.actor([(home,'true','','17','17|100'),(home,'true','17','17','17|200'),
            (home,'true','','18','17|200'),(home,'true','','17','17|200'),(home,'true','','17','17|200')])
        result=self.run_home(actor)
        self.assertEqual(actor.bridge.samples,[])
        self.assertEqual(actor.bridge.calls[:2],[('labels',),('builtin','NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})')])
        self.assertEqual(sum(call[0]=='builtin' for call in actor.bridge.calls),1)
        self.assertEqual(result['home_completion'],{'generation':'17','dispatch_ns':200,'completed_sent_ns':200,'window_id':13000})
        self.assertEqual(actor.windows['home'],13000)
    def test_transient_home_before_parent_menu_does_not_skip_required_cancellation(self):
        home=self.home();menu=self.home(screen='SofaTVMenu.xml',dialog_id=13001,focus=900)
        actor=self.actor([(home,'true','','17','17|100'),(menu,'true','','17','17|100'),
            (home,'true','','17','17|200'),(home,'true','','17','17|200')])
        self.run_home(actor)
        self.assertEqual(actor.bridge.samples,[])
        self.assertEqual(sum(call[0]=='builtin' for call in actor.bridge.calls),1)
    def test_home_rejects_malformed_future_stale_receipts_and_unusable_surfaces(self):
        home=self.home();empty=self.home(controls={str(ident):{'visible':True,'size':0} for ident in (1100,1101,1102,1103)})
        samples=[(self.home(dialog_id=10103),'true','','17','17|200'),(self.home(setup='true'),'true','','17','17|200'),
            (self.home(focus_visible=False),'true','','17','17|200'),(self.home(focus_enabled=False),'true','','17','17|200'),
            (empty,'true','','17','17|200'),(home,'','','17','17|200')]
        samples.extend((home,'true','','17',stamp) for stamp in ('','17|199','17|201','18|200','17|NaN','17|٢٠٠','17|'+('2'*21),'17|200|extra'))
        samples.extend([(home,'true','','17','17|200'),(home,'true','','17','17|200')])
        actor=self.actor(samples);self.run_home(actor);self.assertEqual(actor.bridge.samples,[])
    def test_hub_does_not_select_until_causal_home_focus_is_stable(self):
        home=self.home();rail=self.home(focus=1101)
        actor=self.actor([(rail,'true','17','17','17|200'),(home,'true','','17','17|200'),
            (rail,'true','','17','17|200'),(home,'true','','17','17|200'),(home,'true','','17','17|200')])
        def navigate(target,screen):
            self.assertEqual(actor.bridge.samples,[],'Navigation started before Home focus settled.')
            actor.bridge.calls.append(('navigate',target,screen))
        actor.navigate=navigate;actor.key=lambda key:actor.bridge.calls.append(('key',key))
        actor.wait_title=lambda title:actor.bridge.calls.append(('title',title))
        with patch('tools.qa.bridge.time.sleep',return_value=None),patch('tools.qa.v20.time.monotonic_ns',return_value=200):actor.hub()
        self.assertEqual(actor.bridge.calls[-3:],[('navigate',419,'SofaTV.xml'),('key','ok'),('title','Your TV')])


class NavigationSideEffectTests(unittest.TestCase):
    def test_guard_rejects_an_opened_then_stopped_tune_and_other_playback_side_effects(self):
        guard={'provider_opened_before':3,'provider_opened_after':3,'provider_active_after':0,'native_players_after':0,'queued_playback_after':0}
        V20Journey._assert_navigation_guard(guard)
        for changes in ({'provider_opened_after':4},{'provider_opened_after':2},{'provider_active_after':1},
                {'native_players_after':1},{'queued_playback_after':1}):
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(AssertionError,'unintended playback'):V20Journey._assert_navigation_guard(dict(guard,**changes))
    def test_full_journey_records_guard_before_cleanup_without_adding_a_tenth_check(self):
        for opened_after in (3,4):
            with self.subTest(opened_after=opened_after),tempfile.TemporaryDirectory() as directory:
                actor=V20Journey.__new__(V20Journey);actor.work=Path(directory);actor.output=Path(directory);actor.theme='normal'
                actor.checks=[];actor.shots=[];actor.request_home=lambda:None;actor.bridge=Mock();actor.bridge.rpc.return_value=[]
                actor.provider_stats=Mock(side_effect=[{'opened':3,'active':0},{'opened':opened_after,'active':0}])
                actor._queued_navigation_playback=lambda:0;events=[]
                def guard(value):events.append('guard');V20Journey._assert_navigation_guard(value)
                actor._assert_navigation_guard=guard
                for name in ('new_hub','watchlist','collections','profiles','home_layout','provider_views','archive_views','cloud_sports_household','foreign_dialog_home'):
                    setattr(actor,name,lambda:{'remote_navigation':True})
                with patch('tools.qa.v20.seed'),patch('tools.qa.v20.fixture_store',return_value=object()),                        patch('tools.qa.v20.Profiles') as profiles,patch('tools.qa.v20.Experience'):
                    profiles.return_value.activate.side_effect=lambda *args:events.append('cleanup')
                    result=actor.run()
                self.assertEqual(result['status'],'passed' if opened_after==3 else 'failed')
                self.assertEqual(len(result['checks']),9);self.assertTrue(all(row['status']=='passed' for row in result['checks']))
                self.assertEqual(events,['guard','cleanup'])
                self.assertEqual(result['no_unintended_playback']['provider_opened_after'],opened_after)
    def test_personal_cycle_returns_actual_guard_and_refuses_a_tune_that_already_stopped(self):
        home={'screen':'SofaTV.xml','window_id':13000,'focus':419,'focus_visible':True,'focus_enabled':True,'dialog_id':9999}
        for opened_after in (5,6):
            with self.subTest(opened_after=opened_after):
                actor=V20Journey.__new__(V20Journey);actor.provider_stats=Mock(side_effect=[{'opened':5,'active':0},{'opened':opened_after,'active':0}])
                actor._queued_navigation_playback=lambda:0;actor.hub=lambda *args:None;actor.key=lambda *args:None
                actor.browser=lambda *args:dict(home,window_id=13001);actor.request_home=lambda:dict(home)
                actor.wait_title=lambda *args:dict(home,window_id=13001);actor.bridge=Mock();actor.bridge.rpc.return_value=[];actor.bridge.wait.return_value=home
                if opened_after==6:
                    with self.assertRaisesRegex(AssertionError,'unintended playback'):actor.personal_cycle()
                else:
                    value=actor.personal_cycle()['no_unintended_playback']
                    self.assertEqual(value,{'provider_opened_before':5,'provider_opened_after':5,'provider_active_after':0,'native_players_after':0,'queued_playback_after':0})
    def test_queued_guard_targets_playback_without_counting_stop_or_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);profile=root/'portable_data/userdata/addon_data/script.sofatv';profile.mkdir(parents=True)
            (profile/'.sofatv-qa-profile').write_text('synthetic');atomic(root/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
            atomic(root/'prepare-result.json',{'runtime':str(root/'portable_data')});seed_base(profile,root,channels=8,recordings=0)
            store=fixture_store(root)
            # Preserve each hypothetical pending command; Store.command would
            # intentionally coalesce live/recording requests before this read.
            with store.connect() as db:
                db.executemany('INSERT INTO commands(kind,payload) VALUES(?,?)',[(kind,'') for kind in
                    ('play','play-recording','play-provider','play-catchup','play-cloud','previous-channel','timeshift-pause','timeshift-seek','go-live','stop','refresh-provider-library','refresh-rules')])
            actor=V20Journey.__new__(V20Journey);actor.work=root
            self.assertEqual(actor._queued_navigation_playback(),9)
    def test_missing_or_invalid_synthetic_counters_cannot_be_reported_as_a_pass(self):
        actor=V20Journey.__new__(V20Journey)
        for value in (None,{}, {'opened':True,'active':0},{'opened':1,'active':-1}):
            with self.subTest(value=value):
                actor.provider_stats=lambda:value
                with self.assertRaisesRegex(AssertionError,'counters are unavailable'):actor._navigation_stats()


class PersonalRenderFixtureTests(unittest.TestCase):
    def test_archive_render_fixture_restores_guide_and_has_no_archive_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);profile=root/'portable_data/userdata/addon_data/script.sofatv';profile.mkdir(parents=True)
            (profile/'.sofatv-qa-profile').write_text('synthetic')
            atomic(root/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
            atomic(root/'prepare-result.json',{'runtime':str(root/'portable_data')})
            seed_base(profile,root,channels=8,recordings=0);store=fixture_store(root)
            before=store.programmes('qa1',limit=100)
            original=archive_fixture(store);media=ProviderMedia(store)
            with store.connect() as db:events=[dict(row) for row in db.execute("SELECT * FROM programmes WHERE channel='qa1' ORDER BY start")]
            self.assertEqual({r['title'] for r in events},{'Synthetic archive current','Synthetic archive past','Synthetic archive future'})
            for row in events:
                self.assertNotIn('url',row)
                status=media.catchup_status('1',row['start'],row['stop'])
                if row['title'].endswith('future'):self.assertFalse(status['available'])
                else:
                    self.assertTrue(status['available'])
                    self.assertEqual(status['action'],'Restart from beginning' if row['title'].endswith('current') else 'Watch catch-up')
            self.assertEqual(media.catchup_available('1')['days'],2)
            self.assertTrue(media.catchup_summary()['available'])
            restore_archive_fixture(store,original)
            self.assertEqual(store.programmes('qa1',limit=100),before)
            self.assertIsNone(media.catchup_available('1'))
            (profile/'.sofatv-qa-profile').unlink()
            with self.assertRaisesRegex(ValueError,'marked'):archive_fixture(store)
    def test_v20_seed_contains_only_cached_fiction_and_native_actions_stay_queued(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);profile=root/'portable_data/userdata/addon_data/script.sofatv';profile.mkdir(parents=True)
            (profile/'.sofatv-qa-profile').write_text('synthetic')
            atomic(root/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
            atomic(root/'prepare-result.json',{'runtime':str(root/'portable_data')})
            seed_base(profile,root,channels=8,recordings=0)
            result=seed(root);store=fixture_store(root);media=ProviderMedia(store)
            self.assertTrue(result['synthetic_only']);self.assertEqual(len(media.cached_page('vod')['items']),2)
            self.assertEqual(Experience(store).collections()[0]['name'],'QA favourites')
            self.assertTrue(Experience(store).watchlist())
            self.assertNotIn('url',media.cached_page('vod')['items'][0])
            catalogue(store,'error');self.assertEqual(media.cached_page('vod')['items'],[])
            self.assertEqual(store.meta('provider_state'),'error')
            catalogue(store,'ready');self.assertEqual(len(media.cached_page('vod')['items']),2)


if __name__=='__main__':unittest.main()
