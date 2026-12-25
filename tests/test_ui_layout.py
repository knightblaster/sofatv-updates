"""Check that generated remote navigation remains reachable and in the TV canvas."""
from pathlib import Path
import ast
import types
import unittest
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
XML=ROOT/'addons/script.sofatv/resources/skins/Default/1080i'

class RemoteLayoutTests(unittest.TestCase):
 def test_navigation_targets_exist_and_control_ids_are_unique(self):
  for p in XML.glob('SofaTV*.xml'):
   with self.subTest(screen=p.name):
    tree=ET.parse(p);controls=tree.findall('.//control');ids=[int(c.get('id')) for c in controls if c.get('id')]
    self.assertEqual(len(ids),len(set(ids)))
    self.assertIn(int(tree.findtext('defaultcontrol')),ids)
    for node in tree.findall('.//onleft')+tree.findall('.//onright')+tree.findall('.//onup')+tree.findall('.//ondown'):
     if node.text and node.text.isdecimal():self.assertIn(int(node.text),ids)
 def test_root_level_controls_fit_the_1080p_canvas(self):
  for p in XML.glob('SofaTV*.xml'):
   root=ET.parse(p).getroot()
   for control in root.findall('./controls/control')+root.findall('./controls/control/control'):
    with self.subTest(screen=p.name,control=control.get('id')):
     values={k:control.findtext(k) for k in ('left','top','width','height')}
     if not all(v and v.isdecimal() for v in values.values()):continue
     x,y,w,h=(int(values[k]) for k in ('left','top','width','height'))
     self.assertGreaterEqual(x,0);self.assertGreaterEqual(y,0);self.assertLessEqual(x+w,1920);self.assertLessEqual(y+h,1080)
 def test_lists_show_whole_rows_without_clipped_titles(self):
  for name in ('SofaTV.xml','SofaTVLibrary.xml'):
   root=ET.parse(XML/name).getroot()
   for control in root.findall('.//control[@type="list"]'):
    row=int(control.find('itemlayout').get('height'));height=int(control.findtext('height'))
    self.assertEqual(height%row,0,(name,control.get('id')))
 def test_guide_has_the_documented_bounded_cell_pool(self):
  root=ET.parse(XML/'SofaTVGuide.xml').getroot();ids={int(c.get('id')) for c in root.findall('.//control') if c.get('id')}
  self.assertEqual(len([i for i in ids if 1000<=i<1140]),140)
 def test_large_text_fontset_keeps_tall_headers_and_increases_body(self):
  root=ET.parse(ROOT/'addons/skin.sofatv/xml/Font.xml').getroot()
  sets={f.get('id'):{n.findtext('name'):float(n.findtext('size')) for n in f.findall('font')} for f in root.findall('fontset')}
  self.assertGreater(sets['SofaLarge']['font27'],sets['Default']['font27'])
  self.assertEqual(sets['SofaLarge']['font60'],sets['Default']['font60'])
 def test_long_selected_menu_headings_wrap_and_follow_the_selected_item(self):
  root=ET.parse(XML/'SofaTVMenu.xml').getroot()
  self.assertEqual(root.find('.//control[@id="303"]').get('type'),'textbox')
  tree=ast.parse((ROOT/'addons/script.sofatv/resources/lib/ui_dialogs.py').read_text())
  cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Choices')
  method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='update_details')
  namespace={};exec(compile(ast.Module(body=[method],type_ignores=[]),'<selected menu details>','exec'),namespace)
  class TextBox:
   def setText(self,value):self.text=value
  controls={303:TextBox(),304:TextBox()};selection=[0]
  window=types.SimpleNamespace(ready=True,choices=['Show a new phone pairing code','Check and download software updates'],
   details=['Use a phone on the same home network.','Check for a verified update.'],description='Choose an action.',
   paintPositions=lambda sizes:{900:selection[0]},getControl=lambda ident:controls[ident])
  for position in (0,1):
   selection[0]=position;namespace['update_details'](window)
   self.assertEqual(controls[303].text,window.choices[position])
   self.assertEqual(controls[304].text,window.details[position])
  selection[0]=-1;namespace['update_details'](window)
  self.assertEqual(controls[303].text,'Nothing to choose');self.assertEqual(controls[304].text,window.description)
 def test_menu_guidance_has_separate_wrapped_space_above_the_footer(self):
  root=ET.parse(XML/'SofaTVMenu.xml').getroot()
  controls={ident:root.find('.//control[@id="'+str(ident)+'"]') for ident in (900,303,304,305)}
  def edge(ident,key):return int(controls[ident].findtext(key))
  self.assertLess(edge(900,'left')+edge(900,'width'),edge(303,'left'))
  self.assertLessEqual(edge(303,'top')+edge(303,'height'),edge(304,'top'))
  self.assertLess(edge(304,'top')+edge(304,'height'),edge(305,'top'))
  for ident in (303,304):
   self.assertEqual(controls[ident].get('type'),'textbox')
   self.assertEqual(controls[ident].findtext('autoscroll'),'true')
 def test_notifications_fit_the_header_gap_without_covering_product_headers(self):
  root=ET.parse(ROOT/'addons/skin.sofatv/xml/DialogNotification.xml').getroot()
  group=root.find('./controls/control[@type="group"]');background=group.find('./control[@type="image"]')
  width=int(group.findtext('width'));left=group.findtext('left')
  x=int(left) if left is not None else 1920-int(group.findtext('right','0'))-width
  y=int(group.findtext('top'));height=int(background.findtext('height'));border=int(background.findtext('bordersize','0'))
  toast=(x-border,y-border,x+width+border,y+height+border)
  self.assertGreaterEqual(toast[0],0);self.assertGreaterEqual(toast[1],0)
  self.assertLessEqual(toast[2],1920);self.assertLessEqual(toast[3],1080)
  checked=0
  for p in XML.glob('SofaTV*.xml'):
   for control in ET.parse(p).findall('./controls/control'):
    if control.get('id') not in {'1','2','3','4'}:continue
    a,b,w,h=(int(control.findtext(k)) for k in ('left','top','width','height'))
    overlaps=toast[0]<a+w and a<toast[2] and toast[1]<b+h and b<toast[3]
    self.assertFalse(overlaps,(p.name,control.get('id')));checked+=1
  self.assertGreater(checked,0)
  fonts=ET.parse(ROOT/'addons/skin.sofatv/xml/Font.xml').getroot()
  for control in group.findall('./control'):
   if control.find('font') is None:continue
   sizes=[float(n.findtext('size')) for s in fonts.findall('fontset') for n in s.findall('font') if n.findtext('name')==control.findtext('font')]
   self.assertTrue(sizes);self.assertGreaterEqual(int(control.findtext('height')),max(sizes))

if __name__=='__main__':unittest.main()
