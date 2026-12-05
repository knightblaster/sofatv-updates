"""Footer navigation must return to content visible in the current section."""
from pathlib import Path
import ast,threading,types,unittest,xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]

def action_method():
 tree=ast.parse((ROOT/'addons/script.sofatv/default.py').read_text())
 cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Television')
 node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='onAction')
 namespace={};exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'<production footer navigation>','exec'),namespace)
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

if __name__=='__main__':unittest.main()
