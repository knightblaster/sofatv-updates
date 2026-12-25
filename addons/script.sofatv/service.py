"""Long-lived player, LAN setup, and asynchronous catalogue refresh."""
import os
import json
import sys
import threading
import queue
import sqlite3
import time
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ROOT = Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'resources'/'vendor'))
from resources.lib.core import Store, XtreamClient, ProviderError, import_epg
from resources.lib.pairing import PairingGate, make_server
from resources.lib.recording import Timers, Recorder, RecordingError
from resources.lib.ota import Updates, UpdateError, read_json
from resources.lib.cloud import Cloud, CloudError
from resources.lib.update_policy import UpdatePolicy
from resources.lib.experience import Experience
from resources.lib.artwork import Artwork
from resources.lib.library import Library
from resources.lib.dvr import Rules
from resources.lib.maintenance import Maintenance, MaintenanceError
from resources.lib.player import TelevisionPlayer
from resources.lib.timeshift import Timeshift, TimeshiftError, MediaServer
from resources.lib.cloud_library import CloudLibrary
from resources.lib.cloud_playback import CloudPlaybackProxy
from resources.lib.telemetry import EventLog, playback_timeline
from resources.lib.provider_media import ProviderMedia
from resources.lib.system_update import SystemUpdates
from resources.lib.companion import Companion
from resources.lib.household import HouseholdRuntime
from resources.lib.discovery import Discovery
from resources.lib.recording_art import RecordingArtwork


def run(store):
    # An interrupted preparation/reboot cannot leave household admission closed
    # after the service has started again on the committed or trial system.
    store.set_meta('system_maintenance','')
    try:
        Maintenance(store).recover()
    except MaintenanceError as exc:
        store.set_meta('status',str(exc))
        xbmcgui.Dialog().ok('Settings recovery required',str(exc)+'[CR]Restore from a known backup or reflash a clean image before using this box.')
        return
    store.set_meta('playing_recording','')
    # Do not replay a pending command left behind by a power cut.
    store.take_commands()
    home = xbmcgui.Window(10000)
    from resources.lib.remote import RemoteCommands
    monitor = RemoteCommands(store,home)
    gate = PairingGate()
    if not store.config():
        gate.arm()
    mutation = threading.RLock()
    refresh_requested = threading.Event()
    stop_worker = threading.Event()
    account_requested = threading.Event()
    update_requested = threading.Event()
    timers=Timers(store)
    household=HouseholdRuntime(store,stop_worker)
    recorder=Recorder(timers,household=household)
    pending_household=[None];held_provider_keys=set()
    cloud=Cloud(store,timers)
    experience=Experience(store)
    provider_media=ProviderMedia(store)
    system_updates=SystemUpdates(store)
    pairing_kind=['setup']
    library=Library(store,timers,cloud)
    rules=Rules(store,timers)
    player=TelevisionPlayer(store,experience,library)
    cloud_library=CloudLibrary(cloud)
    recording_art=RecordingArtwork(store,timers)
    Discovery(store)
    cloud_proxy=CloudPlaybackProxy(cloud_library)
    shifts={};pending_live=[None];pending_chase=[None];local_media=[None];pending_stop=[False];pending_open=[None];stopping_cloud_sessions=[()]
    rules_requested=threading.Event();rules_requested.set()
    work_queue=queue.Queue();work_results=queue.Queue();manual_work=threading.Event()
    play_generation=[0]
    restart_pending=threading.Event()
    system_admission_lock=threading.RLock();system_reboot_committed=threading.Event()
    updater=Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv'))
    app_version=xbmcaddon.Addon().getAddonInfo('version')
    policy=UpdatePolicy(store,app_version)
    events=EventLog(store.directory);events.emit('startup',version=app_version)

    def box_idle():
        return not pending_household[0] and not pending_stop[0] and not pending_open[0] and not recorder.workers and not timers.busy(within=600) and not player.desired and not getattr(player,'provider_id',None) and not player.isPlaying() and not pending_live[0] and not pending_chase[0]

    def upload_idle():
        return not restart_pending.is_set() and not manual_work.is_set() and box_idle()

    def system_update_idle():
        # Household activity is a local coordinator/cache read, never peer I/O
        # on the service loop or during the final pre-reboot safety check.
        producers=any(getattr(buffer,'process',None) and buffer.process.poll() is None for buffer in shifts.values())
        return (not stop_worker.is_set() and box_idle() and not producers and not held_provider_keys and not cloud.busy.is_set()
                and not household.household.system_update_busy(within=600))

    def start_video(callback,*args,**kwargs):
        """Serialize native starts with the final idle-check/reboot commit."""
        with system_admission_lock:
            if system_reboot_committed.is_set():
                store.set_meta('playback_status','The system is restarting. Reopen this video after restart.')
                return False
            callback(*args,**kwargs);return True

    def active_recordings():
        return [row for ident in recorder.workers if (row:=timers.get(ident))]

    def clean_shifts(force=False,preserve_channel=None):
        if pending_stop[0] and not force:return
        occupied={r['channel_id'] for r in active_recordings()}
        for channel,buffer in list(shifts.items()):
            if channel!=preserve_channel and channel!=player.desired and (not pending_live[0] or channel!=pending_live[0][0]):
                if channel in occupied:
                    # Stop closed the viewer, while the recording still owns
                    # this sole producer and its ordinary index capability.
                    buffer.release_replay();buffer.release_live()
                else:buffer.close();del shifts[channel]

    def release_playback_resources(preserve_channel=None):
        if local_media[0]:local_media[0].close();local_media[0]=None
        clean_shifts(force=True,preserve_channel=preserve_channel)
        preserved_key='channel:'+str(preserve_channel) if preserve_channel is not None else None
        for key in tuple(held_provider_keys):
            if key!=preserved_key:household.release_live(key);held_provider_keys.discard(key)

    def finish_stop():
        if not pending_stop[0]:
            # Natural completion and a native remote Stop use the same cleanup
            # owner as an app Stop. Never leave a finished recording protected
            # as though its HTTP source were still playing.
            native_stopped=getattr(player,'native_stopped',None)
            if (player.recording_id or getattr(player,'provider_id',None) or (native_stopped is not None and native_stopped.is_set())) and player.stopped.is_set() and not player.isPlaying():stop_playback()
            elif (held_provider_keys and player.stopped.is_set() and not player.desired
                  and not player.recording_id and not getattr(player,'provider_id',None)
                  and not pending_live[0] and not pending_household[0] and not player.isPlaying()):release_playback_resources()
            return
        if not player.stopped.is_set():return
        # OnPlayBackStopped is delivered after native closure. Keep all sources
        # and guards through that callback, then release before a new tuner.
        requested=pending_open[0];preserve_channel=None
        if requested and requested[0]=='buffer':
            payload=requested[1];ident=payload['channel_id'];buffer=shifts.get(ident)
            if (buffer is payload['buffer'] and not buffer.error and
                    (buffer.ready() or (payload['mode']=='replay' and buffer.replay_status()['pressure']))):
                preserve_channel=ident
            elif payload['mode']=='live' and buffer and buffer.replay_status()['pressure']:
                # Go Live was explicitly requested, but storage filled while
                # native Stop was closing. Restart after ordinary source cleanup.
                requested=('live',ident,True)
            else:requested=None
        release_playback_resources(preserve_channel);cloud_proxy.clear(stopping_cloud_sessions[0]);stopping_cloud_sessions[0]=()
        player.finish_halt();pending_stop[0]=False
        pending_open[0]=None
        if requested:
            try:
                kind,payload,resume=requested
                if kind=='live':open_live(payload)
                elif kind=='recording':open_recording(payload,resume)
                elif kind=='cloud':
                    experience.assert_playable('cloud',payload['id']);start_video(player.recording,payload['id'],payload['url'],payload['title'],True,cloud=True)
                elif kind=='provider':open_provider(payload,resume)
                elif kind=='buffer':
                    experience.assert_playable('channel',payload['channel_id'])
                    buffer=payload['buffer']
                    if payload['mode']=='live':
                        # The old EVENT capability is retired only after its
                        # native stopped callback. The producer and lease stay.
                        buffer.release_replay();buffer.release_live()
                        start_video(player.tune,payload['channel_id'],url_override=buffer.native_live())
                    else:
                        buffer.release_live()
                        player.pause_pending=payload['paused']
                        start_video(player.replay,payload['channel_id'],payload['url'],payload['position'])
            except (RecordingError,TimeshiftError,OSError,ValueError,ProviderError):
                if kind=='buffer':release_playback_resources()
                store.set_meta('playback_status','The selected video is unavailable. Choose another channel or recording.')

    def stop_playback():
        play_generation[0]+=1;pending_live[0]=None;pending_chase[0]=None;pending_open[0]=None;pending_household[0]=None
        if pending_stop[0]:return False
        # External direct streams have no Python HTTP dependency, so their
        # synchronous close still enforces the provider connection allowance.
        local=bool(local_media[0] or getattr(player,'current_source',None) or getattr(player,'cloud_recording',False))
        if local and (not player.stopped.is_set() or player.isPlaying()):
            stopping_cloud_sessions[0]=cloud_proxy.session_ids()
            pending_stop[0]=True;player.halt(asynchronous=True)
            return False
        player.halt();cloud_proxy.clear();release_playback_resources()
        return True

    def source_for(row):
        buffer=shifts.get(row['channel_id'])
        if buffer and buffer.ready():
            original=store.config()
            if not hasattr(buffer,'source_disabled'):buffer.source_disabled=threading.Event()
            return dict(original,format='m3u8',_source_url=buffer.media.url(),_source_channel=row['channel_id'],
                        _original_format=original['format'],_source_checker=lambda:bool(buffer.process and buffer.process.poll() is None),
                        _source_disabled=buffer.source_disabled)
        return store.config()

    def stop_for_recording():
        return stop_playback()

    def open_recording(ident,resume=True):
        experience.assert_playable('recording',ident)
        row=timers.get(ident)
        if not row:raise RecordingError('This recording is no longer available.')
        entries=library.segment_entries(ident)
        position=library.progress(ident)['position'] if resume else 0
        active=row['state'] in ('recording','interrupted','cancelling')
        total=sum(e['duration'] for e in entries)
        if active and (not entries or position>=total-.5):
            stop_playback();pending_chase[0]=(ident,resume)
            store.set_meta('playback_status','Waiting for the next recording segment…');return
        files=timers.files(row)
        if not entries or not files:raise RecordingError('Reconnect the recording drive, or play its verified pCloud copy.')
        if not stop_playback():pending_open[0]=('recording',ident,resume);return
        manifest=library.chase_manifest(ident,force_end=True)
        media=MediaServer();media.set(files[0].parent);local_media[0]=media
        start_video(player.recording,ident,media.snapshot(manifest),row['title'],resume)

    def return_live():
        ident=player.desired
        if not ident and pending_open[0] and pending_open[0][0]=='buffer':ident=pending_open[0][1]['channel_id']
        buffer=shifts.get(ident)
        if buffer and buffer.replay_status()['pressure']:
            # Stop retains the HTTP owner until native closure; clean_shifts
            # then removes this exhausted producer before a fresh live source.
            buffer.restart_requested=True
            open_live(ident)
        elif buffer and buffer.ready():
            switch_buffer(ident,'live')

    def switch_buffer(ident,mode,delta=0,paused=False):
        """Change a local timeline after Stop, retaining its one live producer.

        Kodi Player.play(url) posts a native play request; return from play does
        not mean its old HTTP source has closed. Keep the buffer capability and
        channel lease through the same stopped-callback barrier as recordings.
        """
        ident=str(ident);experience.assert_playable('channel',ident);buffer=shifts.get(ident)
        if mode not in ('live','replay') or not buffer or not buffer.ready():raise TimeshiftError('The live pause buffer is unavailable.')
        if mode=='replay':
            support=player.replay_support()
            if not support['available']:raise TimeshiftError(support['message'])
            if paused and delta==0 and not player.replay_mode:
                buffer.pause_native(player.getTime())
                player.replay_mode=True
                if not player.pause_buffered(buffer.replay_url):
                    raise TimeshiftError('The live channel changed. Try Pause again.')
                return
        if pending_stop[0]:
            if not pending_open[0] or pending_open[0][0]!='buffer' or pending_open[0][1]['buffer'] is not buffer:return
        value=buffer.replay_from_native(player.getTime(),delta) if mode=='replay' else {'url':None,'position':0}
        pending_open[0]=('buffer',{'channel_id':ident,'buffer':buffer,'mode':mode,
            'url':value['url'],'position':value['position'],'paused':bool(paused)},True)
        if pending_stop[0]:return
        if player.isPlaying() or not player.stopped.is_set():
            stopping_cloud_sessions[0]=cloud_proxy.session_ids()
            pending_stop[0]=True;player.halt(asynchronous=True)
        else:
            pending_stop[0]=True;finish_stop()

    def open_provider(descriptor,resume=True):
        if descriptor['kind']=='catchup':experience.assert_playable('channel',descriptor['channel_id'])
        else:experience.assert_playable('provider',descriptor['media_id'])
        if not recorder.can_watch():raise RecordingError('Recordings use the available provider connections.')
        if not stop_playback():pending_open[0]=('provider',descriptor,resume);return
        key='provider:'+descriptor['media_id']
        result=household.request_live(key,timers.options()['connections']);held_provider_keys.add(key)
        if result['state']!='ready':
            pending_household[0]=('provider',descriptor,resume,key)
            store.set_meta('playback_status',result['message']);return
        start_provider(descriptor,resume)

    def start_provider(descriptor,resume=True):
        if descriptor['kind']=='catchup':experience.assert_playable('channel',descriptor['channel_id'])
        else:experience.assert_playable('provider',descriptor['media_id'])
        start_video(player.provider,descriptor,resume)

    def open_live(ident):
        experience.assert_playable('channel',ident)
        channel=experience.channel(ident)
        if not channel:return
        matching=next((r for r in active_recordings() if r['channel_id']==str(ident)),None)
        buffer=shifts.get(str(ident))
        if buffer and getattr(buffer,'restart_requested',False):
            if not stop_playback():pending_open[0]=('live',str(ident),True);return
            buffer.close();shifts.pop(str(ident),None);buffer=None
        if matching and (not buffer or not buffer.ready()):
            open_recording(matching['id'],False);return
        if not matching and not recorder.can_watch():
            raise RecordingError('Recordings use the available provider connections. Choose an active recording to watch it.')
        if not stop_playback():pending_open[0]=('live',str(ident),True);return
        key='channel:'+str(ident)
        result=household.request_live(key,timers.options()['connections'],shared_recording_id=matching['id'] if matching else None)
        held_provider_keys.add(key)
        if result['state']!='ready':
            pending_household[0]=('live',str(ident),True,key)
            store.set_meta('playback_status',result['message']);return
        start_live(ident)

    def start_live(ident):
        with system_admission_lock:
            if system_reboot_committed.is_set():
                store.set_meta('playback_status','The system is restarting. Reopen this channel after restart.');return
            experience.assert_playable('channel',ident)
            buffer=shifts.get(str(ident))
            if buffer and buffer.ready():start_video(player.tune,ident,url_override=buffer.native_live());return
            if experience.prefs()['timeshift'] and player.replay_support()['available']:
                buffer=Timeshift(timers,experience.prefs);buffer.start(store.config(),ident);shifts[str(ident)]=buffer
                pending_live[0]=(str(ident),time.monotonic()+30)
                store.set_meta('playback_status','Preparing live pause buffer…')
            else:start_video(player.tune,ident)

    def rules_loop():
        next_run=0
        while not stop_worker.wait(1):
            if not rules_requested.is_set() and time.monotonic()<next_run:continue
            rules_requested.clear();next_run=time.monotonic()+60
            try:rules.expand(store.config())
            except Exception:store.set_meta('rule_status','Recording rules will retry. Check guide and recording storage.')

    def operation_loop():
        while not stop_worker.is_set():
            try:kind,payload,generation=work_queue.get(timeout=1)
            except queue.Empty:continue
            manual_work.set()
            try:
                if kind in ('pair-household','sync-household'):
                    if kind=='pair-household':
                        address=payload['address'];code=payload['code'];local=payload.get('local_address') or home.getProperty('sofatv.address').split('/companion')[0]
                        household.household.pair(address,code,local)
                    else:household.household.sync()
                    work_results.put(('notice','Household settings synced. Both TV boxes must remain on the home network.',generation))
                    work_results.put(('refresh','',generation))
                elif kind in ('refresh-provider-library','provider-series'):
                    store.set_meta('provider_state','loading');store.set_meta('provider_status','Refreshing saved provider catalogue…')
                    if kind=='provider-series':provider_media.refresh_series(str(payload))
                    else:provider_media.refresh(payload.get('kind','vod'),payload.get('category'))
                    store.set_meta('provider_state','ready')
                    store.set_meta('provider_status','Provider library updated')
                    work_results.put(('refresh','',generation))
                elif kind in ('play-provider','play-catchup'):
                    descriptor=(provider_media.catchup(str(payload['channel_id']),int(payload['start']),int(payload['stop']))
                                if kind=='play-catchup' else provider_media.playback(payload['kind'],str(payload['id'])))
                    work_results.put(('provider-play',descriptor,generation))
                elif kind=='check-system-update':
                    result=system_updates.check(app_version)
                    work_results.put(('notice','System update available; open Updates to install.' if result else 'System is up to date.',generation))
                elif kind in ('install-system-update','rollback-system-update'):
                    restart_pending.set();reboot_requested=False
                    store.set_meta('system_maintenance','preparing')
                    try:
                        if not system_update_idle():raise UpdateError('Wait until both televisions finish playback, recordings and transfers before a system update.')
                        if kind=='install-system-update':system_updates.install(app_version,allowed=system_update_idle)
                        else:system_updates.rollback()
                        # A 512 MiB write may outlast the original idle check.
                        # Preserve its verified trial for retry if any new local
                        # activity, remote reservation, timer or transfer arose.
                        with system_admission_lock:
                            # Timer/remote admissions serialize on this SQLite
                            # flag; native starts and recorder ticks share this
                            # lock. Publish the barrier BEFORE the final check.
                            store.set_meta('system_maintenance','rebooting')
                            system_reboot_committed.set()
                            if not system_update_idle():
                                message='System is verified and ready. Restart deferred while a television is busy. Choose Restart prepared system when both televisions are idle.'
                                store.set_meta('system_update_status',message)
                                work_results.put(('notice',message,generation))
                            else:
                                store.set_meta('system_update_status','Verified system is ready. Restarting for its test boot…')
                                system_updates.reboot_trial();reboot_requested=True
                    finally:
                        if not reboot_requested:
                            with system_admission_lock:
                                system_reboot_committed.clear();store.set_meta('system_maintenance','');restart_pending.clear()
                elif kind=='refresh-cloud-library':
                    cloud_library.refresh(allowed=lambda:not stop_worker.is_set() and not timers.busy(within=120))
                    work_results.put(('notice','pCloud library refreshed',generation))
                elif kind=='play-cloud':
                    ident=payload['id'];experience.assert_playable('cloud',ident)
                    # Native Stop may still be reading the old capability.
                    # Retire that selection after its stopped callback, while
                    # retaining this next worker-created manifest.
                    url=cloud_proxy.manifest_url(ident,retain=True)
                    work_results.put(('cloud-play',{'id':ident,'url':url,'title':cloud_library.get(ident)['title']},generation))
                elif kind=='download-cloud':
                    options=timers.options();folder=timers.check_volume(options['folder'],options['volume'])
                    cloud_library.download(payload['id'],folder,allowed=lambda:not stop_worker.is_set() and box_idle())
                    work_results.put(('notice','Recording downloaded and verified on the USB drive',generation))
                elif kind=='delete-cloud':
                    if player.recording_id==payload['id']:raise CloudError('Stop playback before deleting this recording.')
                    cloud_library.delete(payload['id'],confirmed=payload.get('confirmed') is True)
                    work_results.put(('notice','Cloud copy deleted; local files were kept',generation))
                elif kind=='retention':
                    prefs=experience.prefs()
                    if prefs['retention_days'] and box_idle() and not cloud.busy.is_set():
                        library.cleanup(prefs['retention_days'],cloud_verified_only=prefs['retention_verified_only'])
                elif kind in ('backup-settings','restore-settings','diagnostics'):
                    maintenance=Maintenance(store)
                    if kind=='restore-settings':
                        if not box_idle() or cloud.busy.is_set():raise MaintenanceError('Stop playback and wait for recordings/uploads before restoring settings.')
                        with mutation:maintenance.restore(payload)
                        work_results.put(('notice','Settings restored; logins and recording files were kept',generation))
                    elif kind=='backup-settings':
                        maintenance.backup(payload);work_results.put(('notice','Settings backed up. Logins and video are excluded.',generation))
                    else:maintenance.diagnostics(payload);work_results.put(('notice','Diagnostics saved without credentials',generation))
                events.emit('operation',kind=kind,outcome='complete')
            except Exception as exc:
                events.emit('operation',kind=kind,outcome='failed')
                message=str(exc) if isinstance(exc,(CloudError,RecordingError,MaintenanceError,ProviderError,UpdateError)) else 'The operation failed. Local recordings and settings were kept.'
                if kind in ('refresh-provider-library','provider-series'):
                    store.set_meta('provider_state','error');store.set_meta('provider_status',message)
                    work_results.put(('refresh','',generation))
                work_results.put(('notice',message,generation))
            finally:manual_work.clear()

    def artwork_loop():
        art=Artwork(store);offset=0
        while not stop_worker.wait(5):
            if not upload_idle():continue
            try:
                with store.connect() as db:
                    rows=db.execute('SELECT icon FROM channel_art ORDER BY id LIMIT 12 OFFSET ?',(offset,)).fetchall()
                if not rows:
                    offset=0
                    with store.connect() as db:rows=db.execute('SELECT icon FROM programme_art ORDER BY start LIMIT 12').fetchall()
                else:offset+=len(rows)
                result=art.warm([r[0] for r in rows],allowed=lambda:not stop_worker.is_set() and upload_idle(),limit=12)
                previews=recording_art.warm_completed(allowed=lambda:not stop_worker.is_set() and upload_idle(),limit=1)
                cloud_previews=cloud_library.warm_previews(allowed=lambda:not stop_worker.is_set() and upload_idle(),limit=1)
                if result['cached'] or previews or cloud_previews:store.set_meta('revision',time.time_ns())
            except Exception:pass

    def save_cloud(values):
        try:
            cloud.set_config(values)
        except CloudError as exc:
            raise ProviderError(str(exc)) from None

    def save_config(config):
        # Pairing/validation workers enqueue; only the service owner changes the active player/buffers.
        with mutation:
            if recorder.workers or timers.busy():
                raise ProviderError('A recording is active. Cancel it before changing the subscription.')
            store.command('apply-config',json.dumps(config))
            store.set_meta('status','Account accepted. Applying your setup…')

    def update_loop():
        while not stop_worker.wait(2):
            if not updater.repo():
                continue
            if not policy.due(requested=update_requested.is_set(),blocked=timers.busy(within=600) or cloud.busy.is_set()):
                continue
            update_requested.clear()
            try:
                store.set_meta('update_status','Checking signed GitHub release…')
                result=updater.check_and_stage(app_version)
                try:
                    system_result=system_updates.check(app_version)
                    if system_result and store.meta('system_update_notified')!=system_result['version']:
                        store.set_meta('system_update_notified',system_result['version'])
                        xbmcgui.Dialog().notification('SofaTV system update',system_result['version']+' available. Open Updates when idle.',time=10000)
                except UpdateError:pass
                policy.checked(True)
                events.emit('update_check',outcome='available' if result else 'current',version=result['version'] if result else app_version)
                store.set_meta('update_status','Downloaded '+result['version']+'; ready to install' if result else 'Up to date · '+app_version)
                if result and policy.notify_once(result['version']):
                    xbmcgui.Dialog().notification('SofaTV update ready',result['version']+' downloaded. Open Updates to install.',time=10000)
            except Exception as exc:
                policy.checked(False)
                events.emit('update_check',outcome='failed')
                store.set_meta('update_status',str(exc) if isinstance(exc,UpdateError) else 'Update check failed; installed files were kept.')

    def refresh_loop():
        next_catalog = next_guide = 0
        while not stop_worker.wait(1):
            if account_requested.is_set():
                account_requested.clear()
                pending=store.directory/'pending-account.json'
                try:
                    candidate=json.loads(pending.read_text(encoding='utf-8'))
                    store.set_meta('status','Checking your subscription…')
                    XtreamClient(candidate).authenticate()
                    save_config(candidate)
                    gate.close()
                except Exception as exc:
                    store.set_meta('status',str(exc) if isinstance(exc,ProviderError) else 'Unable to save the account. Please check your details.')
                finally:
                    pending.unlink(missing_ok=True)
            config=store.config()
            if not config:
                continue
            if recorder.workers or timers.busy(within=120):
                continue
            forced=refresh_requested.is_set()
            if forced:
                refresh_requested.clear()
            now=time.monotonic()
            try:
                if forced or now>=next_catalog:
                    store.set_meta('status','Updating channels…')
                    client=XtreamClient(config)
                    categories,channels=client.catalog()
                    with mutation:
                        if store.config()!=config:
                            continue
                        store.replace_catalog(categories,channels)
                        store.set_channel_art(client.channel_icons)
                    next_catalog=now+6*3600
                if forced or now>=next_guide:
                    data=XtreamClient(config).fetch('xmltv.php',limit=64*1024*1024)
                    with mutation:
                        if store.config()!=config:
                            continue
                        count=import_epg(store,data)
                        rules_requested.set()
                        if not count:
                            store.set_meta('guide_status','No matching guide information was supplied.')
                        else:
                            store.set_meta('guide_status','Guide updated')
                    next_guide=now+6*3600
            except Exception as exc:
                # Unexpected exception text can include credentials. Show only known safe messages.
                message=str(exc) if isinstance(exc,ProviderError) else 'Update interrupted. Your saved channels are still available.'
                with mutation:
                    if store.config()==config:
                        store.set_meta('status',message)
                next_catalog=max(next_catalog,now+60)
                next_guide=now+300

    def phone_schedule(value):
        target=Experience(store,value['profile_id']);target.assert_playable('channel',value['channel_id'])
        channel=target.channel(value['channel_id'])
        if not channel:raise ValueError('This channel is unavailable for this profile.')
        ident=timers.schedule(channel,value['title'],value['start'],value['stop'],store.config())
        return {'id':ident,'state':'scheduled'}

    companion=Companion(store,gate,health=lambda:{'ready':home.getProperty('sofatv.service')=='ready',
        'recordings':len(recorder.workers),'update':store.meta('update_status','')},schedule=phone_schedule)
    web=None
    try:
        web=make_server(('0.0.0.0',8765),store,gate,
            ROOT/'resources'/'web'/'index.html',save_config,XtreamClient,on_cloud=save_cloud,companion=companion)
        threading.Thread(target=web.serve_forever,daemon=True).start()
    except OSError:
        store.set_meta('status','Phone setup is unavailable. Use Enter account with remote in Settings.')
    worker=threading.Thread(target=refresh_loop,daemon=True)
    worker.start()
    cloud_worker=threading.Thread(target=cloud.run,args=(stop_worker,upload_idle),daemon=True)
    cloud_worker.start()
    threading.Thread(target=update_loop,daemon=True).start()
    threading.Thread(target=rules_loop,daemon=True).start()
    threading.Thread(target=artwork_loop,daemon=True).start()
    threading.Thread(target=operation_loop,daemon=True).start()
    threading.Thread(target=household.run,daemon=True).start()
    refresh_requested.set()
    home.setProperty('sofatv.service','ready')
    previous_pair=None
    next_network=0
    next_status=0
    next_sample=0
    last_revision=None
    last_minute=None
    next_recording=0
    healthy_marked=False
    auto_queued=False
    next_auto=0
    next_buffer=0
    next_retention=0
    startup_pending=True
    try:
        while not monitor.waitForAbort(.05):
            finish_stop()
            monitor.flush_ui()
            if pending_household[0] and not pending_stop[0]:
                kind,payload,resume,key=pending_household[0]
                if household.live_allowed(key):
                    pending_household[0]=None
                    try:
                        if kind=='live':start_live(payload)
                        else:start_provider(payload,resume)
                    except (ValueError,RecordingError,TimeshiftError):
                        stop_playback();store.set_meta('playback_status','The selection is unavailable. Choose another channel or title.')
            if time.monotonic()>=next_auto:
                next_auto=time.monotonic()+1
                safe_update=box_idle() and not cloud.busy.is_set() and not manual_work.is_set()
                activation=read_json(updater.data/'activation.json',{})
                if not auto_queued and policy.should_auto_install(updater.staged(),safe_update,activation):
                    store.command('install-update')
                    auto_queued=True
            if not healthy_marked and home.getProperty('sofatv.ui.ready')=='true':
                updater.mark_healthy(app_version)
                healthy_marked=True
            if time.monotonic()>=next_recording:
                next_recording=time.monotonic()+.5
                shared=player.desired if player.desired in shifts and shifts[player.desired].ready() else None
                if time.time()>1577836800:
                    with system_admission_lock:
                        if not system_reboot_committed.is_set():
                            recorder.tick(store.config(),live_playing=bool(player.desired or getattr(player,'provider_id',None) or pending_live[0] or pending_stop[0]),stop_live=stop_for_recording,
                                          source_for=source_for,shared_live_channel=shared,shared_live_key=('channel:'+str(shared)) if shared else None)
                else:store.set_meta('status','Waiting for the box clock. Connect to the Internet before recording.')
            if time.monotonic()>=next_status:
                next_status=time.monotonic()+1
                system_updates.heartbeat(home.getProperty('sofatv.ui.ready')=='true')
                home.setProperty('sofatv.current-recording',player.recording_id or '')
                home.setProperty('sofatv.current-channel',player.desired or '')
                active_buffer=shifts.get(player.desired)
                active_key=('channel:'+str(player.desired)) if player.desired else ('provider:'+player.provider_id) if player.provider_id else None
                if active_key and active_key in held_provider_keys:
                    if active_buffer and active_buffer.replay_status()['paused_capture']:
                        household.release_live(active_key);held_provider_keys.discard(active_key)
                    elif not household.live_allowed(active_key):
                        stop_playback();store.set_meta('playback_status','Household connection reservation expired. Reconnect the other TV and reopen this channel.')
                buffered=sum(entry[1] for entry in active_buffer.entries()) if active_buffer else 0
                home.setProperty('sofatv.buffer-status',('Live pause · %s min available'%int(buffered//60)) if active_buffer else '')
                playing=False if pending_stop[0] else player.isPlayingVideo()
                try:position,total=(player.getTime(),player.getTotalTime()) if playing else (0,0)
                except Exception:position,total=0,0
                mode=('cloud' if player.cloud_recording else 'recorded') if player.recording_id else ('catchup' if player.provider_kind=='catchup' else 'vod') if player.provider_id else 'replay' if player.replay_mode else 'live' if player.desired else 'idle'
                timeline=playback_timeline(mode,position,total,buffered,
                    getattr(active_buffer,'replay_total',0),getattr(active_buffer,'replay_captured_at',0),
                    paused=bool(playing and xbmc.getCondVisibility('Player.Paused')))
                if active_buffer:
                    replay_state=active_buffer.replay_status()
                    timeline.update(native_origin=replay_state.get('native_origin'),replay_origin=replay_state.get('replay_origin'))
                home.setProperty('sofatv.playback-timeline',json.dumps(timeline,separators=(',',':')))
                if home.getProperty('sofatv.playback-overlay')=='true':xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Playback)')
                if time.monotonic()>=next_sample:
                    next_sample=time.monotonic()+30
                    sample={'buffer_seconds':buffered,'active_recordings':len(recorder.workers)}
                    try:
                        import shutil
                        sample['free_mib']=shutil.disk_usage(store.directory).free/1024**2
                        for line in Path('/proc/self/status').read_text().splitlines():
                            if line.startswith('VmRSS:'):sample['rss_mib']=int(line.split()[1])/1024;break
                        sample['temperature_c']=max(0,int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())/1000)
                    except (OSError,ValueError):pass
                    events.emit('sample',**sample)
                home.setProperty('sofatv.status',store.meta('status','Ready when you are.'))
                home.setProperty('sofatv.configured','true' if store.config() else '')
                revision=store.meta('revision')
                minute=int(time.time()//60)
                browser_active=str(xbmcgui.getCurrentWindowId())==home.getProperty('sofatv.window')
                if revision!=last_revision or minute!=last_minute:
                    last_revision=revision
                    last_minute=minute
                    xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Refresh)')
            if time.monotonic()>=next_network:
                next_network=time.monotonic()+5
                ip=xbmc.getIPAddress()
                usable=bool(ip and ip!='0.0.0.0' and not ip.startswith('127.'))
                home.setProperty('sofatv.address',('http://%s:8765/'%ip+('companion' if pairing_kind[0]=='companion' else '')) if usable and web else '')
                if not store.config() and not gate.active():
                    gate.arm()
                current=(ip,gate.code if gate.active() else '')
                home.setProperty('sofatv.code',current[1])
                home.setProperty('sofatv.pairing','true' if gate.active() else '')
                if current!=previous_pair:
                    previous_pair=current
                    home.clearProperty('sofatv.qr')
                    if usable and current[1] and web:
                        try:
                            import segno
                            qr_path=store.directory/('setup-'+current[1]+'.png')
                            for old in store.directory.glob('setup-*.png'):
                                old.unlink(missing_ok=True)
                            segno.make(('http://%s:8765/'%ip+('companion' if pairing_kind[0]=='companion' else '')+'#'+current[1]),micro=False).save(str(qr_path),scale=8,border=4)
                            home.setProperty('sofatv.qr',str(qr_path))
                        except Exception:
                            pass  # The typed URL and code remain usable without the QR package.
            if time.monotonic()>=next_buffer:
                next_buffer=time.monotonic()+1
                for buffer in shifts.values():
                    if hasattr(buffer,'source_disabled') and buffer.source_disabled.is_set():
                        if not buffer.replay_status()['pressure']:
                            buffer.error='The pause buffer failed; recording is recovering from the provider.'
                            buffer.stop(keep_error=True)
                        buffer.source_disabled.clear()
                    buffer.tick()
                if player.desired in shifts and shifts[player.desired].error:
                    events.emit('buffer_failed',recording_active=bool(recorder.workers))
                    message=shifts[player.desired].error;stop_playback()
                    xbmcgui.Dialog().notification('SofaTV',message,time=7000)
                active_buffer=shifts.get(player.desired)
                if active_buffer and active_buffer.replay_status()['pressure'] and not getattr(active_buffer,'pressure_notified',False):
                    active_buffer.pressure_notified=True
                    xbmcgui.Dialog().notification('Your replay is saved',active_buffer.replay_status()['message'],time=10000)
                if active_buffer and not player.replay_mode and active_buffer.replay_status().get('refresh_live') and not pending_stop[0]:
                    try:
                        switch_buffer(player.desired,'live')
                        store.set_meta('playback_status','Live video timing changed. Reopening the current channel…')
                    except (TimeshiftError,ValueError):
                        stop_playback();store.set_meta('playback_status','Reopen this channel to refresh live pause.')
                if pending_live[0] and not pending_stop[0]:
                    ident,deadline=pending_live[0];buffer=shifts.get(ident)
                    if buffer and buffer.ready():
                        pending_live[0]=None
                        if player.pause_pending:
                            value=buffer.replay(position=0);start_video(player.replay,ident,value['url'],value['position'])
                        else:start_video(player.tune,ident,url_override=buffer.native_live())
                    elif time.monotonic()>deadline or not buffer or buffer.error:
                        pending_live[0]=None
                        if buffer:buffer.close();shifts.pop(ident,None)
                        xbmcgui.Dialog().notification('SofaTV','Live pause could not start. Opening direct live TV.',time=6000)
                        start_video(player.tune,ident)
                if pending_chase[0] and not pending_stop[0]:
                    ident,resume=pending_chase[0];row=timers.get(ident)
                    if row:
                        available=sum(e['duration'] for e in library.segment_entries(ident))
                        position=library.progress(ident)['position'] if resume else 0
                        if row['state'] not in ('recording','interrupted','cancelling') or available>position+.5:
                            try:open_recording(ident,resume)
                            except RecordingError as exc:
                                pending_chase[0]=None;xbmcgui.Dialog().notification('SofaTV',str(exc))
                    else:pending_chase[0]=None
                clean_shifts()
                if time.monotonic()>next_retention and upload_idle():
                    next_retention=time.monotonic()+3600
                    if experience.prefs()['retention_days']:work_queue.put(('retention','',play_generation[0]))
                while not work_results.empty():
                    action,payload,generation=work_results.get_nowait()
                    if action in ('cloud-play','provider-play') and system_reboot_committed.is_set():continue
                    if action=='cloud-play' and generation==play_generation[0]:
                        if pending_stop[0]:pending_open[0]=('cloud',payload,True)
                        else:start_video(player.recording,payload['id'],payload['url'],payload['title'],True,cloud=True)
                    elif action=='provider-play' and generation==play_generation[0]:
                        try:open_provider(payload,True)
                        except (ValueError,RecordingError):xbmcgui.Dialog().notification('SofaTV','This video is unavailable for the current profile or provider connection allowance.')
                    elif action=='refresh':xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Refresh)')
                    elif action=='notice':xbmcgui.Dialog().notification('SofaTV',payload,time=7000)
                if startup_pending and home.getProperty('sofatv.ui.ready')=='true':
                    startup_pending=False
                    if experience.prefs()['startup_last'] and store.meta('last_channel') and not timers.busy():
                        try:open_live(store.meta('last_channel'))
                        except (RecordingError,TimeshiftError,ValueError):pass
            commands=store.take_commands() if (store.directory/'command.wake').exists() else []
            for cmd in commands:
                if system_reboot_committed.is_set() and cmd['kind'] in ('play','play-recording','play-provider','play-catchup','play-cloud','previous-channel','timeshift-pause','timeshift-seek','go-live','record-now'):
                    xbmcgui.Dialog().notification('SofaTV','The system is restarting. Try playback or recording again after restart.');continue
                if cmd['kind']=='refresh':
                    refresh_requested.set()
                elif cmd['kind'] in ('pair','pair-cloud','pair-companion'):
                    pairing_kind[0]='companion' if cmd['kind']=='pair-companion' else 'setup'
                    gate.arm();previous_pair=None;next_network=0
                elif cmd['kind']=='play':
                    try:open_live(cmd['payload'])
                    except (RecordingError,TimeshiftError,ValueError) as exc:xbmcgui.Dialog().notification('SofaTV',str(exc),time=7000)
                elif cmd['kind']=='stop':stop_playback()
                elif cmd['kind']=='previous-channel':
                    try:open_live(store.meta('previous_channel'))
                    except (RecordingError,TimeshiftError):pass
                elif cmd['kind']=='timeshift-pause':
                    if pending_stop[0]:pass
                    elif player.desired and player.desired not in shifts:
                        try:
                            support=player.replay_support()
                            if not support['available']:raise TimeshiftError(support['message'])
                            experience.set_prefs(timeshift=True)
                            open_live(player.desired);player.pause_pending=True
                        except (RecordingError,TimeshiftError) as exc:xbmcgui.Dialog().notification('SofaTV',str(exc))
                    elif player.isPlayingVideo():
                        buffer=shifts.get(player.desired)
                        if buffer and not player.replay_mode:
                            try:
                                switch_buffer(player.desired,'replay',paused=True)
                            except TimeshiftError as exc:xbmcgui.Dialog().notification('SofaTV',str(exc))
                        elif buffer and player.replay_mode and player.current_source==buffer.replay_url:
                            player.toggle_buffered_pause(buffer.replay_url)
                        else:player.pause()
                elif cmd['kind']=='go-live':return_live()
                elif cmd['kind']=='timeshift-seek':
                    try:
                        delta=max(-3600,min(3600,float(cmd['payload'])))
                        buffer=shifts.get(player.desired)
                        if pending_stop[0]:pass
                        elif buffer and not player.replay_mode:
                            switch_buffer(player.desired,'replay',delta=delta)
                        elif player.isPlayingVideo():
                            player.cancel_buffered_resume()
                            requested=player.getTime()+delta;target=max(0,requested)
                            if buffer and target>=player.getTotalTime()-1:return_live()
                            elif buffer and requested<0 and player.current_source==buffer.replay_url and '/live-' in str(player.current_source):
                                switch_buffer(player.desired,'replay',delta=delta,paused=bool(xbmc.getCondVisibility('Player.Paused')))
                            else:player.seekTime(target)
                    except (ValueError,TimeshiftError) as exc:xbmcgui.Dialog().notification('SofaTV',str(exc) if isinstance(exc,TimeshiftError) else 'Seek is unavailable.')
                elif cmd['kind']=='record-now':
                    try:
                        experience.assert_playable('channel',cmd['payload'])
                        channel=experience.channel(cmd['payload']);programmes=store.programmes(channel['epg_id'],limit=1)
                        duration=max(60,programmes[0]['stop']-int(time.time())) if programmes and programmes[0]['start']<=time.time() else 3600
                        title=programmes[0]['title'] if programmes and programmes[0]['start']<=time.time() else channel['name']
                        timers.record_now(channel,store.config(),duration=duration,title=title)
                        xbmcgui.Dialog().notification('SofaTV','Recording queued; open Library to check progress or extend it.')
                    except (RecordingError,TypeError,KeyError,ValueError) as exc:
                        xbmcgui.Dialog().notification('SofaTV',str(exc) if isinstance(exc,RecordingError) else 'Choose an available channel first.')
                elif cmd['kind']=='refresh-rules':rules_requested.set()
                elif cmd['kind']=='apply-config':
                    try:
                        config=json.loads(cmd['payload'])
                        if recorder.workers or timers.busy():raise ProviderError('Finish the active recording before changing the subscription.')
                        stop_playback()
                        with mutation:store.save_config(config)
                        store.set_meta('status','Account saved. Loading your channels…');refresh_requested.set();rules_requested.set()
                    except (ValueError,ProviderError) as exc:store.set_meta('status',str(exc) if isinstance(exc,ProviderError) else 'Account setup failed. Check your details.')
                elif cmd['kind']=='configure':
                    account_requested.set()
                elif cmd['kind']=='play-recording':
                    try:
                        payload=json.loads(cmd['payload']) if cmd['payload'].startswith('{') else {'id':cmd['payload'],'resume':True}
                        open_recording(payload['id'],payload.get('resume',True))
                    except (RecordingError,OSError,ValueError,KeyError) as exc:
                        xbmcgui.Dialog().notification('SofaTV',str(exc) if isinstance(exc,RecordingError) else 'The recording is unavailable.')
                elif cmd['kind'] in ('refresh-cloud-library','play-cloud','download-cloud','delete-cloud','backup-settings','restore-settings','diagnostics'):
                    try:
                        payload=json.loads(cmd['payload']) if cmd['kind'] in ('play-cloud','download-cloud','delete-cloud') else cmd['payload']
                        if cmd['kind']=='play-cloud':stop_playback()
                        work_queue.put((cmd['kind'],payload,play_generation[0]))
                    except (ValueError,KeyError):pass
                elif cmd['kind'] in ('refresh-provider-library','provider-series','play-provider','play-catchup','check-system-update','install-system-update','rollback-system-update','pair-household','sync-household'):
                    try:
                        payload=json.loads(cmd['payload']) if cmd['kind'] in ('refresh-provider-library','play-provider','play-catchup','pair-household') else cmd['payload']
                        if cmd['kind'] in ('play-provider','play-catchup'):
                            if not recorder.can_watch():raise RecordingError('Recordings use the available provider connections.')
                            stop_playback()
                        work_queue.put((cmd['kind'],payload,play_generation[0]))
                    except (ValueError,RecordingError) as exc:xbmcgui.Dialog().notification('SofaTV',str(exc) if isinstance(exc,RecordingError) else 'Choose an available provider title.')
                elif cmd['kind']=='check-update':
                    update_requested.set()
                elif cmd['kind'] in ('install-update','rollback-update'):
                    restart_pending.set()
                    safe=box_idle() and not cloud.busy.is_set() and not manual_work.is_set()
                    try:
                        if cmd['kind']=='install-update':updater.request_install(app_version,safe)
                        else:updater.request_rollback(safe)
                        events.emit('update_request',outcome='install' if cmd['kind']=='install-update' else 'rollback')
                        xbmc.executebuiltin('RestartApp')
                    except UpdateError as exc:
                        events.emit('update_request',outcome='blocked')
                        restart_pending.clear()
                        auto_queued=False
                        xbmcgui.Dialog().notification('SofaTV',str(exc),time=8000)
            if not pending_stop[0]:player.tick()
    finally:
        monitor.detach()
        stop_worker.set()
        try:
            player.halt(asynchronous=True)
        except sqlite3.Error as exc:
            # A status write can fail after the native Stop has been issued.
            # Continue closing the recorder, streams and LAN server.
            xbmc.log('SofaTV shutdown storage error: '+getattr(exc,'sqlite_errorname','unknown'),xbmc.LOGERROR)
        player.stopped.wait(2)
        recorder.shutdown()
        for key in tuple(held_provider_keys):household.release_live(key)
        for buffer in shifts.values():buffer.close()
        if local_media[0]:local_media[0].close()
        cloud_proxy.close()
        cloud_worker.join(12)
        home.clearProperty('sofatv.playback-timeline')
        home.clearProperty('sofatv.service')
        home.clearProperty('sofatv.code')
        if web:
            web.shutdown();web.server_close()
        # The network worker has bounded socket timeouts and is daemonized.


if __name__=='__main__':
    os.umask(0o077)
    try:
        store = Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))
        with store.catalog_session():
            run(store)
    except sqlite3.Error as exc:
        # Do not log SQL parameters, credentials or provider URLs.
        xbmc.log('SofaTV catalogue error: '+getattr(exc,'sqlite_errorname','unknown'),xbmc.LOGERROR)
        xbmcgui.Dialog().notification('SofaTV','Storage error. Check your microSD card and restart SofaTV.',time=10000)
        raise
