"""A short generation-scoped Home intent survives genuine onInit, never retirement."""
import ast,json,sys,threading,types,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib import shortcuts
from resources.lib.ui_window import ModalRegistry
import test_remote_rc2 as fixture


class InitializingHomeTests(unittest.TestCase):
    def setUp(self):
        self.props={'sofatv.running':'true','sofatv.ui.ready':'','sofatv.ui.initializing':'12345','sofatv.ui.generation':'12345','sofatv.window':'13000'}
        self.now=100_000_000_000;self.sent=[]
        self.home=types.SimpleNamespace(getProperty=lambda key:self.props.get(key,''))
        self.monitor=fixture.remote_type([])(object(),self.home)
        self.native=types.SimpleNamespace(getInfoLabel=lambda key:self.props.get(key[len('Window(10000).Property('):-1],''),executebuiltin=self.sent.append)
    def request(self,raw='{"command":"home"}'):
        with patch.dict(sys.modules,{'xbmc':self.native}),patch('time.monotonic_ns',side_effect=lambda:self.now):
            return self.monitor.onNotification('SofaTV','Other.SofaTV.RemoteUI',raw)
    def flush(self):
        with patch.dict(sys.modules,{'xbmc':self.native}),patch('time.monotonic_ns',side_effect=lambda:self.now):return self.monitor.flush_ui()
    def ready(self):self.props['sofatv.ui.ready']='true';self.props.pop('sofatv.ui.initializing',None)
    def test_unready_initializing_home_is_retained_and_delivered_exactly_once(self):
        self.assertTrue(self.request());self.assertEqual(self.sent,[]);self.assertIsNotNone(self.monitor._pending_home)
        self.assertFalse(self.flush());self.assertEqual(self.sent,[])
        self.now+=300_000_000;self.ready();self.assertTrue(self.flush())
        self.assertIsNone(self.monitor._pending_home);self.assertFalse(self.flush());self.assertEqual(len(self.sent),1)
        self.assertTrue(self.sent[0].startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'));self.assertNotIn('RunScript',self.sent[0])
    def test_flag_takes_priority_over_previous_ready_and_duplicate_keys_keep_original_ttl(self):
        self.props['sofatv.ui.ready']='true';self.assertTrue(self.request());received=self.monitor._pending_home['received_ns']
        self.now+=1_000_000_000;self.assertTrue(self.request());self.assertEqual(self.monitor._pending_home['received_ns'],received)
        self.assertFalse(self.flush());self.assertEqual(self.sent,[])
    def test_retirement_is_consumed_without_a_pending_home_or_new_invoker(self):
        self.props.pop('sofatv.ui.initializing');self.assertTrue(self.request())
        self.assertIsNone(self.monitor._pending_home);self.assertFalse(self.flush());self.assertEqual(self.sent,[])
        with patch.dict(sys.modules,{'xbmc':self.native}):self.assertTrue(shortcuts.publish_ui('home'))
        self.assertEqual(self.sent,[])
    def test_retirement_changed_generation_window_and_malformed_flags_clear_intent(self):
        for changes in ({'sofatv.ui.initializing':''},{'sofatv.ui.generation':'99999','sofatv.ui.initializing':'99999'},
                        {'sofatv.window':'13001'},{'sofatv.ui.generation':'bad|generation'},
                        {'sofatv.window':'13000)Injected'},{'sofatv.ui.initializing':'not-this-generation'}):
            with self.subTest(changes=changes):
                self.setUp();self.assertTrue(self.request());self.props.update(changes);self.assertFalse(self.flush())
                self.assertIsNone(self.monitor._pending_home);self.assertEqual(self.sent,[])
    def test_original_ttl_expiry_and_clock_regression_drop_intent(self):
        for delta in (5_000_000_001,-1):
            with self.subTest(delta=delta):
                self.setUp();self.request();self.now+=delta;self.ready();self.assertFalse(self.flush())
                self.assertIsNone(self.monitor._pending_home);self.assertEqual(self.sent,[])
    def test_malformed_payload_and_detach_clear_pending_intent(self):
        for raw in ('[]','null','{"command":[]}','{"command":"home","extra":1}','not json'):
            with self.subTest(raw=raw):
                self.setUp();self.request();self.assertFalse(self.request(raw));self.assertIsNone(self.monitor._pending_home)
        self.setUp();self.request();self.monitor.detach();self.ready();self.assertFalse(self.flush());self.assertEqual(self.sent,[])
    def test_publication_race_reinitializing_keeps_same_intent_for_a_later_flush(self):
        self.request();self.now+=1_000_000;self.ready()
        def raced(*args):self.props['sofatv.ui.initializing']='12345';self.props['sofatv.ui.ready']='';return False
        with patch.dict(self.monitor.flush_ui.__globals__,{'publish_ready_ui':raced}):self.assertFalse(self.flush())
        self.assertIsNotNone(self.monitor._pending_home);self.ready();self.assertTrue(self.flush());self.assertEqual(len(self.sent),1)
    def test_delivery_timestamp_is_fresh_after_intervening_modal_close_but_ttl_stays_original(self):
        self.request();original=self.monitor._pending_home['received_ns'];closed=original+150_000_000
        self.now=original+300_000_000;self.ready();self.assertTrue(self.flush())
        raw=self.sent[-1].split(',',2)[2][:-1];payload=json.loads(raw);sent=int(payload['request'].split('|')[2])
        self.assertEqual(sent,self.now);self.assertGreater(sent,closed);self.assertLess(self.now-original,5_000_000_000)
        namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}),executebuiltin=self.sent.append),
                   'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000,getCurrentWindowDialogId=lambda:9999),
                   'json':json,'time':types.SimpleNamespace(monotonic_ns=lambda:self.now),
                   'REMOTE_UI_COMMANDS':shortcuts.REMOTE_UI_COMMANDS,'MODALS':ModalRegistry()}
        node=next(n for n in ast.parse((APP/'resources/lib/television.py').read_text()).body if getattr(n,'name',None)=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<HomeRefresh>','exec'),namespace)
        owner=types.SimpleNamespace(ready=True,generation='12345',window_id=13000,_lifecycle=threading.RLock(),home=types.SimpleNamespace(clearProperty=lambda *args:None,setProperty=lambda *args:None),dispatch_click=lambda ident:None)
        owner.home=types.SimpleNamespace(getProperty=lambda key:self.props.get(key,''),clearProperty=lambda key:self.props.pop(key,None),setProperty=lambda key,value:self.props.__setitem__(key,value))
        owner._closing=False;owner._initializing=False;owner._home_action_depth=0;owner._home_native_pending=False;owner.view='home'
        owner.home_focus=lambda:1101;owner.getFocusId=lambda:1101
        owner.update_details=lambda:None
        owner._selectionScope=lambda:(owner.generation,owner.window_id,namespace['MODALS'].home_epoch,owner.ready,owner._closing,getattr(owner,'returning_home',False),owner.view)
        tree=ast.parse((APP/'resources/lib/television.py').read_text());cls=next(n for n in tree.body if getattr(n,'name',None)=='Television')
        helpers=[n for n in cls.body if getattr(n,'name',None) in ('_enter_home_action','_leave_home_action','_home_request_valid','_cancel_home_completion','_complete_home')]
        exec(compile(ast.fix_missing_locations(ast.Module(body=helpers,type_ignores=[])),'<actual completion>','exec'),namespace)
        for helper in helpers:setattr(owner,helper.name,types.MethodType(namespace[helper.name],owner))
        consumer=namespace['HomeRefresh'](owner);consumer.ui_closed_ns=closed
        self.assertTrue(consumer.onNotification('SofaTV','Other.SofaTV.OpenUI',raw))
        self.assertEqual(self.props['sofatv.ui.home_complete'],'12345|'+str(sent))
        self.assertEqual(len(self.sent),1,'Foreground Home needs no redundant activation')
    def test_retained_home_does_not_close_a_foreign_keyboard(self):
        self.request();self.now+=300_000_000;self.ready();self.flush();raw=self.sent[-1].split(',',2)[2][:-1]
        namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}),executebuiltin=self.sent.append),
                   'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000,getCurrentWindowDialogId=lambda:10103),
                   'json':json,'time':types.SimpleNamespace(monotonic_ns=lambda:self.now),
                   'REMOTE_UI_COMMANDS':shortcuts.REMOTE_UI_COMMANDS,'MODALS':ModalRegistry()}
        node=next(n for n in ast.parse((APP/'resources/lib/television.py').read_text()).body if getattr(n,'name',None)=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<HomeRefresh>','exec'),namespace)
        owner=types.SimpleNamespace(ready=True,generation='12345',window_id=13000,_lifecycle=threading.RLock())
        consumer=namespace['HomeRefresh'](owner);before=list(self.sent)
        self.assertFalse(consumer.onNotification('SofaTV','Other.SofaTV.OpenUI',raw));self.assertEqual(self.sent,before)


if __name__=='__main__':unittest.main()
