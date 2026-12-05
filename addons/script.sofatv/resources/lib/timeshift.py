"""Bounded USB HLS timeshift and local-only media serving; original codecs retained."""
import csv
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


class TimeshiftError(Exception):pass


class MediaServer:
    """Serve only an explicitly selected directory on loopback, never credentials."""
    def __init__(self):
        self.directory=None;self.token=secrets.token_urlsafe(24);self.playlist=None
        self.lock=threading.RLock();self.snapshots={}
        owner=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def setup(self):super().setup();self.connection.settimeout(5)
            def do_HEAD(self):
                self.headers_only=True;self.do_GET()
            def do_GET(self):
                path=urlsplit(self.path).path
                prefix='/'+owner.token+'/'
                if not path.startswith(prefix):self.send_error(404);return
                name=path[len(prefix):]
                if name=='index.m3u8' or re.fullmatch(r'replay-[a-f0-9]{16}\.m3u8',name):
                    try:
                        if name=='index.m3u8':body=owner.manifest().encode()
                        else:
                            with owner.lock:body=owner.snapshots[name].encode()
                    except KeyError:self.send_error(404);return
                    except Exception:self.send_error(503);return
                    self.send_response(200);self.send_header('Content-Type','application/vnd.apple.mpegurl')
                    self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.end_headers()
                    if not getattr(self,'headers_only',False):
                        try:self.wfile.write(body)
                        except OSError:pass
                    return
                if not re.fullmatch(r'part-[0-9]{4,12}\.ts',name):self.send_error(404);return
                with owner.lock:directory=owner.directory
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
                self.token=secrets.token_urlsafe(24);self.snapshots.clear()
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
        with self.lock:self.snapshots.clear()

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

    def close(self):self.server.shutdown();self.server.server_close();self.thread.join(2)


class Timeshift:
    def __init__(self, timers, preferences, ffmpeg=None):
        self.timers=timers;self.preferences=preferences
        self.ffmpeg=ffmpeg or os.environ.get('SOFATV_FFMPEG','/storage/.kodi/addons/tools.ffmpeg-tools/bin/ffmpeg')
        self.media=MediaServer();self.process=None;self.directory=None;self.channel_id=None
        self.started=0;self.error='';self.last_bytes=0;self.last_progress=0;self.last_marker=None
        self.lock=threading.RLock();self.replay_active=False;self.replay_expired=False
        self.replay_url='';self.replay_total=0;self.replay_paths=set();self.replay_captured_at=0
        self._entries_signature=None;self._entries_cache=[];self._pruned_names=set()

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
        args=[self.ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-rw_timeout','5000000','-i',url,
              '-map','0:v:0?','-map','0:a?','-c','copy','-sn','-dn','-f','hls','-hls_time','3',
              '-hls_list_size','10000','-hls_flags','temp_file+program_date_time',
              '-hls_segment_filename',str(self.directory/'part-%08d.ts'),str(self.directory/'capture.m3u8')]
        try:self.process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            self.stop();raise TimeshiftError('Live pause could not start.') from None
        self.media.set(self.directory,self.manifest)
        return self.media.url()

    def entries(self):
        if not self.directory:return []
        try:
            playlist=self.directory/'capture.m3u8';info=playlist.stat()
            signature=(str(playlist),info.st_mtime_ns,info.st_size)
            if signature==self._entries_signature:
                return [entry for entry in self._entries_cache if entry[0].name not in self._pruned_names]
            lines=playlist.read_text().splitlines()
        except OSError:return []
        result=[];duration=3.0;stamp='';manifest_names=set()
        for line in lines:
            if line.startswith('#EXTINF:'):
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
    def _playlist(entries, final=False):
        if not entries:raise TimeshiftError('Waiting for live video')
        first=int(entries[0][0].stem.split('-')[1]);target=max(1,math.ceil(max(x[1] for x in entries)))
        lines=['#EXTM3U','#EXT-X-VERSION:3','#EXT-X-TARGETDURATION:'+str(target),
               '#EXT-X-MEDIA-SEQUENCE:'+str(first)]
        if final:lines.append('#EXT-X-PLAYLIST-TYPE:VOD')
        else:lines.append('#EXT-X-START:TIME-OFFSET=-3.000,PRECISE=NO')
        for p,duration,stamp in entries:
            if stamp:lines.append(stamp)
            lines.extend(('#EXTINF:%.6f,'%duration,p.name))
        if final:lines.append('#EXT-X-ENDLIST')
        return '\n'.join(lines)+'\n'

    def manifest(self):
        return self._playlist(self._live_entries(self.entries()))

    def replay(self, delta_from_live=-30, position=None):
        """Freeze closed segments into one seekable VOD item without another tuner.

        delta_from_live is zero/negative seconds behind the closed live edge.
        position, when supplied, is an absolute position in this snapshot. While
        a snapshot is active it is reused; subsequent controls can seek that VOD
        item directly. release_replay() before returning to the live index.
        """
        try:
            delta_from_live=float(delta_from_live)
            position=float(position) if position is not None else None
            if not math.isfinite(delta_from_live) or (position is not None and not math.isfinite(position)):raise ValueError()
        except (TypeError,ValueError):raise TimeshiftError('The replay position is invalid.') from None
        with self.lock:
            if self.replay_active:
                total=self.replay_total
                target=position if position is not None else total+min(0,delta_from_live)
                return {'url':self.replay_url,'position':max(0,min(max(0,total-.1),target)),'total':total}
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
            manifest=self._playlist(entries,True)
            url=self.media.snapshot(manifest)
            self.replay_active=True;self.replay_captured_at=time.time();self.replay_expired=False;self.replay_url=url
            self.replay_total=seconds;self.replay_paths={p.name for p,_,_ in entries}
            target=position if position is not None else seconds+min(0,delta_from_live)
            return {'url':url,'position':max(0,min(max(0,seconds-.1),target)),'total':seconds}

    def release_replay(self):
        with self.lock:
            self.replay_active=False;self.replay_expired=False;self.replay_url='';self.replay_total=0;self.replay_captured_at=0;self.replay_paths.clear()
            self.media.clear_snapshots()

    def ready(self):return bool(self.entries()) and self.process and self.process.poll() is None

    def tick(self):
        if not self.process:return
        if self.process.poll() is not None:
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
            while len(entries)>2 and (seconds>prefs.get('timeshift_minutes',30)*60 or total>limit):
                # Keep the immutable replay and a short live tail. If the source
                # bitrate grows beyond the reservation, expire replay explicitly
                # rather than overrunning USB storage or deleting a pinned file.
                tail={p.name for p,_,_ in entries[-4:]}
                candidate=next((e for e in entries if e[0].name not in self.replay_paths and
                                (not self.replay_active or e[0].name not in tail)),None)
                if candidate is None:
                    if self.replay_active:
                        self.release_replay();self.replay_expired=True;continue
                    break
                p,duration,_=candidate;entries.remove(candidate);self._pruned_names.add(p.name)
                size=sizes.get(p.name,0)
                try:p.unlink()
                except OSError:pass
                total-=size;seconds-=duration
            self.last_bytes=total
        all_bytes=sum(p.stat().st_size for p in self.directory.glob('*.ts*') if p.is_file())
        if all_bytes>limit+64*1024**2:
            self.error='Live pause reached its storage limit. Increase the buffer size or disable live pause.';self.stop(keep_error=True);return
        if time.monotonic()-self.last_progress>45:
            self.error='No new live video reached the pause buffer.';self.stop(keep_error=True)

    def stop(self, keep_error=False):
        self.release_replay();self.replay_expired=False
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait()
        self.process=None;self.channel_id=None;self.last_bytes=0
        if self.directory:shutil.rmtree(self.directory,ignore_errors=True)
        self.directory=None;self._entries_signature=None;self._entries_cache=[];self._pruned_names.clear()
        if not keep_error:self.error=''

    def close(self):self.stop();self.media.close()
