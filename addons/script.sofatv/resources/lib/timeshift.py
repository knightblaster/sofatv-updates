"""Bounded USB HLS timeshift and local-only media serving; original codecs retained."""
import csv
import datetime as dt
import http.server
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit
from .core import XtreamClient
from .recording import Timers, RecordingError, RESERVE_BYTES

MAX_SEGMENTS = 4096
MAX_PLAYLIST_BYTES = 2 * 1024 * 1024


class TimeshiftError(Exception):pass


class MediaServer:
    """Serve only an explicitly selected directory on loopback, never credentials."""
    def __init__(self):
        self.directory=None;self.token=secrets.token_urlsafe(24);self.playlist=None
        self.lock=threading.RLock();self.snapshots={};self.playlists={}
        owner=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def setup(self):super().setup();self.connection.settimeout(5)
            def do_HEAD(self):
                self.headers_only=True;self.do_GET()
            def do_GET(self):
                path=urlsplit(self.path).path
                with owner.lock:token=owner.token;directory=owner.directory
                prefix='/'+token+'/'
                if not path.startswith(prefix):self.send_error(404);return
                name=path[len(prefix):]
                if name=='index.m3u8' or re.fullmatch(r'(?:replay|live)-[a-f0-9]{16}\.m3u8',name):
                    try:
                        if name=='index.m3u8':body=owner.manifest().encode()
                        else:
                            with owner.lock:
                                callback=owner.playlists.get(name);snapshot=owner.snapshots.get(name)
                            # Callback owns its own lock. Never call it under the
                            # HTTP lock: native Stop can still be reading here.
                            if callback:body=(callback(getattr(self,'headers_only',False)) if name.startswith('live-') else callback()).encode()
                            elif snapshot is not None:body=snapshot.encode()
                            else:raise KeyError(name)
                    except KeyError:self.send_error(404);return
                    except Exception:self.send_error(503);return
                    self.send_response(200);self.send_header('Content-Type','application/vnd.apple.mpegurl')
                    self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers()
                    if not getattr(self,'headers_only',False):
                        try:self.wfile.write(body)
                        except OSError:pass
                    return
                if not re.fullmatch(r'part-[0-9]{4,12}\.ts',name):self.send_error(404);return
                if not directory:self.send_error(404);return
                file=directory/name
                try:
                    if file.is_symlink() or file.resolve().parent!=directory.resolve():raise OSError()
                    with file.open('rb') as source:
                        size=os.fstat(source.fileno()).st_size;first,last=0,size-1;partial=False
                        value=self.headers.get('Range','')
                        if value:
                            match=re.fullmatch(r'bytes=(\d+)-(\d*)',value)
                            if not match:raise ValueError()
                            first=int(match[1]);last=min(last,int(match[2])) if match[2] else last
                            if first>last or first>=size:raise ValueError()
                            partial=True
                        self.send_response(206 if partial else 200)
                        self.send_header('Content-Type','video/mp2t');self.send_header('Accept-Ranges','bytes')
                        self.send_header('Content-Length',str(last-first+1))
                        if partial:self.send_header('Content-Range','bytes %s-%s/%s'%(first,last,size))
                        self.end_headers()
                        if getattr(self,'headers_only',False):return
                        source.seek(first);remaining=last-first+1
                        while remaining:
                            block=source.read(min(256*1024,remaining))
                            if not block:break
                            self.wfile.write(block);remaining-=len(block)
                except ValueError:self.send_error(416)
                except OSError:
                    if not self.wfile.closed:
                        try:self.send_error(404)
                        except OSError:pass
        self.server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def url(self):return 'http://127.0.0.1:%s/%s/index.m3u8'%(self.server.server_port,self.token)

    def set(self, directory, playlist=None):
        with self.lock:
            path=Path(directory).resolve()
            if path!=self.directory:
                self.token=secrets.token_urlsafe(24);self.snapshots.clear();self.playlists.clear()
            self.directory=path;self.playlist=playlist

    def snapshot(self, manifest):
        if not isinstance(manifest,str) or len(manifest)>2*1024*1024 or '#EXT-X-ENDLIST' not in manifest:
            raise TimeshiftError('The replay playlist is invalid.')
        allowed_tags=('#EXTM3U','#EXT-X-VERSION:','#EXT-X-TARGETDURATION:','#EXT-X-MEDIA-SEQUENCE:',
                      '#EXT-X-PLAYLIST-TYPE:','#EXTINF:','#EXT-X-ENDLIST','#EXT-X-DISCONTINUITY',
                      '#EXT-X-PROGRAM-DATE-TIME:','#EXT-X-START:')
        with self.lock:
            if self.directory is None:raise TimeshiftError('No replay buffer is available.')
            for line in manifest.splitlines():
                if not line:continue
                if line.startswith('#'):
                    if not line.startswith(allowed_tags) or 'URI=' in line.upper():raise TimeshiftError('The replay playlist is invalid.')
                else:
                    if not re.fullmatch(r'part-[0-9]{4,12}\.ts',line):raise TimeshiftError('The replay playlist is invalid.')
                    path=self.directory/line
                    if path.is_symlink() or not path.is_file():raise TimeshiftError('The replay buffer changed. Try again.')
            name='replay-'+secrets.token_hex(8)+'.m3u8'
            if len(self.snapshots)>=4:self.snapshots.pop(next(iter(self.snapshots)))
            self.snapshots[name]=manifest
            return self.url().rsplit('/',1)[0]+'/'+name

    def clear_snapshots(self):
        with self.lock:self.snapshots.clear();self.playlists.clear()

    def clear_kind(self,kind):
        with self.lock:
            if kind=='replay':self.snapshots.clear()
            for name in tuple(self.playlists):
                if name.startswith(kind+'-'):del self.playlists[name]

    def event(self, callback):
        """Register one growing replay; only the selected callback is retained."""
        with self.lock:
            if self.directory is None:raise TimeshiftError('No replay buffer is available.')
            for old in tuple(self.playlists):
                if old.startswith('replay-'):del self.playlists[old]
            name='replay-'+secrets.token_hex(8)+'.m3u8';self.playlists[name]=callback
            return self.url().rsplit('/',1)[0]+'/'+name

    def live(self,callback):
        with self.lock:
            if self.directory is None:raise TimeshiftError('No live buffer is available.')
            for old in tuple(self.playlists):
                if old.startswith('live-'):del self.playlists[old]
            name='live-'+secrets.token_hex(8)+'.m3u8';self.playlists[name]=callback
            return self.url().rsplit('/',1)[0]+'/'+name

    def clear(self):
        with self.lock:
            self.directory=None;self.playlist=None;self.snapshots.clear();self.playlists.clear()
            self.token=secrets.token_urlsafe(24)

    def manifest(self):
        with self.lock:
            playlist=self.playlist;directory=self.directory
        # User callbacks may acquire a Timeshift/library lock. Never hold the
        # media lock across that call: replay teardown takes those locks in the
        # opposite order when it clears immutable snapshots.
        if playlist:return playlist()
        if not directory:raise TimeshiftError('No media is available')
        # A recording can be watched while growing; only complete files are advertised.
        paths=sorted(directory.glob('part-*.ts'))
        if not paths:raise TimeshiftError('Waiting for video')
        complete=paths[:-1] if len(paths)>1 else paths
        lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:90','#EXT-X-MEDIA-SEQUENCE:0']
        for p in complete:lines.extend(('#EXTINF:60.000,',p.name))
        return '\n'.join(lines)+'\n'

    def close(self):
        self.clear();self.server.shutdown();self.server.server_close();self.thread.join(2)


class Timeshift:
    def __init__(self, timers, preferences, ffmpeg=None):
        self.timers=timers;self.preferences=preferences
        self.ffmpeg=ffmpeg or os.environ.get('SOFATV_FFMPEG','/storage/.kodi/addons/tools.ffmpeg-tools/bin/ffmpeg')
        self.media=MediaServer();self.process=None;self.directory=None;self.channel_id=None
        self.started=0;self.error='';self.last_bytes=0;self.last_progress=0;self.last_marker=None
        self.lock=threading.RLock();self.replay_active=False;self.replay_expired=False
        self.replay_url='';self.replay_total=0;self.replay_paths=set();self.replay_captured_at=0
        self.replay_pressure=False;self.replay_message='';self._replay_entries=[];self._replay_first=None;self._replay_bytes=0;self._replay_target=0
        self._entries_signature=None;self._entries_cache=[];self._pruned_names=set();self._producer_target=0;self._replay_target=0
        self._native_url='';self._native_first=None;self._native_origin=None;self._native_generation=0
        self._native_entries=[];self._native_event_entries=None;self._native_target=0;self._native_body='';self._native_refresh=False

    def start(self, config, channel_id):
        self.stop()
        options=self.timers.options()
        if not options['folder']:raise TimeshiftError('Choose a USB recording folder before enabling live pause.')
        try:base=self.timers.check_volume(options['folder'],options['volume'])
        except RecordingError as exc:raise TimeshiftError(str(exc)) from None
        if not Path(self.ffmpeg).is_file():raise TimeshiftError('Live pause tools are unavailable.')
        parent=base/'.sofatv-timeshift'
        if parent.is_symlink():raise TimeshiftError('The timeshift folder is invalid.')
        parent.mkdir(exist_ok=True)
        self.directory=parent/secrets.token_hex(16);self.directory.mkdir(mode=0o700)
        self.channel_id=str(channel_id);self.started=time.time();self.last_progress=time.monotonic();self.error=''
        url=XtreamClient(config).stream_url(channel_id)
        # The pinned adaptive reader treats sequence zero as an unset cursor
        # when refreshing HLS. Start at one to avoid replaying the first part.
        args=[self.ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-rw_timeout','5000000','-i',url,
              '-map','0:v:0?','-map','0:a?','-c','copy','-sn','-dn','-f','hls','-hls_time','3','-start_number','1',
              '-hls_list_size',str(MAX_SEGMENTS),'-hls_flags','temp_file+program_date_time',
              '-hls_segment_filename',str(self.directory/'part-%08d.ts'),str(self.directory/'capture.m3u8')]
        try:self.process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            self.stop();raise TimeshiftError('Live pause could not start.') from None
        self.media.set(self.directory,self.manifest)
        return self.media.url()

    def entries(self):
        with self.lock:return self._entries()

    def _entries(self):
        if not self.directory:return []
        try:
            playlist=self.directory/'capture.m3u8';info=playlist.stat()
            signature=(str(playlist),info.st_mtime_ns,info.st_size)
            if info.st_size>MAX_PLAYLIST_BYTES:return []
            if signature==self._entries_signature:
                return [entry for entry in self._entries_cache if entry[0].name not in self._pruned_names]
            lines=playlist.read_text().splitlines()
        except OSError:return []
        result=[];duration=3.0;stamp='';manifest_names=set()
        for line in lines:
            if line.startswith('#EXT-X-TARGETDURATION:'):
                try:
                    target=int(line.split(':',1)[1])
                    if 1<=target<=3600:self._producer_target=target
                except ValueError:pass
            elif line.startswith('#EXTINF:'):
                try:duration=float(line.split(':',1)[1].split(',')[0])
                except ValueError:duration=3.0
                if not math.isfinite(duration) or not 0<duration<=3600:duration=3.0
            elif line.startswith('#EXT-X-PROGRAM-DATE-TIME:'):stamp=line
            elif re.fullmatch(r'part-[0-9]{8}\.ts',line):
                manifest_names.add(line)
                if line in self._pruned_names:continue
                p=self.directory/line
                if p.is_file() and not p.is_symlink():
                    try:
                        if p.stat().st_size>0:result.append((p,duration,stamp))
                    except OSError:pass
                if len(manifest_names)>=MAX_SEGMENTS:break
        self._pruned_names.intersection_update(manifest_names)
        self._entries_signature=signature;self._entries_cache=result
        return [entry for entry in result if entry[0].name not in self._pruned_names]

    @staticmethod
    def _live_entries(entries):
        # Protected old replay files may be separated from the live tail by pruned
        # files. Never advertise that gap as a contiguous live playlist.
        if not entries:return []
        result=[entries[-1]];expected=int(entries[-1][0].stem.split('-')[1])-1
        for entry in reversed(entries[:-1]):
            number=int(entry[0].stem.split('-')[1])
            if number!=expected:break
            result.append(entry);expected-=1
        return list(reversed(result))

    @staticmethod
    def _target_seconds(duration):
        # RFC 8216 section 4.3.3.1 compares each EXTINF rounded to the
        # nearest integer with TARGETDURATION. Match the advertised six
        # decimals. Rounding every fraction up delays adaptive refresh and
        # can starve the native audio clock at the end of a segment.
        return max(1, math.floor(float("%.6f" % duration) + 0.5))

    @staticmethod
    def _playlist(entries, final=False, event=False, target=None):
        if not entries:raise TimeshiftError('Waiting for live video')
        first=int(entries[0][0].stem.split('-')[1]);target=max(1,int(target)) if target else max(1,Timeshift._target_seconds(max(x[1] for x in entries)))
        lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:'+str(target),
               '#EXT-X-MEDIA-SEQUENCE:'+str(first)]
        if event:lines.append('#EXT-X-PLAYLIST-TYPE:EVENT')
        elif final:lines.append('#EXT-X-PLAYLIST-TYPE:VOD')
        else:lines.append('#EXT-X-START:TIME-OFFSET=-3.000,PRECISE=NO')
        for p,duration,stamp in entries:
            if stamp:lines.append(stamp)
            lines.extend(('#EXTINF:%.6f,'%duration,p.name))
        if final:lines.append('#EXT-X-ENDLIST')
        return '\n'.join(lines)+'\n'

    def manifest(self):
        with self.lock:return self._playlist(self._live_entries(self.entries()))

    @staticmethod
    def _origin(entry):
        try:
            value=entry[2].split(':',1)[1]
            parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
            if parsed.tzinfo is None:return None
            result=parsed.timestamp()
            return result if math.isfinite(result) else None
        except (IndexError,TypeError,ValueError,OverflowError):return None

    def native_live(self):
        """Give the native player its own first-response clock, apart from DVR."""
        with self.lock:
            if not self._native_url:
                self._native_first=None;self._native_origin=None
                self._native_entries=[];self._native_event_entries=None;self._native_generation+=1;self._native_target=0;self._native_body='';self._native_refresh=False
                generation=self._native_generation
                self._native_url=self.media.live(lambda head=False:self.native_manifest(head,generation))
            return self._native_url

    def native_manifest(self,headers_only=False,generation=None):
        with self.lock:
            if generation is not None and generation!=self._native_generation:raise TimeshiftError('This live selection has closed.')
            if self._native_event_entries is not None:
                if self.replay_active and self.replay_url==self._native_url:return self.replay_manifest()
                return self._playlist(self._native_event_entries,event=True,target=self._native_target)
            entries=self._live_entries(self.entries())
            if not entries:raise TimeshiftError('Waiting for live video')
            if self._native_first is None:
                # One segment makes FFmpeg's default last-three selection
                # unambiguous. HEAD probes and shared recording reads cannot
                # establish the native player's clock origin.
                entries=entries[-1:]
                if not headers_only:
                    self._native_first=int(entries[0][0].stem.split('-')[1])
                    self._native_origin=self._origin(entries[0])
            else:
                entries=[entry for entry in entries if int(entry[0].stem.split('-')[1])>=self._native_first]
                # Keep room to continue capturing after an instant same-URI
                # pause. Older history remains in the ordinary USB ring.
                prefs=self.preferences();budget=max(1,prefs.get('timeshift_megabytes',2048)*1024**2/2)
                seconds=0;size=0;selected=[]
                for entry in reversed(entries):
                    count=entry[0].stat().st_size
                    if selected and (seconds+entry[1]>max(30,prefs.get('timeshift_minutes',30)*30) or size+count>budget):break
                    selected.append(entry);seconds+=entry[1];size+=count
                entries=list(reversed(selected))
            target=self._native_target or max(self._producer_target,self._target_seconds(max(e[1] for e in entries)))
            if any(self._target_seconds(e[1])>target for e in entries) and self._native_body:
                self._native_refresh=True
                return self._native_body
            body=self._playlist(entries,target=target)
            if not headers_only:
                self._native_entries=entries;self._native_origin=self._origin(entries[0]);self._native_target=target;self._native_body=body
            return body

    def release_live(self):
        with self.lock:
            self._native_url='';self._native_generation+=1;self._native_entries=[];self._native_event_entries=None;self._native_target=0;self._native_body='';self._native_refresh=False;self.media.clear_kind('live')

    def pause_native(self,position):
        """Pin the current native manifest without Seek, Stop or a URL change."""
        with self.lock:
            entries=self._native_entries
            if not self._native_url or not entries or not all(e[0].is_file() for e in entries):
                raise TimeshiftError('The live buffer is refreshing. Try Pause again.')
            prefs=self.preferences();size=sum(e[0].stat().st_size for e in entries);seconds=sum(e[1] for e in entries)
            reserve=max(16*1024**2,sum(e[0].stat().st_size for e in entries[-4:])*2)
            if size+reserve>=prefs.get('timeshift_megabytes',2048)*1024**2:
                raise TimeshiftError('Increase the live pause buffer size for this channel.')
            self._replay_entries=list(entries);self._native_event_entries=self._replay_entries;self._replay_target=self._native_target
            self._replay_first=int(entries[0][0].stem.split('-')[1]);self._replay_bytes=size
            self.replay_active=True;self.replay_expired=False;self.replay_url=self._native_url;self.replay_total=seconds
            self.replay_paths={e[0].name for e in entries};self.replay_pressure=False;self.replay_message='';self.replay_captured_at=0
            return {'url':self.replay_url,'position':max(0,float(position)),'total':seconds,'event':True}

    def replay_from_native(self,position,delta=0):
        try:
            position,delta=float(position),float(delta)
            if not math.isfinite(position) or not math.isfinite(delta) or position<0:raise ValueError()
        except (TypeError,ValueError,OverflowError):raise TimeshiftError('The watched replay position is unavailable.') from None
        with self.lock:
            if self._native_origin is None:raise TimeshiftError('The watched replay position is unavailable. Choose Go Live and try again.')
            # Pin first, because size/time budgets can move the EVENT origin
            # forward from the ordinary ring's oldest retained segment.
            was_active=self.replay_active
            if was_active and self.replay_url==self._native_url:
                # The old native EVENT remains served until the Stop callback;
                # the new full-history EVENT includes its still-pinned tail.
                self.release_replay();was_active=False
            try:
                value=self.replay(position=0)
                origin=self._origin(self._replay_entries[0])
                if origin is None:raise TimeshiftError('The watched replay position is unavailable. Choose Go Live and try again.')
                target=self._native_origin+position-origin+delta
                if delta==0 and not 0<=target<self.replay_total:
                    raise TimeshiftError('This watched point is outside the saved buffer. Choose Go Live to reconnect.')
                value['position']=max(0,min(max(0,self.replay_total-.1),target))
                return value
            except TimeshiftError:
                if not was_active:self.release_replay()
                raise

    def replay(self, delta_from_live=-30, position=None):
        """Pin a stable EVENT origin, then append closed segments as live advances.

        Kodi positions stay relative to that origin across pause/resume/seek.
        There is still exactly one provider producer. At a storage/time limit we
        stop that producer and end the event, preserving the viewer's position
        until an explicit Go Live. No pinned media is silently evicted.
        """
        try:
            delta_from_live=float(delta_from_live)
            position=float(position) if position is not None else None
            if not math.isfinite(delta_from_live) or (position is not None and not math.isfinite(position)):raise ValueError()
        except (TypeError,ValueError):raise TimeshiftError('The replay position is invalid.') from None
        with self.lock:
            if self.replay_active:
                self._extend_replay(self.entries())
                total=self.replay_total
                target=position if position is not None else total+min(0,delta_from_live)
                return {'url':self.replay_url,'position':max(0,min(max(0,total-.1),target)),'total':total,'event':True}
            entries=self._live_entries(self.entries())
            if not entries:raise TimeshiftError('Live pause is still filling the replay buffer.')
            prefs=self.preferences();limit=max(1,int(prefs.get('timeshift_megabytes',2048)*1024**2))
            tail_bytes=sum(p.stat().st_size for p,_,_ in entries[-4:])
            reserve=max(16*1024**2,tail_bytes*2)
            budget=limit-reserve
            if budget<=0:raise TimeshiftError('Increase the live pause buffer size for this channel.')
            selected=[];size=0;seconds=0
            time_reserve=max(12,sum(e[1] for e in entries[-4:])*2)
            max_seconds=max(0,prefs.get('timeshift_minutes',30)*60-time_reserve)
            if max_seconds<=0:raise TimeshiftError('Increase the live pause buffer time for replay.')
            for entry in reversed(entries):
                count=entry[0].stat().st_size
                if size+count>budget or seconds+entry[1]>max_seconds:break
                selected.append(entry);size+=count;seconds+=entry[1]
            entries=list(reversed(selected))
            if not entries:raise TimeshiftError('Increase the live pause buffer size for this channel.')
            self._replay_entries=entries;self._replay_target=max(self._producer_target,self._target_seconds(max(e[1] for e in entries)));self._replay_first=int(entries[0][0].stem.split('-')[1]);self._replay_bytes=size
            url=self.media.event(self.replay_manifest)
            self.replay_active=True;self.replay_captured_at=0;self.replay_expired=False;self.replay_url=url
            self.replay_pressure=False;self.replay_message=''
            self.replay_total=seconds;self.replay_paths={p.name for p,_,_ in entries}
            target=position if position is not None else seconds+min(0,delta_from_live)
            return {'url':url,'position':max(0,min(max(0,seconds-.1),target)),'total':seconds,'event':True}

    def _extend_replay(self, entries):
        if not self.replay_active or self.replay_pressure:return
        last=int(self._replay_entries[-1][0].stem.split('-')[1])
        prefs=self.preferences();limit=prefs.get('timeshift_megabytes',2048)*1024**2
        for entry in entries:
            number=int(entry[0].stem.split('-')[1])
            if number<=last:continue
            # A producer discontinuity cannot be hidden by concatenating a gap.
            if number!=last+1:
                self.replay_pressure=True
                self.replay_message='Live pause stopped receiving continuous video. Your place is saved; choose Go Live to reconnect.'
                break
            if self._replay_target and self._target_seconds(entry[1])>self._replay_target:
                self._mark_pressure();self.replay_message='Live video timing changed. Your replay is saved; choose Go Live to reopen live TV.';break
            try:size=entry[0].stat().st_size
            except OSError:
                self._mark_pressure();break
            if (self._replay_bytes+size+max(4*1024**2,size)>limit or
                    self.replay_total+entry[1]>prefs.get('timeshift_minutes',30)*60):
                self._mark_pressure();break
            self._replay_entries.append(entry);self.replay_paths.add(entry[0].name)
            self.replay_total+=entry[1];self._replay_bytes+=size;last=number
            if len(self._replay_entries)>=MAX_SEGMENTS-4:
                self._mark_pressure();break

    def replay_manifest(self):
        with self.lock:
            if not self.replay_active:raise TimeshiftError('This replay is no longer selected.')
            self._extend_replay(self.entries())
            return self._playlist(self._replay_entries,final=self.replay_pressure,event=True,target=self._replay_target)

    def _mark_pressure(self):
        self.replay_pressure=True
        self.replay_message='Live pause buffer is full. Your place is saved; choose Go Live to restart live TV.'

    def replay_status(self):
        with self.lock:
            return {'active':self.replay_active,'pressure':self.replay_pressure,
                    'message':self.replay_message,'seconds':self.replay_total,
                    'native_origin':self._native_origin,'refresh_live':self._native_refresh,
                    'replay_origin':self._origin(self._replay_entries[0]) if self._replay_entries else None,
                    'paused_capture':bool(self.replay_pressure and (not self.process or self.process.poll() is not None))}

    def release_replay(self):
        with self.lock:
            self.replay_active=False;self.replay_expired=False;self.replay_url='';self.replay_total=0;self.replay_captured_at=0;self.replay_paths.clear()
            self.replay_pressure=False;self.replay_message='';self._replay_entries=[];self._replay_first=None;self._replay_bytes=0;self._replay_target=0
            self.media.clear_kind('replay')

    def ready(self):return bool(self.entries()) and self.process and self.process.poll() is None

    def tick(self):
        if not self.process:return
        if self.process.poll() is not None:
            if self.replay_pressure:return
            self.error='Live pause stream stopped. Reopen the channel or disable live pause.';return
        options=self.timers.options()
        try:self.timers.check_volume(options['folder'],options['volume'])
        except RecordingError as exc:self.error=str(exc);self.stop(keep_error=True);return
        entries=self.entries();prefs=self.preferences();seconds=sum(x[1] for x in entries)
        sizes={p.name:p.stat().st_size for p,_,_ in entries if p.exists()}
        total=sum(sizes.values());limit=prefs.get('timeshift_megabytes',2048)*1024**2
        marker=entries[-1][0].name if entries else None
        if marker!=self.last_marker:self.last_progress=time.monotonic();self.last_marker=marker
        with self.lock:
            self._extend_replay(entries)
            while len(entries)>2 and (seconds>prefs.get('timeshift_minutes',30)*60 or total>limit):
                candidate=next((e for e in entries if e[0].name not in self.replay_paths),None)
                if candidate is None:
                    if self.replay_active:
                        self._mark_pressure()
                    break
                p,duration,_=candidate;entries.remove(candidate);self._pruned_names.add(p.name)
                size=sizes.get(p.name,0)
                try:p.unlink()
                except OSError:pass
                total-=size;seconds-=duration
            self.last_bytes=total
        # Include in-progress parts and files no longer advertised by FFmpeg.
        # Scandir is streaming, avoiding another growing list in a long session.
        all_bytes=0
        try:
            with os.scandir(self.directory) as paths:
                for path in paths:
                    if re.fullmatch(r'part-[0-9]{4,12}\.ts(?:\.tmp)?',path.name) and not path.is_symlink():
                        try:all_bytes+=path.stat().st_size
                        except OSError:pass
        except OSError:pass
        if self.replay_active:
            reserve=max(4*1024**2,max(sizes.values(),default=0))
            if all_bytes>=max(0,limit-reserve) or self.replay_total>=prefs.get('timeshift_minutes',30)*60:
                with self.lock:self._mark_pressure()
            if self.replay_pressure:
                # Reap outside the HTTP/replay lock. Playback can keep requesting
                # the final event and pinned files throughout producer closure.
                self._stop_producer()
                # Nothing beyond the final EVENT is needed. Reclaim rejected
                # parts and the unfinished segment after FFmpeg closes them.
                try:
                    with os.scandir(self.directory) as paths:
                        for path in paths:
                            if (re.fullmatch(r'part-[0-9]{4,12}\.ts(?:\.tmp)?',path.name) and
                                    path.name not in self.replay_paths and not path.is_symlink()):
                                try:os.unlink(path.path)
                                except OSError:pass
                except OSError:pass
                self.last_bytes=self._replay_bytes
                with self.lock:self._entries_signature=None;self._entries_cache=[]
                return
        if all_bytes>limit+64*1024**2:
            self.error='Live pause reached its storage limit. Increase the buffer size or disable live pause.';self.stop(keep_error=True);return
        if time.monotonic()-self.last_progress>45:
            self.error='No new live video reached the pause buffer.';self.stop(keep_error=True)

    def _stop_producer(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait()

    def stop(self, keep_error=False):
        self._stop_producer()
        self.release_replay();self.release_live();self._native_first=None;self._native_origin=None;self._producer_target=0;self.replay_expired=False;self.media.clear()
        self.process=None;self.channel_id=None;self.last_bytes=0
        if self.directory:shutil.rmtree(self.directory,ignore_errors=True)
        self.directory=None;self._entries_signature=None;self._entries_cache=[];self._pruned_names.clear()
        if not keep_error:self.error=''

    def close(self):self.stop();self.media.close()
