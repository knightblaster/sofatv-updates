"""Prompt UI reference release at the real production call boundaries.

Cyclic collection is disabled only in these diagnostics. A modal window must
release its references without a collector/restart workaround. Native RSS and
rendering remain separate Kodi workload checks.
"""
import ast
import gc
from pathlib import Path
import types
import unittest
from unittest.mock import patch
import weakref
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_window import MODALS,HomeReturn
SOURCE=ROOT/'addons/script.sofatv/resources/lib/ui_screens.py'
TREE=ast.parse(SOURCE.read_text())


def load(names,namespace):
    namespace.setdefault('MODALS',MODALS)
    namespace.setdefault('HomeReturn',HomeReturn)
    nodes=[node for tree in (TREE,ast.parse(SOURCE.with_name('ui_dialogs.py').read_text())) for node in tree.body if isinstance(node,(ast.ClassDef,ast.FunctionDef)) and node.name in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),str(SOURCE),'exec'),namespace)
    return namespace


class ModalLifetimes(unittest.TestCase):
    def test_controls_returns_only_native_close_scalar_after_releasing_owned_frame(self):
        references=[];observers=[];properties={}
        class Window:
            def __init__(self,*args,**kwargs):self.ready=False;references.append(weakref.ref(self))
            def doModal(self):self.native_closed_ns=123_456
        class Monitor:
            def __init__(self):observers.append(self)
        home=types.SimpleNamespace(setProperty=lambda key,value:properties.__setitem__(key,value),clearProperty=lambda key:properties.pop(key,None))
        scope={'ROOT':ROOT,'PlaybackControls':Window,'xbmc':types.SimpleNamespace(Monitor=Monitor),
               'xbmcgui':types.SimpleNamespace(Window=lambda ident:home)}
        show=load({'_ScreenRefresh','show_controls'},scope)['show_controls']
        self.assertEqual(show(object()),123_456)
        self.assertTrue(all(reference() is None for reference in references))
        self.assertTrue(all(observer.window is None for observer in observers));self.assertFalse(MODALS.stack)
        self.assertNotIn('sofatv.playback-overlay',properties)
    def test_all_modal_refreshes_detach_and_release_on_return_or_error(self):
        for name in ('show_controls','show_guide','show_library','show_programme','choose','confirm'):
            for fails in (False,True):
                with self.subTest(modal=name,error=fails):
                    references=[];observers=[];release_state=[];properties={}
                    class NativeWindow:
                        def __init__(self,*args,**kwargs):
                            self.ready=False;self.result=-1;references.append(weakref.ref(self))
                        def doModal(self):
                            self.ready=True
                            if fails:raise ValueError('synthetic modal failure')
                        def __del__(self):
                            release_state.append((self.ready,all(m.window is None for m in observers)))
                    class NativeMonitor:
                        # Keep a queued observer alive beyond the modal call.
                        def __init__(self):observers.append(self)
                    home=types.SimpleNamespace(setProperty=lambda k,v:properties.__setitem__(k,v),clearProperty=lambda k:properties.pop(k,None))
                    namespace={'ROOT':ROOT,'GuideWindow':NativeWindow,'RecordingLibrary':NativeWindow,'PlaybackControls':NativeWindow,'ProgrammeDetails':NativeWindow,'Choices':NativeWindow,
                        'xbmc':types.SimpleNamespace(Monitor=NativeMonitor),'xbmcgui':types.SimpleNamespace(Window=lambda ident:home),
                        'RecordingError':type('RecordingError',(Exception,),{}),'CloudError':type('CloudError',(Exception,),{}),'error':lambda value:None}
                    entry=load({'_ScreenRefresh',name},namespace)[name]
                    enabled=gc.isenabled();gc.disable()
                    try:
                        for _ in range(12):
                            try:
                                if name=='show_programme':entry(object(),{'name':'Synthetic'})
                                elif name=='choose':entry('Synthetic',['One'])
                                elif name=='confirm':entry('Synthetic','Message')
                                else:entry(object())
                            except ValueError:
                                self.assertTrue(fails)
                        self.assertEqual(len(references),12)
                        self.assertTrue(all(ref() is None for ref in references),'A closed native window must not wait for cyclic collection')
                        self.assertEqual(release_state,[(False,True)]*12,'Retire and detach before releasing the native window')
                        for observer in observers:
                            self.assertIsNone(observer.window)
                            observer.onNotification('SofaTV','Other.SofaTV.Playback','')
                            observer.onNotification('SofaTV','Other.SofaTV.Refresh','')
                        self.assertNotIn('sofatv.playback-overlay',properties)
                    finally:
                        if enabled:gc.enable()

    def test_observer_preserves_guide_focus_and_visibility_rules(self):
        calls=[];current=[13000]
        namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{})),
            'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:current[0])}
        refresh_type=load({'_ScreenRefresh'},namespace)['_ScreenRefresh']
        window=types.SimpleNamespace(ready=True,window_id=13000,populate=lambda **kwargs:calls.append(kwargs))
        guide=refresh_type(window,preserve_focus=True)
        guide.onNotification('SofaTV','Other.SofaTV.Refresh','')
        self.assertEqual(calls,[{'preserve_focus':True}])
        current[0]=13001
        guide.onNotification('SofaTV','Other.SofaTV.Refresh','')
        window.ready=False;current[0]=13000
        guide.onNotification('SofaTV','Other.SofaTV.Refresh','')
        self.assertEqual(len(calls),1)
        window.ready=True
        library=refresh_type(window)
        library.onNotification('SofaTV','Other.SofaTV.Refresh','')
        self.assertEqual(calls[-1],{})
        controls=refresh_type(window,notification='Other.SofaTV.Playback')
        current[0]=13001
        controls.onNotification('SofaTV','Other.SofaTV.Playback','')
        self.assertEqual(len(calls),3)
        controls.window=None
        controls.onNotification('SofaTV','Other.SofaTV.Playback','')
        self.assertEqual(len(calls),3)

    def test_manual_schedule_context_does_not_capture_library_or_owner(self):
        namespace={'__package__':'resources.lib'}
        load({'_ScheduleContext'},namespace)
        source_class=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='RecordingLibrary')
        dispatch=next(n for n in source_class.body if isinstance(n,ast.FunctionDef) and n.name=='dispatch_click')
        cls=ast.ClassDef(name='LibraryBoundary',bases=[],keywords=[],body=[dispatch],decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),str(SOURCE),'exec'),namespace)
        contexts=[];calls=[];references=[]
        def schedule(context,guide):
            self.assertFalse(guide);contexts.append(context)
            self.assertIs(context.store,store);self.assertIs(context.selected(),channel)
        recording_ui=types.ModuleType('resources.lib.recording_ui');recording_ui.schedule=schedule
        store=object();channel={'id':'synthetic-channel'}
        enabled=gc.isenabled();gc.disable()
        try:
            with patch.dict(sys.modules,{'resources.lib.recording_ui':recording_ui}):
                for _ in range(12):
                    window=namespace['LibraryBoundary']();window.store=store;window.channel=channel
                    window.owner=namespace['LibraryBoundary']()
                    references.extend((weakref.ref(window),weakref.ref(window.owner)))
                    window.populate=lambda:calls.append('refresh')
                    window.dispatch_click(606)
                    del window
            self.assertTrue(all(ref() is None for ref in references),'A retained schedule context must not retain either native UI')
            self.assertEqual(calls,['refresh']*12)
            self.assertEqual(len(contexts),12)
        finally:
            if enabled:gc.enable()


if __name__=='__main__':unittest.main()
