"""Causal Home receipts follow owned Python and actual native lifetimes."""
import ast
import types
import unittest
try:
    from . import test_resident_ui_rc2 as resident
except ImportError:
    import test_resident_ui_rc2 as resident
from resources.lib.ui_window import ControlCache,home_action


class HomeCompletionTests(unittest.TestCase):
    def setUp(self):
        self.runtime=resident.ResidentModalTests();self.runtime.setUp()
        self.window=self.runtime.window;self.monitor=self.runtime.monitor;self.registry=self.runtime.registry
        self.properties=self.runtime.properties
    def send_home(self):return self.runtime.send(self.runtime.request('home'))
    def stamp(self):return self.properties.get('sofatv.ui.home_complete')
    def native_init(self):
        runtime=self.runtime;window=self.window;runtime.origin=13000;runtime.dialog=9999
        window.resume_state=None;window.apply_preferences=lambda:None;window.populate_groups=lambda:None;window.populate_channels=lambda:None
        window.clearControlCache=types.MethodType(ControlCache.clearControlCache,window)
        window.setFocusId=lambda value:setattr(window,'_focus',value)
        cls=next(n for n in resident.TREE.body if getattr(n,'name',None)=='Television')
        init=next(n for n in cls.body if getattr(n,'name',None)=='onInit')
        scope=dict(runtime.namespace)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[init],type_ignores=[])),'<actual native Home init>','exec'),scope)
        scope['onInit'](window)
    def test_visible_home_during_full_outer_action_cannot_complete_or_reopen_another_menu(self):
        events=[];runtime=self.runtime
        @home_action
        def callback(window):
            child=types.SimpleNamespace(window_id=13001,close=lambda:events.append('closed'))
            token=self.registry.enter(child);runtime.origin=13001
            self.assertTrue(self.send_home());self.assertIsNone(self.stamp())
            runtime.origin=13000;self.registry.leave(token)
            self.assertFalse(self.registry.stack);self.assertFalse(self.monitor.ui_busy)
            self.assertIsNone(self.stamp(),'Native Home and an empty registry do not end the outer action.')
            events.append('outer-unwound')
        callback(self.window)
        self.assertEqual(events,['closed','outer-unwound']);self.assertEqual(self.stamp(),'12345|99999999999')
        self.assertEqual(self.window._home_action_depth,0);self.assertEqual(runtime.activations,[])
    def test_already_foreground_home_has_no_redundant_activation_and_receipt_is_last(self):
        events=[];home=self.window.home;setter=home.setProperty
        home.setProperty=lambda key,value:(events.append(('property',key)),setter(key,value))
        self.window.dispatch_click=lambda ident:(events.append(('focus',1101)),setattr(self.window,'_focus',1101))
        self.assertTrue(self.send_home())
        self.assertEqual(self.runtime.activations,[])
        self.assertEqual(events[-1],('property','sofatv.ui.home_complete'));self.assertIsNone(self.window._home_request)
    def test_actual_root_click_and_action_callbacks_hold_the_barrier_through_their_tails(self):
        cls=next(n for n in resident.TREE.body if getattr(n,'name',None)=='Television')
        for name in ('onClick','onAction'):
            with self.subTest(callback=name):
                self.setUp();events=[]
                def modal(*args):
                    self.assertEqual(self.window._home_action_depth,1)
                    token=self.registry.enter(types.SimpleNamespace(window_id=13001,close=lambda:None));self.runtime.origin=13001
                    self.assertTrue(self.send_home());self.runtime.origin=13000;self.registry.leave(token)
                    self.assertIsNone(self.stamp());events.append('modal-unwound')
                self.window.activate_click=modal;self.window.selected=lambda:{'id':'1'};self.window.selected_row=lambda:{}
                self.window.update_details=lambda:(self.assertIsNone(self.stamp()),events.append('details-tail'))
                node=next(n for n in cls.body if getattr(n,'name',None)==name)
                scope=dict(self.runtime.namespace,home_action=home_action,show_programme=modal)
                exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<actual root callback>','exec'),scope)
                scope[name](self.window,419 if name=='onClick' else types.SimpleNamespace(getId=lambda:11))
                self.assertEqual(events,['modal-unwound']+(['details-tail'] if name=='onAction' else [])+['details-tail'])
                self.assertIsNotNone(self.stamp());self.assertEqual(self.window._home_action_depth,0)
    def test_fullscreen_activation_never_acknowledges_before_real_native_init_and_focus(self):
        self.runtime.origin=12005;self.window._focus=0
        self.assertTrue(self.send_home());self.assertEqual(self.runtime.activations,['ActivateWindow(13000)'])
        self.assertIsNone(self.stamp());self.assertNotIn('sofatv.ui.ready',self.properties)
        self.assertTrue(self.window._home_native_pending)
        self.native_init()
        self.assertEqual(self.window._focus,1101);self.assertEqual(self.stamp(),'12345|99999999999')
        self.assertEqual(self.properties['sofatv.ui.ready'],'true');self.assertFalse(self.window._home_native_pending)
    def test_native_init_error_cannot_publish_completion(self):
        self.runtime.origin=12005;self.assertTrue(self.send_home())
        # Use the production init with a native control failure, not a success stub.
        cls=next(n for n in resident.TREE.body if getattr(n,'name',None)=='Television')
        init=next(n for n in cls.body if getattr(n,'name',None)=='onInit')
        scope=dict(self.runtime.namespace);exec(compile(ast.fix_missing_locations(ast.Module(body=[init],type_ignores=[])),'<failed native Home init>','exec'),scope)
        self.window.clearControlCache=lambda:(_ for _ in ()).throw(RuntimeError('native controls unavailable'))
        with self.assertRaisesRegex(RuntimeError,'native controls'):scope['onInit'](self.window)
        self.assertIsNone(self.stamp());self.assertIsNone(self.window._home_request);self.assertFalse(self.window.ready)
    def test_newer_home_supersedes_pending_receipt_without_adding_another_frame(self):
        self.window._enter_home_action();self.assertTrue(self.send_home());first=self.window._home_request
        self.runtime.now+=100;self.assertTrue(self.send_home());latest=self.window._home_request
        self.assertGreater(latest[1],first[1]);self.assertIsNone(self.stamp())
        self.window._leave_home_action();self.assertEqual(self.stamp(),'12345|'+str(latest[1]))
        self.assertFalse(self.runtime.send(self.runtime.request('home',sent=first[1])))
    def test_home_priority_survives_prior_modal_cleanup_floor_without_relaxing_other_gates(self):
        self.monitor.ui_closed_ns=self.runtime.now;sent=self.runtime.now-100
        self.assertTrue(self.runtime.send(self.runtime.request('home',sent=sent)))
        self.assertEqual(self.stamp(),'12345|'+str(sent))
        self.runtime.now+=100;self.runtime.dialog=10103
        self.assertFalse(self.send_home());self.assertEqual(self.stamp(),'12345|'+str(sent))
        self.assertFalse(self.runtime.send(self.runtime.request('home',sent=self.runtime.now+1)))
        self.assertFalse(self.runtime.send(self.runtime.request('home',sent=self.runtime.now-5_000_000_001)))
    def test_expiry_and_clock_regression_cancel_pending_instead_of_stamping(self):
        for delta in (5_000_000_001,-100):
            with self.subTest(delta=delta):
                self.setUp();self.window._enter_home_action();self.assertTrue(self.send_home());self.runtime.now+=delta
                self.window._leave_home_action();self.assertIsNone(self.stamp());self.assertIsNone(self.window._home_request)
                self.assertIsNone(self.registry.pending);self.assertEqual(self.properties['sofatv.ui.ready'],'true')
    def test_owner_replacement_preserves_its_stamp_while_old_pending_is_cancelled(self):
        self.window._enter_home_action();self.assertTrue(self.send_home())
        self.properties.update({'sofatv.ui.generation':'98765','sofatv.ui.home_complete':'98765|200','sofatv.ui.ready':'true'})
        self.window._leave_home_action()
        self.assertEqual(self.stamp(),'98765|200');self.assertIsNone(self.window._home_request)
    def test_error_unwinds_depth_and_cancels_home_without_a_success_receipt(self):
        @home_action
        def callback(window):
            self.assertTrue(self.send_home());raise ValueError('outer action failed')
        with self.assertRaisesRegex(ValueError,'outer action failed'):callback(self.window)
        self.assertEqual(self.window._home_action_depth,0);self.assertIsNone(self.stamp());self.assertIsNone(self.registry.pending)
    def test_reentrant_focus_cannot_acknowledge_mid_rebuild_or_erase_the_final_receipt(self):
        def focus(ident):
            self.window._focus=1101;self.assertFalse(self.window._complete_home())
            self.assertIsNone(self.stamp());self.window.view='home'  # More model work follows the native focus callback.
        self.window.dispatch_click=focus
        self.assertTrue(self.send_home());self.assertEqual(self.stamp(),'12345|99999999999')
        self.assertFalse(self.window._complete_home());self.assertEqual(self.stamp(),'12345|99999999999')
    def test_foreign_dialog_appearing_during_unwind_is_preserved_without_completion(self):
        self.window._enter_home_action();self.assertTrue(self.send_home());self.runtime.dialog=10103
        self.window._leave_home_action();self.assertIsNone(self.stamp());self.assertEqual(self.runtime.activations,[])
        self.assertEqual(self.runtime.dialog,10103);self.assertIsNone(self.window._home_request)
    def test_open_ui_home_return_completes_but_actual_modal_error_does_not(self):
        from resources.lib.ui_window import HomeReturn
        for failure in (HomeReturn,ValueError):
            with self.subTest(failure=failure.__name__):
                self.setUp()
                def modal(store):
                    self.runtime.now+=100;self.assertTrue(self.send_home());raise failure('modal return')
                self.runtime.namespace['show_guide']=modal
                if failure is HomeReturn:self.assertTrue(self.runtime.send(self.runtime.request('guide')))
                else:
                    with self.assertRaises(ValueError):self.runtime.send(self.runtime.request('guide'))
                self.assertEqual(self.stamp() is not None,failure is HomeReturn)
                self.assertFalse(self.monitor.ui_busy);self.assertIsNone(self.registry.pending)
    def test_model_or_activation_failure_clears_pending_and_restores_live_readiness(self):
        for origin in (13000,12005):
            with self.subTest(origin=origin):
                self.setUp();self.runtime.origin=origin
                def fail(*args):raise RuntimeError('native Home return failed')
                if origin==13000:self.window.dispatch_click=fail
                else:self.runtime.namespace['xbmc'].executebuiltin=fail
                with self.assertRaisesRegex(RuntimeError,'Home return'):self.send_home()
                self.assertIsNone(self.stamp());self.assertIsNone(self.window._home_request)
                self.assertEqual(self.properties['sofatv.ui.ready'],'true')
    def test_action_barrier_has_a_fixed_depth_limit(self):
        for _ in range(16):self.window._enter_home_action()
        with self.assertRaisesRegex(RuntimeError,'nested'):self.window._enter_home_action()
        self.assertEqual(self.window._home_action_depth,16)
        for _ in range(16):self.window._leave_home_action()
        self.assertEqual(self.window._home_action_depth,0)


if __name__=='__main__':unittest.main()
