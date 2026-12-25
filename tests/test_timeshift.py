import io,json,shutil,subprocess,tempfile,threading,time,unittest,sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.request import urlopen,Request
from urllib.error import HTTPError
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers
from resources.lib.timeshift import Timeshift,MediaServer,TimeshiftError

class MediaTests(unittest.TestCase):
 def test_only_selected_parts_are_served_and_ranges_work(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d);(p/'part-0001.ts').write_bytes(b'0123456789')
   server=MediaServer();server.set(p,lambda:'#EXTM3U\n#EXTINF:1,\npart-0001.ts\n#EXT-X-ENDLIST\n')
   try:
    base=server.url().rsplit('/',1)[0]
    with urlopen(Request(base+'/part-0001.ts',headers={'Range':'bytes=2-5'})) as r:self.assertEqual((r.status,r.read()),(206,b'2345'))
    for path in ('/../private.json','/part-0001.ts/extra','/index.json'):
     with self.assertRaises(HTTPError):urlopen(base+path)
    with urlopen(server.url()) as r:self.assertIn(b'#EXTM3U',r.read())
   finally:server.close()

 def test_head_probes_return_metadata_without_fetching_a_body(self):
  with tempfile.TemporaryDirectory() as d:
   path=Path(d);(path/'part-0001.ts').write_bytes(b'0123456789')
   body='#EXTM3U\n#EXTINF:1,\npart-0001.ts\n#EXT-X-ENDLIST\n'
   server=MediaServer();server.set(path,lambda:body)
   try:
    with urlopen(Request(server.url(),method='HEAD')) as response:
     self.assertEqual(response.status,200);self.assertEqual(response.read(),b'')
     self.assertEqual(int(response.headers['Content-Length']),len(body))
    url=server.url().rsplit('/',1)[0]+'/part-0001.ts'
    with urlopen(Request(url,method='HEAD')) as response:
     self.assertEqual(response.status,200);self.assertEqual(response.read(),b'')
     self.assertEqual(int(response.headers['Content-Length']),10)
   finally:server.close()


class TimeshiftTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.store=Store(self.root/'profile')
  self.timers=Timers(self.store);drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
 def tearDown(self):self.tmp.cleanup()
 def test_window_prunes_old_parts_and_playlist_never_references_deleted_files(self):
  ts=Timeshift(self.timers,lambda:{'timeshift_minutes':.1,'timeshift_megabytes':128},ffmpeg='/bin/true')
  try:
   ts.directory=self.root/'segments';ts.directory.mkdir();ts.process=type('Running',(),{'poll':lambda self:None})()
   lines=['#EXTM3U','#EXT-X-TARGETDURATION:3']
   for i in range(5):
    name='part-%08d.ts'%i;(ts.directory/name).write_bytes(b'G'*188)
    lines.extend(('#EXTINF:3.0,',name))
   (ts.directory/'capture.m3u8').write_text('\n'.join(lines)+'\n')
   ts.last_progress=time.monotonic();ts.tick()
   entries=ts.entries();self.assertEqual(len(entries),2)
   playlist=ts.manifest();self.assertNotIn('part-00000000.ts',playlist);self.assertIn('#EXT-X-MEDIA-SEQUENCE:3',playlist)
  finally:ts.process=None;ts.close()
 def test_live_metadata_stays_bounded_after_102400_segments_roll_through_the_producer_window(self):
  from types import SimpleNamespace
  from unittest.mock import patch
  from resources.lib.timeshift import MAX_SEGMENTS
  ts=Timeshift(self.timers,lambda:{'timeshift_minutes':.1,'timeshift_megabytes':128},ffmpeg='/bin/true')
  ts.directory=self.root/'long-live';ts.directory.mkdir();ts.process=type('Running',(),{'poll':lambda self:None})()
  real_stat=Path.stat;real_is_file=Path.is_file
  def segment(path):return path.parent==ts.directory and path.name.startswith('part-')
  def stat(path,*args,**kwargs):
   if segment(path):return SimpleNamespace(st_size=188)
   return real_stat(path,*args,**kwargs)
  def is_file(path):return True if segment(path) else real_is_file(path)
  try:
   with patch.object(Path,'stat',stat),patch.object(Path,'is_file',is_file),patch.object(Path,'is_symlink',return_value=False):
    for generation in range(25):
     first=generation*MAX_SEGMENTS;lines=['#EXTM3U']
     for number in range(first,first+MAX_SEGMENTS):lines.extend(('#EXTINF:3,','part-%08d.ts'%number))
     (ts.directory/'capture.m3u8').write_text('\n'.join(lines)+'\n')
     ts.tick()
     self.assertLessEqual(len(ts._entries_cache),MAX_SEGMENTS)
     self.assertLessEqual(len(ts._pruned_names),MAX_SEGMENTS)
     self.assertEqual(len(ts.entries()),2)
     self.assertIn('part-%08d.ts'%(first+MAX_SEGMENTS-1),ts.manifest())
     self.assertFalse(ts.replay_active);self.assertEqual(ts.error,'')
    self.assertEqual(ts.entries()[-1][0].name,'part-00102399.ts')
  finally:ts.process=None;ts.close()
 @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg required')
 def test_actual_single_source_hls_capture_is_playable(self):
  clip=self.root/'fixture.ts'
  subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=10','-t','8','-c:v','libx264','-preset','ultrafast','-threads','1','-g','10','-an','-f','mpegts',str(clip)],check=True)
  data=clip.read_bytes();counter=[0];finish=threading.Event()
  class Handler(BaseHTTPRequestHandler):
   def log_message(self,*args):pass
   def do_GET(self):
    counter[0]+=1;self.send_response(200);self.send_header('Content-Type','video/mp2t');self.end_headers()
    try:
     while not finish.is_set():
      for offset in range(0,len(data),188*50):
       if finish.is_set():return
       self.wfile.write(data[offset:offset+188*50]);self.wfile.flush();time.sleep(.02)
    except OSError:pass
  server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
  threading.Thread(target=server.serve_forever,daemon=True).start()
  ts=Timeshift(self.timers,lambda:{'timeshift_minutes':5,'timeshift_megabytes':128},ffmpeg=shutil.which('ffmpeg'))
  try:
   url=ts.start({'server':'http://127.0.0.1:'+str(server.server_port),'username':'u','password':'p'},'1')
   deadline=time.monotonic()+12
   while not ts.ready() and time.monotonic()<deadline:time.sleep(.1)
   self.assertTrue(ts.ready());self.assertEqual(counter[0],1)
   with urlopen(url) as r:self.assertIn(b'#EXTINF',r.read())
   path=ts.entries()[0][0]
   result=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','json',str(path)],check=True,capture_output=True)
   self.assertEqual(json.loads(result.stdout)['streams'][0]['codec_name'],'h264')
   replay=ts.replay(delta_from_live=-1)
   with urlopen(replay['url']) as response:
    manifest=response.read();self.assertIn(b'#EXT-X-PLAYLIST-TYPE:EVENT',manifest);self.assertNotIn(b'#EXT-X-ENDLIST',manifest)
   initial_count=manifest.count(b'#EXTINF');deadline=time.monotonic()+3
   while time.monotonic()<deadline:
    with urlopen(replay['url']) as response:advanced=response.read()
    if advanced.count(b'#EXTINF')>initial_count:break
    time.sleep(.05)
   self.assertGreater(advanced.count(b'#EXTINF'),initial_count)
   self.assertIn(manifest.split(b'#EXT-X-MEDIA-SEQUENCE:')[1].splitlines()[0],advanced)
   probe=subprocess.run(['ffprobe','-v','error','-read_intervals','%+0.5','-show_entries','stream=codec_name','-of','json',replay['url']],check=True,capture_output=True,timeout=10)
   info=json.loads(probe.stdout);self.assertEqual(info['streams'][0]['codec_name'],'h264')
   subprocess.run(['ffmpeg','-v','error','-ss','0.5','-i',replay['url'],'-t','0.5','-c','copy','-f','null','-'],check=True,capture_output=True,timeout=10)
   self.assertEqual(counter[0],1)
  finally:finish.set();ts.close();server.shutdown();server.server_close()

class ReplayTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.store=Store(self.root/'profile')
  self.timers=Timers(self.store);self.drive=self.root/'drive';self.drive.mkdir();self.timers.set_folder(self.drive)
  self.prefs={'timeshift_minutes':1,'timeshift_megabytes':128}
  self.ts=Timeshift(self.timers,lambda:self.prefs,ffmpeg='/bin/true')
  self.ts.directory=self.root/'segments';self.ts.directory.mkdir()
  class Running:
   done=False
   def poll(self):return 0 if self.done else None
   def terminate(self):self.done=True
   def wait(self,timeout=None):return 0
   def kill(self):self.done=True
  self.ts.process=Running()
  self.ts.media.set(self.ts.directory,self.ts.manifest);self.ts.last_progress=time.monotonic()
  self.names=[]
 def tearDown(self):
  self.ts.process=None;self.ts.close();self.tmp.cleanup()
 def add(self,count,size=188,duration=3):
  for _ in range(count):
   name='part-%08d.ts'%len(self.names);self.names.append(name)
   with (self.ts.directory/name).open('wb') as f:f.truncate(size)
  lines=['#EXTM3U','#EXT-X-TARGETDURATION:'+str(duration)]
  for name in self.names:lines.extend(('#EXTINF:'+str(duration)+',',name))
  (self.ts.directory/'capture.m3u8').write_text('\n'.join(lines)+'\n')
 def fetch(self,url):
  with urlopen(url,timeout=3) as r:return r.read().decode()
 def test_replay_event_grows_from_stable_origin_and_live_url_stays_live(self):
  self.add(8)
  result=self.ts.replay(delta_from_live=-6)
  frozen=self.fetch(result['url'])
  self.assertNotIn('#EXT-X-ENDLIST',frozen);self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT',frozen)
  self.assertEqual(result['total'],24);self.assertEqual(result['position'],18)
  self.assertNotIn('#EXT-X-ENDLIST',self.fetch(self.ts.media.url()))
  self.add(2)
  advanced=self.fetch(result['url'])
  self.assertNotEqual(advanced,frozen);self.assertIn('part-00000009.ts',advanced)
  self.assertIn('#EXT-X-MEDIA-SEQUENCE:0',advanced);self.assertEqual(self.ts.replay_total,30)
  # Existing replay seeking does not create another callback or source process.
  again=self.ts.replay(position=2)
  self.assertEqual(again['url'],result['url']);self.assertEqual(again['position'],2)
  self.assertEqual(len(self.ts.media.playlists),1);self.assertEqual(self.ts.replay_captured_at,0)
 def test_event_pins_origin_and_finishes_at_time_budget_without_jumping_live(self):
  self.add(20);result=self.ts.replay(delta_from_live=-9)
  protected=set(self.ts.replay_paths);self.assertTrue(protected)
  self.assertLess(result['total'],60) # Space reserved for continuing live video.
  self.add(15);self.ts.tick()
  self.assertTrue(self.ts.replay_active)
  self.assertTrue(self.ts.replay_pressure);self.assertFalse(self.ts.replay_expired)
  self.assertTrue(all((self.ts.directory/p).exists() for p in protected))
  self.assertLessEqual(sum(e[1] for e in self.ts.entries()),60)
  event=self.fetch(result['url']);self.assertIn('#EXT-X-ENDLIST',event)
  self.assertGreater(event.count('#EXTINF'),len(protected));self.assertIn('Your place is saved',self.ts.replay_status()['message'])
  live=self.ts.manifest();advertised=[l for l in live.splitlines() if l.endswith('.ts')]
  numbers=[int(Path(l).stem.split('-')[1]) for l in advertised]
  self.assertEqual(numbers,list(range(numbers[0],numbers[-1]+1)))
  self.assertEqual(numbers[-1],27);self.assertIsNotNone(self.ts.process.poll())
 def test_byte_budget_pressure_stops_capture_and_keeps_replay_and_position(self):
  self.add(10);result=self.ts.replay(delta_from_live=-6)
  self.add(4,size=40*1024**2);self.ts.tick()
  self.assertTrue(self.ts.replay_active);self.assertFalse(self.ts.replay_expired);self.assertTrue(self.ts.replay_pressure)
  self.assertLessEqual(self.ts.last_bytes,128*1024**2)
  self.assertIsNotNone(self.ts.process.poll())
  self.assertIn('#EXT-X-ENDLIST',self.fetch(result['url']))
  self.assertEqual(self.ts.replay(position=2)['position'],2)
  self.assertTrue(all((self.ts.directory/p).exists() for p in self.ts.replay_paths))
  self.ts.release_replay();self.assertFalse(self.ts.replay_expired)
 def test_snapshot_rejects_arbitrary_paths_keys_missing_files_and_invalidates_on_directory_change(self):
  self.add(2);base='#EXTM3U\n#EXTINF:3,\n%s\n#EXT-X-ENDLIST\n'
  for name in ('../secret.ts','https://example.test/secret.ts','part-00000000.ts/extra','part-99999999.ts'):
   with self.subTest(name=name),self.assertRaises(TimeshiftError):self.ts.media.snapshot(base%name)
  with self.assertRaises(TimeshiftError):self.ts.media.snapshot('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="file:///secret"\n#EXT-X-ENDLIST\n')
  result=self.ts.replay(delta_from_live=-6);other=self.root/'other';other.mkdir()
  self.ts.media.set(other,lambda:'#EXTM3U\n#EXT-X-ENDLIST\n')
  with self.assertRaises(HTTPError):urlopen(result['url'])
 def test_snapshot_creation_and_seek_positions_are_bounded(self):
  self.add(10)
  result=self.ts.replay(delta_from_live=-9999)
  self.assertEqual(result['position'],0)
  self.assertLess(self.ts.replay(position=9999)['position'],result['total'])
  self.ts.release_replay()
  self.assertEqual(self.ts.replay_paths,set());self.assertEqual(self.ts.media.snapshots,{})
  with self.assertRaises(TimeshiftError):self.ts.replay(position=float('nan'))

class SharedRecoveryTests(unittest.TestCase):
 @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg required')
 def test_actual_shared_capture_recovers_after_timeshift_producer_dies(self):
  from unittest.mock import patch
  from resources.lib.recording import Capture
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);store=Store(root/'profile');timers=Timers(store);drive=root/'drive';drive.mkdir();timers.set_folder(drive)
   clip=root/'source.ts'
   subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=10','-t','8',
      '-c:v','libx264','-preset','ultrafast','-threads','1','-g','10','-an','-f','mpegts',str(clip)],check=True)
   data=clip.read_bytes();stats={'opened':0,'active':0,'peak':0};lock=threading.Lock();finish=threading.Event()
   class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
     with lock:
      stats['opened']+=1;stats['active']+=1;stats['peak']=max(stats['peak'],stats['active'])
     self.send_response(200);self.send_header('Content-Type','video/mp2t');self.end_headers()
     try:
      while not finish.is_set():
       for offset in range(0,len(data),188*50):
        if finish.is_set():return
        self.wfile.write(data[offset:offset+188*50]);self.wfile.flush();time.sleep(.02)
     except OSError:pass
     finally:
      with lock:stats['active']-=1
   server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
   threading.Thread(target=server.serve_forever,daemon=True).start()
   config={'server':'http://127.0.0.1:'+str(server.server_port),'username':'u','password':'p','format':'ts'}
   ts=Timeshift(timers,lambda:{'timeshift_minutes':5,'timeshift_megabytes':128},ffmpeg=shutil.which('ffmpeg'))
   worker=None;disabled=threading.Event()
   try:
    ts.start(config,'1');deadline=time.monotonic()+12
    while not ts.ready() and time.monotonic()<deadline:time.sleep(.1)
    self.assertTrue(ts.ready());self.assertEqual(stats['opened'],1)
    now=int(time.time());ident=timers.schedule({'id':'1','name':'Synthetic channel'},'Shared recovery',now,now+28,config,before=0,after=0)
    timers.update(ident,state='recording')
    source=dict(config,format='m3u8',_source_url=ts.media.url(),_source_channel='1',_original_format='ts',
       _source_checker=lambda:bool(ts.process and ts.process.poll() is None),_source_disabled=disabled)
    worker=Capture(timers,timers.get(ident),source)
    with patch.dict('os.environ',{'SOFATV_FFMPEG':shutil.which('ffmpeg')}):
     worker.start();deadline=time.monotonic()+9
     recording=drive/('SofaTV-'+ident)
     while time.monotonic()<deadline:
      csv=recording/'segments.csv'
      if csv.exists() and csv.stat().st_size and list(recording.glob('part-*.ts')):break
      time.sleep(.1)
     self.assertTrue((recording/'segments.csv').exists() and (recording/'segments.csv').stat().st_size,'Shared recording had not closed its first segment')
     self.assertEqual(stats['opened'],1)
     ts.process.terminate();ts.process.wait(timeout=4)
     deadline=time.monotonic()+11
     while stats['opened']<2 and time.monotonic()<deadline:
      if disabled.is_set():ts.stop(keep_error=True);disabled.clear()
      time.sleep(.1)
     self.assertGreaterEqual(stats['opened'],2,{'stats':dict(stats),'state':timers.get(ident),'fallback':worker.config.get('_source_fallback')})
     self.assertEqual(stats['peak'],1)
     worker.join(20)
    self.assertFalse(worker.is_alive());result=timers.get(ident)
    self.assertEqual(result['state'],'partial');self.assertGreater(result['bytes'],0)
    files=timers.files(result);self.assertTrue(files)
    probe=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_name','-of','json',str(files[-1])],check=True,capture_output=True)
    self.assertIn('h264',probe.stdout.decode())
   finally:
    finish.set()
    if worker:worker.stop_event.set();worker.join(6)
    ts.close();server.shutdown();server.server_close()

class MediaLockOrderTests(unittest.TestCase):
 def test_clearing_event_drops_bound_callback_owner_without_cyclic_collection(self):
  import weakref
  class Owner:
   def manifest(self):return '#EXTM3U\n'
  with tempfile.TemporaryDirectory() as d:
   server=MediaServer();server.set(Path(d));owner=Owner();reference=weakref.ref(owner)
   try:
    server.event(owner.manifest);del owner;self.assertIsNotNone(reference())
    server.clear_snapshots();self.assertIsNone(reference());self.assertEqual(server.playlists,{})
   finally:server.close()

 def test_manifest_callback_does_not_hold_media_lock_during_replay_teardown(self):
  with tempfile.TemporaryDirectory() as d:
   entered=threading.Event();release=threading.Event();cleared=threading.Event();timed_out=[]
   server=MediaServer()
   def callback():
    entered.set()
    if not release.wait(1):timed_out.append(True)
    return '#EXTM3U\n#EXT-X-ENDLIST\n'
   server.set(Path(d),callback)
   requested=threading.Thread(target=server.manifest,daemon=True);requested.start()
   try:
    self.assertTrue(entered.wait(1))
    def teardown():
     server.clear_snapshots();cleared.set();release.set()
    cleanup=threading.Thread(target=teardown,daemon=True);cleanup.start()
    cleanup.join(2);requested.join(2)
    self.assertTrue(cleared.is_set());self.assertEqual(timed_out,[])
    self.assertFalse(requested.is_alive())
   finally:release.set();requested.join(2);server.close()
