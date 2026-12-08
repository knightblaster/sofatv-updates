"""Footer navigation must return to content visible in the current section."""
from pathlib import Path
import ast,sys,threading,types,unittest,xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_window import home_action

def action_method():
 tree=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())
 cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
 node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='onAction')
 namespace={'home_action':home_action};exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production footer navigation>','exec'),namespace)
 return namespace['onAction']

class FooterFocusTests(unittest.TestCase):
 def test_live_up_falls_back_when_the_xml_home_rail_is_hidden(self):
  action=action_method()
  for section in ('live','search'):
   for footer in (415,416,417,418,421):
    with self.subTest(section=section,footer=footer):
     # Kodi cannot apply the XML target1102 in Live, so focus stays on the
     # footer before Python receives the Up callback.
     obj=types.SimpleNamespace(ready=True,_lifecycle=threading.RLock(),view=section,dashboard_focus=1103,populating=False,getFocusId=lambda:footer)
     obj.setFocusId=lambda ident:setattr(obj,'selected_focus',ident)
     action(obj,types.SimpleNamespace(getId=lambda:3))
     self.assertEqual(obj.selected_focus,100)
 def test_down_from_home_rail_stays_on_footer_after_kodi_applies_xml(self):
  root=ET.parse(ROOT/'addons/script.sofatv/resources/skins/Default/1080i/SofaTV.xml')
  for rail in (1102,1103):
   target=int(root.find('.//control[@id="'+str(rail)+'"]').findtext('ondown'))
   self.assertEqual(target,415)
   obj=types.SimpleNamespace(ready=True,_lifecycle=threading.RLock(),view='home',dashboard_focus=rail,populating=False,focus=target,update_details=lambda:None)
   obj.getFocusId=lambda:obj.focus;obj.setFocusId=lambda ident:setattr(obj,'focus',ident)
   action_method()(obj,types.SimpleNamespace(getId=lambda:4))
   self.assertEqual(obj.focus,415,'Python must not bounce a successful XML footer entry back to the rail')
 def test_home_footer_down_and_up_respect_the_already_applied_xml_target(self):
  root=ET.parse(ROOT/'addons/script.sofatv/resources/skins/Default/1080i/SofaTV.xml')
  for footer in (415,416,417,418,421):
   for direction,key in ((3,'onup'),(4,'ondown')):
    target=int(root.find('.//control[@id="'+str(footer)+'"]').findtext(key))
    self.assertEqual(target,1102)
    obj=types.SimpleNamespace(ready=True,_lifecycle=threading.RLock(),view='home',dashboard_focus=1103,populating=False,focus=target,update_details=lambda:None)
    obj.getFocusId=lambda:obj.focus;obj.setFocusId=lambda ident:setattr(obj,'focus',ident)
    action_method()(obj,types.SimpleNamespace(getId=lambda:direction))
    self.assertEqual(obj.focus,1102)
 def test_unavailable_previous_home_rail_has_visible_fallback(self):
  obj=types.SimpleNamespace(ready=True,_lifecycle=threading.RLock(),view='home',dashboard_focus=9999,populating=False,getFocusId=lambda:421)
  obj.setFocusId=lambda ident:setattr(obj,'selected_focus',ident)
  action_method()(obj,types.SimpleNamespace(getId=lambda:3))
  self.assertEqual(obj.selected_focus,1102)
 def test_xml_footer_fallback_never_targets_hidden_live_content_on_home(self):
  root=ET.parse(ROOT/'addons/script.sofatv/resources/skins/Default/1080i/SofaTV.xml')
  for ident in (415,416,417,418,421):
   node=root.find('.//control[@id="'+str(ident)+'"]')
   self.assertEqual(node.findtext('onup'),'1102');self.assertEqual(node.findtext('ondown'),'1102')

class HomeEntryFocusTests(unittest.TestCase):
 def test_explicit_home_focus_matches_setup_visibility_even_with_cached_rows(self):
  tree=ast.parse((ROOT/'addons/script.sofatv/resources/lib/television.py').read_text())
  cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
  methods=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in ('home_focus','dispatch_click')]
  xml=ET.parse(ROOT/'addons/script.sofatv/resources/skins/Default/1080i/SofaTV.xml').getroot()
  conditions={}
  def visit(node,parents):
   visible=node.findtext('visible');path=parents+([visible] if visible else [])
   if node.tag=='control' and node.get('id'):conditions[int(node.get('id'))]=path
   for child in node:
    if child.tag in ('control','controls'):visit(child,path)
  visit(xml,[])
  cases=((True,12,'192.0.2.1',1101),(True,0,'192.0.2.1',405),(False,0,'192.0.2.1',406),
         (False,0,'0.0.0.0',411),(False,12,'192.0.2.1',406),(False,12,'127.0.0.1',411),(False,12,'::1',411))
  for configured,count,address,wanted in cases:
   with self.subTest(configured=configured,count=count,address=address):
    namespace={'home_action':home_action,'xbmc':types.SimpleNamespace(getIPAddress=lambda:address)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=methods,type_ignores=[])),'<production explicit Home focus>','exec'),namespace)
    obj=types.SimpleNamespace(ready=True,view='search',store=types.SimpleNamespace(config=lambda:configured,count=lambda:count),
       populate_groups=lambda:None,populate_channels=lambda:None,update_details=lambda:None)
    obj.setFocusId=lambda ident:setattr(obj,'focus',ident)
    obj.home_focus=types.MethodType(namespace['home_focus'],obj)
    namespace['dispatch_click'](obj,412)
    self.assertEqual(obj.focus,wanted);self.assertEqual(obj.view,'home')
    for condition in conditions[wanted]:
     if 'sofatv.setup' in condition:
      self.assertEqual(condition.startswith('!'),configured,'The chosen control must be visible in the actual setup/main XML group')
     elif 'sofatv.section' in condition:
      self.assertEqual(condition,'String.IsEqual(Window.Property(sofatv.section),home)')

if __name__=='__main__':unittest.main()
