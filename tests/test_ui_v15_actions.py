"""Execute UI controller bodies with a small local GUI boundary.

These are action/cancellation regressions, not a substitute for native journeys.
"""
import ast
from pathlib import Path
import sys,time,types,unittest
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.ui_models import ActionGate,nearest_cell,GRID_ROWS,GRID_CELLS,GRID_SPAN
from resources.lib.recording import RecordingError
from resources.lib.ui_window import ControlCache,home_action
SOURCE=Path(__file__).resolve().parents[1]/'addons/script.sofatv/resources/lib/ui_screens.py'

def body(name,scope):
 scope.setdefault('ControlCache',ControlCache)
 scope.setdefault('home_action',home_action)
 scope.setdefault('time',time)
 tree=ast.parse(SOURCE.read_text());node=next(n for n in tree.body if getattr(n,'name',None)==name)
 module=ast.Module(body=[node],type_ignores=[]);exec(compile(ast.fix_missing_locations(module),str(SOURCE),'exec'),scope)
 return scope[name]

class ProgrammeActionTests(unittest.TestCase):
 def setup_function(self,name):
  timers=Mock();rules=Mock();rules.list.return_value=[]
  store=Mock();store.config.return_value={'server':'https://example.test'}
  library=Mock();library.capacity.return_value={'available':True,'usable_bytes':10**12,'pending_estimated_bytes':0}
  experience=Mock();experience.prefs.return_value={'bitrate_mbps':10}
  scope={'choose_padding':lambda:(120,900),'Timers':Mock(return_value=timers),'Library':Mock(return_value=library),
         'Experience':Mock(return_value=experience),'Rules':Mock(return_value=rules),'RecordingError':RecordingError,
         'confirm':Mock(return_value=False),'select':Mock(side_effect=[0,0]),'notify':Mock(),'error':Mock(),
         'stamp':lambda value:str(value),'clean_text':str}
  return body(name,scope),scope,store,timers,rules
 def test_cancel_final_schedule_review_creates_no_timer(self):
  function,scope,store,timers,rules=self.setup_function('schedule_programme')
  self.assertFalse(function(store,{'id':'1','name':'Channel'},{'title':'Sports event','start':100,'stop':400}))
  timers.schedule.assert_not_called();store.command.assert_not_called()
 def test_cancel_rule_scope_or_final_review_creates_no_rule(self):
  for selections in ([0,-1],[0,0]):
   function,scope,store,timers,rules=self.setup_function('add_rule');scope['select'].side_effect=selections
   self.assertFalse(function(store,{'id':'1','name':'Channel'},{'title':'Series'}))
   rules.add.assert_not_called();store.command.assert_not_called()
 def test_identical_rule_is_reused_without_creating_another(self):
  function,scope,store,timers,rules=self.setup_function('add_rule')
  rules.list.return_value=[{'kind':'series','title':'Series','channel_id':'1','keyword':'','new_only':False,'before':120,'after':900}]
  self.assertTrue(function(store,{'id':'1','name':'Channel'},{'title':'Series'}))
  rules.add.assert_not_called();store.command.assert_not_called()
 def test_onclick_repeat_is_debounced_and_reentrant_action_is_ignored(self):
  cls=body('ProgrammeDetails',{'xbmcgui':types.SimpleNamespace(WindowXMLDialog=object),'ActionGate':ActionGate})
  window=object.__new__(cls);window.gate=ActionGate();window.ready=True;calls=[]
  window.dispatch_click=lambda ident:(calls.append(ident),window.onClick(ident))
  window.onClick(511);window.onClick(511)
  self.assertEqual(calls,[511]);self.assertFalse(window.gate.busy)
 def test_dispatch_exception_does_not_leave_window_busy_forever(self):
  cls=body('ProgrammeDetails',{'xbmcgui':types.SimpleNamespace(WindowXMLDialog=object),'ActionGate':ActionGate})
  window=object.__new__(cls);window.gate=ActionGate();window.ready=True;window.dispatch_click=Mock(side_effect=ValueError('synthetic'))
  with self.assertRaises(ValueError):window.onClick(511)
  self.assertFalse(window.gate.busy)

class PlaybackLifetimeTests(unittest.TestCase):
 def window(self,choice=-1):
  events=[];home=Mock()
  home.clearProperty.side_effect=lambda key:events.append(('clear',key))
  class DialogBase:
   def close(inner):
    if inner.ready:raise AssertionError('Native window closed before callbacks retired')
    events.append(('native-close',))
  scope={'xbmcgui':types.SimpleNamespace(WindowXMLDialog=DialogBase,Window=lambda ident:home),
         'xbmc':types.SimpleNamespace(executebuiltin=lambda value:events.append(('builtin',value))),
         'select':Mock(return_value=choice)}
  cls=body('PlaybackControls',scope);window=object.__new__(cls);window.ready=True
  window.store=Mock();window.store.command.side_effect=lambda *args:events.append(('command',)+args)
  window.getControl=Mock(side_effect=AssertionError('Closed controls must never be accessed'))
  return window,events
 def test_more_stop_retires_before_command_and_never_populates_closed_window(self):
  window,events=self.window(choice=5);window.populate=Mock()
  window.dispatch_click(213)
  self.assertFalse(window.ready);window.populate.assert_not_called();window.getControl.assert_not_called()
  self.assertLess(events.index(('native-close',)),events.index(('command','stop')))
  self.assertLess(events.index(('clear','sofatv.playback-overlay')),events.index(('native-close',)))
 def test_more_cancel_repopulates_still_open_controls_without_stopping_player(self):
  window,events=self.window(choice=-1);window.populate=Mock();window.dispatch_click(213)
  self.assertTrue(window.ready);window.populate.assert_called_once();window.store.command.assert_not_called()
  self.assertEqual(events,[])
 def test_close_is_idempotent_and_populate_after_close_touches_no_controls(self):
  window,events=self.window();window.close();window.close();window.populate()
  self.assertEqual(events.count(('native-close',)),1);window.getControl.assert_not_called()
 def test_close_timestamp_is_after_native_teardown_and_not_rewritten(self):
  window,events=self.window()
  def stamp():
   self.assertEqual(events[-1],('native-close',));return 123_456
  with patch('time.monotonic_ns',side_effect=stamp):window.close()
  self.assertEqual(window.native_closed_ns,123_456)
  with patch('time.monotonic_ns',side_effect=AssertionError('Idempotent close rewrote the native boundary')):window.close()
  self.assertEqual(window.native_closed_ns,123_456)
 def test_transport_and_previous_channel_commands_follow_dialog_close(self):
  for ident,command in ((201,('timeshift-pause',)),(202,('go-live',)),(209,('timeshift-seek','-10')),(210,('timeshift-seek','10'))):
   window,events=self.window();window.dispatch_click(ident)
   self.assertLess(events.index(('native-close',)),events.index(('command',)+command))
  window,events=self.window(choice=3);window.dispatch_click(213)
  self.assertLess(events.index(('native-close',)),events.index(('command','previous-channel')))

class LibraryLifetimeTests(unittest.TestCase):
 def window(self,choice=-1):
  import json
  events=[]
  class WindowBase:
   def close(inner):
    if inner.ready:raise AssertionError('Callbacks must retire before native teardown')
    events.append(('native-close',))
  scope={'xbmcgui':types.SimpleNamespace(WindowXML=WindowBase),'json':json,'ACTIVE':('scheduled','recording','interrupted','cancelling'),
         'select':Mock(return_value=choice),'recording_badge':lambda row:'On USB',
         'recording_progress':lambda row:{'label':'Not watched'}}
  cls=body('RecordingLibrary',scope);window=object.__new__(cls);window.ready=True;window.view='recorded';window._populating=False
  row={'id':'a'*32,'title':'Test recording','state':'complete','available':True,'event_start':100}
  window.selected=lambda:row;window.store=Mock();window.store.command.side_effect=lambda *args:events.append(('command',)+args)
  window.getControl=Mock(side_effect=AssertionError('No GUI access after close'))
  return window,events
 def test_more_resume_closes_before_play_and_does_not_repopulate(self):
  window,events=self.window(choice=0);window.populate=Mock();window.dispatch_click(600)
  self.assertFalse(window.ready);window.populate.assert_not_called();window.getControl.assert_not_called()
  self.assertEqual(events[0],('native-close',));self.assertEqual(events[1][0:2],('command','play-recording'))
 def test_more_cancel_keeps_library_open_and_refreshes(self):
  window,events=self.window(choice=-1);window.populate=Mock();window.dispatch_click(600)
  self.assertTrue(window.ready);window.populate.assert_called_once();window.store.command.assert_not_called();self.assertEqual(events,[])
 def test_close_is_idempotent_and_late_refresh_is_ignored(self):
  window,events=self.window();window.close();window.close();window.populate()
  self.assertEqual(events,[('native-close',)]);window.getControl.assert_not_called()

class UpdateActionTests(unittest.TestCase):
 def test_install_without_a_staged_update_opens_recovery_message_and_queues_nothing(self):
  path=SOURCE.with_name('recording_ui.py');tree=ast.parse(path.read_text())
  node=next(n for n in tree.body if getattr(n,'name',None)=='show_updates')
  policy=Mock();policy.maintenance.return_value=None;policy.auto_install_enabled.return_value=False
  version=Mock();version.getAddonInfo.return_value='1.4.91'
  scope={'UpdatePolicy':Mock(return_value=policy),'xbmcaddon':types.SimpleNamespace(Addon=lambda:version),
         'select':Mock(return_value=1),'confirm':Mock(),'message':Mock()}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(path),'exec'),scope)
  window=Mock();window.store.meta.return_value='Ready';updates=Mock();updates.staged.return_value=None
  updates.repo.return_value='example/repository';updates.channel.return_value='stable'
  scope['show_updates'](window,updates)
  window.store.command.assert_not_called();scope['confirm'].assert_not_called();scope['message'].assert_called_once()

class GuideAnchorTests(unittest.TestCase):
 def window(self):
  scope={'xbmcgui':types.SimpleNamespace(WindowXML=object),'GRID_ROWS':GRID_ROWS,'GRID_CELLS':GRID_CELLS,
         'GRID_SPAN':GRID_SPAN,'nearest_cell':nearest_cell,'ActionGate':ActionGate}
  cls=body('GuideWindow',scope);window=object.__new__(cls);window.ready=True
  window.rows=[{'channel':{'name':'One','num':1},'cells':[{'start':0,'stop':120},{'start':120,'stop':1000}]},
               {'channel':{'name':'Two','num':2},'cells':[{'start':0,'stop':1000}]},
               {'channel':{'name':'Three','num':3},'cells':[{'start':0,'stop':150},{'start':150,'stop':1000}]}]
  window.focused_row=0;window.focused_cell=0;window.anchor=100;window.offset=0;window.more=False
  window.getFocusId=lambda:1000+window.focused_row*GRID_CELLS+window.focused_cell
  window.focus_cell=Mock();window.details=Mock();window.setFocusId=Mock();window.populate=Mock();window.getControl=lambda ident:Mock()
  return window
 def test_vertical_moves_preserve_time_across_long_and_short_programmes(self):
  window=self.window();down=types.SimpleNamespace(getId=lambda:4);up=types.SimpleNamespace(getId=lambda:3)
  window.onAction(down);self.assertEqual(window.focused_row,1);self.assertEqual(window.anchor,100)
  window.onAction(down);self.assertEqual(window.focused_row,2);self.assertEqual(window.focused_cell,0);self.assertEqual(window.anchor,100)
  window.onAction(up);window.onAction(up);self.assertEqual(window.focused_cell,0);self.assertEqual(window.anchor,100)
 def test_focus_notification_does_not_move_time_anchor_to_programme_midpoint(self):
  window=self.window();window.focused_row=1;window.focused_cell=0;window.onFocus(1020)
  self.assertEqual(window.anchor,100)
 def test_horizontal_move_updates_anchor_to_new_selected_programme(self):
  window=self.window();window.onAction(types.SimpleNamespace(getId=lambda:2))
  self.assertEqual(window.focused_cell,1);self.assertEqual(window.anchor,560)
 def test_top_edge_has_a_reachable_footer_without_a_page_key(self):
  window=self.window();window.onAction(types.SimpleNamespace(getId=lambda:3))
  window.setFocusId.assert_called_once_with(3001)

if __name__=='__main__':unittest.main()
