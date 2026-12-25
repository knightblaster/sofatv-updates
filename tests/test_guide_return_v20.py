"""Exercise actual Guide return scope without native Kodi or external fixtures."""
import ast,gc,threading,types,unittest,weakref
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
TELEVISION=ROOT/'addons/script.sofatv/resources/lib/television.py'

def fixture():
    tree=ast.parse(TELEVISION.read_text());cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
    names={'onInit','_show_guide','_guide_return_focus','_cancel_home_completion'}
    methods=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names]
    node=ast.ClassDef(name='ActualMethods',bases=[],keywords=[],body=methods,decorator_list=[])
    native={'window':13000,'dialog':9999,'focus':403};props={'sofatv.ui.generation':'123','sofatv.window':'13000'};events=[];calls=[]
    registry=types.SimpleNamespace(home_epoch=1,stack=[('identified-closing-Guide',object())],cancel=lambda owner:events.append(('cancel',owner)))
    visibility={'visible':True,'enabled':True}
    def builtin(value,wait=False):
        raise AssertionError('Guide return must use the owner window focus setter')
    env={'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:native['window'],getCurrentWindowDialogId=lambda:native['dialog']),
         'xbmc':types.SimpleNamespace(executebuiltin=builtin,getCondVisibility=lambda value:visibility['visible' if '.IsVisible' in value else 'enabled']),
         'MODALS':registry,'show_guide':lambda *args:calls.append(args)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production Guide return methods>','exec'),env)
    obj=env['ActualMethods']();obj._lifecycle=threading.RLock();obj.ready=True;obj._closing=False;obj._initializing=False;obj.returning_home=False
    obj.generation='123';obj.window_id=13000;obj.view='home';obj.pending_font=None;obj.resume_state=None;obj._home_request=None;obj._home_native_pending=False;obj._home_action_depth=1;obj._guide_return=None
    obj.store=types.SimpleNamespace(config=lambda:True);obj.home=types.SimpleNamespace(getProperty=lambda key:props.get(key,''),setProperty=lambda key,value:props.__setitem__(key,value),clearProperty=lambda key:props.pop(key,None))
    obj.getProperty=lambda key:'';obj.getFocusId=lambda:native['focus'];obj.setFocusId=lambda ident:(native.__setitem__('focus',ident),events.append(('focus-owner',ident)))
    obj.home_focus=lambda:1101;obj.clearControlCache=lambda:events.append(('clear-controls',));obj.apply_preferences=lambda:None
    obj.populate_groups=lambda:events.append(('groups',));obj.populate_channels=lambda:events.append(('channels',));obj._complete_home=lambda:events.append(('home-complete',))
    return types.SimpleNamespace(obj=obj,native=native,props=props,events=events,calls=calls,registry=registry,visibility=visibility,env=env)

class GuideReturn(unittest.TestCase):
    def test_cold_native_init_without_guide_scope_keeps_normal_default(self):
        f=fixture();f.native['focus']=0;f.obj.onInit();self.assertEqual(f.native['focus'],1101);self.assertEqual(f.events[-1],('focus-owner',1101))
    def test_actual_guide_frame_restores403_during_init_with_closing_child_registered(self):
        f=fixture();seen=[]
        def guide(store,channel):
            seen.append(f.obj._guide_return);self.assertEqual(channel,'channel1');f.obj.onInit()
            self.assertEqual(f.native['focus'],403);self.assertIsNone(f.obj._guide_return)
        f.env['show_guide']=guide;f.obj._show_guide('channel1')
        self.assertEqual(seen,[('123',1,13000,'home',403)]);self.assertEqual(f.events[-1],('focus-owner',403));self.assertIsNone(f.obj._guide_return)
        self.assertEqual(len(f.registry.stack),1,'Do not require closing Guide frame to have left')
    def test_request_is_single_use_and_cold_or_unrelated_init_keeps_fallback(self):
        f=fixture();f.obj._guide_return=('123',1,13000,'home',403);f.obj.onInit();self.assertEqual(f.native['focus'],403)
        f.obj.onInit();self.assertEqual(f.native['focus'],1101)
        cold=fixture();cold.obj.ready=False;cold.obj.onInit();self.assertEqual(cold.native['focus'],1101)
    def test_generation_epoch_view_window_foreign_hidden_disabled_and_unconfigured_discard(self):
        changes=[lambda f:setattr(f.obj,'generation','124'),lambda f:setattr(f.registry,'home_epoch',2),lambda f:setattr(f.obj,'view','search'),lambda f:f.native.__setitem__('window',12005),lambda f:f.native.__setitem__('dialog',10103),lambda f:f.visibility.__setitem__('visible',False),lambda f:f.visibility.__setitem__('enabled',False),lambda f:setattr(f.obj.store,'config',lambda:False),lambda f:f.props.__setitem__('sofatv.ui.generation','124'),lambda f:f.props.__setitem__('sofatv.window','13001')]
        for change in changes:
            f=fixture();f.obj._guide_return=('123',1,13000,'home',403);change(f)
            with self.subTest(change=change):self.assertIsNone(f.obj._guide_return_focus());self.assertIsNone(f.obj._guide_return)
    def test_explicit_home_error_retirement_font_and_first_run_keep_priority(self):
        changes=[lambda f:setattr(f.obj,'returning_home',True),lambda f:setattr(f.obj,'_home_request',('123',42)),lambda f:setattr(f.obj,'_closing',True),lambda f:setattr(f.obj,'ready',False),lambda f:setattr(f.obj,'pending_font','SofaLarge'),lambda f:setattr(f.obj,'resume_state',{'settings_position':7}),lambda f:setattr(f.obj,'getProperty',lambda key:'true')]
        for change in changes:
            f=fixture();f.obj._guide_return=('123',1,13000,'home',403);change(f)
            with self.subTest(change=change):self.assertIsNone(f.obj._guide_return_focus())
        f=fixture();f.obj._guide_return=('123',1,13000,'home',403);f.obj._cancel_home_completion();self.assertIsNone(f.obj._guide_return)
        font=fixture();font.obj._guide_return=('123',1,13000,'home',403);font.obj.resume_state={'settings_position':7};font.obj.onInit();self.assertEqual(font.native['focus'],405)
    def test_invalid_scalar_markers_never_focus(self):
        for request in (True,[],(),('123',True,13000,'home',403),('123',1,True,'home',403),('123',1,13000,'home',True),('123',1,13000,'home',999999),('old',1,13000,'home',403)):
            f=fixture();f.obj._guide_return=request
            with self.subTest(request=request):self.assertIsNone(f.obj._guide_return_focus());self.assertIsNone(f.obj._guide_return)
    def test_guide_error_finally_clears_own_scope_without_erasing_replacement(self):
        f=fixture()
        def failed(*args):raise RuntimeError('synthetic')
        f.env['show_guide']=failed
        with self.assertRaises(RuntimeError):f.obj._show_guide()
        self.assertIsNone(f.obj._guide_return)
        replacement=('123',1,13000,'home',409)
        f.env['show_guide']=lambda *args:setattr(f.obj,'_guide_return',replacement);f.obj._show_guide();self.assertIs(f.obj._guide_return,replacement)
    def test_guide_from_foreign_fullscreen_setup_or_retired_never_captures(self):
        changes=[lambda f:f.native.__setitem__('window',12005),lambda f:f.native.__setitem__('dialog',10103),lambda f:setattr(f.obj,'getProperty',lambda key:'true'),lambda f:setattr(f.obj,'_closing',True),lambda f:setattr(f.obj,'_initializing',True),lambda f:setattr(f.obj,'returning_home',True),lambda f:setattr(f.obj,'_home_request',('123',42)),lambda f:setattr(f.obj,'resume_state',{'settings_position':7})]
        for change in changes:
            f=fixture();change(f);seen=[];f.env['show_guide']=lambda *args:seen.append(f.obj._guide_return);f.obj._show_guide()
            with self.subTest(change=change):self.assertEqual(seen,[None]);self.assertIsNone(f.obj._guide_return)
    def test_no_native_reinit_no_delayed_restore_or_historical_marker(self):
        f=fixture();f.env['show_guide']=lambda *args:None;f.obj._show_guide();self.assertIsNone(f.obj._guide_return)
        f.obj.onInit();self.assertEqual(f.native['focus'],1101)
        f.obj.getFocusId=lambda:(_ for _ in ()).throw(RuntimeError('native unavailable'));f.obj._show_guide();self.assertIsNone(f.obj._guide_return)
    def test_reentrant_home_while_reading_native_focus_prevents_scope_installation(self):
        f=fixture();seen=[]
        def native_focus():
            f.registry.home_epoch+=1;f.obj.returning_home=True;f.obj._home_request=('123',42)
            return 403
        f.obj.getFocusId=native_focus;f.env['show_guide']=lambda *args:seen.append(f.obj._guide_return)
        f.obj._show_guide();self.assertEqual(seen,[None]);self.assertIsNone(f.obj._guide_return)
    def test_reentrant_home_or_retirement_in_visibility_predicates_prevents_focus_effect(self):
        for change in (lambda f:(setattr(f.registry,'home_epoch',2),setattr(f.obj,'returning_home',True),setattr(f.obj,'_home_request',('123',42))),lambda f:setattr(f.obj,'_closing',True),lambda f:setattr(f.obj,'generation','124'),lambda f:setattr(f.obj,'view','live')):
            f=fixture();f.obj._guide_return=('123',1,13000,'home',403)
            def visible(value):change(f);return True
            f.env['xbmc'].getCondVisibility=visible
            with self.subTest(change=change):self.assertIsNone(f.obj._guide_return_focus());self.assertIsNone(f.obj._guide_return)
    def test_foreign_window_or_dialog_during_native_focus_read_prevents_scope_installation(self):
        for key,value in (('window',12005),('dialog',10103)):
            f=fixture();seen=[]
            def native_focus():f.native[key]=value;return 403
            f.obj.getFocusId=native_focus;f.env['show_guide']=lambda *args:seen.append(f.obj._guide_return)
            f.obj._show_guide()
            with self.subTest(key=key):self.assertEqual(seen,[None]);self.assertIsNone(f.obj._guide_return)
    def test_foreign_window_or_dialog_during_visibility_read_prevents_focus_effect(self):
        for key,value in (('window',12005),('dialog',10103)):
            f=fixture();f.obj._guide_return=('123',1,13000,'home',403)
            def visible(predicate):f.native[key]=value;return True
            f.env['xbmc'].getCondVisibility=visible
            with self.subTest(key=key):self.assertIsNone(f.obj._guide_return_focus());self.assertIsNone(f.obj._guide_return)
    def test_scope_memory_stays_scalar_constant_and_releases_guide_locals(self):
        f=fixture();refs=[]
        class Child:pass
        def guide(*args):
            child=Child();refs.append(weakref.ref(child));self.assertTrue(all(type(x) in (str,int) for x in f.obj._guide_return))
        f.env['show_guide']=guide
        for _ in range(1000):f.obj._show_guide()
        gc.collect();self.assertTrue(all(ref() is None for ref in refs));self.assertIsNone(f.obj._guide_return)
    def test_all_three_owner_guide_routes_use_scope_standalone_remote_route_unchanged(self):
        text=TELEVISION.read_text();tree=ast.parse(text);cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        for method in ('activate','dispatch_click','shortcut'):
            node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name==method)
            self.assertTrue(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='_show_guide' for n in ast.walk(node)))
        self.assertIn("action={'controls':show_controls,'guide':show_guide,'recordings':show_library}[command]",text)
        self.assertNotIn('time.sleep',text)

if __name__=='__main__':unittest.main()
