"""Home waits for a registered opening window to prove native identity."""
import ast,gc,json,sys,threading,types,unittest,weakref
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.ui_window import ModalRegistry
from resources.lib import shortcuts


class OpeningHomeTests(unittest.TestCase):
    def setUp(self):
        self.now=100_000_000_000;self.current=13000;self.dialog=13001;self.events=[];self.activations=[]
        self.registry=ModalRegistry();self.props={'sofatv.ui.ready':'true','sofatv.ui.generation':'12345','sofatv.window':'13000'}
        home=types.SimpleNamespace(getProperty=lambda key:self.props.get(key,''),clearProperty=lambda key:self.props.pop(key,None),setProperty=lambda key,value:self.props.__setitem__(key,value))
        self.window=types.SimpleNamespace(ready=True,generation='12345',window_id=13000,_lifecycle=threading.RLock(),home=home,dispatch_click=lambda ident:self.events.append(('dispatch',ident)))
        scope={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}),executebuiltin=self.activations.append),
               'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:self.current,getCurrentWindowDialogId=lambda:self.dialog),
               'time':types.SimpleNamespace(monotonic_ns=lambda:self.now),'json':json,'REMOTE_UI_COMMANDS':shortcuts.REMOTE_UI_COMMANDS,'MODALS':self.registry}
        node=next(n for n in ast.parse((APP/'resources/lib/television.py').read_text()).body if getattr(n,'name',None)=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<HomeRefresh>','exec'),scope)
        self.window._closing=False;self.window._initializing=False;self.window._home_action_depth=0;self.window._home_native_pending=False;self.window.view='home'
        self.window.home_focus=lambda:1101;self.window.getFocusId=lambda:1101
        self.window.update_details=lambda:None
        self.window._selectionScope=lambda:(self.window.generation,self.window.window_id,self.registry.home_epoch,self.window.ready,self.window._closing,getattr(self.window,'returning_home',False),self.window.view)
        tree=ast.parse((APP/'resources/lib/television.py').read_text());cls=next(n for n in tree.body if getattr(n,'name',None)=='Television')
        helpers=[n for n in cls.body if getattr(n,'name',None) in ('_enter_home_action','_leave_home_action','_home_request_valid','_cancel_home_completion','_complete_home')]
        exec(compile(ast.fix_missing_locations(ast.Module(body=helpers,type_ignores=[])),'<Home completion>','exec'),scope)
        for helper in helpers:setattr(self.window,helper.name,types.MethodType(scope[helper.name],self.window))
        self.monitor=scope['HomeRefresh'](self.window)
    def child(self):
        child=types.SimpleNamespace(window_id=None,ready=False,_closing=False)
        def cancel():
            self.events.append('cancel-child');child.ready=False;child._closing=True;child.home_cancelled=True
            self.current=13000;self.dialog=9999
        child.cancel_for_home=cancel;child.close=cancel
        return child,self.registry.enter(child)
    def request(self):
        raw=json.dumps({'request':'home|12345|'+str(self.now)})
        return self.monitor.onNotification('SofaTV','Other.SofaTV.OpenUI',raw)
    def initialize(self,child,ident=13001):
        child.window_id=ident;child.ready=True
        return self.registry.initialized(child,now=self.now)
    def test_owned_dialog_and_full_window_wait_for_the_exact_identity_handshake(self):
        for dialog in (True,False):
            with self.subTest(dialog=dialog):
                self.setUp();child,token=self.child()
                self.current=13000 if dialog else 13001;self.dialog=13001 if dialog else 9999
                self.assertTrue(self.request());self.assertEqual(self.events,[]);self.assertEqual(self.registry.home_epoch,0)
                self.assertIsNotNone(self.registry.opening_home);self.assertEqual(self.props['sofatv.ui.ready'],'true')
                self.assertTrue(self.initialize(child));self.assertEqual(self.events,['cancel-child'])
                self.assertIsNone(self.registry.opening_home);self.assertEqual(self.registry.home_epoch,1)
                self.assertEqual(self.activations,[],'Home must still wait for the modal Python frame to unwind.')
                self.registry.leave(token)
                self.assertEqual(self.activations,[]);self.assertEqual(self.events[-1],('dispatch',412))
    def test_native_id_assignment_alone_does_not_prove_completed_control_initialization(self):
        child,token=self.child();child.window_id=13001;child.ready=True
        self.assertFalse(self.registry.owns(13001));self.assertTrue(self.request())
        self.assertEqual(self.events,[],'Home must not tear down controls while onInit is still running.')
        self.assertTrue(self.initialize(child));self.assertEqual(self.events,['cancel-child'])
    def test_foreign_keyboard_is_never_eligible_even_with_an_opening_owned_frame(self):
        child,token=self.child();self.dialog=10103
        self.assertFalse(self.request());self.assertIsNone(self.registry.opening_home)
        self.assertFalse(self.initialize(child));self.assertEqual(self.events,[]);self.assertEqual(self.activations,[])
    def test_keyboard_appearing_after_deferral_is_preserved_and_intent_is_not_replayed(self):
        child,token=self.child();self.assertTrue(self.request());self.dialog=10103
        self.assertFalse(self.initialize(child));self.assertIsNone(self.registry.opening_home);self.assertEqual(self.events,[])
        self.dialog=13001;self.assertFalse(self.registry.initialized(child,now=self.now));self.assertEqual(self.events,[])
    def test_different_native_id_or_owner_generation_cannot_consume_deferred_home(self):
        for mismatch in ('id','generation'):
            with self.subTest(mismatch=mismatch):
                self.setUp();child,token=self.child();self.assertTrue(self.request())
                if mismatch=='generation':self.window.generation='99999'
                self.assertFalse(self.initialize(child,13002 if mismatch=='id' else 13001))
                self.assertIsNone(self.registry.opening_home);self.assertEqual(self.events,[]);self.assertEqual(self.registry.home_epoch,0)
    def test_no_registered_opening_frame_does_not_relax_foreign_dialog_guard(self):
        self.assertFalse(self.request());self.assertIsNone(self.registry.opening_home);self.assertEqual(self.activations,[])
    def test_leaving_or_cancelling_owner_clears_an_uninitialized_intent(self):
        for action in ('leave','cancel'):
            with self.subTest(action=action):
                self.setUp();child,token=self.child();self.assertTrue(self.request())
                self.registry.leave(token) if action=='leave' else self.registry.cancel('12345')
                self.assertIsNone(self.registry.opening_home);self.assertFalse(self.initialize(child));self.assertEqual(self.events,[])
    def test_ttl_is_original_and_expired_or_regressed_clock_never_applies_home(self):
        for delta in (5_000_000_001,-1):
            with self.subTest(delta=delta):
                self.setUp();child,token=self.child();self.assertTrue(self.request());received=self.registry.opening_home['received_ns']
                self.now+=1_000;self.assertTrue(self.registry.defer_opening_home('12345',13001,self.monitor.resume_opening_home,self.now))
                self.assertEqual(self.registry.opening_home['received_ns'],received)
                self.now=received+delta;self.assertFalse(self.initialize(child));self.assertEqual(self.events,[])
    def test_deferred_callback_references_release_on_leave_without_cyclic_collection(self):
        class Observer:
            def resume(self,owner):return True
        observer=Observer();reference=weakref.ref(observer);child,token=self.child()
        self.assertTrue(self.registry.defer_opening_home('12345',13001,observer.resume,self.now));del observer
        self.assertIsNotNone(reference());self.registry.leave(token);self.assertIsNone(reference())


class InitializedHookTests(unittest.TestCase):
    def test_child_identity_handshake_is_last_after_native_control_initialization(self):
        expected={'ui_dialogs.py':{'Choices'},'ui_screens.py':{'ProgrammeDetails','GuideWindow','RecordingLibrary','PlaybackControls'},'ui_hub.py':{'CachedBrowser'}}
        for filename,names in expected.items():
            tree=ast.parse((APP/'resources/lib'/filename).read_text())
            for name in names:
                with self.subTest(window=name):
                    cls=next(n for n in tree.body if getattr(n,'name',None)==name);init=next(n for n in cls.body if getattr(n,'name',None)=='onInit')
                    last=init.body[-1]
                    self.assertIsInstance(last,ast.Expr);call=last.value;self.assertIsInstance(call,ast.Call)
                    self.assertEqual(ast.unparse(call.func),'MODALS.initialized');self.assertEqual(ast.unparse(call.args[0]),'self')


if __name__=='__main__':unittest.main()
