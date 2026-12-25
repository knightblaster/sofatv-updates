"""Native replay adapter selection and initial-control lifetime; no Kodi launch."""
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch
import test_service_contract as contracts
from resources.lib.timeshift import TimeshiftError


class ReplayInputstreamTests(unittest.TestCase):
    def setUp(self):
        contracts.PlayerTests.setUp(self)
        self.runtime=self.player.tune.__globals__['xbmc']
        self.flags={'System.HasAddon(inputstream.adaptive)':True,'Player.Paused':False}
        self.runtime.getCondVisibility=lambda key:self.flags.get(key,False)
        self.player.store.config=lambda:{'format':'ts'}
        self.player.experience.channel=lambda ident:{'id':str(ident),'name':'Synthetic channel'}
        self.player.experience.remember=lambda ident:None
        self.pauses=[]
        self.player.pause=lambda:self.pauses.append(True)
        self.now=100
        clock=patch.object(self.player.tune.__globals__['time'],'monotonic',lambda:self.now);clock.start();self.addCleanup(clock.stop)

    def acknowledge_seek(self):
        self.player.tick();self.now+=.2;self.player.position+=.2;self.player.tick()

    def addon(self,version='21.5.22'):
        return patch.dict(sys.modules,{'xbmcaddon':SimpleNamespace(Addon=lambda ident:SimpleNamespace(getAddonInfo=lambda key:version))})

    def test_enabled_supported_addon_versions_include_packaging_revision(self):
        for version in ('20.3.18','21.5.22','21.5.22.1','21.5.26.1'):
            with self.subTest(version=version),self.addon(version):
                support=self.player.replay_support();self.assertTrue(support['available']);self.assertEqual(support['version'],version)

    def test_missing_disabled_old_and_unknown_versions_fail_with_safe_upgrade_message(self):
        for version in ('','20.3.17','21.5.21','22.0.0','invalid'):
            with self.subTest(version=version),self.addon(version):
                support=self.player.replay_support();self.assertFalse(support['available']);self.assertIn('2.0 image',support['message']);self.assertIn('App or system updates do not install',support['message'])
        self.flags['System.HasAddon(inputstream.adaptive)']=False
        with self.addon():self.assertFalse(self.player.replay_support()['available'])

    def test_replay_selects_adaptive_reader_and_retry_retains_it_and_position(self):
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay-1.m3u8',17)
        properties=self.player.last_item.properties
        self.assertEqual(properties['inputstream'],'inputstream.adaptive')
        self.assertEqual(properties['inputstream.adaptive.manifest_type'],'hls')
        self.assertEqual(properties['inputstream.adaptive.play_timeshift_buffer'],'true')
        self.assertNotIn('StartOffset',properties);self.assertTrue(self.player.replay_mode)
        self.player.replay_position=29
        self.player.tune('1',retry=True,url_override='http://127.0.0.1:1234/replay-1.m3u8')
        self.assertEqual(self.player.last_item.properties['inputstream'],'inputstream.adaptive')
        self.assertEqual(self.player.resume_pending,29)

    def test_live_buffer_reader_is_unchanged_and_missing_addon_does_not_replace_live(self):
        self.player.tune('1',url_override='http://127.0.0.1:1234/index.m3u8')
        self.assertNotIn('inputstream',self.player.last_item.properties)
        previous=self.player.last_item;events=list(self.player.events)
        self.flags['System.HasAddon(inputstream.adaptive)']=False
        with self.addon(),self.assertRaises(TimeshiftError):self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.assertIs(self.player.last_item,previous);self.assertEqual(self.player.events,events);self.assertFalse(self.player.replay_mode)

    def test_history_identity_excludes_changing_media_capabilities_on_live_and_replay(self):
        requests=[]
        self.player.play=lambda url,item,**kw:requests.append((url,item))
        for i in range(40):
            url='http://127.0.0.1:%d/private-%d/live-%016x.m3u8'%(8000+i,i,i)
            self.player.tune(str(i+1),url_override=url)
            self.assertEqual(requests[-1][0],url)
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/private/replay-1.m3u8',17)
        self.assertEqual(self.player.resume_pending,17)
        self.assertEqual({item.properties['original_listitem_url'] for url,item in requests},
                         {'plugin://script.sofatv/session/live'})

    def test_history_identity_does_not_use_direct_xtream_path(self):
        self.player.store.config=lambda:{'server':'https://example.org','username':'hidden-user','password':'hidden-pass','format':'ts'}
        self.player.tune('900')
        self.assertEqual(self.player.last_item.properties['original_listitem_url'],'plugin://script.sofatv/session/live')
        self.assertNotIn('inputstream',self.player.last_item.properties)

    def test_recording_and_movie_history_identity_preserves_independent_progress(self):
        url='https://example.org/private-account/media.mp4?auth=private'
        for cloud,kind,offset in [(False,'recording','30'),(True,'cloud','15')]:
            self.player.recording('r-123',url,'A title',cloud=cloud)
            self.assertEqual(self.player.last_item.properties['original_listitem_url'],'plugin://script.sofatv/session/'+kind)
            self.assertEqual(self.player.last_item.properties['StartOffset'],offset)
        for kind in ('vod','episode','catchup'):
            self.player.provider(dict(kind=kind,media_id='123',title='A title',url=url))
            self.assertEqual(self.player.last_item.properties['original_listitem_url'],'plugin://script.sofatv/session/'+kind)
            self.assertEqual(self.player.last_item.properties['StartOffset'],'15.0')

    def test_native_live_selects_adaptive_from_start_without_an_initial_seek(self):
        self.player.tune('1',url_override='http://127.0.0.1:1234/live-1234.m3u8')
        self.assertEqual(self.player.last_item.properties['inputstream'],'inputstream.adaptive')
        self.assertEqual(self.player.last_item.properties['inputstream.adaptive.play_timeshift_buffer'],'true')
        self.assertNotIn('StartOffset',self.player.last_item.properties)
        self.player.onAVStarted();self.player.tick()
        self.assertFalse(any(isinstance(value,tuple) and value[0]=='seek' for value in self.player.events))

    def test_optimistic_wrong_clock_and_caching_cannot_acknowledge_a_replay_seek(self):
        self.player.pause_pending=True
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',22)
        self.player.onAVStarted();self.player.tick();self.player.position=24.9
        self.now+=8;self.player.tick();self.assertEqual(self.player.resume_pending,22);self.assertEqual(self.pauses,[])
        self.assertEqual(self.player.replay_position,22)
        self.flags['Player.Caching']=True;self.player.position=22;self.player.tick()
        self.assertEqual(self.player.resume_pending,22);self.assertEqual(self.pauses,[])
        self.flags['Player.Caching']=False;self.acknowledge_seek()
        self.assertEqual(self.player.resume_pending,0);self.assertEqual(len(self.pauses),1)

    def test_initial_seek_and_pause_wait_for_native_duration_and_confirm_pause(self):
        self.player.pause_pending=True;self.player.duration=0
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.player.onAVStarted()
        self.assertEqual(self.player.resume_pending,17);self.assertTrue(self.player.pause_pending);self.assertEqual(self.pauses,[])
        self.player.duration=25;self.player.tick()
        self.assertEqual(self.player.position,17);self.assertEqual(self.player.resume_pending,17);self.assertEqual(self.pauses,[])
        self.acknowledge_seek();self.assertEqual(self.player.resume_pending,0)
        self.assertEqual(len(self.pauses),1);self.assertTrue(self.player.pause_pending)
        self.player.tick();self.assertEqual(len(self.pauses),1)
        self.flags['Player.Paused']=True;self.player.tick()
        self.assertFalse(self.player.pause_pending);self.player.tick();self.assertEqual(len(self.pauses),1)

    def test_stop_clears_unsettled_initial_controls_before_later_tick(self):
        self.player.pause_pending=True;self.player.duration=0
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.player.onAVStarted();self.player.finish_halt();self.player.duration=30;self.player.tick()
        self.assertFalse(self.player.pause_pending);self.assertEqual(self.player.resume_pending,0);self.assertEqual(self.pauses,[])

    def test_callback_marks_readiness_but_only_service_tick_sends_replay_controls(self):
        self.player.pause_pending=True
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.player.tick();self.assertEqual(self.pauses,[]);self.assertEqual(self.player.position,0)
        self.player.onAVStarted();self.assertEqual(self.pauses,[]);self.assertEqual(self.player.position,0)
        self.player.tick();self.assertEqual(len(self.pauses),0);self.assertEqual(self.player.position,17)
        self.acknowledge_seek();self.assertEqual(len(self.pauses),1)
        self.player.onAVStarted();self.player.tick();self.assertEqual(len(self.pauses),1)

    def test_native_stop_is_distinct_from_natural_saved_replay_end(self):
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.player.onPlayBackEnded();self.assertFalse(self.player.native_stopped.is_set())
        self.assertEqual(self.player.desired,'1');self.assertTrue(self.player.replay_mode)
        self.player.onPlayBackStopped();self.assertTrue(self.player.native_stopped.is_set())
        self.player.finish_halt();self.assertFalse(self.player.native_stopped.is_set())

    def buffered_pause(self):
        source='http://127.0.0.1:1234/capability/live-owned.m3u8'
        self.player.cancel_buffered_resume()
        self.player.desired='1';self.player.current_source=source;self.player.replay_mode=True
        self.player.playing=True;self.player.position=15.841;self.player.duration=50
        self.player.getPlayingFile=lambda:source
        self.flags.update({'Player.Paused':True,'Player.Caching':True})
        self.player.pause=lambda:self.player.events.append(('pause',self.player.position))
        return source

    def test_paused_replay_seeks_actual_frame_before_one_resume_toggle(self):
        source=self.buffered_pause()
        self.flags['Player.Caching']=False  # Actual native state before the v3 failure.
        reset=[False];seek=self.player.seekTime
        def accurate_seek(position):
            seek(position);reset[0]=True
        def native_resume():
            # Model the saved native failure: realtime resume with stale full
            # queues discards read-ahead and jumps 7.515 seconds. A seek to the
            # actual paused frame resets those queues before resume.
            if not reset[0]:self.player.position+=7.515
            self.player.events.append(('pause',self.player.position))
        self.player.seekTime=accurate_seek;self.player.pause=native_resume
        native_resume()
        self.assertAlmostEqual(self.player.position,23.356)
        self.player.position=15.841;self.player.events.clear();reset[0]=False
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.assertEqual(self.player.events,[('seek',15.841)])
        self.now+=.25;self.player.tick();self.now+=.15;self.player.tick()
        self.assertEqual(self.player.events,[('seek',15.841),('pause',15.841)])
        self.assertEqual(self.player.current_source,source);self.assertEqual(self.player.desired,'1')

    def test_running_replay_only_pauses_and_every_owned_paused_resume_restores_frame(self):
        for paused,caching in ((False,True),(False,False),(True,False),(True,True)):
            with self.subTest(paused=paused,caching=caching):
                source=self.buffered_pause();self.player.events.clear()
                self.flags.update({'Player.Paused':paused,'Player.Caching':caching})
                self.assertTrue(self.player.toggle_buffered_pause(source))
                if paused:
                    self.assertEqual(self.player.events,[('seek',15.841)])
                    self.flags['Player.Caching']=False
                    self.now+=.25;self.player.tick();self.now+=.15;self.player.tick()
                self.assertEqual(self.player.events,[('seek',15.841),('pause',15.841)] if paused else [('pause',15.841)])

    def test_healthy_pause_preserves_decoder_queue_when_event_grows(self):
        source=self.buffered_pause()
        self.flags.update({'Player.Caching':False,'Player.Paused':False})
        self.player.duration=33.333
        self.assertTrue(self.player.pause_buffered(source))
        self.player.position=15.95;self.player.duration=58.333
        self.flags['Player.Paused']=True
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.assertEqual(self.player.events,[('pause',15.841),('pause',15.95)])
        self.assertIsNone(self.player._buffered_resume)

    def test_native_edge_at_pause_uses_recovery_even_after_event_grows(self):
        source=self.buffered_pause()
        self.flags.update({'Player.Caching':False,'Player.Paused':False})
        self.player.duration=16.667
        self.assertTrue(self.player.pause_buffered(source))
        self.player.duration=58.333;self.flags['Player.Paused']=True
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.assertEqual(self.player.events,[('pause',15.841),('seek',15.841)])
        for t,pos in ((.10,24.167),(.25,24.167),(.46,16.733),(.49,16.733)):
            self.now=100+t;self.player.position=pos;self.player.tick()
            self.assertEqual(len(self.player.events),2)
        self.now+=.2;self.player.tick();self.player.tick()
        self.assertEqual(self.player.events[-1],('pause',16.733))
        self.assertEqual(len(self.player.events),3)

    def test_short_pause_does_not_seek_into_adaptive_live_delay(self):
        source=self.buffered_pause()
        self.flags['Player.Caching']=False;self.player.duration=20
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.assertEqual(self.player.events,[('pause',15.841)])

    def test_seek_settling_never_resumes_different_or_retired_native_media(self):
        for mode in ('changed','stopped','unpaused','external-file','cancel','second-press'):
            with self.subTest(mode=mode):
                source=self.buffered_pause();self.player.events.clear();self.flags['Player.Caching']=False
                self.assertTrue(self.player.toggle_buffered_pause(source))
                self.now+=.25;self.player.tick()
                if mode=='changed':self.player.desired='2'
                elif mode=='stopped':self.player.playing=False
                elif mode=='unpaused':self.flags['Player.Paused']=False
                elif mode=='external-file':self.player.getPlayingFile=lambda:'other'
                elif mode=='cancel':self.player.cancel_buffered_resume()
                else:self.assertTrue(self.player.toggle_buffered_pause(source))
                self.now+=.25;self.player.tick()
                self.assertIsNone(self.player._buffered_resume)
                self.assertEqual(self.player.events,[('seek',15.841)])

    def test_unsettled_recovery_times_out_paused_without_another_seek(self):
        source=self.buffered_pause();self.flags['Player.Caching']=False
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.player.position=24.167
        for _ in range(18):self.now+=.2;self.player.tick()
        self.assertIsNone(self.player._buffered_resume)
        self.assertEqual(self.player.events,[('seek',15.841)])

        self.assertEqual(self.player.replay_position,15.841)
        self.assertTrue(self.player.toggle_buffered_pause(source))
        self.assertEqual(self.player.events[-1],('seek',15.841))
        self.player.position=24.167
        with patch.object(self.player,'getTime',side_effect=RuntimeError('clock unavailable')):
            self.now+=.35;self.player.tick()
        self.now+=.2;self.player.tick()
        self.assertIsNone(self.player._buffered_resume)
        self.assertEqual(self.player.replay_position,15.841)
        self.player.tune('1',retry=True,url_override=source)
        self.assertEqual(self.player.resume_pending,15.841)
        self.assertIsNone(self.player._recovery_target)

    def test_seek_or_cache_in_progress_invalidates_earlier_observations(self):
        for condition in ('Player.Seeking','Player.Caching'):
            with self.subTest(condition=condition):
                source=self.buffered_pause();self.player.events.clear();self.flags['Player.Caching']=False
                self.assertTrue(self.player.toggle_buffered_pause(source))
                self.now+=.25;self.player.tick()
                self.flags[condition]=True;self.now+=.2;self.player.tick()
                self.flags[condition]=False;self.now+=.2;self.player.tick()
                self.assertEqual(self.player.events,[('seek',15.841)])
                self.now+=.2;self.player.tick()
                self.assertEqual(self.player.events,[('seek',15.841),('pause',15.841)])

    def test_invalid_saved_frame_keeps_replay_paused_without_seek_or_toggle(self):
        for position,total in ((float('nan'),50),(float('inf'),50),(-1,50),(50,50),(51,50),
                               (15,float('inf')),(15,0),(True,50),(15,True)):
            with self.subTest(position=position,total=total):
                source=self.buffered_pause();self.player.events.clear()
                self.flags['Player.Caching']=False
                self.player.position=position;self.player.duration=total
                self.assertFalse(self.player.toggle_buffered_pause(source))
                self.assertEqual(self.player.events,[])

    def test_foreign_changed_stopped_or_nonreplay_owner_cannot_be_seeked_or_toggled(self):
        for change in ('foreign','changed','stopped','nonreplay','racing'):
            with self.subTest(change=change):
                source=self.buffered_pause();self.player.events.clear()
                if change=='foreign':source='https://synthetic.invalid/live-owned.m3u8'
                elif change=='changed':self.player.current_source='http://127.0.0.1:1234/capability/live-other.m3u8'
                elif change=='stopped':self.player.playing=False
                elif change=='nonreplay':self.player.replay_mode=False
                else:
                    def change_source():
                        self.player.current_source='http://127.0.0.1:1234/capability/live-other.m3u8'
                        return 15.841
                    self.player.getTime=change_source
                self.assertFalse(self.player.toggle_buffered_pause(source))
                self.assertEqual(self.player.events,[])

    def test_actual_native_file_change_or_query_error_cannot_seek_or_toggle_a_foreign_player(self):
        native_seek=self.player.seekTime
        for phase in ('before','after-time-query','after-seek','query-error'):
            with self.subTest(phase=phase):
                source=self.buffered_pause();self.player.events.clear()
                native=[source]
                self.player.getPlayingFile=lambda:native[0]
                self.player.getTime=lambda:self.player.position
                self.player.seekTime=native_seek
                seek=self.player.seekTime
                if phase=='before':native[0]='http://127.0.0.1:1234/foreign/live-other.m3u8'
                elif phase=='after-time-query':
                    def switch_during_time_query():
                        native[0]='http://127.0.0.1:1234/foreign/live-other.m3u8'
                        return self.player.position
                    self.player.getTime=switch_during_time_query
                elif phase=='after-seek':
                    def switch_after_owned_seek(position):
                        seek(position);native[0]='http://127.0.0.1:1234/foreign/live-other.m3u8'
                    self.player.seekTime=switch_after_owned_seek
                else:
                    def native_query_failed():raise RuntimeError('Native media has closed')
                    self.player.getPlayingFile=native_query_failed
                # Deliberately leave Python bookkeeping stale in every case.
                self.assertEqual(self.player.current_source,source)
                self.assertFalse(self.player.toggle_buffered_pause(source))
                self.assertEqual(self.player.current_source,source)
                self.assertEqual(self.player.events,[('seek',15.841)] if phase=='after-seek' else [])

    def test_app_handoff_stop_does_not_publish_an_external_native_stop(self):
        with self.addon():self.player.replay('1','http://127.0.0.1:1234/replay.m3u8',17)
        self.player.stop_pending=True;self.player.onPlayBackStopped()
        self.assertFalse(self.player.native_stopped.is_set())

    def test_error_followed_by_stop_keeps_live_reconnect_owner(self):
        self.player.tune('1',url_override='http://127.0.0.1:1234/index.m3u8')
        self.player.onPlayBackError();self.player.onPlayBackStopped()
        self.assertFalse(self.player.native_stopped.is_set());self.assertEqual(self.player.desired,'1')
        self.player.tick();self.assertEqual(self.player.attempt,1);self.assertGreater(self.player.retry_at,0)


if __name__=='__main__':unittest.main()
