"""Viewer cleanup and native timing renewal preserve recording-owned capture."""
from types import SimpleNamespace
import time
import unittest
import test_v20_service as fixtures
import test_native_live_v20 as buffers
from resources.lib import timeshift as candidate

class SharedReplayTests(unittest.TestCase):
    setUp=fixtures.ServiceIntegrationTests.setUp
    tearDown=fixtures.ServiceIntegrationTests.tearDown
    branch=fixtures.ServiceIntegrationTests.branch
    execute=fixtures.ServiceIntegrationTests.execute
    def real_buffer(self):
        buffer=candidate.Timeshift(self.timers,self.env['experience'].prefs,ffmpeg='/bin/true')
        buffer.directory=self.path/'candidate-segments';buffer.directory.mkdir();buffer.process=buffers.RunningCapture()
        lines=['#EXTM3U','#EXT-X-TARGETDURATION:3']
        for number in range(8):
            name='part-%08d.ts'%number;(buffer.directory/name).write_bytes(b'G'*188)
            lines+=['#EXT-X-PROGRAM-DATE-TIME:2026-12-08T12:00:%02d+00:00'%(number*3),'#EXTINF:3,',name]
        (buffer.directory/'capture.m3u8').write_text('\n'.join(lines)+'\n');buffer.media.set(buffer.directory,buffer.manifest)
        self.env['shifts']['1']=buffer;self.addCleanup(buffer.close)
        return buffer
    def fetch(self,url):
        from urllib.request import build_opener,ProxyHandler
        with build_opener(ProxyHandler({})).open(url,timeout=3) as response:return response.read().decode()
    def test_viewer_stop_retires_native_pins_but_preserves_shared_recorder_producer(self):
        from urllib.error import HTTPError
        buffer=self.real_buffer();url=buffer.native_live();self.fetch(url);buffer.pause_native(1)
        producer=buffer.process;now=int(time.time())
        ident=self.timers.schedule(self.store.channel('1'),'Shared capture',now+1,now+300,self.store.config(),before=0,after=0)
        self.timers.update(ident,state='recording');self.recorder.workers[ident]=SimpleNamespace(row=self.timers.get(ident))
        self.player.desired='1';self.player.current_source=url;self.player.replay_mode=True;self.playing[0]=True
        self.env['household'].request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        self.assertFalse(self.env['stop_playback']());self.assertIn('#EXT-X-PLAYLIST-TYPE:EVENT',self.fetch(url));self.assertTrue(buffer.replay_paths)
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertIs(buffer.process,producer);self.assertIsNone(producer.poll());self.assertIs(self.env['shifts']['1'],buffer)
        self.assertFalse(buffer.replay_paths);self.assertFalse(buffer.replay_active);self.assertEqual(buffer.media.playlists,{})
        with self.assertRaises(HTTPError):self.fetch(url)
        self.assertIn('#EXTM3U',self.fetch(buffer.media.url()));self.assertEqual(self.env['held_provider_keys'],set())
    def test_larger_gop_renews_only_native_capability_after_stopped_callback(self):
        from urllib.error import HTTPError
        buffer=self.real_buffer();old=buffer.native_live();body=self.fetch(old);producer=buffer.process
        name='part-00000008.ts';(buffer.directory/name).write_bytes(b'G'*188)
        p=buffer.directory/'capture.m3u8';p.write_text(p.read_text().replace('#EXT-X-TARGETDURATION:3','#EXT-X-TARGETDURATION:9')+'#EXT-X-PROGRAM-DATE-TIME:2026-12-08T12:00:24+00:00\n#EXTINF:9,\n'+name+'\n')
        self.assertEqual(self.fetch(old),body);self.assertTrue(buffer.replay_status()['refresh_live'])
        self.player.desired='1';self.player.current_source=old;self.playing[0]=True
        self.env['household'].request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        self.env['active_buffer']=buffer
        branch=self.branch('active_buffer and not player.replay_mode')
        self.execute(branch.body);self.assertEqual(self.calls,[('halt',True)]);self.assertEqual(self.fetch(old),body)
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertIs(buffer.process,producer);self.assertIsNone(producer.poll());new=self.player.current_source
        self.assertNotEqual(new,old);self.assertIn('#EXT-X-TARGETDURATION:9',self.fetch(new));self.assertFalse(buffer.replay_status()['refresh_live'])
        with self.assertRaises(HTTPError):self.fetch(old)
        self.assertEqual(self.env['held_provider_keys'],{'channel:1'})


if __name__=='__main__':unittest.main()
