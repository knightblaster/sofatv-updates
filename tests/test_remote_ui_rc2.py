"""Actual UI wire passes through the service to Home without service modals."""
import ast
import json
import importlib.util
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'addons/script.sofatv'
sys.path.insert(0,str(APP))
from resources.lib import shortcuts
from resources.lib.ui_window import ModalRegistry,HomeReturn
import test_remote_rc2 as remote_fixture


class RemoteUIRouteTests(unittest.TestCase):
    def setUp(self):
        self.props={'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.ui.generation':'12345','sofatv.window':'13000'}
        self.now=100_000_000_000;self.seconds=10.;self.sent=[];self.modals=[];self.notifications=[]
        self.origin=12005;self.dialog=9999;self.registry=ModalRegistry()
        self.home=types.SimpleNamespace(getProperty=lambda key:self.props.get(key,''),clearProperty=lambda key:self.props.pop(key,None),setProperty=lambda key,value:self.props.__setitem__(key,value))
        self.service=remote_fixture.remote_type(self.notifications)(object(),self.home)
        self.native=types.ModuleType('xbmc');self.native.getInfoLabel=lambda key:self.props.get(key[len('Window(10000).Property('):-1],'')
        self.native.executebuiltin=self.sent.append
        window=types.SimpleNamespace(ready=True,generation='12345',window_id=13000,store=object(),_lifecycle=threading.RLock())
        window.home=self.home
        window.dispatch_click=lambda ident:None
        self.window=window
        namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}),executebuiltin=self.sent.append),
            'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:self.origin,getCurrentWindowDialogId=lambda:self.dialog),
            'time':types.SimpleNamespace(monotonic_ns=lambda:self.now),'json':json,'UI_COMMANDS':shortcuts.UI_COMMANDS,
            'REMOTE_UI_COMMANDS':shortcuts.REMOTE_UI_COMMANDS,'MODALS':self.registry,'HomeReturn':HomeReturn}
        for name in ('controls','guide','library'):namespace['show_'+name]=lambda store,n=name:self.modals.append((n,store))
        tree=ast.parse((APP/'resources/lib/television.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production HomeRefresh>','exec'),namespace)
        window._closing=False;window._initializing=False;window._home_action_depth=0;window._home_native_pending=False;window.view='home'
        window.home_focus=lambda:1101;window.getFocusId=lambda:1101
        window.update_details=lambda:None
        window._selectionScope=lambda:(window.generation,window.window_id,self.registry.home_epoch,window.ready,window._closing,getattr(window,'returning_home',False),window.view)
        cls=next(n for n in tree.body if getattr(n,'name',None)=='Television')
        helpers=[n for n in cls.body if getattr(n,'name',None) in ('_enter_home_action','_leave_home_action','_home_request_valid','_cancel_home_completion','_complete_home')]
        exec(compile(ast.fix_missing_locations(ast.Module(body=helpers,type_ignores=[])),'<actual completion>','exec'),namespace)
        for helper in helpers:setattr(window,helper.name,types.MethodType(namespace[helper.name],window))
        self.owner=namespace['HomeRefresh'](window)

    def service_request(self,command):
        # This is the exact single-member JSON third parameter used by keymaps.
        raw='{"command":"'+command+'"}'
        self.assertEqual(json.loads(raw),{'command':command})
        with patch.dict(sys.modules,{'xbmc':self.native}),patch('time.monotonic_ns',return_value=self.now-1):
            return self.service.onNotification('SofaTV','Other.SofaTV.RemoteUI',raw)

    def test_ui_wire_service_publisher_and_home_consumer_open_all_three_modals(self):
        for command,wanted in (('controls','controls'),('guide','guide'),('recordings','library')):
            with self.subTest(command=command):
                self.now+=1_000;self.assertTrue(self.service_request(command))
                # The service only publishes; it must not show or wait for a modal.
                self.assertEqual(len(self.modals),len(self.sent)-1)
                wire=self.sent[-1]
                self.assertTrue(wire.startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'));self.assertTrue(wire.endswith(')'))
                raw=wire.split(',',2)[2][:-1]
                self.assertEqual(json.loads(raw),{'request':command+'|12345|'+str(self.now-1)})
                self.assertTrue(self.owner.onNotification('SofaTV','Other.SofaTV.OpenUI',raw))
                self.assertEqual(self.modals[-1],(wanted,self.window.store))
        self.assertEqual(self.notifications,[])

    def test_delivered_seed_keymap_wires_reach_service_and_resident_home(self):
        tree=ast.parse((ROOT/'tools/prepare_seed.py').read_text())
        wires={}
        for node in ast.walk(tree):
            if isinstance(node,ast.Constant) and isinstance(node.value,str) and node.value.startswith('NotifyAll(SofaTV,SofaTV.RemoteUI,'):
                raw=node.value.split(',',2)[2][:-1]
                payload=json.loads(raw);self.assertEqual(set(payload),{'command'})
                self.assertIn(payload['command'],shortcuts.REMOTE_UI_COMMANDS)
                wires[payload['command']]=raw
        self.assertTrue({'controls','guide','home'}<=set(wires),'The primary delivered keys must use service notifications')
        for command in ('controls','guide','home'):
            with self.subTest(command=command):
                self.now+=1_000
                with patch.dict(sys.modules,{'xbmc':self.native}),patch('time.monotonic_ns',return_value=self.now-1):
                    self.assertTrue(self.service.onNotification('SofaTV','Other.SofaTV.RemoteUI',wires[command]))
                forwarded=self.sent[-1].split(',',2)[2][:-1]
                self.assertTrue(self.owner.onNotification('SofaTV','Other.SofaTV.OpenUI',forwarded))
                if command=='home':self.assertEqual(self.sent[-1],'ActivateWindow(13000)')
                else:
                    self.assertEqual(self.modals[-1],(command,self.window.store))

    def test_home_ready_activation_requires_known_native_id_and_generation(self):
        self.assertTrue(self.service_request('home'))
        self.assertTrue(self.sent[-1].startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'))
        self.assertTrue(self.owner.onNotification('SofaTV','Other.SofaTV.OpenUI',self.sent[-1].split(',',2)[2][:-1]))
        self.assertEqual(self.sent[-1],'ActivateWindow(13000)');accepted=list(self.sent)
        self.props['sofatv.ui.ready']='true'  # Publisher validation after a native initialization completes.
        for key,value in (('sofatv.ui.ready',''),('sofatv.window','0'),('sofatv.window','13000)PlayMedia(injected)'),
                          ('sofatv.ui.generation',''),('sofatv.ui.generation','123|injected')):
            with self.subTest(key=key,value=value):
                previous=self.props[key];self.props[key]=value
                self.assertTrue(self.service_request('home'));self.props[key]=previous
                self.assertEqual(self.sent,accepted)
        self.assertEqual(self.modals,[])

    def test_legacy_zero_argument_home_wire_retires_owned_guide_before_activation(self):
        closed=[];token=self.registry.enter(types.SimpleNamespace(window_id=13001,close=lambda:closed.append(True)))
        self.origin=13001
        spec=importlib.util.spec_from_file_location('legacy_home_entry',APP/'default.py')
        entry=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'xbmc':self.native}),patch('time.monotonic_ns',return_value=self.now-1):
            spec.loader.exec_module(entry);entry.main(['default.py'])
        wire=self.sent[-1];self.assertTrue(wire.startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'))
        self.assertTrue(self.owner.onNotification('SofaTV','Other.SofaTV.OpenUI',wire.split(',',2)[2][:-1]))
        self.assertEqual(closed,[True]);self.assertEqual(len(self.sent),1,'Legacy Home must not activate over an owned doModal frame')
        self.origin=13000;self.registry.leave(token)
        self.assertEqual(len(self.sent),1,'Foreground Home must not be asynchronously reactivated');self.assertEqual(self.props['sofatv.ui.ready'],'true')
        self.assertEqual(self.props['sofatv.ui.home_complete'],'12345|'+str(self.now-1))

    def test_font_retirement_drops_all_ui_commands_without_recovery_invoker(self):
        self.props['sofatv.ui.ready']='';self.props['sofatv.window']='';self.props['sofatv.ui.generation']=''
        for command in shortcuts.REMOTE_UI_COMMANDS:self.assertTrue(self.service_request(command))
        self.assertEqual(self.sent,[]);self.assertEqual(self.modals,[])

    def test_absent_home_starts_one_fallback_until_deadline_then_later_press_works(self):
        self.props.clear()
        with patch.dict(self.service.onNotification.__globals__,{'time':types.SimpleNamespace(monotonic=lambda:self.seconds)}):
            self.assertTrue(self.service_request('guide'))
            for command in ('home','controls','guide'):self.assertTrue(self.service_request(command))
            self.assertEqual(self.sent,['RunScript(script.sofatv,guide)'])
            self.seconds+=2.01
            self.assertTrue(self.service_request('home'))
        self.assertEqual(self.sent,['RunScript(script.sofatv,guide)','RunScript(script.sofatv)'])

    def test_home_starting_resets_recovery_gate_but_never_opens_a_modal_in_service(self):
        self.props.clear()
        with patch.dict(self.service.onNotification.__globals__,{'time':types.SimpleNamespace(monotonic=lambda:self.seconds)}):
            self.assertTrue(self.service_request('home'))
            self.props['sofatv.running']='true'
            self.assertTrue(self.service_request('controls'));self.assertEqual(self.service.ui_recovery_until,0)
        self.assertEqual(self.sent,['RunScript(script.sofatv)']);self.assertEqual(self.modals,[])

    def test_invalid_ui_payload_and_wrong_command_family_are_rejected(self):
        for raw in ('home','[]','null','{"command":[]}','{"command":"stop"}','{"command":"home","extra":1}',
                    '{"command":"home),System.Exec(injected)"}'):
            with self.subTest(raw=raw):
                self.assertFalse(self.service.onNotification('SofaTV','Other.SofaTV.RemoteUI',raw))
        self.assertFalse(self.service.onNotification('SofaTV','Other.SofaTV.Remote','{"command":"home"}'))
        self.assertEqual(self.sent,[]);self.assertEqual(self.modals,[])
        self.service.detach()
        self.assertFalse(self.service_request('home'));self.assertEqual(self.sent,[])




class HomeInitializationTests(unittest.TestCase):
    def test_native_refresh_during_oninit_is_deferred_until_controls_are_populated(self):
        from test_ui_action_safety import method
        events=[];props={};holder={}
        window=types.SimpleNamespace(_lifecycle=threading.RLock(),resume_state=None,returning_home=False,generation='123',ready=False)
        window.home=types.SimpleNamespace(clearProperty=lambda key:props.pop(key,None),setProperty=lambda key,value:props.__setitem__(key,value))
        window.clearControlCache=lambda:events.append('controls')
        window.apply_preferences=lambda:events.append('preferences')
        window.populate_groups=lambda:events.append('groups')
        def populate():
            events.append('channels')
            if events.count('channels')==1:
                self.assertFalse(holder['monitor'].onNotification('SofaTV','Other.SofaTV.Refresh',''))
                self.assertEqual(events,['controls','preferences','groups','channels'])
                self.assertTrue(window._pending_refresh)
                self.assertNotIn('sofatv.ui.ready',props)
                self.assertEqual(props['sofatv.ui.initializing'],'123')
        window.populate_channels=populate;window.home_focus=lambda:1101;window.setFocusId=lambda ident:events.append(('focus',ident))
        window._guide_return_focus=types.MethodType(method('_guide_return_focus'),window)
        namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}))}
        tree=ast.parse((APP/'resources/lib/television.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<HomeRefresh>','exec'),namespace)
        holder['monitor']=namespace['HomeRefresh'](window)
        method('onInit',{'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000)})(window)
        self.assertEqual(events,['controls','preferences','groups','channels','groups','channels',('focus',1101)])
        self.assertEqual(props['sofatv.ui.ready'],'true');self.assertFalse(window._initializing);self.assertNotIn('sofatv.ui.initializing',props)
    def test_native_initialization_error_retires_callbacks_and_keeps_ready_unpublished(self):
        from test_ui_action_safety import method
        props={};window=types.SimpleNamespace(_lifecycle=threading.RLock(),resume_state=None,generation='123',ready=False)
        window.home=types.SimpleNamespace(clearProperty=lambda key:props.pop(key,None),setProperty=lambda key,value:props.__setitem__(key,value))
        window.clearControlCache=lambda:None;window.apply_preferences=lambda:None;window._cancel_home_completion=lambda:props.pop('sofatv.ui.home_complete',None)
        def fail():raise RuntimeError('Synthetic native population failure')
        window.populate_groups=fail
        with self.assertRaises(RuntimeError):method('onInit',{'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000)})(window)
        self.assertFalse(window.ready);self.assertFalse(window._initializing);self.assertNotIn('sofatv.ui.ready',props);self.assertNotIn('sofatv.ui.initializing',props)

if __name__=='__main__':unittest.main()
