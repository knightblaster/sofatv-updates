"""Font changes must happen between custom WindowXML lifetimes.

Exercise production controller methods with explicit native-control boundaries;
the separate Kodi journey proves actual font reload in both directions.
"""
import ast
from pathlib import Path
import threading
import types
import unittest
from unittest.mock import Mock
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_window import MODALS,home_action
TREE=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())


def load(names,namespace=None,methods=False):
    namespace=dict(namespace or {})
    namespace.setdefault('MODALS',MODALS)
    namespace.setdefault('home_action',home_action)
    nodes=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television').body if methods else TREE.body
    selected=[n for n in nodes if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in names]
    exec(compile(ast.fix_missing_locations(ast.Module(body=selected,type_ignores=[])),'<production Home lifecycle>','exec'),namespace)
    return namespace


class HomeFontTests(unittest.TestCase):
    def test_accessibility_defers_native_font_change_and_retires_home(self):
        for initial,wanted in ((False,'SofaLarge'),(True,'Default')):
            events=[]
            experience=types.SimpleNamespace(prefs=lambda:{'large_text':initial},set_prefs=lambda **v:events.append(('prefs',v)))
            obj=types.SimpleNamespace(experience=experience,close=lambda:events.append(('close',)))
            native=Mock(side_effect=AssertionError('Font reload inside custom window callback'))
            method=load({'accessibility'},{'choose':lambda *a:0,'rpc':native},methods=True)['accessibility']
            method(obj)
            self.assertEqual(obj.pending_font,wanted)
            self.assertEqual(events,[('prefs',{'large_text':not initial}),('close',)])
            native.assert_not_called()

    def test_close_retires_before_native_close_and_is_idempotent(self):
        events=[]
        flags={'sofatv.window':'13000','sofatv.ui.ready':'true',
               'sofatv.ui.generation':'123','sofatv.ui.initializing':'123','sofatv.ui.home_complete':'123|99'}
        retired_flags=set(flags)
        class NativeWindow:
            def close(self):
                self.assert_retired()
                events.append('native-close')
        node=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        close=next(n for n in node.body if isinstance(n,ast.FunctionDef) and n.name=='close')
        cls=ast.ClassDef(name='Television',bases=[ast.Name(id='NativeWindow',ctx=ast.Load())],keywords=[],body=[close,next(n for n in node.body if getattr(n,'name',None)=='_cancel_home_completion')],decorator_list=[])
        namespace={'NativeWindow':NativeWindow,'MODALS':MODALS}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),'<production close>','exec'),namespace)
        window=namespace['Television']();window._lifecycle=threading.RLock();window._closing=False;window.ready=True;window.generation='123'
        def assert_retired():
            self.assertFalse(window.ready)
            self.assertTrue(window._closing)
            self.assertEqual(flags,{},'Published ownership and readiness must retire before native close.')
        def clear_property(key):
            flags.pop(key,None);events.append(key)
        window.assert_retired=assert_retired
        window.home=types.SimpleNamespace(clearProperty=clear_property,getProperty=lambda key:flags.get(key,''))
        window.close();first_close=list(events);window.close()
        self.assertEqual(events,first_close,'A second close must not repeat property retirement or native teardown.')
        self.assertEqual(events[-1],'native-close')
        self.assertEqual(events.count('native-close'),1)
        self.assertCountEqual(events[:-1],retired_flags)

    def test_retired_callbacks_and_populate_do_not_touch_gui(self):
        methods=load({'onClick','onAction','onFocus','dispatch_click','update_details','populate_groups','populate_channels'},methods=True)
        obj=types.SimpleNamespace(ready=False,_lifecycle=threading.RLock())
        for name,args in (('onClick',(405,)),('onAction',(object(),)),('onFocus',(1101,)),('dispatch_click',(405,)),('update_details',()),('populate_groups',()),('populate_channels',())):
            with self.subTest(callback=name):methods[name](obj,*args)

    def test_closing_settings_action_has_no_post_close_details(self):
        def retire():obj.ready=False
        obj=types.SimpleNamespace(ready=True,settings=retire,update_details=Mock(side_effect=AssertionError('retired GUI')))
        load({'dispatch_click'},methods=True)['dispatch_click'](obj,405)
        obj.update_details.assert_not_called()

    def test_refresh_does_not_access_retired_or_detached_home(self):
        class Monitor:pass
        refresh_cls=load({'HomeRefresh'},{'xbmc':types.SimpleNamespace(Monitor=Monitor),
            'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000,getCurrentWindowDialogId=lambda:9999)})['HomeRefresh']
        obj=types.SimpleNamespace(ready=False,_lifecycle=threading.RLock(),populate_groups=Mock(),populate_channels=Mock(),
            generation='123',window_id=13000,view='home',dashboard_focus=1101,_home_action_depth=0,getFocusId=Mock(return_value=405))
        refresh=refresh_cls(obj);refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
        obj.populate_groups.assert_not_called();obj.populate_channels.assert_not_called()
        obj.ready=True;refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
        obj.populate_groups.assert_called_once();obj.populate_channels.assert_called_once()
        refresh.ui_pending_controls=('123',99,0);refresh.ui_active_controls=('123',0,1)
        refresh.detach();self.assertIsNone(refresh.window)
        self.assertIsNone(refresh.ui_pending_controls);self.assertIsNone(refresh.ui_active_controls)
        refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
        self.assertEqual(obj.populate_groups.call_count,1)

    def test_main_releases_old_window_before_font_reload_and_recreates(self):
        events=[];live=[]
        class Window:
            def __init__(self,*args,**kwargs):
                self.number=len([e for e in events if e[0]=='create']);self.pending_font='SofaLarge' if not self.number else None
                self.settings_position=7;self.ready=True;self._lifecycle=threading.RLock()
                events.append(('create',kwargs['resume_state']));live.append(self.number)
            def doModal(self):events.append(('modal',self.number))
            def __del__(self):live.remove(self.number);events.append(('destroy',self.number))
        class Refresh:
            def __init__(self,window):self.window=window
            def detach(self):self.window=None
        def native(method,params):
            self.assertEqual(live,[],'Font reload must not retain the old Home WindowXML')
            events.append(('font',params['value']));return True
        namespace={'Television':Window,'HomeRefresh':Refresh,'ROOT':ROOT,'rpc':native,
            'xbmc':types.SimpleNamespace(sleep=lambda ms:None),'xbmcgui':types.SimpleNamespace(Dialog=Mock())}
        load({'show_television'},namespace)['show_television'](types.SimpleNamespace(clearProperty=lambda key:None,getProperty=lambda key:''))
        self.assertEqual(events,[('create',None),('modal',0),('destroy',0),('font','SofaLarge'),('create',{'settings_position':7}),('modal',1),('destroy',1)])


if __name__=='__main__':unittest.main()
