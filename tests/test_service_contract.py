"""Behavior checks of actual service closures and Kodi player callbacks.

The service closures are executed from their source AST with deterministic
player/buffer edges, rather than comparing source text or reimplementing their
routing. Actual SQLite timers and Recorder.tick enforce the connection budget.
"""
import ast
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'addons/script.sofatv'))
from resources.lib.core import Store,ProviderError
from resources.lib.recording import Timers,Recorder,RecordingError
from resources.lib.timeshift import TimeshiftError
from resources.lib.experience import Experience
from resources.lib.household import HouseholdRuntime

SERVICE=ROOT/'addons/script.sofatv/service.py'


def service_closures(environment):
    tree=ast.parse(SERVICE.read_text());run=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='run')
    names={'box_idle','start_video','active_recordings','clean_shifts','release_playback_resources','finish_stop','stop_playback','source_for','stop_for_recording','open_live','start_live','open_provider','start_provider','open_recording','save_config'}
    nodes=[node for node in run.body if isinstance(node,ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(SERVICE),'exec'),environment)
    return run

class Buffer:
    def __init__(self,ready=True):self.alive=True;self.ready_value=ready;self.media=SimpleNamespace(url=lambda:'http://127.0.0.1:9999/buffer.m3u8')
    def ready(self):return self.alive and self.ready_value
    def close(self):self.alive=False
    def native_live(self):return self.media.url()
    def release_replay(self):pass
    def release_live(self):pass

class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)
        self.store=Store(self.path/'profile');self.config={'server':'https://provider.example','username':'demo','password':'demo','format':'ts'}
        self.store.save_config(self.config);self.store.replace_catalog([('1','TV')],[('1','One','1','one',1),('2','Two','1','two',2)])
        self.timers=Timers(self.store);drive=self.path/'drive';drive.mkdir();self.timers.set_folder(drive)
        self.recorder=Recorder(self.timers);self.player=SimpleNamespace(desired=None,recording_id=None,halt=lambda **kw:None,tune=lambda *args,**kw:None,isPlaying=lambda:False,finish_halt=lambda:None,stopped=threading.Event())
        self.env={'store':self.store,'timers':self.timers,'recorder':self.recorder,'player':self.player,
            'experience':Experience(self.store),'household':HouseholdRuntime(self.store,threading.Event()),
            'pending_household':[None],'held_provider_keys':set(),
            'system_admission_lock':threading.RLock(),'system_reboot_committed':threading.Event(),
            'pending_stop':[False],'pending_open':[None],'stopping_cloud_sessions':[()],'shifts':{},'pending_live':[None],'pending_chase':[None],'local_media':[None],'play_generation':[0],
            'cloud_proxy':SimpleNamespace(clear=lambda *args:None,session_ids=lambda:()),'mutation':threading.RLock(),
            'refresh_requested':threading.Event(),'rules_requested':threading.Event(),'RecordingError':RecordingError,'ProviderError':ProviderError,'TimeshiftError':TimeshiftError,'json':json,
            'time':time}
        self.run_ast=service_closures(self.env)
    def tearDown(self):self.temp.cleanup()
    def test_pending_live_buffer_is_counted_before_a_due_recording_opens_provider_connection(self):
        now=int(time.time());self.timers.schedule(self.store.channel('2'),'Due recording',now+1,now+300,self.config,before=0,after=0)
        buffer=Buffer(ready=False);self.env['shifts']['1']=buffer;self.env['pending_live'][0]=('1',time.monotonic()+30)
        used=[]
        class Worker:
            def __init__(self,timers,row,config,opener):self.row=row;self.config=config;self.stop_event=threading.Event()
            def start(self):used.append(int(buffer.alive)+int(not self.config.get('_source_url')))
            def is_alive(self):return True
            def join(self):pass
        # Execute the real tick call from the service loop with the actual Recorder.
        tick=next(node for node in ast.walk(self.run_ast) if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
                  and isinstance(node.func.value,ast.Name) and node.func.value.id=='recorder' and node.func.attr=='tick')
        self.env['shared']=None
        with patch('resources.lib.recording.Capture',Worker),patch('resources.lib.recording.time.time',return_value=now+2):
            exec(compile(ast.Expression(body=tick),str(SERVICE),'eval'),self.env)
        self.assertEqual(used,[1],'The warm-up source must stop before a one-connection recording opens.')
        self.assertFalse(buffer.alive);self.assertIsNone(self.env['pending_live'][0])
    def test_open_live_preserves_a_buffer_owned_by_an_active_recording(self):
        now=int(time.time());ident=self.timers.schedule(self.store.channel('1'),'Active',now+1,now+300,self.config,before=0,after=0)
        self.timers.update(ident,state='recording');self.recorder.workers[ident]=SimpleNamespace(row=self.timers.get(ident))
        buffer=Buffer();self.env['shifts']['1']=buffer;calls=[]
        self.player.tune=lambda channel_id,**kw:calls.append((channel_id,kw))
        self.env['open_live']('1')
        self.assertTrue(buffer.alive);self.assertEqual(calls[0][1]['url_override'],buffer.media.url())
    def test_switching_provider_cancels_pending_buffer_before_saving_new_account(self):
        buffer=Buffer(ready=False);self.env['shifts']['1']=buffer;self.env['pending_live'][0]=('1',time.monotonic()+30)
        original=self.store.save_config
        def save(values):
            self.assertFalse(buffer.alive,'Old-provider capture cannot survive the account switch.')
            self.assertIsNone(self.env['pending_live'][0]);original(values)
        self.store.save_config=save
        self.store.take_commands()
        self.env['save_config'](dict(self.config,username='new-account'))
        self.assertTrue(buffer.alive,'The pairing callback only queues; player mutation belongs to the service owner.')
        command=next(c for c in self.store.take_commands() if c['kind']=='apply-config')
        branch=next(node for node in ast.walk(self.run_ast) if isinstance(node,ast.If) and isinstance(node.test,ast.Compare)
                    and any(isinstance(child,ast.Constant) and child.value=='apply-config' for child in ast.walk(node.test)))
        self.env['cmd']=command
        exec(compile(ast.Module(body=branch.body,type_ignores=[]),str(SERVICE),'exec'),self.env)
        self.assertTrue(self.env['refresh_requested'].is_set())

class LocalStopBarrierTests(unittest.TestCase):
    setUp=ServiceTests.setUp
    tearDown=ServiceTests.tearDown
    def test_naturally_ended_recording_releases_source_and_allows_actual_local_delete(self):
        from resources.lib.library import Library
        now=int(time.time());ident=self.timers.schedule(self.store.channel('1'),'Finished',now+1,now+300,self.config,before=0,after=0)
        self.timers.update(ident,state='complete')
        directory=Path(self.timers.get(ident)['folder'])/('SofaTV-'+ident);directory.mkdir();(directory/'part-0001.ts').write_bytes(b'finished synthetic recording')
        library=Library(self.store,self.timers);self.store.set_meta('playing_recording',ident)
        self.player.recording_id=ident;self.player.stopped.set();closed=[]
        self.env['local_media'][0]=SimpleNamespace(close=lambda:closed.append(True))
        def halt(**kwargs):
            self.player.recording_id=None;self.store.set_meta('playing_recording','')
        self.player.halt=halt;self.player.isPlaying=lambda:True
        self.env['finish_stop']()
        self.assertEqual(closed,[])
        with self.assertRaisesRegex(RecordingError,'Stop playback'):library.delete(ident)
        self.player.isPlaying=lambda:False;self.env['finish_stop']()
        self.assertEqual(closed,[True]);self.assertIsNone(self.env['local_media'][0])
        self.assertEqual(self.store.meta('playing_recording'),'')
        self.assertTrue(library.delete(ident)['local_deleted']);self.assertFalse(directory.exists())

    def test_local_stop_keeps_source_and_deletion_guard_until_callback(self):
        closed=[];calls=[]
        self.store.set_meta('playing_recording','saved-id')
        self.player.recording_id='saved-id';self.player.current_source='http://127.0.0.1/local.m3u8'
        self.player.isPlaying=lambda:True;self.player.halt=lambda **kw:calls.append(kw)
        self.env['local_media'][0]=SimpleNamespace(close=lambda:closed.append('source-closed'))
        self.assertFalse(self.env['stop_playback']())
        self.assertEqual(calls,[{'asynchronous':True}]);self.assertEqual(closed,[])
        self.assertEqual(self.store.meta('playing_recording'),'saved-id')
        self.assertFalse(self.env['box_idle']())
        self.env['finish_stop']();self.assertEqual(closed,[])
        self.player.stopped.set()
        def finished():self.store.set_meta('playing_recording','');self.player.recording_id=None
        self.player.finish_halt=finished
        self.env['finish_stop']()
        self.assertEqual(closed,['source-closed']);self.assertFalse(self.env['pending_stop'][0])
        self.assertEqual(self.store.meta('playing_recording'),'')

    def test_new_channel_waits_for_local_stop_before_opening_provider(self):
        closed=[];tuned=[]
        self.player.current_source='http://127.0.0.1/local.m3u8';self.player.isPlaying=lambda:True
        self.player.halt=lambda **kw:None
        self.env['local_media'][0]=SimpleNamespace(close=lambda:closed.append(True))
        self.player.tune=lambda channel,**kw:tuned.append((channel,bool(closed)))
        self.env['open_live']('2')
        self.assertEqual(tuned,[]);self.assertEqual(self.env['pending_open'][0],('live','2',True))
        self.player.stopped.set();self.player.isPlaying=lambda:False
        self.env['finish_stop']()
        self.assertEqual(tuned,[('2',True)]);self.assertIsNone(self.env['pending_open'][0])

    def test_stop_retires_only_previous_cloud_selection_before_new_open_and_blocks_ota_idle(self):
        events=[];self.player.cloud_recording=True;self.player.isPlaying=lambda:True
        self.env['cloud_proxy']=SimpleNamespace(session_ids=lambda:('old-capability',),clear=lambda ids=None:events.append(('retire',ids)))
        self.player.halt=lambda **kw:None
        self.assertFalse(self.env['stop_playback']())
        self.player.isPlaying=lambda:False
        self.assertFalse(self.env['box_idle'](),'A native close without its callback is not safe for OTA.')
        payload={'id':'next-id','url':'http://127.0.0.1/new-capability/index.m3u8','title':'Next recording'}
        self.env['pending_open'][0]=('cloud',payload,True)
        # This fixture has no cloud catalogue; authorization is independently
        # exercised in profile tests. Here the invariant is source retirement.
        self.env['experience'].assert_playable=lambda kind,ident:True
        self.player.recording=lambda *args,**kw:events.append(('play-next',args[0]))
        self.player.finish_halt=lambda:events.append(('guard-released',))
        self.env['finish_stop']();self.assertEqual(events,[])
        self.player.stopped.set();self.env['finish_stop']()
        self.assertEqual(events,[('retire',('old-capability',)),('guard-released',),('play-next','next-id')])

    def test_due_recorder_defers_until_stop_callback_releases_stream_slot(self):
        now=int(time.time());ident=self.timers.schedule(self.store.channel('2'),'Due recording',now+1,now+300,self.config,before=0,after=0)
        opened=[];allowed=[False]
        class Worker:
            def __init__(inner,timers,row,config,opener):inner.row=row;inner.stop_event=threading.Event()
            def start(inner):opened.append(allowed[0])
            def is_alive(inner):return True
            def join(inner):pass
        with patch('resources.lib.recording.Capture',Worker):
            self.recorder.tick(self.config,live_playing=True,stop_live=lambda:False,now=now+2)
            self.assertEqual(opened,[]);self.assertEqual(self.timers.get(ident)['state'],'scheduled')
            allowed[0]=True
            self.recorder.tick(self.config,live_playing=True,stop_live=lambda:True,now=now+2)
        self.assertEqual(opened,[True])

class FakeKodiPlayer:
    def __init__(self):self.playing=False;self.position=0;self.duration=200;self.events=[]
    def play(self,*args,**kwargs):self.playing=True;self.last_item=args[1] if len(args)>1 else None;self.events.append('play')
    def stop(self):self.events.append('stop');self.playing=False
    def isPlayingVideo(self):return self.playing
    def isPlaying(self):return self.playing
    def getTime(self):return self.position
    def getTotalTime(self):return self.duration
    def seekTime(self,position):self.position=position;self.events.append(('seek',position))

class ListItem:
    def __init__(self,*args,**kwargs):self.properties={}
    def setInfo(self,*args):pass
    def setProperty(self,key,value):self.properties[key]=value
    def setContentLookup(self,*args):pass
    def setMimeType(self,*args):pass

class PlayerTests(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('resources.lib.player_contract_under_test',ROOT/'addons/script.sofatv/resources/lib/player.py')
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'xbmc':SimpleNamespace(Player=FakeKodiPlayer),'xbmcgui':SimpleNamespace(ListItem=ListItem)}):spec.loader.exec_module(module)
        self.saved=[];self.media_saved=[]
        profile=tempfile.TemporaryDirectory();self.addCleanup(profile.cleanup)
        store=SimpleNamespace(directory=Path(profile.name),meta=lambda key,default='':default,set_meta=lambda *args:None,confirm_stopped=lambda:None)
        experience=SimpleNamespace(media_progress=lambda *args:{'position':15},set_media_progress=lambda *args:self.media_saved.append(args))
        library=SimpleNamespace(progress=lambda ident:{'position':30},set_progress=lambda *args:self.saved.append(args))
        self.player=module.TelevisionPlayer(store,experience,library)

    def test_storage_error_does_not_clear_recording_guard_or_confirm_stop(self):
        import sqlite3
        player=self.player;player.recording_id='recording';player.stop_pending=True;player.stopped.clear()
        def fail():raise sqlite3.OperationalError('disk I/O error')
        player.store.confirm_stopped=fail
        with self.assertRaises(sqlite3.OperationalError):player.finish_halt()
        self.assertEqual(player.recording_id,'recording');self.assertTrue(player.stop_pending)
        self.assertFalse(player.stopped.is_set())

    def test_async_stop_preserves_completion_that_arrives_after_stop_classification(self):
        commands=[];self.player.halt.__globals__['xbmc'].executebuiltin=lambda *args:commands.append(args)
        self.player.desired='1';self.player.replay_mode=True;self.player.stopped.clear()
        self.player.onPlayBackEnded();self.assertTrue(self.player.stopped.is_set())
        self.player.halt(asynchronous=True)
        self.assertTrue(self.player.stopped.is_set());self.assertTrue(self.player.stop_pending)
        self.assertEqual(commands,[('PlayerControl(Stop)',False)])

    def test_async_stop_keeps_an_outstanding_play_incomplete_until_native_callback(self):
        self.player.halt.__globals__['xbmc'].executebuiltin=lambda *args:None
        self.player.desired='1';self.player.stopped.clear()
        self.player.halt(asynchronous=True);self.assertFalse(self.player.stopped.is_set())
        self.player.onPlayBackStopped();self.assertTrue(self.player.stopped.is_set())

    def test_new_local_play_submission_clears_previous_completion_before_native_start(self):
        self.player.store.config=lambda:{'format':'m3u8'}
        self.player.experience.channel=lambda ident:{'name':'Synthetic opening'}
        submitted=[];self.player.play=lambda *args,**kwargs:submitted.append(args[0])
        self.assertTrue(self.player.stopped.is_set())
        self.player.tune('1',url_override='http://127.0.0.1:1/live-opening.m3u8')
        self.assertEqual(len(submitted),1);self.assertFalse(self.player.isPlaying())
        self.assertFalse(self.player.stopped.is_set());self.assertFalse(self.player.started)
    def test_end_completion_waits_for_progress_save_and_active_chase_command(self):
        entered=threading.Event();release=threading.Event();commands=[]
        self.player.recording_id='active-id';self.player.last_position=(119,120);self.player.stopped.clear()
        self.player.library.timers=SimpleNamespace(get=lambda ident:{'id':ident,'state':'recording'})
        def save(*args):
            entered.set();release.wait(2)
            self.assertFalse(self.player.stopped.is_set())
        def command(kind,payload):
            self.assertFalse(self.player.stopped.is_set());commands.append((kind,json.loads(payload)))
        self.player.library.set_progress=save;self.player.store.command=command
        worker=threading.Thread(target=self.player.onPlayBackEnded);worker.start()
        try:
            self.assertTrue(entered.wait(1));self.assertFalse(self.player.stopped.is_set())
            self.assertEqual(self.player.recording_id,'active-id');self.assertEqual(commands,[])
        finally:release.set();worker.join(2)
        self.assertFalse(worker.is_alive());self.assertTrue(self.player.stopped.is_set())
        self.assertEqual(commands,[('play-recording',{'id':'active-id','resume':True})])

    def test_saved_replay_end_publishes_completion_without_automatic_live_jump(self):
        self.player.desired='1';self.player.replay_mode=True;self.player.stopped.clear()
        def unavailable(*args):raise OSError('Synthetic queue failure')
        self.player.store.command=unavailable
        self.player.onPlayBackEnded()
        self.assertTrue(self.player.stopped.is_set())
        self.assertTrue(self.player.replay_mode);self.assertEqual(self.player.desired,'1')

    def test_local_recording_resume_and_stop_save_global_position_before_stopping(self):
        self.player.recording('local-id','http://127.0.0.1/recording.m3u8','Recording');self.player.onAVStarted()
        self.assertEqual(self.player.last_item.properties['StartOffset'],'30')
        self.assertEqual(self.player.resume_pending,0)
        self.assertFalse(any(isinstance(value,tuple) and value[0]=='seek' for value in self.player.events))
        self.player.position=43;self.player.halt()
        self.assertEqual(self.saved[-1][:3],('local-id',43,200));self.assertEqual(self.player.events[-1],'stop')
    def test_cloud_recording_uses_cloud_progress_without_mutating_local_recording_progress(self):
        self.player.recording('cloud-id','http://127.0.0.1/cloud.m3u8','Cloud',cloud=True);self.player.onAVStarted()
        self.assertEqual(self.player.last_item.properties['StartOffset'],'15')
        self.assertEqual(self.player.resume_pending,0)
        self.player.position=27;self.player.halt()
        self.assertEqual(self.media_saved[-1][:4],('cloud','cloud-id',27,200));self.assertEqual(self.saved,[])


    def test_failed_local_source_stop_is_queued_without_blocking_capture_threads(self):
        runtime=self.player.halt.__globals__['xbmc'];commands=[]
        runtime.executebuiltin=lambda name,wait:commands.append((name,wait))
        self.player.desired='1';self.player.playing=True
        def blocked_stop():raise AssertionError('Synchronous local-source stop would block the recorder')
        self.player.stop=blocked_stop
        self.player.halt(asynchronous=True)
        self.assertEqual(commands,[('PlayerControl(Stop)',False)])
        self.assertIsNone(self.player.desired)



# Metadata transfers need the same mutual exclusion as media uploads: otherwise
# a delete can race a manifest republish while uploading.is_set() is already false.
from resources.lib.cloud import CloudError
from resources.lib.cloud_library import MANIFEST
import test_cloud_v1 as cloud_fixtures
MemoryClient=cloud_fixtures.MemoryClient

class CloudControlTests(unittest.TestCase):
    setUp=cloud_fixtures.LibraryTests.setUp
    tearDown=cloud_fixtures.LibraryTests.tearDown
    upload=cloud_fixtures.LibraryTests.upload

    def test_metadata_publication_sets_busy_and_excludes_concurrent_control_operation(self):
        self.upload();row=self.timers.get(self.ident);jobs=self.cloud.jobs(self.ident)
        with self.store.connect() as db:db.execute('DELETE FROM cloud_manifests')
        entered=threading.Event();release=threading.Event();errors=[]
        class BlockingClient(MemoryClient):
            def upload_file(self,folder,path,allowed=lambda:True,progress=lambda sent,total:None):
                if path.name==MANIFEST:
                    entered.set()
                    if not release.wait(3):raise CloudError('Test metadata timeout')
                return super().upload_file(folder,path,allowed,progress)
        def publish():
            try:self.cloud.publish_manifest(row,BlockingClient(self.cloud.config()),jobs[0]['folderid'])
            except Exception as exc:errors.append(exc)
        thread=threading.Thread(target=publish);thread.start()
        try:
            self.assertTrue(entered.wait(2));self.assertTrue(self.cloud.busy.is_set())
            self.assertFalse(self.cloud.uploading.is_set(),'Metadata busy is broader than the file-upload flag.')
            with self.assertRaises(CloudError):
                with self.cloud.network_operation(timeout=.02):pass
            self.assertTrue(self.cloud.busy.is_set())
        finally:release.set();thread.join(3)
        self.assertEqual(errors,[]);self.assertFalse(self.cloud.busy.is_set())

    def test_nested_control_context_keeps_busy_until_outer_exit_and_recovers_after_error(self):
        with self.cloud.network_operation():
            self.assertTrue(self.cloud.busy.is_set())
            with self.cloud.network_operation():self.assertTrue(self.cloud.busy.is_set())
            self.assertTrue(self.cloud.busy.is_set())
        self.assertFalse(self.cloud.busy.is_set())
        with self.assertRaises(CloudError):
            with self.cloud.network_operation():raise CloudError('Synthetic API failure')
        self.assertFalse(self.cloud.busy.is_set())
        with self.cloud.network_operation(timeout=.02):self.assertTrue(self.cloud.busy.is_set())

if __name__=='__main__':unittest.main()
