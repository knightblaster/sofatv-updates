"""Single Kodi video player with durable recording resume and safe live retries."""
import threading
import json
import time
import xbmc
import xbmcgui
from .core import XtreamClient
from .recording import ACTIVE
from .telemetry import EventLog


class TelevisionPlayer(xbmc.Player):
    def __init__(self, store, experience, library):
        super().__init__();self.event_log=EventLog(store.directory);self.tune_started_at=0;self.stopped=threading.Event();self.stopped.set();self.stop_pending=False;self.store=store;self.experience=experience;self.library=library
        self.desired=None;self.recording_id=None;self.resume_pending=0
        self.attempt=0;self.retry_at=0;self.deadline=0;self.started=False
        self.failed=threading.Event();self.current_source=None;self.last_saved=0;self.last_position=None;self.cloud_recording=False;self.replay_mode=False;self.pause_pending=False

    def onAVStarted(self):
        self.stopped.clear()
        self.started=True;self.deadline=0
        if self.desired:self.event_log.emit('tune_started',elapsed_ms=max(0,(time.monotonic()-self.tune_started_at)*1000),buffered=bool(self.current_source),retry=self.attempt)
        self.attempt=0
        if self.desired:
            old=self.store.meta('last_channel')
            if old and old!=self.desired:self.store.set_meta('previous_channel',old)
            self.store.set_meta('last_channel',self.desired);self.experience.remember(self.desired)
        self.store.set_meta('playback_status','Playing')
        if self.resume_pending>0:
            try:self.seekTime(self.resume_pending)
            except Exception:pass
            self.resume_pending=0
        if self.pause_pending:
            self.pause_pending=False
            try:self.pause()
            except Exception:pass

    def onPlayBackError(self):self.failed.set()
    def onPlayBackEnded(self):
        try:
            if self.desired and self.replay_mode:self.store.command('go-live')
            elif self.desired:self.failed.set()
            elif self.recording_id and self.last_position:
                try:
                    p,total=self.last_position
                    if self.cloud_recording:self.experience.set_media_progress('cloud',self.recording_id,total or p,total)
                    else:
                        self.library.set_progress(self.recording_id,total or p,total,0)
                        row=self.library.timers.get(self.recording_id)
                        if row and row['state'] in ACTIVE:self.store.command('play-recording',json.dumps({'id':self.recording_id,'resume':True}))
                except Exception:pass
        finally:
            # The service may release IDs and HTTP sources once this is set.
            # Finish progress and chase commands before publishing completion.
            self.stopped.set()
    def onPlayBackStopped(self):
        if not self.stop_pending:self.save_progress()
        self.stopped.set()

    def save_progress(self):
        if not self.recording_id:return
        try:
            if self.isPlayingVideo():
                position,total=self.getTime(),self.getTotalTime();self.last_position=(position,total)
                if self.cloud_recording:self.experience.set_media_progress('cloud',self.recording_id,position,total)
                else:self.library.set_progress(self.recording_id,position,total,0)
        except Exception:pass

    def finish_halt(self):
        """Clear deletion guards only after native playback has stopped."""
        self.desired=None;self.recording_id=None;self.stop_pending=False
        self.store.set_meta('playing_recording','')
        self.deadline=self.retry_at=0;self.failed.clear();self.resume_pending=0
        self.replay_mode=False;self.cloud_recording=False;self.pause_pending=False;self.current_source=None
        self.store.set_meta('playback_status','Stopped');self.stopped.set()

    def halt(self, asynchronous=False):
        self.save_progress();self.desired=None
        self.deadline=self.retry_at=0;self.failed.clear();self.resume_pending=0;self.pause_pending=False
        if asynchronous:
            # Keep the recording guard and Python HTTP endpoint alive while the
            # native GUI owns Stop; synchronous Stop can wait on that endpoint.
            self.stop_pending=True;self.stopped.clear()
            xbmc.executebuiltin('PlayerControl(Stop)',False)
            self.store.set_meta('playback_status','Stopping playback…')
        else:
            self.stop();self.finish_halt()

    def tune(self, channel_id, retry=False, url_override=None):
        config=self.store.config();channel=self.experience.channel(channel_id)
        if not config or not channel:return
        self.replay_mode=False
        if not retry:self.attempt=0
        self.save_progress();self.recording_id=None;self.desired=str(channel_id)
        self.retry_at=0;self.failed.clear();self.started=False;self.deadline=time.monotonic()+30
        self.stopped.clear();self.current_source=url_override;self.tune_started_at=time.monotonic()
        self.event_log.emit('tune_requested',buffered=bool(url_override),retry=self.attempt)
        self.store.set_meta('playback_status','Opening '+channel['name'])
        item=xbmcgui.ListItem(label=channel['name']);item.setInfo('video',{'title':channel['name'],'mediatype':'video'})
        item.setProperty('IsPlayable','true');item.setContentLookup(False)
        item.setProperty('isrealtimestream','false' if url_override else 'true')
        item.setMimeType('application/vnd.apple.mpegurl' if url_override or config['format']=='m3u8' else 'video/mp2t')
        if url_override and self.resume_pending>0:
            item.setProperty('StartOffset',str(self.resume_pending));self.resume_pending=0
        url=url_override or XtreamClient(config).stream_url(channel_id)
        if not url_override and config['format']=='ts':url+='|seekable=0'
        self.play(url,item,windowed=False)

    def recording(self, ident, url, title, resume=True, cloud=False):
        self.halt();self.recording_id=ident;self.last_position=None;self.cloud_recording=cloud
        self.store.set_meta('playing_recording',ident)
        progress=self.experience.media_progress('cloud',ident) if cloud else self.library.progress(ident)
        offset=progress['position'] if resume else 0
        self.resume_pending=0;self.stopped.clear()
        item=xbmcgui.ListItem(label=title);item.setInfo('video',{'title':title,'mediatype':'video'})
        item.setProperty('IsPlayable','true');item.setContentLookup(False);item.setMimeType('application/vnd.apple.mpegurl')
        if offset>0:item.setProperty('StartOffset',str(offset))
        self.play(url,item,windowed=False)

    def replay(self, channel_id, url, position):
        self.resume_pending=max(0,float(position));self.tune(channel_id,url_override=url);self.replay_mode=True

    def files(self, urls, title='Cloud recording'):
        self.halt();playlist=xbmc.PlayList(xbmc.PLAYLIST_VIDEO);playlist.clear()
        for url in urls:
            item=xbmcgui.ListItem(label=title);item.setProperty('IsPlayable','true');item.setContentLookup(False)
            playlist.add(str(url),item)
        self.play(playlist)

    def tick(self):
        now=time.monotonic()
        if self.recording_id and now-self.last_saved>=5:self.save_progress();self.last_saved=now
        if self.desired and (self.failed.is_set() or (self.deadline and now>self.deadline)):
            self.failed.clear();self.deadline=0
            self.event_log.emit('tune_failed',retry=self.attempt)
            if self.attempt<2:
                self.attempt+=1;self.retry_at=now+2**self.attempt;self.store.set_meta('playback_status','Reconnecting…')
            else:
                self.halt();self.store.set_meta('playback_status','Channel unavailable. Try another channel or stream format.')
                xbmcgui.Dialog().notification('SofaTV','Channel unavailable. Try another channel.',time=6000)
        if self.desired and self.retry_at and now>=self.retry_at:self.tune(self.desired,True,self.current_source)
