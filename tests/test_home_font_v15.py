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
        class NativeWindow:
            def close(self):
                self.assert_retired()
                events.append('native-close')
        node=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        close=next(n for n in node.body if isinstance(n,ast.FunctionDef) and n.name=='close')
        cls=ast.ClassDef(name='Television',bases=[ast.Name(id='NativeWindow',ctx=ast.Load())],keywords=[],body=[close],decorator_list=[])
        namespace={'NativeWindow':NativeWindow,'MODALS':MODALS}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),'<production close>','exec'),namespace)
        window=namespace['Television']();window._lifecycle=threading.RLock();window._closing=False;window.ready=True
        window.assert_retired=lambda:self.assertFalse(window.ready)
        window.home=types.SimpleNamespace(clearProperty=lambda key:events.append(key))
        window.close();window.close()
        self.assertEqual(events,['sofatv.window','sofatv.ui.ready','sofatv.ui.generation','native-close'])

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
        refresh_cls=load({'HomeRefresh'},{'xbmc':types.SimpleNamespace(Monitor=Monitor)})['HomeRefresh']
        obj=types.SimpleNamespace(ready=False,_lifecycle=threading.RLock(),populate_groups=Mock(),populate_channels=Mock())
        refresh=refresh_cls(obj);refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
        obj.populate_groups.assert_not_called();obj.populate_channels.assert_not_called()
        obj.ready=True;refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
        obj.populate_groups.assert_called_once();obj.populate_channels.assert_called_once()
        refresh.window=None;refresh.onNotification('SofaTV','Other.SofaTV.Refresh','')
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
        def native(method,params):
            self.assertEqual(live,[],'Font reload must not retain the old Home WindowXML')
            events.append(('font',params['value']));return True
        namespace={'Television':Window,'HomeRefresh':Refresh,'ROOT':ROOT,'rpc':native,
            'xbmc':types.SimpleNamespace(sleep=lambda ms:None),'xbmcgui':types.SimpleNamespace(Dialog=Mock())}
        load({'show_television'},namespace)['show_television'](types.SimpleNamespace(clearProperty=lambda key:None))
        self.assertEqual(events,[('create',None),('modal',0),('destroy',0),('font','SofaLarge'),('create',{'settings_position':7}),('modal',1),('destroy',1)])


if __name__=='__main__':unittest.main()
