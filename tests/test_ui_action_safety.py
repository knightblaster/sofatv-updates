"""Exercise real UI action methods with a small Kodi boundary adapter.

These checks complement native journeys; they do not claim rendered TV coverage.
"""
from pathlib import Path
import ast,json,sys,tempfile,threading,types,unittest,xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_window import ControlCache,home_action


def method(name,globals=None):
 tree=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())
 node=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
 selected=next(n for n in node.body if isinstance(n,ast.FunctionDef) and n.name==name)
 module=ast.Module(body=[selected],type_ignores=[]);namespace=dict(globals or {});namespace['home_action']=home_action
 exec(compile(ast.fix_missing_locations(module),'<production UI '+name+'>','exec'),namespace)
 return namespace[name]


class UIActionSafetyTests(unittest.TestCase):
 def test_first_run_and_configured_focus_choose_visible_purposeful_controls(self):
  for count,configured,address,wanted in ((8,True,'192.0.2.1',1101),(0,True,'192.0.2.1',405),(0,False,'192.0.2.1',406),(0,False,'0.0.0.0',411),(8,False,'192.0.2.1',406),(8,False,'127.0.0.1',411)):
   with self.subTest(count=count,configured=configured,address=address):
    obj=types.SimpleNamespace(_lifecycle=threading.RLock(),resume_state=None,home=types.SimpleNamespace(setProperty=lambda *args:None,clearProperty=lambda *args:None),store=types.SimpleNamespace(count=lambda:count,config=lambda:configured),
      apply_preferences=lambda:None,populate_groups=lambda:None,populate_channels=lambda:None)
    obj.setFocusId=lambda value:setattr(obj,'focus',value)
    obj.clearControlCache=types.MethodType(ControlCache.clearControlCache,obj)
    obj._guide_return_focus=types.MethodType(method('_guide_return_focus'),obj)
    obj.home_focus=types.MethodType(method('home_focus',{'xbmc':types.SimpleNamespace(getIPAddress=lambda:address)}),obj)
    method('onInit',{'xbmcgui':types.SimpleNamespace(getCurrentWindowId=lambda:13000),'xbmc':types.SimpleNamespace(getIPAddress=lambda:address)})(obj)
    self.assertEqual(obj.focus,wanted)
  for p in (ROOT/'addons/script.sofatv/resources/skins/Default/1080i').glob('SofaTV*.xml'):
   default=ET.parse(p).find('defaultcontrol')
   self.assertNotEqual(default.get('always'),'true','An XML default must not override conditional onInit focus.')
 def test_empty_home_actions_route_to_guide_or_library_without_tuning(self):
  calls=[];namespace={'show_guide':lambda *args:calls.append('guide'),'show_library':lambda *args,**kw:calls.append('library')}
  for action in ('guide','library'):
   obj=types.SimpleNamespace(selected_row=lambda:{'kind':'empty','action':action},store=object(),_show_guide=lambda *args:calls.append('guide'))
   method('activate',namespace)(obj)
  self.assertEqual(calls,['guide','library'])
 def test_double_click_does_not_duplicate_same_action_but_later_click_works(self):
  times=iter((1.0,1.1,1.5));calls=[]
  obj=types.SimpleNamespace(ready=True,_lifecycle=threading.RLock(),last_click=None,selected_row=lambda:{'id':'one'},dispatch_click=lambda ident:calls.append(ident))
  obj.activate_click=types.MethodType(method('activate_click',{'time':types.SimpleNamespace(monotonic=lambda:next(times)),'RecordingError':RuntimeError,'error':lambda x:None}),obj)
  click=method('onClick')
  for _ in range(3):click(obj,403)
  self.assertEqual(calls,[403,403])
 def test_cancelled_stream_format_does_not_write_or_queue_an_account(self):
  calls=[]
  class Keyboard:
   def __init__(self,value,title,hidden):self.title=title
   def doModal(self):pass
   def isConfirmed(self):return True
   def getText(self):return 'synthetic'
  with tempfile.TemporaryDirectory() as d:
   obj=types.SimpleNamespace(store=types.SimpleNamespace(config=lambda:None,directory=Path(d),command=lambda *v:calls.append(v)))
   namespace={'xbmc':types.SimpleNamespace(Keyboard=Keyboard),'choose':lambda *v:-1,
     'validate_config':lambda v:calls.append('validate'),'atomic_json':lambda *v:calls.append('write'),
     'xbmcgui':types.SimpleNamespace(Dialog=lambda:None),'error':lambda v:calls.append('error')}
   method('remote_setup',namespace)(obj)
   self.assertEqual(calls,[]);self.assertFalse((Path(d)/'pending-account.json').exists())
 def test_native_state_reader_never_wraps_closing_custom_window_controls(self):
  tree=ast.parse((ROOT/'tools/qa/bridge_service.py').read_text())
  state=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='state')
  calls={node.func.attr for node in ast.walk(state) if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)}
  self.assertFalse(calls.intersection({'Window','getControl','getFocusId'}))
  literals={node.value for node in ast.walk(state) if isinstance(node,ast.Constant) and isinstance(node.value,str)}
  self.assertIn('System.CurrentControlId',literals)
 def test_ancestor_visibility_is_preserved_for_native_focus_checks(self):
  source=ast.parse((ROOT/'tools/qa/bridge_service.py').read_text())
  node=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='visible_conditions')
  namespace={};exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<native QA visibility>','exec'),namespace)
  root=ET.fromstring('<window><controls><control type="group"><visible>section-is-live</visible><control type="list" id="200"><visible>has-channels</visible></control></control><control type="group"><visible>section-is-home</visible><control type="list" id="1101"/></control></controls></window>')
  result=namespace['visible_conditions'](root)
  self.assertEqual(result[200],['section-is-live','has-channels']);self.assertEqual(result[1101],['section-is-home'])
  values={'section-is-live':False,'section-is-home':True,'has-channels':True}
  self.assertFalse(all(values[v] for v in result[200]));self.assertTrue(all(values[v] for v in result[1101]))


if __name__=='__main__':unittest.main()
