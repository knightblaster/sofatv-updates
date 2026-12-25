"""Test the QA harness itself, isolated fixtures and release boundaries."""
from pathlib import Path
import importlib.util,json,os,sqlite3,sys,tempfile,threading,time,unittest,urllib.request
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.qa.bridge import Bridge,atomic,PURPOSE
from tools.qa.fixtures import fixture_catalog,programme_rows,seed
from tools.qa.prepare import check_runtime
from tools.qa.run import navigation_graph,path_to,navigation_path,percentile,Journey,resume_target_reached,ResumeWindow,CaptureWindow
from tools.qa.visual import compare
from PIL import Image,ImageDraw
from unittest.mock import patch


class HarnessTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.work=Path(self.temp.name)
  atomic(self.work/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1})
 def tearDown(self):self.temp.cleanup()
 def test_transport_correlates_responses_without_shared_result_races(self):
  bridge=Bridge(self.work);seen=[]
  def respond():
   deadline=time.monotonic()+3
   while time.monotonic()<deadline:
    for p in (self.work/'requests').glob('*.json'):
     value=json.loads(p.read_text());p.unlink();seen.append(value['id'])
     atomic(self.work/'responses'/(value['id']+'.json'),{'id':value['id'],'result':value['command'],'error':None});return
    time.sleep(.005)
  thread=threading.Thread(target=respond);thread.start()
  self.assertEqual(bridge.request({'op':'state'}),{'op':'state'});thread.join()
  self.assertEqual(len(seen),1);self.assertFalse(list((self.work/'responses').glob('*.json')))
 def test_timeout_is_bounded_and_cleans_pending_request(self):
  bridge=Bridge(self.work,timeout=.1)
  with self.assertRaises(TimeoutError):bridge.request({'op':'state'})
  self.assertFalse(list((self.work/'requests').glob('*.json')))
 def test_unmarked_and_actual_user_accounts_are_refused(self):
  with self.assertRaises((FileNotFoundError,ValueError)):Bridge(self.work/'unknown')
  with self.assertRaises(ValueError):check_runtime(self.work/'userdata')
  root=self.work/'portable_data';p=root/'userdata/addon_data/script.sofatv';p.mkdir(parents=True)
  (p/'provider.json').write_text('{}')
  with self.assertRaises(ValueError):check_runtime(root)
  (p/'.sofatv-qa-profile').write_text('test')
  self.assertEqual(check_runtime(root),root)
  (p/'pcloud.json').write_text('{}')
  with self.assertRaises(ValueError):check_runtime(root)
 def test_navigation_paths_exclude_hidden_and_disabled_controls(self):
  graph={1:{'right':2,'down':3},2:{'right':4},3:{'right':4},4:{}}
  self.assertEqual(path_to(graph,1,4,{1,3,4}),['down','right'])
  self.assertIsNone(path_to(graph,1,4,{1,2}))
  self.assertEqual(path_to(graph,1,4,None,{(1,'right')}),['down','right'])
 def test_navigation_exits_vertical_lists_without_changing_target_recording(self):
  graph={900:{'down':600,'right':600},600:{'right':609},609:{}}
  self.assertEqual(navigation_path(graph,{900:'vertical'},900,609),['right','right'])
  home={1101:{'up':412,'left':1100},1100:{'right':1101},412:{'right':403},403:{}}
  self.assertEqual(navigation_path(home,{1101:'vertical',1100:'vertical'},1101,403),['up','right'])
 def test_navigation_parses_only_focusable_controls_and_latency_p95(self):
  p=self.work/'screen.xml';p.write_text('<window><controls><control type="label" id="9"/><control type="button" id="1"><onright>2</onright></control><control type="list" id="2"><onleft>1</onleft></control></controls></window>')
  self.assertEqual(navigation_graph(p),{1:{'right':2},2:{'left':1}})
  self.assertEqual(percentile(list(range(1,101)),.95),95)
 def test_library_group_back_waits_for_stable_focus_and_selection_after_header_hides(self):
  def state(focus=900,group=False,selected=0,**changes):
   value={'screen':'SofaTVLibrary.xml','window_id':13001,'dialog_id':9999,
     'focus':focus,'focus_visible':True,'focus_enabled':True,'selected_label':'Coastal Stories' if focus==900 else '',
     'controls':{'900':{'selected':selected,'size':2},'713':{'visible':group}}}
   value.update(changes);return value
  menu={'screen':'SofaTVMenu.xml','focus':900,'controls':{'900':{'size':2}},'focus_visible':True,'focus_enabled':True}
  transitions=[state(focus=600),state(selected=-1),state(dialog_id=13003),
    state(focus_visible=False),state(focus_enabled=False),state(window_id=13002),
    state(screen='SofaTVGuide.xml'),state(),state()]
  class FakeBridge:
   def __init__(inner):inner.waits=0;inner.samples=[]
   def state(inner,controls=()):
    return inner.samples.pop(0) if inner.samples else state(group=True)
   def wait(inner,predicate,**kwargs):
    inner.waits+=1
    inner.samples=[menu,menu] if inner.waits==1 else [state(focus=600,group=True)]*2 if inner.waits==2 else list(transitions)
    if inner.waits==3:self.assertEqual(kwargs.get('stable'),2,'Group Back needs repeated completed focus/selection samples.')
    result=Bridge.wait(inner,predicate,**kwargs)
    self.assertEqual(inner.samples,[],'The journey accepted an intermediate or unstable Library Back snapshot.')
    return result
  journey=Journey.__new__(Journey);journey.bridge=FakeBridge();journey.windows={'library':13001};journey.before=3
  journey.open_nav=lambda *args:state();journey.capture=lambda name:None;journey.key=lambda key:None
  journey.navigate=lambda *args:None;journey.count_timers=lambda:3;journey.home=lambda:None
  with patch('tools.qa.run.time.sleep',return_value=None):result=journey.library()
  self.assertTrue(result['series_group_opened']);self.assertTrue(result['group_or_action_back_restored_row'])
  self.assertEqual(journey.bridge.waits,3)
 def test_recorded_mode_caption_cannot_be_confused_with_active_capture(self):
  from resources.lib.ui_models import playback_view
  view=playback_view({'mode':'recorded','position':48,'total':120,'seekable':True,'updated':1800000000},now=1800000000)
  self.assertEqual(view['label'],'RECORDED');self.assertTrue(view['timeline_visible'])
 def test_resume_proof_requires_saved_offset_and_rejects_natural_playback(self):
  self.assertTrue(resume_target_reached(48.8,48,3))
  self.assertFalse(resume_target_reached(48,48,48))
  self.assertFalse(resume_target_reached(8,8,8))
  self.assertFalse(resume_target_reached(58,48,3))
 def test_resume_proof_rejects_optimistic_seek_clock_then_position_reversion(self):
  value=lambda seconds:{'speed':1,'time':{'seconds':int(seconds),'milliseconds':int((seconds%1)*1000)}}
  window=ResumeWindow(48,seconds=1.0)
  self.assertFalse(window.observe(value(48),0,3))
  self.assertFalse(window.observe(value(48),.6,3.6))
  self.assertFalse(window.observe(value(48),1.1,4.1))
  self.assertFalse(window.observe(value(1.4),1.4,4.4))
  self.assertFalse(window.observe(value(48),2,5))
  self.assertFalse(window.observe(value(48.6),2.6,5.6))
  self.assertTrue(window.observe(value(49.2),3.2,6.2))
 def test_capture_requests_a_fresh_image_instead_of_reusing_an_old_baseline(self):
  directory=self.work/'screenshots';directory.mkdir();path=directory/'normal-test.png'
  Image.new('RGB',(1920,1080),'red').save(path)
  class FakeBridge:
   def state(inner):return {'screen':'SofaTV.xml','window_id':13000,'dialog_id':9999,'window_topmost_modal':False,'focus':1101,'focus_visible':True,'focus_enabled':True}
   def request(inner,command):
    self.assertFalse(path.exists(),'The previous screenshot was still eligible for reuse.')
    Image.new('RGB',(1920,1080),'green').save(path)
    return {'path':str(path)}
  journey=Journey.__new__(Journey);journey.work=self.work;journey.output=self.work/'results';journey.output.mkdir()
  journey.theme='normal';journey.bridge=FakeBridge();journey.fixture={'scenario':'standard'};journey.baseline=None;journey.shots=[]
  with patch('tools.qa.run.time.sleep',return_value=None),patch('tools.qa.run.CaptureWindow.observe',return_value=True):result=journey.capture('test')
  with Image.open(journey.output/'normal-test.png') as image:self.assertEqual(image.getpixel((0,0)),(0,128,0))
  self.assertEqual(result['visual_status'],'review_required');self.assertEqual(len(journey.shots),1)
  self.assertEqual(result['state_before'],result['state_after']);self.assertGreaterEqual(result['capture_completed_at_unix'],result['capture_requested_at_unix'])
 def test_capture_wait_rejects_underlying_home_until_the_topmost_dialog_retires(self):
  state={'screen':'SofaTV.xml','window_id':13000,'dialog_id':13001,'window_topmost_modal':False,'focus':1101,'focus_visible':True,'focus_enabled':True}
  window=CaptureWindow()
  self.assertFalse(window.observe(state,0));self.assertFalse(window.observe(state,1))
  state['dialog_id']=9999
  self.assertFalse(window.observe(state,1.1));self.assertFalse(window.observe(state,1.5));self.assertTrue(window.observe(state,1.7))
  state['focus']=405
  self.assertFalse(window.observe(state,1.8));self.assertTrue(window.observe(state,2.4))
 def test_capture_wait_accepts_real_topmost_menu_and_rejects_hidden_focus(self):
  state={'screen':'SofaTVMenu.xml','window_id':13001,'dialog_id':13001,'window_topmost_modal':True,'focus':900,'focus_visible':True,'focus_enabled':True}
  window=CaptureWindow();self.assertFalse(window.observe(state,0));self.assertTrue(window.observe(state,.6))
  state['focus_visible']=False;self.assertFalse(window.observe(state,.7))
 def test_qa_bridge_is_not_in_delivery_addons_or_generated_seed(self):
  self.assertFalse((ROOT/'addons/service.sofatv.qa').exists())
  seed=ROOT/'image-seed'
  if seed.exists():self.assertFalse(list(seed.rglob('service.sofatv.qa')))
  runtime=(ROOT/'tools/qa/bridge_service.py').read_text()
  self.assertNotIn('eval(',runtime);self.assertNotIn('exec(',runtime)
  self.assertIn('BoundedSemaphore(4)',runtime)
 def test_theme_sync_never_reloads_native_fonts_inside_live_window(self):
  runtime=(ROOT/'tools/qa/bridge_service.py').read_text().split("elif op=='theme':",1)[1].split('else:raise ValueError()',1)[0]
  self.assertIn('Settings.GetSettingValue',runtime)
  self.assertNotIn('Settings.SetSettingValue',runtime)
  self.assertIn("if 'large' in command or 'contrast' in command:raise ValueError",runtime)
 def test_menu_selection_uses_native_label_when_visible_position_is_not_absolute(self):
  labels=['Recording storage and connection budget','pCloud connection','Picture and playback','Accessibility and startup']
  obj=Journey.__new__(Journey);obj.index=0;actions=[]
  obj.wait_title=lambda title:{'controls':{'900':{'size':18,'selected':0,'selected_label':labels[obj.index]}}}
  def key(value):
   actions.append(value)
   if value=='down':obj.index=min(len(labels)-1,obj.index+1)
   elif value=='up':obj.index=max(0,obj.index-1)
  obj.key=key
  self.assertEqual(obj.select_menu_label('Settings','Accessibility and startup'),'Accessibility and startup')
  self.assertEqual(actions,['down','down','down','ok'])
 def test_first_run_theme_mismatch_requires_cold_setup_instead_of_live_font_rpc(self):
  class FakeBridge:
   def builtin(inner,value):self.assertEqual(value,'RunScript(script.sofatv)')
   def wait(inner,predicate,**kwargs):self.assertTrue(predicate({'screen':'SofaTV.xml','setup':'true','focus':411}))
   def request(inner,command):
    self.assertEqual(command,{'op':'theme'});return {'font':'Default','large':False,'contrast':False}
  obj=Journey.__new__(Journey);obj.bridge=FakeBridge();obj.theme='large';obj.fixture={'scenario':'first-run'}
  with self.assertRaisesRegex(AssertionError,'before starting Kodi'):obj.apply_theme()
 def test_existing_initialized_home_returns_without_relaunching_the_app(self):
  state={'screen':'SofaTV.xml','section':'home','window_id':13000,'dialog_id':9999,'focus':1101,'focus_visible':True,'focus_enabled':True,'properties':{'running':'true'},
    'controls':{str(ident):{'visible':True,'size':2} for ident in (1100,1101,1102,1103)}}
  class FakeBridge:
   def state(inner,controls):return state
   def wait(inner,predicate,**kwargs):self.assertTrue(predicate(state));return state
   def builtin(inner,value):self.fail('Initialized Home was redundantly relaunched: '+value)
  obj=Journey.__new__(Journey);obj.bridge=FakeBridge();obj.windows={}
  self.assertEqual(obj.home(),state);self.assertEqual(obj.windows['home'],13000)
 def test_absent_app_launches_once_and_waits_for_actual_home_readiness(self):
  ready={'screen':'SofaTV.xml','section':'home','window_id':13000,'dialog_id':9999,'focus':1101,'focus_visible':True,'focus_enabled':True,
    'controls':{str(ident):{'visible':True,'size':1} for ident in (1100,1101,1102,1103)}}
  actions=[]
  class FakeBridge:
   def state(inner,controls):return {'screen':None,'properties':{'running':''}}
   def builtin(inner,value):actions.append(value)
   def wait(inner,predicate,**kwargs):self.assertTrue(predicate(ready));return ready
  obj=Journey.__new__(Journey);obj.bridge=FakeBridge();obj.windows={}
  self.assertEqual(obj.home(),ready);self.assertEqual(actions,['RunScript(script.sofatv)'])


class FixtureTests(unittest.TestCase):
 def test_catalogue_and_guide_are_bounded_deterministic_and_literal(self):
  a=fixture_catalog(16,'longtext');self.assertEqual(a,fixture_catalog(16,'longtext'))
  self.assertIn('日本語',a[1][0][1]);self.assertIn('العربية',a[1][0][1])
  self.assertEqual(len(list(programme_rows(a[1],1800000000,1,2))),100)
  self.assertEqual(list(programme_rows(a[1],1800000000,scenario='no-guide')),[])
  with self.assertRaises(ValueError):fixture_catalog(20001)
  with self.assertRaises(ValueError):list(programme_rows(a[1],1800000000,15))
 def test_seed_creates_resume_favourites_episode_metadata_and_future_timer(self):
  with tempfile.TemporaryDirectory() as d:
   work=Path(d);profile=work/'profile';profile.mkdir();(profile/'.sofatv-qa-profile').write_text('test')
   with patch('tools.qa.fixtures.probe_transport_duration',side_effect=AssertionError('Render fixtures must not spawn a media probe')), patch('tools.qa.media.subprocess.run',side_effect=AssertionError('Render fixtures must not spawn FFmpeg')):
    result=seed(profile,work,channels=8,recordings=8,at=1800000000)
   self.assertEqual(result['channels'],8);self.assertFalse(result['hardware_boot_tested'])
   with sqlite3.connect(profile/'catalog.sqlite') as db:
    self.assertEqual(db.execute('SELECT COUNT(*) FROM favourites').fetchone()[0],6)
    self.assertEqual(db.execute('SELECT COUNT(*) FROM recordings').fetchone()[0],8)
    self.assertEqual(db.execute("SELECT COUNT(*) FROM recordings WHERE state='scheduled' AND start>1800000000").fetchone()[0],1)
    self.assertEqual(db.execute('SELECT COUNT(*) FROM recording_library WHERE position>0').fetchone()[0],2)
    self.assertEqual(db.execute('SELECT COUNT(*) FROM programme_metadata').fetchone()[0],8)
   self.assertFalse((profile/'pcloud.json').exists())
   self.assertFalse(result['media_playback_available'])
 def test_fixture_refuses_unmarked_profile_and_empty_has_no_records(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);p=root/'profile'
   with self.assertRaises(ValueError):seed(p,root)
   p.mkdir();(p/'.sofatv-qa-profile').touch()
   result=seed(p,root,scenario='empty',at=1800000000)
   self.assertEqual(result['channels'],0);self.assertEqual(result['recordings'],0)


class ScreenshotTests(unittest.TestCase):
 def test_clock_mask_ignores_clock_but_catches_focus_change(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);base=Image.new('RGB',(1920,1080),'#101a20');base.save(root/'base.png')
   clock=base.copy();ImageDraw.Draw(clock).rectangle((1500,30,1800,90),fill='white');clock.save(root/'clock.png')
   self.assertTrue(compare(root/'clock.png',root/'base.png')['passed'])
   focus=clock.copy();ImageDraw.Draw(focus).rectangle((72,300,700,420),fill='#d6ef91');focus.save(root/'focus.png')
   result=compare(root/'focus.png',root/'base.png');self.assertFalse(result['passed']);self.assertGreater(result['changed_fraction'],.02)
 def test_image_size_and_oversized_masks_cannot_silently_pass(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);Image.new('RGB',(1920,1080)).save(root/'a.png');Image.new('RGB',(1280,720)).save(root/'b.png')
   self.assertFalse(compare(root/'a.png',root/'b.png')['passed'])
   Image.new('RGB',(1920,1080)).save(root/'c.png')
   with self.assertRaises(ValueError):compare(root/'a.png',root/'c.png',masks=((0,0,1920,1080),))
 def test_self_comparison_is_rejected_and_distinct_capture_hashes_are_recorded(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);Image.new('RGB',(1920,1080)).save(root/'a.png')
   with self.assertRaisesRegex(ValueError,'separate new capture'):compare(root/'a.png',root/'a.png')
   (root/'hardlink.png').hardlink_to(root/'a.png')
   with self.assertRaises(ValueError):compare(root/'hardlink.png',root/'a.png')
   Image.new('RGB',(1920,1080)).save(root/'b.png')
   result=compare(root/'b.png',root/'a.png');self.assertTrue(result['passed'])
   self.assertEqual(len(result['actual_sha256']),64);self.assertEqual(result['actual_sha256'],result['baseline_sha256'])


if __name__=='__main__':unittest.main()
