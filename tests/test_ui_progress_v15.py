"""Protect thin progress tracks against Kodi's native cap texture scaling.

An 8px-wide texture used for every part of a thin track makes Kodi scale both
caps to the full control width. Plain tracks must use only background + middle
fill; native rendering and screenshots verify the resulting pixels separately.
"""
from pathlib import Path
import ast,json,struct,sys,time,types,unittest,xml.etree.ElementTree as ET
from collections import defaultdict
from unittest.mock import Mock
ROOT=Path(__file__).resolve().parents[1]
SKIN=ROOT/'addons/script.sofatv/resources/skins/Default'
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.ui_models import playback_view,recording_progress,local_art
from resources.lib.ui_window import ControlCache,home_action
SOURCE=ROOT/'addons/script.sofatv/resources/lib/ui_screens.py'

def controller(name,scope):
 scope.setdefault('ControlCache',ControlCache)
 scope.setdefault('home_action',home_action)
 scope.setdefault('local_art',local_art)
 node=next(n for n in ast.parse(SOURCE.read_text()).body if getattr(n,'name',None)==name)
 exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),str(SOURCE),'exec'),scope)
 return scope[name]

class ProgressTrackTests(unittest.TestCase):
 def test_thin_tracks_use_middle_fill_without_stretched_end_caps(self):
  for screen in ('SofaTVLibrary.xml','SofaTVControls.xml'):
   with self.subTest(screen=screen):
    root=ET.parse(SKIN/'1080i'/screen)
    control=root.find('.//control[@id="307"]')
    self.assertIsNotNone(control)
    self.assertEqual(control.get('type'),'progress')
    self.assertLessEqual(int(control.findtext('height')),10)
    self.assertFalse(control.findtext('lefttexture'))
    self.assertFalse(control.findtext('righttexture'))
    self.assertFalse(control.findtext('overlaytexture'))
    for field in ('texturebg','midtexture'):
     texture=control.findtext(field);self.assertTrue(texture)
     raw=(SKIN/'media'/texture).read_bytes()
     self.assertEqual(raw[:8],b'\x89PNG\r\n\x1a\n')
     self.assertEqual(struct.unpack('>II',raw[16:24]),(8,8))
    x,y,w,h=(int(control.findtext(name)) for name in ('left','top','width','height'))
    self.assertGreater(w,8)
    self.assertGreaterEqual(x,0);self.assertGreaterEqual(y,0)
    self.assertLessEqual(x+w,1848);self.assertLessEqual(y+h,1080)

 def test_separate_track_is_aligned_and_uses_no_accent_fill(self):
  for screen in ('SofaTVLibrary.xml','SofaTVControls.xml'):
   root=ET.parse(SKIN/'1080i'/screen);fill=root.find('.//control[@id="307"]');track=root.find('.//control[@id="308"]')
   self.assertEqual(track.get('type'),'image');self.assertEqual(track.findtext('texture'),'selection.png')
   self.assertEqual([track.findtext(v) for v in ('left','top','width','height')],[fill.findtext(v) for v in ('left','top','width','height')])

class ZeroProgressControllerTests(unittest.TestCase):
 def test_library_zero_has_background_only_and_positive_progress_keeps_fill(self):
  scope={'xbmcgui':types.SimpleNamespace(WindowXML=object),'recording_progress':recording_progress,
         'recording_badge':lambda row:'On USB','recording_subtitle':lambda row,progress:'Test recording','ACTIVE':()}
  cls=controller('RecordingLibrary',scope)
  for percent in (0,40,100):
   with self.subTest(percent=percent):
    row={'id':'a'*32,'title':'Test recording','state':'complete','available':True,'event_start':100,'position':percent,'total':100,'duration':100}
    window=object.__new__(cls);window.view='recorded';window.selected=lambda paint=False:row
    controls=defaultdict(Mock);window.getControl=lambda ident:controls[ident]
    window.details()
    self.assertEqual(controls[307].setVisible.call_args.args,(percent>0,))
    self.assertEqual(controls[308].setVisible.call_args.args,(True,))
    controls[307].setPercent.assert_called_with(percent)
 def test_playback_zero_preserves_track_and_live_hides_both_tracks(self):
  for mode,percent in (('recorded',0),('recorded',40),('recorded',100),('live',0)):
   with self.subTest(mode=mode,percent=percent):
    snapshot={'mode':mode,'position':percent,'total':100,'updated':time.time(),'seekable':True}
    home=Mock();home.getProperty.side_effect=lambda key:json.dumps(snapshot) if key=='sofatv.playback-timeline' else ''
    scope={'xbmcgui':types.SimpleNamespace(WindowXMLDialog=object,Window=lambda ident:home),
           'xbmc':types.SimpleNamespace(getInfoLabel=lambda name:'Test recording'),'clean_text':lambda value,limit:value,
           'json':json,'playback_view':playback_view}
    cls=controller('PlaybackControls',scope);window=object.__new__(cls);window.ready=True;window.store=Mock()
    window.store.channel.return_value=None;controls=defaultdict(Mock);window.getControl=lambda ident:controls[ident]
    window.populate()
    self.assertEqual(controls[307].setVisible.call_args.args,(mode!='live' and percent>0,))
    self.assertEqual(controls[308].setVisible.call_args.args,(mode!='live',))

if __name__=='__main__':unittest.main()
