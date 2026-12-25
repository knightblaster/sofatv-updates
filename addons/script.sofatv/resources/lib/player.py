"""Single Kodi video player with durable recording resume and safe live retries."""
import threading
import copy
import json
import math
import time
from urllib.parse import urlsplit
import xbmc
import xbmcgui
from .core import XtreamClient
from .recording import ACTIVE
from .telemetry import EventLog
from .timeshift import TimeshiftError


class TelevisionPlayer(xbmc.Player):
    def __init__(self, store, experience, library):
        super().__init__();self.event_log=EventLog(store.directory);self.tune_started_at=0;self.stopped=threading.Event();self.stopped.set();self.stop_pending=False;self.store=store;self.experience=experience;self.library=library
        self.desired=None;self.recording_id=None;self.resume_pending=0
        self.attempt=0;self.retry_at=0;self.deadline=0;self.started=False
        self.failed=threading.Event();self.current_source=None;self.last_saved=0;self.last_position=None;self.cloud_recording=False;self.replay_mode=False;self.pause_pending=False
        self.provider_id=None;self.provider_kind=None;self.replay_position=0
        self._viewer_experience=None;self._viewer_library=None
        self._pause_requested_at=0;self.native_stopped=threading.Event()
        self._replay_seek_requested=False;self._replay_seek_observed=None;self._replay_seek_at=0
        self._buffered_pause=None;self._buffered_resume=None;self._recovery_target=None

    @staticmethod
    def replay_support():
        """The native adaptive reader supplies a growing HLS display timeline.

        Kodi's default FFmpeg HLS reader reports no duration for EVENT, which
        disables its native pause and seek controls. Do not silently select it.
        The binary is supplied by the system image, outside the app OTA ZIP.
        """
        message='Continuous replay needs a fresh SofaTV 2.0 image with InputStream Adaptive enabled. App or system updates do not install this component. Live TV is still available.'
        try:
            import xbmcaddon
            if not xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)'):
                return {'available':False,'message':message}
            version=xbmcaddon.Addon('inputstream.adaptive').getAddonInfo('version')
            values=tuple(int(part) for part in version.split('.')[:3])
            minimum={20:(20,3,18),21:(21,5,22)}.get(values[0])
            if len(values)!=3 or minimum is None or values<minimum:
                return {'available':False,'message':message}
            return {'available':True,'message':'','addon':'inputstream.adaptive','version':version}
        except (ImportError,RuntimeError,AttributeError,ValueError,IndexError):
            return {'available':False,'message':message}

    def _settle_replay(self):
        """Keep initial seek/pause until native adaptive timing is available."""
        if not self.replay_mode or not self.started:return
        try:
            if not self.isPlayingVideo() or self.getTotalTime()<=0:return
            if xbmc.getCondVisibility('Player.Caching') or xbmc.getCondVisibility('Player.Seeking'):
                self._replay_seek_observed=None;return
            if self.resume_pending>0:
                now=time.monotonic()
                if not self._replay_seek_requested:
                    self.seekTime(self.resume_pending);self._replay_seek_requested=True;self._replay_seek_at=now
                    self.store.set_meta('playback_status','Preparing the saved replay position…');return
                position=self.getTime()
                if abs(position-self.resume_pending)>.75:
                    self._replay_seek_observed=None
                    if now-self._replay_seek_at>20:
                        self.resume_pending=0;self.pause_pending=False
                        self.store.set_meta('playback_status','The saved replay position could not settle. Choose Go Live or try Rewind again.')
                    return
                previous=self._replay_seek_observed
                if previous is None:self._replay_seek_observed=(now,position);return
                if now-previous[0]<.1 or position-previous[1]<.01:return
                self.resume_pending=0;self._replay_seek_observed=None
            if self.pause_pending:
                if xbmc.getCondVisibility('Player.Paused'):
                    self.pause_pending=False;self._pause_requested_at=0
                elif not self._pause_requested_at or time.monotonic()-self._pause_requested_at>=1:
                    self.pause();self._pause_requested_at=time.monotonic()
        except Exception:
            # AVStarted can precede native capability publication. The service
            # tick retries without replacing the media URL or capture producer.
            pass

    def cancel_buffered_resume(self):
        self._buffered_pause=None
        self._buffered_resume=None
        self._recovery_target=None

    def _owns_replay(self,channel,source):
        return (channel and self.desired==channel and self.replay_mode and
                self.current_source==source and not self.stop_pending and
                self.isPlayingVideo() and self.getPlayingFile()==source)

    def pause_buffered(self,source):
        """Remember native headroom at Pause, before the growing EVENT hides a stall."""
        self.cancel_buffered_resume()
        channel=self.desired
        try:
            if not self._owns_replay(channel,source):return False
            position=self.getTime();total=self.getTotalTime()
            # A healthy decoder can resume exactly in place. Seeking here
            # discards its queues and briefly mixes pre- and post-seek PTS.
            ready=(math.isfinite(position) and math.isfinite(total) and
                   0<=position<=total-3 and not xbmc.getCondVisibility('Player.Caching')
                   and not xbmc.getCondVisibility('Player.Seeking'))
            if not self._owns_replay(channel,source):return False
            self.pause()
            self._buffered_pause=(channel,source,position,ready)
            return True
        except (RuntimeError,ValueError,TypeError,OverflowError):
            self.cancel_buffered_resume()
            return False

    def _finish_buffered_resume(self):
        pending=self._buffered_resume
        if pending is None:return
        channel,source,target,started,observed=pending
        now=time.monotonic()
        try:
            if not self._owns_replay(channel,source) or not xbmc.getCondVisibility('Player.Paused'):
                self.cancel_buffered_resume();return
            if now-started>3:
                # Keep the original frame through a timeout. The native
                # display clock can still describe pre-seek read-ahead.
                self._buffered_resume=None
                self.store.set_meta('playback_status','Replay could not settle. Still paused. Choose Rewind or Go Live.')
                return
            # Kodi refreshes its display clock independently of seekTime().
            # Keep the decoder paused until two subsequent positions agree.
            if now-started<.2:return
            actual=self.getTime()
            if (xbmc.getCondVisibility('Player.Seeking') or xbmc.getCondVisibility('Player.Caching')
                    or not math.isfinite(actual) or actual<0 or abs(actual-target)>2):
                self._buffered_resume=(channel,source,target,started,None)
                return
            if observed is None or abs(actual-observed[1])>.1:
                self._buffered_resume=(channel,source,target,started,(now,actual))
                return
            if now-observed[0]<.1:return
            if self._owns_replay(channel,source) and xbmc.getCondVisibility('Player.Paused'):
                self.pause()
            self.cancel_buffered_resume()
        except (RuntimeError,ValueError,TypeError,OverflowError):
            self._buffered_resume=None
            self.store.set_meta('playback_status','Replay could not resume. Choose Rewind or Go Live.')

    def toggle_buffered_pause(self, source):
        """Preserve healthy queues. Recover a starved reader while it is still paused."""
        try:
            parsed=urlsplit(source) if isinstance(source,str) else None
            name=parsed.path.rsplit('/',1)[-1] if parsed else ''
            if (not parsed or parsed.scheme!='http' or parsed.hostname not in ('127.0.0.1','::1')
                    or not name.startswith(('live-','replay-')) or not name.endswith('.m3u8')):
                return False
            channel=self.desired
            if (not channel or not self.replay_mode or self.current_source!=source
                    or not self.isPlayingVideo() or self.getPlayingFile()!=source):
                return False
            if self._buffered_resume is not None:
                # A second press cancels the pending resume, keeping Pause.
                self._buffered_resume=None
                return True
            if not xbmc.getCondVisibility('Player.Paused'):
                return self.pause_buffered(source)
            position=self.getTime();total=self.getTotalTime()
            recovery=self._recovery_target
            if recovery is not None and recovery[:2]==(channel,source):
                position=recovery[2]
            if (type(position) not in (int,float) or type(total) not in (int,float)
                    or not math.isfinite(position) or not math.isfinite(total)
                    or not 0<=position<total):
                self.store.set_meta('playback_status','The saved replay position is unavailable. Keep paused or choose Go Live.')
                return False
            # Recheck both bookkeeping and the actual native media URI.
            # A native file change can precede its Python callback.
            if (self.desired!=channel or not self.replay_mode or self.current_source!=source
                    or not self.isPlayingVideo() or self.getPlayingFile()!=source
                    or not xbmc.getCondVisibility('Player.Paused')):
                return False
            saved=self._buffered_pause
            self._buffered_pause=None
            healthy=(saved is not None and saved[:2]==(channel,source) and saved[3]
                     and abs(saved[2]-position)<=1 and not xbmc.getCondVisibility('Player.Caching')
                     and not xbmc.getCondVisibility('Player.Seeking'))
            # The adaptive reader clamps seeks close to the live edge.
            # A short pause must never be pulled back by its live delay.
            if not healthy and total-position>=16:
                self.replay_position=position
                self._recovery_target=(channel,source,position)
                self.seekTime(position)
                if not self._owns_replay(channel,source) or not xbmc.getCondVisibility('Player.Paused'):
                    return False
                self._buffered_resume=(channel,source,position,time.monotonic(),None)
                return True
            if self._owns_replay(channel,source) and xbmc.getCondVisibility('Player.Paused'):
                self.pause()
                self.cancel_buffered_resume()
                return True
            return False
        except (RuntimeError,ValueError,TypeError,OverflowError):
            self.store.set_meta('playback_status','Replay could not resume from its saved position. Keep paused or choose Go Live.')
            return False

    def _viewer_candidate(self):
        """Capture the viewer once without rebuilding schemas or discovery."""
        experience=copy.copy(self.experience)
        profile=getattr(self.experience,'profile',None)
        experience.profile_id=profile()['id'] if callable(profile) else getattr(experience,'profile_id',None)
        library=copy.copy(self.library);library.experience=experience
        return experience,library

    def _progress_owner(self):
        return self._viewer_experience or self.experience,self._viewer_library or self.library

    def _viewer_still_active(self):
        owner=self._viewer_experience
        if owner is None or getattr(owner,'profile_id',None) is None:return True
        try:return self.experience.profile()['id']==owner.profile_id
        except (ValueError,KeyError):return False

    def onAVStarted(self):
        self.stopped.clear()
        self.started=True;self.deadline=0
        if self.desired:self.event_log.emit('tune_started',elapsed_ms=max(0,(time.monotonic()-self.tune_started_at)*1000),buffered=bool(self.current_source),retry=self.attempt)
        self.attempt=0
        if self.desired:
            old=self.store.meta('last_channel')
            if old and old!=self.desired:self.store.set_meta('previous_channel',old)
            self.store.set_meta('last_channel',self.desired);self._progress_owner()[0].remember(self.desired)
        self.store.set_meta('playback_status','Playing')
        # The service tick owns replay controls. Callback and service threads
        # must not both issue a toggle pause for the same initial request.
        if not self.replay_mode and self.resume_pending>0:
            try:self.seekTime(self.resume_pending)
            except Exception:pass
            self.resume_pending=0
        if self.pause_pending and not self.replay_mode:
            self.pause_pending=False
            try:self.pause()
            except Exception:pass

    def onPlayBackError(self):self.failed.set()
    def onPlayBackEnded(self):
        try:
            experience,library=self._progress_owner()
            if self.desired and self.replay_mode:
                # A growing EVENT ends only when its bounded buffer fills. Keep
                # saved media selected until the viewer explicitly chooses Live.
                self.store.set_meta('playback_status','Saved replay finished. Choose Go Live to resume live TV.')
            elif self.desired:self.failed.set()
            elif self.provider_id and self.last_position:
                position,total=self.last_position
                experience.set_media_progress('provider',self.provider_id,total or position,total)
            elif self.recording_id and self.last_position:
                try:
                    p,total=self.last_position
                    if self.cloud_recording:experience.set_media_progress('cloud',self.recording_id,total or p,total)
                    else:
                        library.set_progress(self.recording_id,total or p,total,0)
                        row=library.timers.get(self.recording_id)
                        if row and row['state'] in ACTIVE and self._viewer_still_active():self.store.command('play-recording',json.dumps({'id':self.recording_id,'resume':True}))
                except Exception:pass
        finally:
            # The service may release IDs and HTTP sources once this is set.
            # Finish progress and chase commands before publishing completion.
            self.stopped.set()
    def onPlayBackStopped(self):
        self.cancel_buffered_resume()
        if not self.stop_pending:
            self.save_progress()
            # A native OSD/JSON-RPC Stop has no queued SofaTV command. Preserve
            # its reason separately from natural End, which keeps saved replay.
            if self.desired and not self.failed.is_set():self.native_stopped.set()
        self.stopped.set()

    def save_progress(self):
        if not self.recording_id and not self.provider_id:return
        try:
            if self.isPlayingVideo():
                position,total=self.getTime(),self.getTotalTime();self.last_position=(position,total)
                experience,library=self._progress_owner()
                if self.provider_id:experience.set_media_progress('provider',self.provider_id,position,total)
                elif self.cloud_recording:experience.set_media_progress('cloud',self.recording_id,position,total)
                else:library.set_progress(self.recording_id,position,total,0)
        except Exception:pass

    def finish_halt(self):
        """Clear deletion guards only after native playback has stopped."""
        self.store.confirm_stopped()
        self.desired=None;self.recording_id=None;self.stop_pending=False
        self.deadline=self.retry_at=0;self.failed.clear();self.resume_pending=0
        self.replay_mode=False;self.cloud_recording=False;self.pause_pending=False;self.current_source=None
        self.provider_id=None;self.provider_kind=None;self.replay_position=0
        self._viewer_experience=None;self._viewer_library=None
        self._pause_requested_at=0;self.native_stopped.clear()
        self._replay_seek_requested=False;self._replay_seek_observed=None;self._replay_seek_at=0
        self._buffered_pause=None;self._buffered_resume=None;self._recovery_target=None
        self.stopped.set()

    def halt(self, asynchronous=False):
        self.cancel_buffered_resume()
        self.save_progress();self.desired=None
        self.deadline=self.retry_at=0;self.failed.clear();self.resume_pending=0;self.pause_pending=False;self._pause_requested_at=0
        if asynchronous:
            # Keep the recording guard and Python HTTP endpoint alive while the
            # native GUI owns Stop; synchronous Stop can wait on that endpoint.
            self.stop_pending=True
            xbmc.executebuiltin('PlayerControl(Stop)',False)
            self.store.set_meta('playback_status','Stopping playback…')
        else:
            self.stop();self.finish_halt()

    @staticmethod
    def _playback_identity(item,kind):
        # Kodi saves play state on Stop. Stat'ing a transient HTTP playlist
        # here can wait for the very player that is closing it. Use a bounded,
        # credential-free database key. SofaTV owns per-viewer resume offsets.
        item.setProperty('original_listitem_url','plugin://script.sofatv/session/'+kind)

    def tune(self, channel_id, retry=False, url_override=None, replay=False):
        owner=self._progress_owner() if retry and self._viewer_experience is not None else self._viewer_candidate()
        config=self.store.config();channel=owner[0].channel(channel_id)
        if not config or not channel:return
        self.save_progress();self._viewer_experience,self._viewer_library=owner
        replay_retry=bool(replay or (retry and self.replay_mode))
        if replay_retry and retry:self.resume_pending=self.replay_position
        self._replay_seek_requested=False;self._replay_seek_observed=None;self._replay_seek_at=0
        self._buffered_pause=None;self._buffered_resume=None;self._recovery_target=None
        self.replay_mode=replay_retry;self.provider_id=None;self.provider_kind=None
        if not retry:self.attempt=0
        self.recording_id=None;self.desired=str(channel_id)
        self.retry_at=0;self.failed.clear();self.started=False;self.deadline=time.monotonic()+30
        self.stopped.clear();self.native_stopped.clear();self.current_source=url_override;self.tune_started_at=time.monotonic()
        self.event_log.emit('tune_requested',buffered=bool(url_override),retry=self.attempt)
        self.store.set_meta('playback_status','Opening '+channel['name'])
        item=xbmcgui.ListItem(label=channel['name']);item.setInfo('video',{'title':channel['name'],'mediatype':'video'})
        self._playback_identity(item,'live')
        item.setProperty('IsPlayable','true');item.setContentLookup(False)
        item.setProperty('isrealtimestream','false' if url_override else 'true')
        item.setMimeType('application/vnd.apple.mpegurl' if url_override or config['format']=='m3u8' else 'video/mp2t')
        native_live=bool(url_override and '/live-' in urlsplit(url_override).path)
        if replay_retry or native_live:
            item.setProperty('inputstream','inputstream.adaptive')
            item.setProperty('inputstream.adaptive.manifest_type','hls')
            item.setProperty('inputstream.adaptive.play_timeshift_buffer','true')
        if url_override and self.resume_pending>0 and not replay_retry:
            item.setProperty('StartOffset',str(self.resume_pending))
        url=url_override or XtreamClient(config).stream_url(channel_id)
        if not url_override and config['format']=='ts':url+='|seekable=0'
        self.play(url,item,windowed=False)

    def recording(self, ident, url, title, resume=True, cloud=False):
        owner=self._viewer_candidate()
        self.halt();self._viewer_experience,self._viewer_library=owner
        self.recording_id=ident;self.last_position=None;self.cloud_recording=cloud
        self.store.set_meta('playing_recording',ident)
        progress=owner[0].media_progress('cloud',ident) if cloud else owner[1].progress(ident)
        offset=progress['position'] if resume else 0
        self.resume_pending=0;self.stopped.clear()
        item=xbmcgui.ListItem(label=title);item.setInfo('video',{'title':title,'mediatype':'video'})
        self._playback_identity(item,'cloud' if cloud else 'recording')
        item.setProperty('IsPlayable','true');item.setContentLookup(False);item.setMimeType('application/vnd.apple.mpegurl')
        if offset>0:item.setProperty('StartOffset',str(offset))
        self.play(url,item,windowed=False)

    def replay(self, channel_id, url, position):
        support=self.replay_support()
        if not support['available']:raise TimeshiftError(support['message'])
        self.resume_pending=max(0,float(position));self.replay_position=self.resume_pending
        self._pause_requested_at=0
        self.tune(channel_id,url_override=url,replay=True)

    def provider(self, descriptor, resume=True):
        """Play a worker-validated provider descriptor after service Stop completes.

        The service owns provider allowance checks and profile restrictions.
        Direct provider URLs do not depend on the local Python HTTP server.
        """
        url=str(descriptor.get('url') or '');parts=urlsplit(url)
        if (descriptor.get('kind') not in ('vod','episode','catchup') or
                parts.scheme not in ('http','https') or not parts.hostname or
                parts.username or parts.password or any(ord(c)<32 for c in url)):
            raise ValueError('The provider video is unavailable.')
        owner=self._viewer_candidate()
        self.halt();self._viewer_experience,self._viewer_library=owner
        self.provider_id=str(descriptor['media_id']);self.provider_kind=descriptor['kind']
        self.last_position=None;self.failed.clear();self.started=False;self.deadline=time.monotonic()+30
        self.stopped.clear();self.store.set_meta('playback_status','Opening '+str(descriptor['title']))
        progress=owner[0].media_progress('provider',self.provider_id)
        try:offset=float(progress['position']) if resume else 0
        except (TypeError,ValueError,KeyError):offset=0
        if not math.isfinite(offset):offset=0
        self.resume_pending=max(0,offset)
        item=xbmcgui.ListItem(label=descriptor['title']);item.setInfo('video',{'title':descriptor['title'],'mediatype':'video'})
        self._playback_identity(item,self.provider_kind)
        item.setProperty('IsPlayable','true');item.setContentLookup(False);item.setProperty('isrealtimestream','false')
        item.setMimeType(descriptor.get('mime_type','video/mp4'))
        if self.resume_pending:item.setProperty('StartOffset',str(self.resume_pending))
        self.play(url,item,windowed=False)

    def files(self, urls, title='Cloud recording'):
        self.halt();playlist=xbmc.PlayList(xbmc.PLAYLIST_VIDEO);playlist.clear()
        for url in urls:
            item=xbmcgui.ListItem(label=title);item.setProperty('IsPlayable','true');item.setContentLookup(False)
            self._playback_identity(item,'cloud')
            playlist.add(str(url),item)
        self.play(playlist)

    def tick(self):
        now=time.monotonic()
        if (self.recording_id or self.provider_id) and now-self.last_saved>=5:self.save_progress();self.last_saved=now
        if self.replay_mode:
            self._finish_buffered_resume()
            self._settle_replay()
            try:
                recovery=self._recovery_target
                if (recovery is not None and self._buffered_resume is None and
                        self._owns_replay(*recovery[:2]) and not xbmc.getCondVisibility('Player.Paused')):
                    self.cancel_buffered_resume()
                if self.isPlayingVideo() and not self.resume_pending and self._recovery_target is None:
                    self.replay_position=max(0,self.getTime())
            except Exception:pass
        if self.provider_id and (self.failed.is_set() or (self.deadline and now>self.deadline)):
            self.halt();self.store.set_meta('playback_status','Provider video unavailable. Try another title or refresh the library.')
            xbmcgui.Dialog().notification('SofaTV','Provider video unavailable. Try another title.',time=6000)
        if self.desired and (self.failed.is_set() or (self.deadline and now>self.deadline)):
            self.failed.clear();self.deadline=0
            self.event_log.emit('tune_failed',retry=self.attempt)
            if self.attempt<2:
                self.attempt+=1;self.retry_at=now+2**self.attempt;self.store.set_meta('playback_status','Reconnecting…')
            else:
                self.halt();self.store.set_meta('playback_status','Channel unavailable. Try another channel or stream format.')
                xbmcgui.Dialog().notification('SofaTV','Channel unavailable. Try another channel.',time=6000)
        if self.desired and self.retry_at and now>=self.retry_at:self.tune(self.desired,True,self.current_source)
