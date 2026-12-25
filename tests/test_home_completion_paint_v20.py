"""Actual-method race guards; no Kodi module, native player or live probe."""
from pathlib import Path
import ast,importlib.util,sys,threading,types,unittest
from unittest.mock import patch
SOURCE=Path(__file__).resolve().parents[1]
HERE=SOURCE/'addons/script.sofatv/resources/lib'
def module(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
base=module('source_selection_fixtures',SOURCE/'tests/test_selection_rpc_v20.py')
m=module('completion_paint_window',HERE/'ui_window.py')

def actual(name,globals_=None):
 path=HERE/'television.py'
 tree=ast.parse(path.read_text());node=next(n for c in tree.body if isinstance(c,ast.ClassDef) and c.name=='Television' for n in c.body if isinstance(n,ast.FunctionDef) and n.name==name)
 env={'MODALS':m.MODALS,'time':types.SimpleNamespace(monotonic_ns=lambda:1000)};env.update(globals_ or {})
 exec(compile(ast.Module(body=[node],type_ignores=[]),'<actual '+name+'>','exec'),env);return env[name]

class Home:
 def __init__(self,events):self.values={'sofatv.ui.generation':'123','sofatv.window':'13000'};self.events=events;self.before_set=None
 def getProperty(self,key):return self.values.get(key,'')
 def clearProperty(self,key):self.values.pop(key,None);self.events.append(('clear',key))
 def setProperty(self,key,value):
  self.events.append(('property',key));self.values[key]=value
  if self.before_set:self.before_set(key)

class Window(m.ControlCache,base.Native):
 def __init__(self):
  self.controls={};self.props={};self.ready=True;self.window_id=13000;self.generation='123';self.view='home';self.dashboard_focus=1101;self.focus=1101
  self.calls=[];self.before_rpc=None;self.response_edit=None;self._lifecycle=threading.RLock();self._closing=False;self._initializing=False;self._home_action_depth=0
  self.returning_home=True;self._home_native_pending=False;self._home_request=('123',900);self.events=[];self.home=Home(self.events)
  self.clearControlCache();self.dashboard={1101:[{'kind':'channel','id':'1','name':'World News'}]};self.setListItems(1101,[base.Item('World News')]);self.selectListItem(1101,0)
 def setProperty(self,key,value):self.props[key]=value
 rpc=base.Window.rpc
 def getFocusId(self):return self.focus
 def home_focus(self):return 1101

def fixture():
 m.MODALS=m.ModalRegistry();w=Window();native=types.SimpleNamespace(window=13000,dialog=9999)
 gui=types.SimpleNamespace(getCurrentWindowId=lambda:native.window,getCurrentWindowDialogId=lambda:native.dialog)
 for name in ('selected_row','update_details','_home_request_valid','_cancel_home_completion','_complete_home','_enter_home_action','_leave_home_action'):
  setattr(w,name,types.MethodType(actual(name,{'xbmcgui':gui}),w))
 return w,native

class CompletionPainting(unittest.TestCase):
 def setUp(self):self.w,self.native=fixture();self.patch=patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=self.w.rpc)});self.patch.start()
 def tearDown(self):self.patch.stop()
 def stamp(self):return self.w.home.values.get('sofatv.ui.home_complete')
 def mutate_during_paint(self,mutate):
  control=self.w.getControl(416);original=control.setEnabled
  def apply(value):
   control.setEnabled=original;mutate();original(value)
  control.setEnabled=apply
 def test_fixed_actual_completion_repaints_matching_favourite_before_receipt_last(self):
  w=self.w;w.update_details();self.assertFalse(w.controls[416].enabled)
  self.assertTrue(w._complete_home());self.assertEqual(w.controls[1204].label,'World News');self.assertTrue(w.controls[416].enabled)
  self.assertTrue(w.controls[417].enabled and w.controls[418].enabled);self.assertEqual(self.stamp(),'123|900')
  self.assertEqual(w.events[-1],('property','sofatv.ui.home_complete'));self.assertIsNone(w._home_completion_paint);self.assertEqual(w._home_action_depth,0)
 def test_actions_stay_strict_while_only_completion_rendering_gets_scalar_grant(self):
  observed=[]
  self.mutate_during_paint(lambda:observed.append((self.w.selected_row(),self.w.returning_home,self.w._home_action_depth)))
  self.assertTrue(self.w._complete_home());self.assertEqual(observed,[(None,True,1)])
  self.assertEqual(self.w.selected_row()['name'],'World News')
 def test_newer_home_during_paint_does_not_acknowledge_old_request(self):
  self.mutate_during_paint(lambda:setattr(self.w,'_home_request',('123',950)))
  self.assertFalse(self.w._complete_home());self.assertIsNone(self.stamp());self.assertEqual(self.w._home_request,('123',950))
  self.assertTrue(self.w._complete_home());self.assertEqual(self.stamp(),'123|950')
 def test_foreign_window_or_dialog_during_paint_does_not_acknowledge(self):
  for key,value in [('window',12005),('dialog',10103)]:
   self.w,self.native=fixture();self.mutate_during_paint(lambda:setattr(self.native,key,value))
   with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=self.w.rpc)}):self.assertFalse(self.w._complete_home())
   self.assertIsNone(self.stamp());self.assertIsNone(self.w._home_completion_paint)
 def test_retirement_generation_or_Home_epoch_during_paint_cannot_ack_old_scope(self):
  for change in ('closing','ready','generation','epoch'):
   self.w,self.native=fixture()
   def mutate():
    if change=='closing':self.w._closing=True
    elif change=='ready':self.w.ready=False
    elif change=='generation':self.w.generation='124';self.w.home.values.update({'sofatv.ui.generation':'124','sofatv.ui.home_complete':'124|777'})
    else:m.MODALS.home_epoch+=1
   self.mutate_during_paint(mutate)
   with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=self.w.rpc)}):self.assertFalse(self.w._complete_home())
   self.assertEqual(self.stamp(),'124|777' if change=='generation' else None);self.assertIsNone(self.w._home_completion_paint)
 def test_reentrant_model_or_dashboard_selection_change_prevents_receipt(self):
  for change in ('model','focus'):
   self.w,self.native=fixture()
   self.mutate_during_paint(lambda:self.w.setListItems(1101,[base.Item('new-model')]) if change=='model' else setattr(self.w,'dashboard_focus',1102))
   with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=self.w.rpc)}):self.assertFalse(self.w._complete_home())
   self.assertIsNone(self.stamp())
 def test_paint_error_clears_temporary_grant_depth_and_receipt(self):
  self.w.update_details=lambda:(_ for _ in ()).throw(RuntimeError('paint failed'))
  with self.assertRaisesRegex(RuntimeError,'paint failed'):self.w._complete_home()
  self.assertIsNone(self.stamp());self.assertIsNone(self.w._home_completion_paint);self.assertEqual(self.w._home_action_depth,0)
 def test_ordinary_pending_home_cannot_use_completion_rendering_cache(self):
  self.w.update_details();self.assertIsNone(self.w.selected_row(paint=True));self.assertIsNone(self.w.selected_row())
  self.assertFalse(self.w.controls[416].enabled)
 def test_mismatched_temporary_grant_never_crosses_retired_or_new_scope(self):
  w=self.w;w._home_action_depth=1;valid=('123',900,0,13000)
  for value in [('123',899,0,13000),('123',900,1,13000),('124',900,0,13000),('123',900,0,13001)]:
   w._home_completion_paint=value;self.assertIsNone(w.selected_row(paint=True))
  w._home_completion_paint=valid;w._closing=True;self.assertIsNone(w.selected_row(paint=True))
 def test_native_focus_or_visibility_context_change_after_ready_publication_prevents_receipt(self):
  self.w.home.before_set=lambda key:setattr(self.native,'dialog',10103) if key=='sofatv.ui.ready' else None
  self.assertFalse(self.w._complete_home());self.assertIsNone(self.stamp())


 def test_final_focus_read_foreign_window_or_dialog_change_never_stamps(self):
  for key,value in [('window',12005),('dialog',10103)]:
   self.w,self.native=fixture();calls=[]
   def focus():
    calls.append(1)
    if len(calls)==2:setattr(self.native,key,value)
    return 1101
   self.w.getFocusId=focus
   with patch.dict(sys.modules,{'xbmc':types.SimpleNamespace(executeJSONRPC=self.w.rpc)}):self.assertFalse(self.w._complete_home())
   self.assertEqual(len(calls),2);self.assertIsNone(self.stamp())
 def test_shared_owner_replacement_during_ready_set_preserves_new_receipt(self):
  def replace(key):
   if key=='sofatv.ui.ready':self.w.home.values.update({'sofatv.ui.generation':'124','sofatv.ui.home_complete':'124|777'})
  self.w.home.before_set=replace
  self.assertFalse(self.w._complete_home());self.assertEqual(self.stamp(),'124|777')


 def test_actual_custom_home_QA_guard_rejects_placeholder_disabled_or_wrong_selected_context(self):
  tree=ast.parse((SOURCE/'tools/qa/v20.py').read_text())
  method=next(n for c in tree.body if isinstance(c,ast.ClassDef) and c.name=='V20Journey' for n in c.body if isinstance(n,ast.FunctionDef) and n.name=='_custom_home_metadata_ready')
  method.decorator_list=[];env={};exec(compile(ast.Module(body=[method],type_ignores=[]),'<actual QA metadata guard>','exec'),env);check=env[method.name]
  controls={'1101':{'visible':True,'enabled':True,'size':2,'selected':0,'selected_label':'World News'},'1204':{'label':'World News'}}
  controls.update({str(ident):{'visible':True,'enabled':True} for ident in (416,417,418)})
  import copy
  state={'screen':'SofaTV.xml','section':'home','dialog_id':9999,'focus':1101,'focus_visible':True,'focus_enabled':True,'controls':controls}
  self.assertTrue(check(state))
  for mode in ('placeholder','disabled','foreign','wrongfocus','wrongselected','noitem'):
   bad=copy.deepcopy(state)
   if mode=='placeholder':bad['controls']['1204']['label']='Choose something to watch'
   elif mode=='disabled':bad['controls']['416']['enabled']=False
   elif mode=='foreign':bad['dialog_id']=10103
   elif mode=='wrongfocus':bad['focus']=419
   elif mode=='wrongselected':bad['controls']['1101']['selected_label']='City Stories'
   else:bad['controls']['1101']['size']=0
   with self.subTest(mode=mode):self.assertFalse(check(bad))


 def test_applied_native_Home_focus_precedes_queued_onFocus_metadata(self):
  w=self.w;w.dashboard_focus=1103;w.dashboard[1103]=[{'kind':'timer','id':'t','title':'Matchday Live'}]
  w.setListItems(1103,[base.Item('Matchday Live')]);w.selectListItem(1103,0)
  self.assertEqual(w.getFocusId(),1101);self.assertTrue(w._complete_home())
  self.assertEqual(w.dashboard_focus,1101);self.assertEqual(w.controls[1204].label,'World News');self.assertTrue(w.controls[416].enabled)

if __name__=='__main__':unittest.main()
