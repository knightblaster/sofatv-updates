"""Long-lived player, LAN setup, and asynchronous catalogue refresh."""
import os
import json
import sys
import threading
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


class TelevisionPlayer(xbmc.Player):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.desired = None
        self.attempt = 0
        self.retry_at = 0
        self.deadline = 0
        self.started = False
        self.failed = threading.Event()

    def onAVStarted(self):
        self.started = True
        self.deadline = 0
        self.attempt = 0
        if self.desired:
            self.store.set_meta('last_channel',self.desired)
            self.store.set_meta('playback_status','Playing')

    def onPlayBackError(self):
        self.failed.set()

    def onPlayBackEnded(self):
        if self.desired:
            self.failed.set()

    def tune(self, channel_id, retry=False):
        config = self.store.config()
        channel = self.store.channel(channel_id)
        if not config or not channel:
            return
        if not retry:
            self.attempt = 0
        self.desired = str(channel_id)
        self.retry_at = 0
        self.failed.clear()
        self.started = False
        self.deadline = time.monotonic()+30
        self.store.set_meta('playback_status','Opening '+channel['name'])
        item = xbmcgui.ListItem(label=channel['name'])
        item.setInfo('video',{'title':channel['name'],'mediatype':'video'})
        item.setProperty('IsPlayable','true')
        item.setProperty('isrealtimestream','true')
        item.setContentLookup(False)
        item.setMimeType('video/mp2t' if config['format']=='ts' else 'application/vnd.apple.mpegurl')
        url = XtreamClient(config).stream_url(channel_id)
        if config['format']=='ts':
            url+='|seekable=0'
        self.play(url,item,windowed=False)

    def halt(self):
        self.desired = None
        self.deadline = self.retry_at = 0
        self.failed.clear()
        self.stop()
        self.store.set_meta('playback_status','Stopped')

    def tick(self):
        now = time.monotonic()
        if self.desired and (self.failed.is_set() or (self.deadline and now>self.deadline)):
            self.failed.clear()
            self.deadline = 0
            if self.attempt<2:
                self.attempt+=1
                self.retry_at=now+2**self.attempt
                self.store.set_meta('playback_status','Reconnecting…')
            else:
                self.halt()
                self.store.set_meta('playback_status','This channel could not be opened. Try another channel or change stream format in Setup.')
                xbmcgui.Dialog().notification('SofaTV','Channel unavailable. Try another channel.',time=6000)
                xbmc.executebuiltin('RunScript(script.sofatv)')
        if self.desired and self.retry_at and now>=self.retry_at:
            self.tune(self.desired,retry=True)


def run():
    os.umask(0o077)
    store = Store(xbmcvfs.translatePath('special://profile/addon_data/script.sofatv'))
    # Do not replay a pending command left behind by a power cut.
    store.take_commands()
    home = xbmcgui.Window(10000)
    monitor = xbmc.Monitor()
    gate = PairingGate()
    if not store.config():
        gate.arm()
    mutation = threading.RLock()
    refresh_requested = threading.Event()
    stop_worker = threading.Event()
    account_requested = threading.Event()
    update_requested = threading.Event()
    player = TelevisionPlayer(store)
    timers=Timers(store)
    recorder=Recorder(timers)
    cloud=Cloud(store,timers)
    restart_pending=threading.Event()
    updater=Updates(os.environ.get('SOFATV_HELPER_ROOT','/storage/.config/sofatv'))
    app_version=xbmcaddon.Addon().getAddonInfo('version')
    policy=UpdatePolicy(store,app_version)

    def box_idle():
        return not recorder.workers and not timers.busy(within=600) and not player.desired and not player.isPlaying()

    def upload_idle():
        return not restart_pending.is_set() and box_idle()

    def save_cloud(values):
        try:
            cloud.set_config(values)
        except CloudError as exc:
            raise ProviderError(str(exc)) from None

    def save_config(config):
        with mutation:
            if recorder.workers or timers.busy():
                raise ProviderError('A recording is active. Cancel it before changing the subscription.')
            player.halt()
            store.save_config(config)
            store.set_meta('status','Account saved. Loading your channels…')
            refresh_requested.set()

    def update_loop():
        while not stop_worker.wait(2):
            if not updater.repo():
                continue
            if not policy.due(requested=update_requested.is_set(),blocked=timers.busy(within=600) or cloud.uploading.is_set()):
                continue
            update_requested.clear()
            try:
                store.set_meta('update_status','Checking signed GitHub release…')
                result=updater.check_and_stage(app_version)
                policy.checked(True)
                store.set_meta('update_status','Downloaded '+result['version']+'; ready to install' if result else 'Up to date · '+app_version)
                if result and policy.notify_once(result['version']):
                    xbmcgui.Dialog().notification('SofaTV update ready',result['version']+' downloaded. Open Updates to install.',time=10000)
            except Exception as exc:
                policy.checked(False)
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
                    categories,channels=XtreamClient(config).catalog()
                    with mutation:
                        if store.config()!=config:
                            continue
                        store.replace_catalog(categories,channels)
                    next_catalog=now+6*3600
                if forced or now>=next_guide:
                    data=XtreamClient(config).fetch('xmltv.php',limit=64*1024*1024)
                    with mutation:
                        if store.config()!=config:
                            continue
                        count=import_epg(store,data)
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

    web=None
    try:
        web=make_server(('0.0.0.0',8765),store,gate,
            ROOT/'resources'/'web'/'index.html',save_config,XtreamClient,on_cloud=save_cloud)
        threading.Thread(target=web.serve_forever,daemon=True).start()
    except OSError:
        store.set_meta('status','Phone setup is unavailable. Use Enter account with remote in Settings.')
    worker=threading.Thread(target=refresh_loop,daemon=True)
    worker.start()
    cloud_worker=threading.Thread(target=cloud.run,args=(stop_worker,upload_idle),daemon=True)
    cloud_worker.start()
    threading.Thread(target=update_loop,daemon=True).start()
    refresh_requested.set()
    home.setProperty('sofatv.service','ready')
    previous_pair=None
    next_network=0
    next_status=0
    last_revision=None
    last_minute=None
    next_recording=0
    healthy_marked=False
    auto_queued=False
    next_auto=0
    try:
        while not monitor.waitForAbort(.05):
            if time.monotonic()>=next_auto:
                next_auto=time.monotonic()+1
                safe_update=box_idle() and not cloud.uploading.is_set()
                activation=read_json(updater.data/'activation.json',{})
                if not auto_queued and policy.should_auto_install(updater.staged(),safe_update,activation):
                    store.command('install-update')
                    auto_queued=True
            if not healthy_marked and home.getProperty('sofatv.ui.ready')=='true':
                updater.mark_healthy(app_version)
                healthy_marked=True
            if time.monotonic()>=next_recording:
                next_recording=time.monotonic()+.5
                recorder.tick(store.config(),live_playing=bool(player.desired),stop_live=player.halt)
            if time.monotonic()>=next_status:
                next_status=time.monotonic()+1
                home.setProperty('sofatv.status',store.meta('status','Ready when you are.'))
                home.setProperty('sofatv.configured','true' if store.config() else '')
                revision=store.meta('revision')
                minute=int(time.time()//60)
                browser_active=str(xbmcgui.getCurrentWindowId())==home.getProperty('sofatv.window')
                if revision!=last_revision or (browser_active and minute!=last_minute):
                    last_revision=revision
                    last_minute=minute
                    xbmc.executebuiltin('NotifyAll(SofaTV,SofaTV.Refresh)')
            if time.monotonic()>=next_network:
                next_network=time.monotonic()+5
                ip=xbmc.getIPAddress()
                usable=bool(ip and ip!='0.0.0.0' and not ip.startswith('127.'))
                home.setProperty('sofatv.address','http://%s:8765/'%ip if usable and web else '')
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
                            segno.make('http://%s:8765/#%s'%current,micro=False).save(str(qr_path),scale=8,border=4)
                            home.setProperty('sofatv.qr',str(qr_path))
                        except Exception:
                            pass  # The typed URL and code remain usable without the QR package.
            commands=store.take_commands() if (store.directory/'command.wake').exists() else []
            for cmd in commands:
                if cmd['kind']=='refresh':
                    refresh_requested.set()
                elif cmd['kind'] in ('pair','pair-cloud'):
                    gate.arm();next_network=0
                elif cmd['kind']=='play':
                    if recorder.can_watch():
                        player.tune(cmd['payload'])
                    else:
                        xbmcgui.Dialog().notification('SofaTV','Recording uses the available provider connections.',time=6000)
                elif cmd['kind']=='stop':
                    player.halt()
                elif cmd['kind']=='configure':
                    account_requested.set()
                elif cmd['kind']=='play-recording':
                    try:
                        row=timers.get(cmd['payload'])
                        files=timers.files(row) if row else []
                        if not files:raise RecordingError('Reconnect the recording drive.')
                        player.halt()
                        playlist=xbmc.PlayList(xbmc.PLAYLIST_VIDEO);playlist.clear()
                        for part in files:playlist.add(str(part))
                        player.play(playlist)
                    except (RecordingError,OSError):
                        xbmcgui.Dialog().notification('SofaTV','The recording files are unavailable.')
                elif cmd['kind']=='check-update':
                    update_requested.set()
                elif cmd['kind'] in ('install-update','rollback-update'):
                    restart_pending.set()
                    safe=box_idle() and not cloud.uploading.is_set()
                    try:
                        if cmd['kind']=='install-update':updater.request_install(app_version,safe)
                        else:updater.request_rollback(safe)
                        xbmc.executebuiltin('RestartApp')
                    except UpdateError as exc:
                        restart_pending.clear()
                        auto_queued=False
                        xbmcgui.Dialog().notification('SofaTV',str(exc),time=8000)
            player.tick()
    finally:
        stop_worker.set()
        recorder.shutdown()
        cloud_worker.join(12)
        home.clearProperty('sofatv.service')
        home.clearProperty('sofatv.code')
        if web:
            web.shutdown();web.server_close()
        # The network worker has bounded socket timeouts and is daemonized.


if __name__=='__main__':
    run()
