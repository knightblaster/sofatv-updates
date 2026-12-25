"""Actual resident Controls routing regressions without native Kodi windows."""
import sys
import types
import unittest
import weakref

try:
    from . import test_resident_ui_rc2 as resident
except ImportError:
    import test_resident_ui_rc2 as resident


class ClosingControls:
    def __init__(self):self.window_id=13001;self.ready=True;self._closing=False
    def close(self):self._closing=True;self.ready=False


class ControlsIntentTests(unittest.TestCase):
    request=resident.ResidentModalTests.request
    send=resident.ResidentModalTests.send
    def setUp(self):
        resident.ResidentModalTests.setUp(self)
        self.namespace['PlaybackControls']=ClosingControls
        self.properties['sofatv.running']='true'

    def run_tail(self,callback,after=None):
        self.origin=12005;self.dialog=9999
        events=[];opens=[]
        def action(store):
            opens.append(len(opens)+1);events.append('open'+str(len(opens)))
            self.assertTrue(self.monitor.ui_busy)
            self.assertFalse(self.registry.stack,'A new action cannot overlap the prior owned frame')
            if len(opens)>1:return None
            child=ClosingControls();token=self.registry.enter(child);self.now+=100
            child.close();child.native_closed_ns=self.now;events.append('closed')
            try:
                callback(child,token,events)
                if after:after(child,token,events)
            finally:
                self.registry.leave(token);events.append('old-return')
            self.now+=100;return child.native_closed_ns
        self.namespace['show_controls']=action
        accepted=self.send(self.request())
        return accepted,opens,events

    def fresh(self):self.now+=10;return self.request(sent=self.now)

    def test_post_close_busy_intent_opens_once_only_after_old_frame_cleanup(self):
        envelope=[]
        def callback(child,token,events):
            envelope.append(self.fresh());self.assertTrue(self.send(envelope[0]))
            self.assertEqual(events,['open1','closed'])
            self.assertEqual(self.monitor.ui_pending_controls,(self.window.generation,self.now,self.registry.home_epoch))
            self.assertTrue(all(type(v) in (str,int) for v in self.monitor.ui_pending_controls))
        accepted,opens,events=self.run_tail(callback)
        self.assertTrue(accepted);self.assertEqual(opens,[1,2]);self.assertLess(events.index('old-return'),events.index('open2'))
        self.assertIsNone(self.monitor.ui_pending_controls);self.assertIsNone(self.monitor.ui_active_controls)
        self.assertFalse(self.send(envelope[0]),'An accepted envelope cannot be replayed after the loop drains')

    def test_later_distinct_closing_presses_coalesce_and_duplicate_is_rejected(self):
        def callback(child,token,events):
            first=self.fresh();self.assertTrue(self.send(first));self.assertFalse(self.send(first))
            second=self.fresh();self.assertTrue(self.send(second));self.assertEqual(self.monitor.ui_pending_controls[1],self.now)
        self.assertEqual(self.run_tail(callback)[1],[1,2])

    def test_active_or_preclose_controls_request_is_consumed_without_retention(self):
        for kind in ('active','preclose'):
            with self.subTest(kind=kind):
                self.setUp()
                def callback(child,token,events):
                    data=self.request(sent=child.native_closed_ns-1)
                    if kind=='active':child.ready=True;child._closing=False;data=self.fresh()
                    self.assertFalse(self.send(data));self.assertIsNone(self.monitor.ui_pending_controls)
                self.assertEqual(self.run_tail(callback)[1],[1])

    def test_retention_requires_exact_top_identified_controls_native_gone_and_valid_marker(self):
        cases=('unidentified','other-class','not-top','native-home','foreign-dialog','bool-marker','future-marker','old-marker','wrong-active-epoch','wrong-active-generation')
        for kind in cases:
            with self.subTest(kind=kind):
                self.setUp()
                def callback(child,token,events):
                    extra=None;original_marker=child.native_closed_ns
                    if kind=='unidentified':self.registry.identified.discard(token)
                    elif kind=='other-class':self.registry.stack[-1]=(token,types.SimpleNamespace(**vars(child)))
                    elif kind=='not-top':extra=self.registry.enter(ClosingControls())
                    elif kind=='native-home':self.origin=13000
                    elif kind=='foreign-dialog':self.dialog=10103
                    elif kind=='bool-marker':child.native_closed_ns=True
                    elif kind=='future-marker':child.native_closed_ns=self.now+1000
                    elif kind=='old-marker':child.native_closed_ns=self.monitor.ui_active_controls[2]-1
                    elif kind=='wrong-active-epoch':self.monitor.ui_active_controls=(self.window.generation,self.registry.home_epoch+1,self.now-100)
                    elif kind=='wrong-active-generation':self.monitor.ui_active_controls=('98765',self.registry.home_epoch,self.now-100)
                    self.assertFalse(self.send(self.fresh()));self.assertIsNone(self.monitor.ui_pending_controls)
                    if extra:self.registry.leave(extra)
                    child.native_closed_ns=original_marker
                self.assertEqual(self.run_tail(callback)[1],[1])

    def test_original_ttl_expires_during_cleanup_without_new_delivery_timestamp(self):
        def callback(child,token,events):self.assertTrue(self.send(self.fresh()))
        def after(child,token,events):self.now+=5_000_000_001
        self.assertEqual(self.run_tail(callback,after)[1],[1]);self.assertIsNone(self.monitor.ui_pending_controls)

    def test_scope_owner_foreign_and_home_barriers_drop_retained_intent(self):
        for kind in ('epoch','generation','retired','closing','initializing','returning-home','owner-publication','ready-publication','foreign-dialog','foreign-window','home-action','home-request','detached','pending-home','opening-home'):
            with self.subTest(kind=kind):
                self.setUp()
                def callback(child,token,events):self.assertTrue(self.send(self.fresh()))
                def after(child,token,events):
                    if kind=='epoch':self.registry.home_epoch+=1
                    elif kind=='generation':self.window.generation='98765'
                    elif kind=='retired':self.window.ready=False
                    elif kind=='closing':self.window._closing=True
                    elif kind=='initializing':self.window._initializing=True
                    elif kind=='returning-home':self.window.returning_home=True
                    elif kind=='owner-publication':self.properties['sofatv.ui.generation']='98765'
                    elif kind=='ready-publication':self.properties.pop('sofatv.ui.ready')
                    elif kind=='foreign-dialog':self.dialog=10103
                    elif kind=='foreign-window':self.origin=13002
                    elif kind=='home-action':self.window._home_action_depth=1
                    elif kind=='home-request':self.window._home_request=(self.window.generation,self.now)
                    elif kind=='detached':self.monitor.detach()
                    elif kind=='pending-home':self.registry.pending=('12345',lambda:None,lambda:False)
                    elif kind=='opening-home':self.registry.opening_home={'token':object(),'owner':'12345'}
                self.assertEqual(self.run_tail(callback,after)[1],[1]);self.assertIsNone(self.monitor.ui_pending_controls)

    def test_accepted_home_cancels_retained_controls_before_any_close_drain(self):
        def callback(child,token,events):
            self.assertTrue(self.send(self.fresh()));self.now+=10
            self.assertTrue(self.send(self.request('home')));self.assertIsNone(self.monitor.ui_pending_controls)
        self.assertEqual(self.run_tail(callback)[1],[1])

    def test_newer_noncontrols_intent_supersedes_retained_controls(self):
        for kind in ('guide','recordings'):
            with self.subTest(kind=kind):
                self.setUp()
                def callback(child,token,events):
                    self.assertTrue(self.send(self.fresh()));self.now+=10
                    self.assertFalse(self.send(self.request(kind)));self.assertIsNone(self.monitor.ui_pending_controls)
                self.assertEqual(self.run_tail(callback)[1],[1])

    def test_action_failure_clears_retained_scalar_and_releases_busy(self):
        def callback(child,token,events):
            self.assertTrue(self.send(self.fresh()));raise ValueError('synthetic old-action failure')
        with self.assertRaisesRegex(ValueError,'synthetic old-action failure'):self.run_tail(callback)
        self.assertIsNone(self.monitor.ui_pending_controls);self.assertIsNone(self.monitor.ui_active_controls);self.assertFalse(self.monitor.ui_busy)

    def test_iterative_closing_intents_keep_one_frame_and_no_dialog_references(self):
        self.origin=12005;self.dialog=9999
        calls=[];depths=set();references=[]
        def action(store):
            frame=sys._getframe();depth=0
            while frame is not None:depth+=1;frame=frame.f_back
            depths.add(depth);calls.append(1);child=ClosingControls();references.append(weakref.ref(child));token=self.registry.enter(child)
            self.now+=100;child.close();child.native_closed_ns=self.now
            if len(calls)<1000:self.assertTrue(self.send(self.fresh()))
            self.registry.leave(token);self.now+=100;return child.native_closed_ns
        self.namespace['show_controls']=action;self.assertTrue(self.send(self.request()))
        self.assertEqual(len(calls),1000);self.assertEqual(len(depths),1);self.assertTrue(all(ref() is None for ref in references))
        self.assertIsNone(self.monitor.ui_pending_controls);self.assertFalse(self.registry.stack)


if __name__=='__main__':unittest.main()
