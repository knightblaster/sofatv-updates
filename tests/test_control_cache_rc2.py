"""Bound native binding wrapper creation to each window's static control IDs."""
import ast
import gc
from pathlib import Path
import sys
import types
import unittest
import weakref

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib.ui_window import ControlCache


class Control:pass


class NativeBoundary:
    def __init__(self,*args,**kwargs):self.calls=[];self.constructor=(args,kwargs)
    def getControl(self,ident):
        self.calls.append(ident)
        if ident<0:raise ValueError('No such native control')
        return Control()


class Window(ControlCache,NativeBoundary):pass


class ControlCacheTests(unittest.TestCase):
    def test_ten_thousand_lookups_allocate_one_native_wrapper(self):
        window=Window();first=window.getControl(301)
        for _ in range(10000):self.assertIs(window.getControl(301),first)
        self.assertEqual(window.calls,[301])

    def test_multiple_controls_remain_bounded_by_distinct_static_ids(self):
        window=Window();seen={}
        for index in range(10000):
            ident=300+index%7;control=window.getControl(ident)
            if ident in seen:self.assertIs(control,seen[ident])
            else:seen[ident]=control
        self.assertEqual(window.calls,list(range(300,307)))
        self.assertEqual(len(window._sofatv_controls),7)

    def test_recreated_window_does_not_reuse_old_native_controls(self):
        first=Window();second=Window()
        self.assertIsNot(first.getControl(301),second.getControl(301))
        self.assertEqual(first.calls,[301]);self.assertEqual(second.calls,[301])
        self.assertIsNot(first._sofatv_controls,second._sofatv_controls)

    def test_failed_native_lookup_is_never_cached(self):
        window=Window()
        for _ in range(2):
            with self.assertRaisesRegex(ValueError,'No such native control'):window.getControl(-1)
        self.assertEqual(window.calls,[-1,-1]);self.assertEqual(window._sofatv_controls,{})
        window.getControl(301);window.getControl(301)
        self.assertEqual(window.calls,[-1,-1,301])

    def test_xml_reinitialisation_releases_previous_handles_and_fetches_fresh(self):
        window=Window();old=weakref.ref(window.getControl(301))
        self.assertIsNotNone(old())
        window.clearControlCache()
        self.assertIsNone(old())
        fresh=window.getControl(301)
        self.assertIs(window.getControl(301),fresh)
        self.assertEqual(window.calls,[301,301])

    def test_owner_destruction_releases_the_cache_without_cyclic_collection(self):
        enabled=gc.isenabled();gc.disable()
        try:
            window=Window();controls=[weakref.ref(window.getControl(ident)) for ident in (301,302,900)]
            owner=weakref.ref(window)
            self.assertTrue(all(ref() is not None for ref in controls))
            del window
            self.assertIsNone(owner())
            self.assertTrue(all(ref() is None for ref in controls),'The cache must not extend its owning window lifetime')
        finally:
            if enabled:gc.enable()

    def test_native_constructor_arguments_flow_through_the_mixin(self):
        window=Window('SofaTV.xml','root',store='synthetic')
        self.assertEqual(window.constructor,(('SofaTV.xml','root'),{'store':'synthetic'}))
        self.assertFalse(hasattr(window,'_sofatv_controls'),'Allocate the cache only when a control is requested')

    def test_all_production_windows_reset_cache_before_control_or_population_work(self):
        expected={'television.py':{'Television':'WindowXML'},'ui_screens.py':{
            'ProgrammeDetails':'WindowXMLDialog','GuideWindow':'WindowXML','RecordingLibrary':'WindowXML','PlaybackControls':'WindowXMLDialog'},
            'ui_dialogs.py':{'Choices':'WindowXMLDialog'},'ui_hub.py':{'CachedBrowser':'WindowXML'}}
        class FirstControlWork(Exception):pass
        class Lifecycle:
            def __init__(self):self.held=False
            def __enter__(self):self.held=True;return self
            def __exit__(self,*args):self.held=False
        test=self
        class InitializationProbe(ControlCache):
            def __init__(self,name):
                self.name=name;self.events=[];self._lifecycle=Lifecycle();self._initializing=False
                self._sofatv_controls={301:Control()};self.programme={};self.channel={'name':'Synthetic'}
                self.channel_id='';self.title='Synthetic';self.description='';self.confirmation=False
                self.home=types.SimpleNamespace(clearProperty=lambda *args:None,setProperty=lambda *args:None)
            def clearControlCache(self):
                self.events.append('reset');ControlCache.clearControlCache(self)
            def first_control_work(self,*args,**kwargs):
                test.assertEqual(self.events,['reset'],'A new XML epoch must clear old wrappers before any control/population access')
                test.assertEqual(self._sofatv_controls,{})
                if self.name=='Television':test.assertTrue(self._lifecycle.held,'Home initialization must hold its lifecycle lock during GUI work')
                self.events.append('control-work');raise FirstControlWork()
            getControl=populate=apply_preferences=first_control_work
            def setProperty(self,*args):pass
            def _cancel_home_completion(self):pass
        for file,classes in expected.items():
            tree=ast.parse((APP/'resources/lib'/file).read_text())
            for name,native in classes.items():
                with self.subTest(file=file,window=name):
                    node=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name==name)
                    self.assertEqual(len(node.bases),2)
                    self.assertIsInstance(node.bases[0],ast.Name);self.assertEqual(node.bases[0].id,'ControlCache')
                    self.assertIsInstance(node.bases[1],ast.Attribute);self.assertEqual(node.bases[1].attr,native)
                    init=next(method for method in node.body if isinstance(method,ast.FunctionDef) and method.name=='onInit')
                    scope={'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000,getCurrentWindowDialogId=lambda:13001)}
                    exec(compile(ast.fix_missing_locations(ast.Module(body=[init],type_ignores=[])),str(APP/'resources/lib'/file),'exec'),scope)
                    probe=InitializationProbe(name)
                    with self.assertRaises(FirstControlWork):scope['onInit'](probe)
                    self.assertEqual(probe.events,['reset','control-work'])
                    self.assertFalse(probe._lifecycle.held,'Initialization must release its lifecycle lock when control work raises')


if __name__=='__main__':unittest.main()
