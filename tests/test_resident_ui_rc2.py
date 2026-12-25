"""Exercise actual resident routing without creating proxy native windows."""
import ast
import json
from pathlib import Path
import threading
import types
import unittest
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.shortcuts import publish_ui
from resources.lib.ui_window import ControlCache,ModalRegistry,HomeReturn
TREE=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())


class ResidentModalTests(unittest.TestCase):
    def setUp(self):
        self.now=100_000_000_000;self.origin=13000;self.dialog=9999;self.calls=[]
        self.window=types.SimpleNamespace(ready=True,generation='12345',window_id=13000,store=object(),_lifecycle=threading.RLock(),
            _closing=False,_initializing=False,_home_action_depth=0,_home_native_pending=False,_home_request=None,returning_home=False,view='home',_focus=1101)
        self.properties={'sofatv.ui.ready':'true','sofatv.ui.generation':'12345','sofatv.window':'13000'};self.activations=[]
        self.window.home=types.SimpleNamespace(getProperty=lambda k:self.properties.get(k,''),clearProperty=lambda k:self.properties.pop(k,None),setProperty=lambda k,v:self.properties.__setitem__(k,v))
        self.window.dispatch_click=lambda ident:(setattr(self.window,'view','home'),setattr(self.window,'_focus',1101))
        self.window.home_focus=lambda:1101;self.window.getFocusId=lambda:self.window._focus
        self.registry=ModalRegistry()
        self.window.update_details=lambda:None
        self.window._selectionScope=lambda:(self.window.generation,self.window.window_id,self.registry.home_epoch,
            self.window.ready,self.window._closing,self.window.returning_home,self.window.view)
        self.namespace={'xbmc':types.SimpleNamespace(Monitor=type('Monitor',(),{}),executebuiltin=self.activations.append),
            'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:self.origin,getCurrentWindowDialogId=lambda:self.dialog),
            'time':types.SimpleNamespace(monotonic_ns=lambda:self.now),'json':json,'UI_COMMANDS':frozenset(('controls','guide','recordings')),
            'REMOTE_UI_COMMANDS':frozenset(('controls','guide','recordings','home')),'MODALS':self.registry,'HomeReturn':HomeReturn}
        for name in ('controls','guide','library'):
            self.namespace['show_'+name]=lambda store,n=name:self.calls.append((n,store))
        node=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='HomeRefresh')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production HomeRefresh>','exec'),self.namespace)
        methods=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television').body
        helpers=[n for n in methods if isinstance(n,ast.FunctionDef) and n.name in ('_enter_home_action','_leave_home_action','_home_request_valid','_cancel_home_completion','_complete_home','_guide_return_focus')]
        exec(compile(ast.fix_missing_locations(ast.Module(body=helpers,type_ignores=[])),'<production Home completion>','exec'),self.namespace)
        for helper in helpers:setattr(self.window,helper.name,types.MethodType(self.namespace[helper.name],self.window))
        self.monitor=self.namespace['HomeRefresh'](self.window)

    def request(self,command='controls',sent=None,generation=None):
        return json.dumps({'request':command+'|'+(self.window.generation if generation is None else generation)+'|'+str(self.now-1 if sent is None else sent)})

    def send(self,data):return self.monitor.onNotification('SofaTV','Other.SofaTV.OpenUI',data)

    def test_each_modal_uses_existing_store_and_preserves_native_origin(self):
        for origin in (13000,12005):
            for command,wanted in (('controls','controls'),('guide','guide'),('recordings','library')):
                with self.subTest(origin=origin,command=command):
                    self.origin=origin;self.now+=1_000
                    self.assertTrue(self.send(self.request(command)))
                    self.assertEqual(self.calls[-1],(wanted,self.window.store))
                    self.assertEqual(self.origin,origin,'Do not force fullscreen callers back to Home')

    def test_actual_ui_publisher_wire_reaches_resident_consumer(self):
        props={'sofatv.running':'true','sofatv.ui.ready':'true','sofatv.ui.generation':self.window.generation,'sofatv.window':'13000'}
        native=types.ModuleType('xbmc');native.getInfoLabel=lambda key:props.get(key[len('Window(10000).Property('):-1],'')
        wire=[];native.executebuiltin=wire.append
        with patch.dict(sys.modules,{'xbmc':native}):
            for command,wanted in (('controls','controls'),('guide','guide'),('recordings','library')):
                with self.subTest(command=command):
                    self.now+=1_000
                    with patch('time.monotonic_ns',return_value=self.now-1):self.assertTrue(publish_ui(command))
                    builtin=wire.pop();self.assertTrue(builtin.startswith('NotifyAll(SofaTV,SofaTV.OpenUI,'));self.assertTrue(builtin.endswith(')'))
                    raw=builtin.split(',',2)[2][:-1]
                    self.assertEqual(json.loads(raw),{'request':command+'|'+self.window.generation+'|'+str(self.now-1)})
                    self.assertNotIn(',',raw)
                    self.assertTrue(self.send(raw));self.assertEqual(self.calls[-1],(wanted,self.window.store))

    def test_competing_window_or_dialog_prevents_nested_modals(self):
        for origin,dialog in ((13001,9999),(10000,9999),(13000,13001),(12005,10101)):
            with self.subTest(origin=origin,dialog=dialog):
                self.now+=1_000;self.origin=origin;self.dialog=dialog
                self.assertFalse(self.send(self.request()))
        self.assertEqual(self.calls,[])

    def test_busy_is_set_before_modal_and_reentrant_requests_are_consumed(self):
        def modal(store):
            self.assertTrue(self.monitor.ui_busy)
            self.now+=10
            self.assertFalse(self.send(self.request('guide')))
            self.calls.append(('controls',store))
            self.now+=2_500_000_000
        self.namespace['show_controls']=modal
        self.assertTrue(self.send(self.request()))
        self.assertEqual(self.calls,[('controls',self.window.store)])
        self.assertFalse(self.monitor.ui_busy)
        self.assertEqual(self.monitor.ui_closed_ns,self.now)
        # A key issued during the old modal must not reopen it after Back.
        self.assertFalse(self.send(self.request(sent=self.now-10)))

    def test_fresh_post_native_close_request_survives_later_cleanup_timestamp(self):
        self.origin=12005;boundary={}
        def modal(store):
            self.calls.append(('controls',store));self.now+=100_000_000
            boundary['closed']=self.now;boundary['fresh_sent']=self.now+250_000_000
            self.now+=750_000_000
            return boundary['closed']
        self.namespace['show_controls']=modal
        self.assertTrue(self.send(self.request()))
        self.assertEqual(self.monitor.ui_closed_ns,boundary['closed'])
        self.assertLess(boundary['fresh_sent'],self.now,'Reproduce delivery after cleanup of a key born inside its tail.')
        self.namespace['show_controls']=lambda store:self.calls.append(('controls',store))
        request=self.request(sent=boundary['fresh_sent'])
        self.assertTrue(self.send(request));self.assertEqual(len(self.calls),2)
        self.assertFalse(self.send(request),'The same legacy counterpart must still be rejected.')

    def test_keys_born_during_active_controls_do_not_replay_after_native_close(self):
        self.origin=12005;boundary={}
        def modal(store):
            self.calls.append(('controls',store));self.now+=100_000_000
            boundary['active']=self.request()
            self.assertFalse(self.send(boundary['active']))
            self.now+=100_000_000;closed=self.now
            self.now+=750_000_000;return closed
        self.namespace['show_controls']=modal
        self.assertTrue(self.send(self.request()))
        self.assertFalse(self.send(boundary['active']));self.assertEqual(len(self.calls),1)

    def test_invalid_close_markers_and_other_modal_results_keep_cleanup_floor(self):
        for kind in ('missing','bool','float','negative','old','future','other-modal'):
            with self.subTest(marker=kind):
                self.now+=1_000;opened=self.now;self.monitor=self.namespace['HomeRefresh'](self.window)
                def modal(store):
                    self.now=opened+1_000
                    return {'missing':None,'bool':True,'float':float(opened+100),'negative':-1,
                            'old':opened-1,'future':self.now+1,'other-modal':opened+100}[kind]
                command='guide' if kind=='other-modal' else 'controls'
                self.namespace['show_guide' if kind=='other-modal' else 'show_controls']=modal
                self.assertTrue(self.send(self.request(command)))
                self.assertEqual(self.monitor.ui_closed_ns,self.now)

    def test_home_owner_change_and_retirement_keep_cleanup_floor(self):
        for kind in ('home','generation','retired','closing','initializing','returning-home'):
            with self.subTest(reason=kind):
                self.now+=1_000;self.window.ready=True;self.window.generation='12345'
                for key in ('_closing','_initializing','returning_home'):setattr(self.window,key,False)
                self.monitor=self.namespace['HomeRefresh'](self.window)
                def modal(store):
                    self.now+=100;closed=self.now;self.now+=750_000_000
                    if kind=='home':self.registry.home_epoch+=1
                    elif kind=='generation':self.window.generation='98765'
                    elif kind=='retired':self.window.ready=False
                    else:setattr(self.window,{'closing':'_closing','initializing':'_initializing','returning-home':'returning_home'}[kind],True)
                    return closed
                self.namespace['show_controls']=modal
                self.assertTrue(self.send(self.request()))
                self.assertEqual(self.monitor.ui_closed_ns,self.now)
                self.assertFalse(self.monitor.ui_busy)

    def test_native_close_floor_does_not_relax_ttl_or_foreign_dialog_guard(self):
        self.origin=12005
        def modal(store):
            self.calls.append(('controls',store));self.now+=100;closed=self.now
            self.now+=750_000_000;return closed
        self.namespace['show_controls']=modal;self.assertTrue(self.send(self.request()))
        self.now+=6_000_000_000
        self.assertFalse(self.send(self.request(sent=self.monitor.ui_closed_ns+1)))
        self.dialog=10103;fresh=self.request()
        self.assertFalse(self.send(fresh));self.assertEqual(len(self.calls),1)
        self.dialog=9999
        self.assertFalse(self.send(fresh),'A request refused above a foreign keyboard must not replay later.')

    def test_duplicate_delayed_counterpart_is_ignored_and_later_press_works(self):
        data=self.request();self.assertTrue(self.send(data));self.assertFalse(self.send(data))
        self.now+=3_000_000_000
        self.assertFalse(self.send(data))
        self.assertTrue(self.send(self.request()))
        self.assertEqual(len(self.calls),2)

    def test_invalid_stale_future_and_old_generation_requests_do_nothing(self):
        bad=(None,[],b'controls|12345|1','controls','controls|12345|1|extra','[]','{"request":[]}','{"request":"controls|12345|1","extra":1}',
             self.request('stop'),self.request(generation='old'),self.request(sent=self.now+1),self.request(sent=self.now-5_000_000_001),
             *(json.dumps({'request':value}) for value in ('controls|12345|NaN','controls|12345|١٢٣','controls|12345|'+('1'*21),'controls|'+('x'*100)+'|1')))
        for data in bad:
            with self.subTest(data=data):self.assertFalse(self.send(data))
        self.assertFalse(self.monitor.onNotification('SofaTV','Other.SofaTV.OpenUI.extra',self.request()))
        self.assertEqual(self.calls,[])

    def test_retired_detached_and_replaced_home_ignore_requests(self):
        data=self.request();self.window.ready=False
        self.assertFalse(self.send(data));self.window.ready=True;self.window.generation='new-generation'
        self.assertFalse(self.send(data));self.monitor.window=None
        self.assertFalse(self.send(self.request()));self.assertEqual(self.calls,[])

    def test_modal_exception_releases_busy_gate_for_a_later_request(self):
        def fail(store):
            self.now+=100;raise ValueError('synthetic failure')
        self.namespace['show_controls']=fail
        with self.assertRaisesRegex(ValueError,'synthetic'):self.send(self.request())
        self.assertFalse(self.monitor.ui_busy);self.assertEqual(self.monitor.ui_closed_ns,self.now)
        self.now+=100
        self.assertTrue(self.send(self.request('guide')))
        self.assertEqual(self.calls,[('guide',self.window.store)])

    def test_home_closes_owned_guide_then_waits_for_modal_frame_and_busy_finally(self):
        events=[]
        def guide(store):
            child=types.SimpleNamespace(window_id=13001,close=lambda:events.append('closed-guide'))
            token=self.registry.enter(child);self.origin=13001
            self.now+=100
            self.assertTrue(self.send(self.request('home')))
            self.assertEqual(events,['closed-guide']);self.assertTrue(self.monitor.ui_busy)
            self.assertNotIn('sofatv.ui.ready',self.properties);self.assertEqual(self.activations,[])
            self.origin=13000;self.registry.leave(token)
            self.assertEqual(self.activations,[],'Home must wait for outer open_ui finally to clear busy')
        self.namespace['show_guide']=guide
        self.assertTrue(self.send(self.request('guide')))
        self.assertFalse(self.monitor.ui_busy);self.assertFalse(self.registry.stack);self.assertIsNone(self.registry.pending)
        self.assertEqual(self.activations,[]);self.assertEqual(self.properties['sofatv.ui.ready'],'true')
        self.now+=1_000
        self.assertTrue(self.send(self.request('controls')),'A new Controls key must work after Home return')
        self.assertEqual(self.calls,[('controls',self.window.store)])

    def test_home_closes_home_click_nested_children_top_down_and_cancels_confirmation(self):
        events=[];confirmation={'result':1}
        def close(label):
            self.assertNotIn('sofatv.ui.ready',self.properties);events.append(label)
        guide=types.SimpleNamespace(window_id=13001,close=lambda:close('guide'))
        details=types.SimpleNamespace(window_id=13002,close=lambda:close('details'))
        def cancel():confirmation['result']=-1;close('confirmation')
        choice=types.SimpleNamespace(window_id=13003,cancel_for_home=cancel)
        tokens=[self.registry.enter(child) for child in (guide,details,choice)]
        self.origin=13001;self.dialog=13003
        self.assertFalse(self.monitor.ui_busy,'Home click children need registry ownership even outside open_ui')
        self.assertTrue(self.send(self.request('home')))
        self.assertEqual(events,['confirmation','details','guide']);self.assertEqual(confirmation['result'],-1)
        self.assertEqual(self.activations,[])
        self.origin=13000;self.dialog=9999
        for token in reversed(tokens):self.registry.leave(token)
        self.assertEqual(self.activations,[]);self.assertFalse(self.registry.stack)

    def test_home_refuses_foreign_keyboard_and_retirement_cancels_pending_return(self):
        closed=[];token=self.registry.enter(types.SimpleNamespace(window_id=13001,close=lambda:closed.append(True)))
        self.origin=13001;self.dialog=10103
        self.assertFalse(self.send(self.request('home')));self.assertEqual(closed,[])
        self.assertEqual(self.properties['sofatv.ui.ready'],'true')
        self.now+=10;self.dialog=9999
        self.assertTrue(self.send(self.request('home')))
        self.registry.cancel(self.window.generation);self.window.ready=False;self.monitor.window=None
        self.registry.leave(token)
        self.assertEqual(self.activations,[]);self.assertIsNone(self.registry.pending)

    def test_home_init_publishes_native_id_and_generation_after_initialisation(self):
        properties={};focus=[]
        obj=types.SimpleNamespace(_lifecycle=threading.RLock(),ready=False,generation='98765',resume_state=None,
            home=types.SimpleNamespace(setProperty=lambda key,value:properties.__setitem__(key,value),clearProperty=lambda key:properties.pop(key,None)),
            store=types.SimpleNamespace(count=lambda:12,config=lambda:True),apply_preferences=lambda:None,
            populate_groups=lambda:None,populate_channels=lambda:None,setFocusId=focus.append)
        obj.clearControlCache=types.MethodType(ControlCache.clearControlCache,obj)
        cls=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='onInit')
        focus_node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='home_focus')
        ns={'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000),'xbmc':types.SimpleNamespace(getIPAddress=lambda:'192.0.2.1')}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node,focus_node],type_ignores=[])),'<production Home init>','exec'),ns)
        obj.home_focus=types.MethodType(ns['home_focus'],obj)
        return_focus=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='_guide_return_focus')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[return_focus],type_ignores=[])),'<production Guide return>','exec'),ns)
        obj._guide_return_focus=types.MethodType(ns['_guide_return_focus'],obj)
        ns['onInit'](obj)
        self.assertEqual(properties,{'sofatv.window':'13000','sofatv.ui.generation':'98765','sofatv.ui.ready':'true'})
        self.assertEqual(obj.window_id,13000);self.assertEqual(focus,[1101])

    def test_explicit_home_after_font_restore_exits_live_search_and_focuses_visible_rail(self):
        cls=next(n for n in TREE.body if isinstance(n,ast.ClassDef) and n.name=='Television')
        nodes=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in ('onInit','dispatch_click','home_focus','_guide_return_focus')]
        ns={'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000),'xbmc':types.SimpleNamespace(getIPAddress=lambda:'192.0.2.1')}
        exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),'<production Home navigation>','exec'),ns)
        for view in ('live','search'):
            with self.subTest(view=view):
                obj=self.window;focus=[];obj.resume_state={'settings_position':7};obj.settings_position=7
                obj.view=view;obj.group='sport';obj.only_favourites=True;obj.search='match';obj.offset=200
                obj.store=types.SimpleNamespace(count=lambda:12,config=lambda:True)
                obj.clearControlCache=types.MethodType(ControlCache.clearControlCache,obj)
                obj.apply_preferences=lambda:None;obj.populate_groups=lambda:None;obj.populate_channels=lambda:None;obj.update_details=lambda:None;obj.setFocusId=lambda ident:(focus.append(ident),setattr(obj,'_focus',ident))
                obj.dispatch_click=types.MethodType(ns['dispatch_click'],obj)
                obj.home_focus=types.MethodType(ns['home_focus'],obj)
                obj._guide_return_focus=types.MethodType(ns['_guide_return_focus'],obj)
                ns['onInit'](obj)
                self.assertEqual(focus[-1],405,'Initial font recreation still restores Settings')
                self.now+=1_000
                self.assertTrue(self.send(self.request('home')))
                ns['onInit'](obj)  # Kodi may initialise the same Home after activation.
                self.assertEqual((obj.view,obj.group,obj.only_favourites,obj.search,obj.offset),('home',None,False,'',0))
                self.assertEqual(focus[-1],1101);self.assertIsNone(obj.resume_state);self.assertEqual(obj.settings_position,7)


if __name__=='__main__':unittest.main()
