import sys,time,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.ui_models import guide_rows,guide_start,cell_geometry,nearest_cell,GRID_SPAN,playback_request

class GuideModelTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.store=Store(self.temp.name)
  self.channels=[{'id':'1','name':'One','epg_id':'one','num':1},{'id':'2','name':'Two','epg_id':'two','num':2}]
 def tearDown(self):self.temp.cleanup()
 def add(self,start,stop,title='Programme'):
  with self.store.connect() as db:db.execute('INSERT INTO programmes VALUES(?,?,?,?,?)',('one',start,stop,title,''))
 def test_grid_clips_overlapping_programmes_and_represents_missing_information(self):
  self.add(0,200,'Earlier');self.add(300,20000,'Later')
  rows=guide_rows(self.store,self.channels,100)
  self.assertEqual([(x['start'],x['stop']) for x in rows[0]['cells']],[(100,200),(200,300),(300,10900)])
  self.assertIsNone(rows[0]['cells'][1]['programme']);self.assertEqual(len(rows[1]['cells']),1)
  self.assertEqual(rows[1]['cells'][0]['title'],'No guide information')
 def test_recording_badges_match_channel_and_original_event_time(self):
  self.add(0,400)
  timer={'channel_id':'1','event_start':0,'state':'recording'}
  rows=guide_rows(self.store,self.channels,100,[timer]);self.assertEqual(rows[0]['cells'][0]['badge'],'REC')
 def test_geometry_is_bounded_and_vertical_navigation_preserves_time(self):
  cells=[{'start':100,'stop':200},{'start':200,'stop':500}]
  self.assertEqual(nearest_cell(cells,220),1);self.assertEqual(nearest_cell(cells,-20),0)
  for c in cells:
   x,width=cell_geometry(c,100);self.assertGreaterEqual(x,380);self.assertGreater(width,0);self.assertLessEqual(x+width,1848)
 def test_dense_guide_has_a_forward_navigation_cell_instead_of_overflow(self):
  for start in range(0,3600,60):self.add(start,start+60,str(start))
  rows=guide_rows(self.store,self.channels,0);self.assertEqual(len(rows[0]['cells']),20)
  self.assertEqual(rows[0]['cells'][-1]['badge'],'MORE')
 def test_default_window_rounds_to_half_hour(self):self.assertEqual(guide_start(3700),3600)

class PlaybackRequestTests(unittest.TestCase):
 def test_audio_delay_quantizes_to_supported_step_and_rejects_extremes(self):
  method,params=playback_request('audio_delay',.037)
  self.assertEqual(method,'Player.SetAudioDelay');self.assertEqual(params,{'playerid':1,'offset':.025})
  for value in (float('nan'),float('inf'),11,-11):
   with self.assertRaises(ValueError):playback_request('audio_delay',value)
 def test_picture_shape_does_not_send_an_unsupported_playerid(self):
  self.assertEqual(playback_request('viewmode','normal'),('Player.SetViewMode',{'viewmode':'normal'}))
  with self.assertRaises(ValueError):playback_request('viewmode','random')
 def test_subtitles_off_and_delay_use_documented_methods(self):
  self.assertEqual(playback_request('subtitle','off')[1],{'playerid':1,'subtitle':'off','enable':False})
  self.assertEqual(playback_request('subtitle_delay','plus'),('Input.ExecuteAction',{'action':'subtitledelayplus'}))
  with self.assertRaises(ValueError):playback_request('subtitle',-1)

if __name__=='__main__':unittest.main()
