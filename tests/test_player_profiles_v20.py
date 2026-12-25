"""Late native callbacks remain scoped to the viewer who opened the media."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'));sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
import test_service_contract as contracts
from resources.lib.core import Store
from resources.lib.experience import Experience
from resources.lib.profiles import Profiles
from resources.lib.recording import Timers
from resources.lib.library import Library


class PlaybackViewerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.store=Store(self.root/'profile');self.config={'server':'https://synthetic.invalid','username':'qa','password':'qa'}
        self.store.save_config(self.config);self.store.replace_catalog([('1','TV')],[('1','Synthetic TV','1','epg',1)])
        self.ex=Experience(self.store);self.profiles=Profiles(self.store)
        self.a=self.profiles.create('Viewer A');self.b=self.profiles.create('Viewer B');self.profiles.activate(self.a['id'])
        self.a_ex=Experience(self.store,self.a['id']);self.b_ex=Experience(self.store,self.b['id'])
        self.timers=Timers(self.store);drive=self.root/'drive';drive.mkdir();self.timers.set_folder(drive)
        self.library=Library(self.store,self.timers);now=int(time.time())
        self.ident=self.timers.schedule(self.store.channel('1'),'Synthetic recording',now+100,now+300,self.config,before=0,after=0)
        self.store.take_commands();self.builtins=[]
        runtime=SimpleNamespace(Player=contracts.FakeKodiPlayer,executebuiltin=lambda *args:self.builtins.append(args),getCondVisibility=lambda key:False)
        spec=importlib.util.spec_from_file_location('resources.lib.player_viewer_under_test',ROOT/'addons/script.sofatv/resources/lib/player.py')
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'xbmc':runtime,'xbmcgui':SimpleNamespace(ListItem=contracts.ListItem)}):spec.loader.exec_module(module)
        self.player=module.TelevisionPlayer(self.store,self.ex,self.library)
        self.player.replay_support=lambda:{'available':True,'message':''}

    def test_recording_late_save_and_async_stop_stay_with_original_viewer(self):
        self.library.set_progress(self.ident,31,200,part=2)
        self.b_ex.set_media_progress('recording',self.ident,83,200)
        self.player.recording(self.ident,'http://127.0.0.1/recording.m3u8','Recording')
        self.assertEqual(self.player.last_item.properties['StartOffset'],'31.0')
        owner=self.player._viewer_experience;library_owner=self.player._viewer_library
        self.profiles.activate(self.b['id']);self.player.onAVStarted();self.player.position=47
        self.player.save_progress();self.player.halt(asynchronous=True)
        self.assertEqual(self.a_ex.media_progress('recording',self.ident)['position'],47)
        self.assertEqual(self.b_ex.media_progress('recording',self.ident)['position'],83)
        self.assertIs(self.player._viewer_experience,owner);self.assertIs(self.player._viewer_library,library_owner)
        self.player.playing=False;self.player.onPlayBackStopped()
        self.assertIs(self.player._viewer_experience,owner,'Owner persists until the service observes native closure')
        self.player.finish_halt();self.assertIsNone(self.player._viewer_experience);self.assertIsNone(self.player._viewer_library)
        self.assertIsNone(self.ex.profile_id);self.assertIsNone(self.library.experience.profile_id)

    def test_cloud_save_and_end_completion_do_not_move_into_new_viewer(self):
        self.a_ex.set_media_progress('cloud','cloud-recording',21,200)
        self.b_ex.set_media_progress('cloud','cloud-recording',88,200)
        self.player.recording('cloud-recording','http://127.0.0.1/cloud.m3u8','Cloud',cloud=True)
        self.assertEqual(self.player.last_item.properties['StartOffset'],'21.0')
        self.profiles.activate(self.b['id']);self.player.position=64;self.player.save_progress()
        self.assertEqual(self.a_ex.media_progress('cloud','cloud-recording')['position'],64)
        self.assertEqual(self.b_ex.media_progress('cloud','cloud-recording')['position'],88)
        self.player.last_position=(198,200);self.player.onPlayBackEnded()
        self.assertEqual(self.a_ex.media_progress('cloud','cloud-recording')['position'],200)
        self.assertEqual(self.b_ex.media_progress('cloud','cloud-recording')['position'],88)
        self.assertEqual(self.player._viewer_experience.profile_id,self.a['id'])

    def test_provider_resume_save_and_end_use_original_viewer(self):
        self.a_ex.set_media_progress('provider','vod:9',37,200);self.b_ex.set_media_progress('provider','vod:9',88,200)
        descriptor={'kind':'vod','id':'9','media_id':'vod:9','title':'Movie','url':'https://synthetic.invalid/movie/qa/qa/9.mp4'}
        self.player.provider(descriptor);self.assertEqual(self.player.last_item.properties['StartOffset'],'37.0')
        self.profiles.activate(self.b['id']);self.player.position=71;self.player.save_progress()
        self.assertEqual(self.a_ex.media_progress('provider','vod:9')['position'],71)
        self.assertEqual(self.b_ex.media_progress('provider','vod:9')['position'],88)
        self.player.last_position=(190,200);self.player.onPlayBackEnded()
        self.assertEqual(self.a_ex.media_progress('provider','vod:9')['position'],200)
        self.assertEqual(self.b_ex.media_progress('provider','vod:9')['position'],88)

    def test_live_started_callback_and_retry_keep_original_recent_history(self):
        self.player.tune('1',url_override='http://127.0.0.1/index.m3u8');owner=self.player._viewer_experience
        self.profiles.activate(self.b['id']);self.player.onAVStarted()
        self.assertEqual([row['id'] for row in self.a_ex.recent()],['1']);self.assertEqual(self.b_ex.recent(),[])
        self.player.tune('1',retry=True,url_override='http://127.0.0.1/index.m3u8');self.player.onAVStarted()
        self.assertIs(self.player._viewer_experience,owner);self.assertEqual(self.b_ex.recent(),[])
        self.assertIsNone(self.ex.profile_id)

    def test_replay_started_callback_captures_viewer_before_profile_change(self):
        self.player.replay('1','http://127.0.0.1/replay.m3u8',10)
        self.profiles.activate(self.b['id']);self.player.onAVStarted()
        self.assertEqual(self.player._viewer_experience.profile_id,self.a['id'])
        self.assertEqual([row['id'] for row in self.a_ex.recent()],['1']);self.assertEqual(self.b_ex.recent(),[])
        self.player.tick()
        self.assertEqual(self.player.position,10)

    def test_active_recording_end_after_profile_switch_does_not_queue_a_new_chase(self):
        self.timers.update(self.ident,state='recording')
        self.player.recording(self.ident,'http://127.0.0.1/recording.m3u8','Recording',resume=False)
        self.profiles.activate(self.b['id']);self.player.last_position=(119,200);self.player.onPlayBackEnded()
        self.assertEqual(self.a_ex.media_progress('recording',self.ident)['position'],200)
        self.assertEqual(self.b_ex.media_progress('recording',self.ident)['position'],0)
        self.assertFalse(any(command['kind']=='play-recording' for command in self.store.take_commands()))

    def test_failed_new_selection_does_not_replace_owner_of_still_playing_media(self):
        self.player.recording(self.ident,'http://127.0.0.1/recording.m3u8','Recording',resume=False)
        owner=self.player._viewer_experience;self.profiles.activate(self.b['id'])
        self.player.tune('999999');self.player.position=54;self.player.save_progress()
        self.assertIs(self.player._viewer_experience,owner)
        self.assertEqual(self.a_ex.media_progress('recording',self.ident)['position'],54)
        self.assertEqual(self.b_ex.media_progress('recording',self.ident)['position'],0)


if __name__=='__main__':unittest.main()
