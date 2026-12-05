"""Check that generated remote navigation remains reachable and in the TV canvas."""
from pathlib import Path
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

if __name__=='__main__':unittest.main()
