"""Execute production service closures and branches with native edges stubbed.

SQLite profiles/timers and the household reservation state machine are real;
these tests never start Kodi, connect a provider, or open a block device.
"""
import ast
import importlib.util
import json
from pathlib import Path
import queue
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
import test_service_contract as contracts
from resources.lib.provider_media import ProviderMedia
from resources.lib.companion import Companion
from resources.lib.pairing import PairingGate
from resources.lib.recording import RecordingError
from resources.lib.ota import UpdateError
from resources.lib.cloud import CloudError
from resources.lib.maintenance import MaintenanceError

SERVICE=ROOT/'addons/script.sofatv/service.py'


class ReplayBuffer:
    def __init__(self,ready=True,pressure=False):
        self.alive=True;self.ready_value=ready;self.pressure=pressure;self.error=''
        self.source_disabled=threading.Event();self.started=[]
        self.media=SimpleNamespace(url=lambda:'http://127.0.0.1:9999/live.m3u8')
        self.process=SimpleNamespace(poll=lambda:0 if self.pressure else None)
        self.replay_url='http://127.0.0.1:9999/replay-owned.m3u8'
    def ready(self):return self.alive and self.ready_value and not self.pressure
    def replay_status(self):return {'pressure':self.pressure,'paused_capture':self.pressure,'message':'Your place is saved'}
    def replay(self,**kwargs):return {'url':'http://127.0.0.1:9999/replay.m3u8','position':9,'total':12}
    def replay_from_native(self,position,delta=0):return self.replay()
    def pause_native(self,position):return self.replay()
    def native_live(self):return self.media.url()
    def release_live(self):pass
    def close(self):self.alive=False
    def stop(self,**kwargs):self.alive=False
    def tick(self):pass
    def release_replay(self):self.pressure=False


class ServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        contracts.ServiceTests.setUp(self)
        self.playing=[False];self.calls=[];self.notices=[]
        self.player.provider_id=None;self.player.provider_kind=None;self.player.current_source=None
        self.player.cloud_recording=False;self.player.pause_pending=False;self.player.replay_mode=False
        self.player.replay_support=lambda:{'available':True,'message':''}
        self.player.isPlaying=lambda:self.playing[0];self.player.isPlayingVideo=lambda:self.playing[0]
        self.player.getTime=lambda:9
        self.player.cancel_buffered_resume=Mock()
        def pause_buffered(url):
            self.assertEqual(url,self.env['shifts'][self.player.desired].replay_url)
            self.player.pause()
            return True
        self.player.pause_buffered=pause_buffered
        self.player.stopped.set()
        def finish():
            self.player.desired=None;self.player.recording_id=None;self.player.provider_id=None
            self.player.provider_kind=None;self.player.current_source=None;self.player.stopped.set()
        def halt(asynchronous=False):
            self.calls.append(('halt',asynchronous));self.player.desired=None
            if asynchronous:self.player.stopped.clear()
            else:self.playing[0]=False;finish()
        def tune(ident,**kwargs):
            self.calls.append(('tune',str(ident),kwargs));self.player.desired=str(ident);self.playing[0]=True
            self.player.current_source=kwargs.get('url_override')
        def replay(ident,url,position):
            self.calls.append(('replay',str(ident),position,self.player.pause_pending))
            self.player.desired=str(ident);self.player.current_source=url;self.player.replay_mode=True
        def provider(descriptor,resume=True):
            self.calls.append(('provider',descriptor['media_id']));self.player.provider_id=descriptor['media_id']
            self.player.provider_kind=descriptor['kind'];self.playing[0]=True
        self.player.halt=halt;self.player.finish_halt=finish;self.player.tune=tune
        self.player.replay=replay;self.player.provider=provider;self.player.pause=lambda:self.calls.append(('pause',))
        self.env.update({'threading':threading,'queue':queue,'CloudError':CloudError,'MaintenanceError':MaintenanceError,'UpdateError':UpdateError,
            'stop_worker':threading.Event(),'work_queue':queue.Queue(),'work_results':queue.Queue(),'manual_work':threading.Event(),
            'restart_pending':threading.Event(),'cloud':SimpleNamespace(busy=threading.Event()),'app_version':'1.99.1',
            'events':SimpleNamespace(emit=lambda *args,**kwargs:None),'xbmcgui':SimpleNamespace(Dialog=lambda:SimpleNamespace(notification=lambda *args,**kwargs:self.notices.append(args))),
            'system_updates':SimpleNamespace(install=Mock(),rollback=Mock(),reboot_trial=Mock()),'json':json})
        extra=[node for node in self.run_ast.body if isinstance(node,ast.FunctionDef) and node.name in ('return_live','switch_buffer','operation_loop','system_update_idle')]
        exec(compile(ast.Module(body=extra,type_ignores=[]),str(SERVICE),'exec'),self.env)

    def tearDown(self):contracts.ServiceTests.tearDown(self)

    def test_stop_during_submitted_local_open_never_probes_native_and_waits_for_callback(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.current_source=buffer.media.url();self.player.stopped.clear()
        self.env['household'].request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        self.player.isPlaying=lambda:(_ for _ in ()).throw(AssertionError('Native getter entered while local open is outstanding'))
        self.assertFalse(self.env['stop_playback']());self.assertEqual(self.calls,[('halt',True)])
        self.assertTrue(buffer.alive);self.assertIn('channel:1',self.env['held_provider_keys'])
        self.env['finish_stop']();self.assertTrue(buffer.alive)
        self.player.stopped.set();self.env['finish_stop']()
        self.assertFalse(buffer.alive);self.assertEqual(self.env['held_provider_keys'],set())
        self.assertFalse(self.env['pending_stop'][0])

    def test_stop_after_completed_local_playback_cleans_up_without_an_idle_callback(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.current_source=buffer.media.url();self.player.stopped.set()
        self.playing[0]=False
        self.assertTrue(self.env['stop_playback']());self.assertEqual(self.calls,[('halt',False)])
        self.assertFalse(buffer.alive);self.assertFalse(self.env['pending_stop'][0])

    def test_missing_native_replay_dependency_preserves_live_source_before_stop(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.playing[0]=True;self.player.stopped.clear()
        self.player.replay_support=lambda:{'available':False,'message':'Install the SofaTV 2.0 system update.'}
        with patch.object(buffer,'replay') as replay,self.assertRaisesRegex(contracts.TimeshiftError,'system update'):
            self.env['switch_buffer']('1','replay',paused=True)
        replay.assert_not_called();self.assertEqual(self.calls,[])
        self.assertTrue(buffer.alive);self.assertFalse(self.env['pending_stop'][0]);self.assertIsNone(self.env['pending_open'][0])

    def test_first_pause_without_native_dependency_keeps_direct_live_and_preferences(self):
        self.player.desired='1';self.playing[0]=True;before=self.env['experience'].prefs()
        self.player.replay_support=lambda:{'available':False,'message':'Install the SofaTV 2.0 system update.'}
        opening=Mock();self.env['open_live']=opening
        self.env['cmd']={'kind':'timeshift-pause','payload':''}
        self.execute(self.branch("cmd['kind'] == 'timeshift-pause'").body)
        opening.assert_not_called();self.assertEqual(self.env['experience'].prefs(),before)
        self.assertTrue(self.playing[0]);self.assertFalse(self.player.pause_pending);self.assertIn('system update',self.notices[-1][1])

    def test_native_stop_releases_buffer_and_live_lease_but_natural_replay_end_keeps_them(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer;self.env['held_provider_keys'].add('channel:1')
        self.player.desired='1';self.player.replay_mode=True;self.player.stopped.set();self.playing[0]=False
        self.player.native_stopped=threading.Event()
        self.env['finish_stop']()
        self.assertTrue(buffer.alive);self.assertIn('channel:1',self.env['held_provider_keys']);self.assertEqual(self.calls,[])
        self.player.native_stopped.set();self.env['finish_stop']()
        self.assertFalse(buffer.alive);self.assertEqual(self.env['held_provider_keys'],set());self.assertNotIn('1',self.env['shifts'])
        self.assertIsNone(self.player.desired);self.assertEqual(self.calls,[('halt',False)])

    def branch(self,marker):
        normalized=lambda value:value.replace('(','').replace(')','')
        return next(node for node in ast.walk(self.run_ast) if isinstance(node,ast.If) and normalized(ast.unparse(node.test)).startswith(normalized(marker)))

    def execute(self,nodes):
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(SERVICE),'exec'),self.env)

    def paired_pending(self):
        runtime=self.env['household'];runtime._paired=True;tick=[0.0];runtime.clock=lambda:tick[0]
        runtime.household.peers=lambda:[{'device':'peer'}];runtime.household.sync=lambda:None
        runtime.household.claim_provider=lambda *args,**kwargs:{'ok':False,'reason':'Other TV uses the connection'}
        runtime.household.release_provider=lambda *args,**kwargs:None
        return runtime,tick

    def provider_descriptor(self):
        ProviderMedia(self.store)
        with self.store.connect() as db:
            from resources.lib.experience import account
            db.execute('INSERT OR REPLACE INTO provider_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (account(self.store),'vod','9','Synthetic film','1','','2026',100,'mp4','',0,0,int(time.time())))
        return {'kind':'vod','id':'9','media_id':'vod:9','title':'Synthetic film','url':'https://provider.invalid/movie/u/p/9.mp4','mime_type':'video/mp4'}

    def test_pending_household_lease_starts_no_tuner_and_stop_releases_pending_key(self):
        runtime,tick=self.paired_pending()
        self.env['open_live']('1');runtime.step()
        self.assertIsNotNone(self.env['pending_household'][0]);self.assertFalse(self.env['box_idle']())
        self.assertFalse(any(call[0]=='tune' for call in self.calls));self.assertFalse(runtime.live_allowed('channel:1'))
        self.env['stop_playback']()
        self.assertIsNone(self.env['pending_household'][0]);self.assertEqual(self.env['held_provider_keys'],set())
        self.assertEqual(runtime.status(),[])

    def test_lease_approval_rechecks_profile_before_starting_and_clears_denied_selection(self):
        runtime,tick=self.paired_pending();self.env['open_live']('1')
        self.env['experience'].set_pin('1234')
        profiles=self.env['experience'].profiles;child=profiles.create('Child',{'blocked_channels':['1']},pin='1234');profiles.activate(child['id'],pin='1234')
        runtime.household.claim_provider=lambda *args,**kwargs:{'ok':True};runtime.step()
        self.execute(self.branch('pending_household[0] and not pending_stop[0]').body)
        self.assertFalse(any(call[0]=='tune' for call in self.calls));self.assertIsNone(self.env['pending_household'][0])
        self.assertEqual(self.env['held_provider_keys'],set());self.assertEqual(runtime.status(),[])

    def test_provider_waits_for_native_local_stop_before_source_cleanup_and_new_lease(self):
        descriptor=self.provider_descriptor();buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.current_source=buffer.media.url();self.playing[0]=True
        runtime=self.env['household'];runtime.request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        self.env['open_provider'](descriptor)
        self.assertTrue(buffer.alive);self.assertTrue(self.env['pending_stop'][0])
        self.assertFalse(any(call[0]=='provider' for call in self.calls));self.assertFalse(runtime.live_allowed('provider:vod:9'))
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertFalse(buffer.alive);self.assertEqual([call for call in self.calls if call[0]=='provider'],[('provider','vod:9')])
        self.assertFalse(runtime.live_allowed('channel:1'));self.assertTrue(runtime.live_allowed('provider:vod:9'))

    def test_provider_natural_end_releases_reservation_and_unblocks_idle(self):
        runtime=self.env['household'];runtime.request_live('provider:vod:9');self.env['held_provider_keys'].add('provider:vod:9')
        self.player.provider_id='vod:9';self.player.provider_kind='vod';self.player.stopped.set()
        self.env['finish_stop']()
        self.assertIsNone(self.player.provider_id);self.assertEqual(runtime.status(),[]);self.assertTrue(self.env['box_idle']())

    def test_pressure_recovery_handshake_never_marks_saved_replay_failed_or_deletes_pins(self):
        buffer=ReplayBuffer(pressure=True);buffer.source_disabled.set();self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.current_source=buffer.media.url();self.playing[0]=True
        section=self.branch('time.monotonic() >= next_buffer')
        loop=next(node for node in section.body if isinstance(node,ast.For) and isinstance(node.target,ast.Name) and node.target.id=='buffer')
        failed=next(node for node in section.body if isinstance(node,ast.If) and ast.unparse(node.test).startswith('player.desired in shifts'))
        self.execute([loop,failed])
        self.assertTrue(buffer.alive);self.assertEqual(buffer.error,'');self.assertFalse(buffer.source_disabled.is_set())
        self.assertFalse(self.env['pending_stop'][0]);self.assertFalse(any(call[0]=='halt' for call in self.calls))

    def test_full_buffer_go_live_retains_old_http_until_stop_callback_then_starts_one_new_capture(self):
        buffer=ReplayBuffer(pressure=True);self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.current_source=buffer.media.url();self.playing[0]=True
        self.env['experience'].set_prefs(timeshift=True);created=[]
        class NewBuffer(ReplayBuffer):
            def __init__(self,*args):super().__init__(ready=False);created.append(self)
            def start(self,config,ident):self.started.append(ident)
        self.env['Timeshift']=NewBuffer
        self.env['return_live']()
        self.assertTrue(buffer.alive);self.assertEqual(created,[]);self.assertTrue(self.env['pending_stop'][0])
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertFalse(buffer.alive);self.assertEqual(len(created),1);self.assertEqual(created[0].started,['1'])
        self.assertEqual(self.env['pending_live'][0][0],'1')

    def test_pause_while_native_live_pins_event_and_pauses_without_seek_stop_or_play(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.playing[0]=True
        self.env['cmd']={'kind':'timeshift-pause','payload':''}
        self.execute(self.branch("cmd['kind'] == 'timeshift-pause'").body)
        self.assertEqual(self.calls,[('pause',)]);self.assertTrue(buffer.alive)
        self.assertFalse(self.env['pending_stop'][0]);self.assertTrue(self.player.replay_mode)
        self.assertIs(self.env['shifts']['1'],buffer)

    def test_go_live_keeps_actual_event_capability_until_native_stopped_and_keeps_one_producer(self):
        from urllib.request import urlopen
        from urllib.error import HTTPError
        from resources.lib.timeshift import Timeshift
        buffer=Timeshift(self.timers,self.env['experience'].prefs,ffmpeg='/bin/true')
        class Producer:
            done=False
            def poll(self):return 0 if self.done else None
            def terminate(self):self.done=True
            def wait(self,timeout=None):return 0
        producer=Producer();buffer.process=producer;buffer.directory=self.path/'segments';buffer.directory.mkdir()
        lines=['#EXTM3U']
        for number in range(8):
            name='part-%08d.ts'%number;(buffer.directory/name).write_bytes(b'G'*188)
            lines+=['#EXTINF:3,',name]
        (buffer.directory/'capture.m3u8').write_text('\n'.join(lines)+'\n')
        buffer.media.set(buffer.directory,buffer.manifest);event=buffer.replay(delta_from_live=-6)['url']
        self.env['shifts']['1']=buffer;self.player.desired='1';self.player.current_source=event;self.player.replay_mode=True;self.playing[0]=True
        runtime=self.env['household'];runtime.request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        try:
            with patch.object(runtime,'request_live',wraps=runtime.request_live) as request:
                self.env['return_live']()
                with urlopen(event,timeout=3) as response:self.assertIn(b'#EXT-X-PLAYLIST-TYPE:EVENT',response.read())
                self.env['finish_stop']()
                self.assertTrue(buffer.replay_active);self.assertIs(buffer.process,producer);self.assertFalse(producer.done)
                self.assertEqual(self.calls,[('halt',True)]);self.assertTrue(runtime.live_allowed('channel:1'))
                self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
                self.assertIs(self.env['shifts']['1'],buffer);self.assertIs(buffer.process,producer);self.assertFalse(producer.done)
                self.assertEqual(self.calls[-1][0],'tune');self.assertFalse(buffer.replay_active)
                with self.assertRaises(HTTPError):urlopen(event,timeout=3)
                with urlopen(buffer.media.url(),timeout=3) as response:self.assertIn(b'#EXTM3U',response.read())
                request.assert_not_called();self.assertTrue(runtime.live_allowed('channel:1'))
        finally:buffer.close();self.env['shifts'].clear()

    def test_stop_cancels_pending_replay_before_callback_then_releases_its_buffer_and_lease(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer;self.player.desired='1';self.playing[0]=True
        runtime=self.env['household'];runtime.request_live('channel:1');self.env['held_provider_keys'].add('channel:1')
        self.env['switch_buffer']('1','replay',delta=-6,paused=True)
        self.env['stop_playback']();self.assertIsNone(self.env['pending_open'][0]);self.assertTrue(buffer.alive)
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertFalse(buffer.alive);self.assertNotIn('1',self.env['shifts']);self.assertFalse(runtime.live_allowed('channel:1'))
        self.assertFalse(any(call[0]=='replay' for call in self.calls))

    def test_seek_from_live_waits_for_stop_callback_without_replacing_its_capture(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer;self.player.desired='1';self.playing[0]=True
        producer=buffer.process;self.env['cmd']={'kind':'timeshift-seek','payload':'-6'}
        self.execute(self.branch("cmd['kind'] == 'timeshift-seek'").body)
        self.assertEqual(self.calls,[('halt',True)]);self.assertIs(buffer.process,producer)
        self.playing[0]=False;self.player.stopped.set();self.env['finish_stop']()
        self.assertEqual(self.calls[-1],('replay','1',9,False));self.assertIs(self.env['shifts']['1'],buffer)

    def test_pause_during_new_buffer_warmup_is_preserved_into_event_open(self):
        self.env['experience'].set_prefs(timeshift=True)
        self.player.pause_pending=True;buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.env['pending_live'][0]=('1',time.monotonic()+30)
        self.execute(self.branch('pending_live[0] and not pending_stop[0]').body)
        self.assertEqual(self.calls,[('replay','1',9,True)]);self.assertIsNone(self.env['pending_live'][0])

    def test_owned_replay_pause_dispatches_guarded_player_without_stop_reopen_or_capture_change(self):
        buffer=ReplayBuffer();self.env['shifts']['1']=buffer
        self.player.desired='1';self.player.replay_mode=True;self.player.current_source=buffer.replay_url
        self.player.toggle_buffered_pause=Mock(return_value=True);self.playing[0]=True
        self.env['cmd']={'kind':'timeshift-pause','payload':''}
        self.execute(self.branch("cmd['kind'] == 'timeshift-pause'").body)
        self.player.toggle_buffered_pause.assert_called_once_with(buffer.replay_url)
        self.assertEqual(self.calls,[]);self.assertIs(self.env['shifts']['1'],buffer);self.assertTrue(buffer.alive)

    def run_operation(self,kind):
        outer=self
        class OneJob:
            used=False
            def get(inner,timeout=None):
                if inner.used:outer.env['stop_worker'].set();raise queue.Empty()
                inner.used=True;return kind,'',0
        self.env['work_queue']=OneJob();self.env['stop_worker'].clear();self.env['operation_loop']()

    def test_system_install_blocks_playback_pending_reservation_and_upload_without_reboot(self):
        for busy in ('playback','lease','upload','timer'):
            with self.subTest(busy=busy):
                self.playing[0]=busy=='playback';self.env['pending_household'][0]=('live','1',True,'channel:1') if busy=='lease' else None
                self.env['cloud'].busy.set() if busy=='upload' else self.env['cloud'].busy.clear()
                with patch.object(self.timers,'busy',return_value=busy=='timer'):
                    self.run_operation('install-system-update')
                self.env['system_updates'].install.assert_not_called();self.env['system_updates'].reboot_trial.assert_not_called()
                self.assertFalse(self.env['restart_pending'].is_set());self.assertFalse(self.env['manual_work'].is_set())

    def test_system_idle_install_supplies_live_busy_guard_and_reboots_only_after_verification(self):
        order=[]
        def install(app_version,allowed):
            self.assertTrue(allowed());self.playing[0]=True;self.assertFalse(allowed());self.playing[0]=False
            order.append('verified')
        self.env['system_updates'].install=install
        self.env['system_updates'].reboot_trial=lambda:order.append('trial reboot')
        self.run_operation('install-system-update')
        self.assertEqual(order,['verified','trial reboot']);self.assertTrue(self.env['restart_pending'].is_set())
        self.assertEqual(self.store.meta('system_maintenance'),'rebooting')

    def test_system_install_that_becomes_busy_after_prepare_defers_restart_and_can_retry_idle(self):
        prepared=[]
        def install(app_version,allowed):
            self.assertTrue(allowed());prepared.append(True);self.playing[0]=True
        self.env['system_updates'].install=install
        self.run_operation('install-system-update')
        self.env['system_updates'].reboot_trial.assert_not_called()
        self.assertEqual(prepared,[True]);self.assertIn('Restart deferred',self.store.meta('system_update_status'))
        self.assertFalse(self.env['restart_pending'].is_set());self.assertEqual(self.store.meta('system_maintenance'),'')
        self.playing[0]=False
        self.env['system_updates'].install=lambda version,allowed:self.assertTrue(allowed())
        self.run_operation('install-system-update')
        self.env['system_updates'].reboot_trial.assert_called_once()

    def test_active_remote_coordinator_reservation_prevents_system_prepare(self):
        household=self.env['household'].household
        now=int(time.time())
        with self.store.connect() as db:
            db.execute('INSERT INTO household_claims VALUES(?,?,?,?,?)',('provider','provider:remote','remote-tv',now+120,'{}'))
        self.run_operation('install-system-update')
        self.env['system_updates'].install.assert_not_called();self.env['system_updates'].reboot_trial.assert_not_called()
        self.assertEqual(self.store.meta('system_maintenance'),'');self.assertFalse(self.env['restart_pending'].is_set())

    def test_new_remote_reservation_during_prepare_defers_restart(self):
        def install(version,allowed):
            self.assertTrue(allowed())
            # Model an already admitted remote activity becoming visible after
            # preparation; the post-write gate must not trust its earlier view.
            with self.store.connect() as db:
                db.execute('INSERT INTO household_claims VALUES(?,?,?,?,?)',('provider','provider:remote','remote-tv',int(time.time())+120,'{}'))
        self.env['system_updates'].install=install
        self.run_operation('install-system-update')
        self.env['system_updates'].reboot_trial.assert_not_called()
        self.assertIn('Restart deferred',self.store.meta('system_update_status'))

    def test_native_and_buffer_producer_starts_are_refused_after_final_reboot_commit(self):
        self.env['system_reboot_committed'].set();callback=Mock()
        self.assertFalse(self.env['start_video'](callback,'url'));callback.assert_not_called()
        self.env['experience'].set_prefs(timeshift=True);factory=Mock();self.env['Timeshift']=factory
        self.env['start_live']('1');factory.assert_not_called()
        self.assertFalse(any(call[0] in ('tune','provider','replay') for call in self.calls))

    def test_late_local_play_and_record_commands_are_rejected_but_stop_remains_available(self):
        self.env['system_reboot_committed'].set();stop=Mock();opened=Mock()
        self.env['stop_playback']=stop;self.env['open_live']=opened
        kinds=('play','play-recording','play-provider','play-catchup','play-cloud','record-now','go-live')
        self.env['commands']=[{'kind':kind,'payload':'1'} for kind in kinds]+[{'kind':'stop','payload':''}]
        command_loop=next(node for node in ast.walk(self.run_ast) if isinstance(node,ast.For) and isinstance(node.target,ast.Name) and node.target.id=='cmd')
        self.execute([command_loop]);opened.assert_not_called();stop.assert_called_once()
        self.assertEqual(len(self.notices),len(kinds));self.assertEqual(self.env['work_queue'].qsize(),0)

    def test_prepared_play_results_cannot_start_native_video_after_commit(self):
        self.env['system_reboot_committed'].set();provider=Mock();recording=Mock()
        self.env['open_provider']=provider;self.player.recording=recording
        self.env['work_results'].put(('provider-play',{'id':'9'},0));self.env['work_results'].put(('cloud-play',{'id':'cloud'},0))
        result_loop=next(node for node in ast.walk(self.run_ast) if isinstance(node,ast.While) and ast.unparse(node.test)=='not work_results.empty()')
        self.execute([result_loop]);provider.assert_not_called();recording.assert_not_called()
        self.assertTrue(self.env['work_results'].empty())

    def test_recorder_tick_is_suspended_only_during_final_reboot_admission_barrier(self):
        self.env['system_reboot_committed'].set();tick=Mock();self.recorder.tick=tick
        branch=self.branch('time.monotonic() >= next_recording')
        self.execute(branch.body);tick.assert_not_called()
        self.env['system_reboot_committed'].clear();self.execute(branch.body);tick.assert_called_once()

    def test_final_idle_check_and_reboot_serialize_against_a_late_native_start(self):
        inside=threading.Event();release=threading.Event();callback=Mock();outcomes=[]
        def reboot():
            self.assertEqual(self.store.meta('system_maintenance'),'rebooting')
            self.assertTrue(self.env['system_reboot_committed'].is_set());inside.set();release.wait(2)
        self.env['system_updates'].reboot_trial=reboot
        operation=threading.Thread(target=lambda:self.run_operation('install-system-update'));operation.start()
        self.assertTrue(inside.wait(2))
        started=threading.Event()
        def late_start():
            started.set();outcomes.append(self.env['start_video'](callback,'url'))
        late=threading.Thread(target=late_start);late.start();self.assertTrue(started.wait(1))
        try:
            callback.assert_not_called();self.assertEqual(outcomes,[])
        finally:release.set();operation.join(2);late.join(2)
        self.assertFalse(operation.is_alive());self.assertFalse(late.is_alive())
        callback.assert_not_called();self.assertEqual(outcomes,[False])

    def test_timer_added_during_long_prepare_defers_restart_and_survives_for_recording(self):
        created=[]
        def install(version,allowed):
            self.assertTrue(allowed());now=int(time.time())
            created.append(self.timers.schedule(self.store.channel('1'),'New due timer',now+30,now+300,self.config,before=0,after=0))
        self.env['system_updates'].install=install;self.run_operation('install-system-update')
        self.env['system_updates'].reboot_trial.assert_not_called()
        self.assertEqual(self.timers.get(created[0])['state'],'scheduled');self.assertFalse(self.env['system_reboot_committed'].is_set())

    def test_direct_timer_scheduler_refuses_admission_after_reboot_flag_commit(self):
        self.store.set_meta('system_maintenance','rebooting');now=int(time.time())
        with self.assertRaisesRegex(RecordingError,'system is restarting'):
            self.timers.schedule(self.store.channel('1'),'Too late',now+30,now+300,self.config,before=0,after=0)
        self.assertEqual(self.timers.list(),[])

    def test_phone_status_is_explicitly_authenticated_read_and_no_push_subscription_is_accepted(self):
        companion=Companion(self.store,PairingGate(),health=lambda:{'ready':True,'password':'MUST_NOT_ESCAPE'})
        self.assertEqual(companion.dispatch('GET','/api/companion/status',{})[0],401)
        token,csrf=companion.sessions.issue('default')
        headers={'Authorization':'Bearer '+token}
        status,value,_=companion.dispatch('GET','/api/companion/status',headers)
        self.assertEqual(status,200);self.assertTrue(value['health']['ready']);self.assertNotIn('MUST_NOT_ESCAPE',json.dumps(value))
        self.assertEqual(companion.dispatch('GET','/api/companion/push-subscription',headers)[0],404)


if __name__=='__main__':unittest.main()
