import io
import json
from pathlib import Path
import sys
import tempfile
import time
import threading
import shutil
import subprocess
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from functools import partial
from unittest.mock import patch
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addons/script.sofatv'))
from resources.lib.core import Store
from resources.lib.recording import Timers, Recorder, RecordingError, Capture, account_id

CONFIG={'server':'https://provider.example','username':'example','password':'not-real'}
CHANNEL={'id':'5','name':'Sports','epg_id':'sports','num':1}


class TimersTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.timers=Timers(self.store)
        self.drive=self.root/'drive';self.drive.mkdir();self.timers.set_folder(self.drive)
        self.now=int(time.time())
    def tearDown(self):self.temp.cleanup()
    def add(self,start=1000,stop=2000,**kw):
        return self.timers.schedule(CHANNEL,'Sports event',self.now+start,self.now+stop,CONFIG,now=self.now,**kw)

    def test_timer_survives_restart_and_subscription_change(self):
        ident=self.add()
        reopened=Timers(Store(self.root/'profile'))
        self.assertEqual(reopened.get(ident)['start'],self.now+880)
        self.store.save_config(CONFIG)
        self.assertEqual(reopened.get(ident)['state'],'scheduled')
        manager=Recorder(reopened)
        manager.tick(dict(CONFIG,username='different'),now=self.now+1000)
        self.assertEqual(reopened.get(ident)['state'],'failed')
        self.assertFalse(manager.workers)

    def test_padding_overlap_and_provider_limit(self):
        self.add()
        with self.assertRaises(RecordingError):self.add(start=2500,stop=3000)
        self.timers.set_connections(2)
        self.add(start=2500,stop=3000)
        with self.assertRaises(RecordingError):self.timers.set_connections(1)

    def test_duplicate_and_invalid_time(self):
        self.add()
        with self.assertRaises(RecordingError):self.add()
        with self.assertRaises(RecordingError):self.add(start=3000,stop=2000)
        with self.assertRaises(RecordingError):self.add(start=-3000,stop=-2000)

    def test_missing_drive_never_falls_back_to_internal_storage(self):
        (self.drive/'.sofatv-volume.json').unlink()
        with self.assertRaises(RecordingError):self.add()
        self.assertEqual(list(self.drive.glob('SofaTV-*')),[])

    def test_recovery_partial_and_missed(self):
        first=self.add(start=1000,stop=2000,before=0,after=0)
        second=self.add(start=3000,stop=4000,before=0,after=0)
        self.timers.update(first,state='recording',bytes=500)
        self.timers.recover(now=self.now+1500)
        self.assertEqual(self.timers.get(first)['state'],'scheduled')
        self.timers.recover(now=self.now+5000)
        self.assertEqual(self.timers.get(first)['state'],'partial')
        self.assertEqual(self.timers.get(second)['state'],'missed')

    def test_update_gate_includes_padding_and_imminent_recordings(self):
        ident=self.add(start=700,stop=2000)
        self.assertTrue(self.timers.busy(within=600,now=self.now))
        self.assertFalse(self.timers.busy(within=500,now=self.now))
        self.timers.cancel(ident)
        self.assertFalse(self.timers.busy(within=600,now=self.now))

    def test_capture_writes_transport_stream_without_transcoding(self):
        packet=b'G'+b'\0'*187
        class Stream:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def geturl(self):return 'https://provider.example/live'
            def read(self,n):time.sleep(.03);return packet*30
        ident=self.add(start=0,stop=2,before=0,after=0)
        row=self.timers.get(ident);self.timers.update(ident,state='recording')
        worker=Capture(self.timers,row,CONFIG,opener=lambda *a,**k:Stream())
        worker.start();worker.join(6)
        self.assertFalse(worker.is_alive())
        result=self.timers.get(ident)
        self.assertEqual(result['state'],'complete')
        files=self.timers.files(result)
        self.assertTrue(files)
        self.assertEqual(files[0].read_bytes()[:188],packet)
        metadata=(files[0].parent/'programme.json').read_text()
        self.assertNotIn('not-real',metadata)

    def test_html_or_hls_response_is_not_saved_as_video(self):
        class Wrong(io.BytesIO):
            def geturl(self):return 'https://provider.example/'
        ident=self.add(start=0,stop=5,before=0,after=0)
        row=self.timers.get(ident);self.timers.update(ident,state='recording')
        worker=Capture(self.timers,row,CONFIG,opener=lambda *a,**k:Wrong(b'#EXTM3U\nhttps://example/segment.ts'))
        worker.start();worker.join(3)
        self.assertEqual(self.timers.get(ident)['state'],'failed')
        self.assertEqual(self.timers.files(self.timers.get(ident)),[])

    def test_one_connection_recording_stops_live_first(self):
        class Wrong(io.BytesIO):
            def geturl(self):return 'https://provider.example/'
        ident=self.add(start=0,stop=5,before=0,after=0)
        events=[];opened=threading.Event()
        def open_stream(*a,**k):events.append('open');opened.set();return Wrong(b'bad')
        manager=Recorder(self.timers,opener=open_stream)
        manager.tick(CONFIG,True,lambda:events.append('stop-live'),now=self.now)
        self.assertTrue(opened.wait(2))
        manager.shutdown()
        self.assertEqual(events[:2],['stop-live','open'])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg needed for HLS integration')
    def test_hls_is_saved_as_playable_ts_with_stream_copy(self):
        directory=self.root/'web/live/example/not-real';directory.mkdir(parents=True)
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i',
            'color=c=black:s=128x72:r=10','-t','1','-c:v','libx264','-threads','1',
            '-f','hls','-hls_time','0.2','-hls_playlist_type','vod','-hls_list_size','0',str(directory/'5.m3u8')],check=True)
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),partial(Handler,directory=str(self.root/'web')))
        server_thread=threading.Thread(target=server.serve_forever,daemon=True);server_thread.start()
        config=dict(CONFIG,server='http://127.0.0.1:%d'%server.server_port,format='m3u8')
        now=int(time.time())
        ident=self.timers.schedule(CHANNEL,'HLS event',now,now+3,config,before=0,after=0)
        self.timers.update(ident,state='recording')
        worker=Capture(self.timers,self.timers.get(ident),config)
        try:
            with patch.dict('os.environ',{'SOFATV_FFMPEG':shutil.which('ffmpeg')}):
                worker.start();worker.join(10)
            self.assertFalse(worker.is_alive())
            result=self.timers.get(ident);files=self.timers.files(result)
            self.assertTrue(files,result['message'])
            probe=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_name',
                '-of','json',str(files[0])],capture_output=True,text=True,check=True)
            self.assertIn('h264',probe.stdout)
            self.assertGreater(result['bytes'],0)
        finally:
            worker.stop_event.set();worker.join(5)
            server.shutdown();server.server_close();server_thread.join()


if __name__=='__main__':unittest.main()
