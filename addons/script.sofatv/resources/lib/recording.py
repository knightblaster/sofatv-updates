"""Persistent one-off timers and low-overhead MPEG-TS recording. No transcoding."""
import csv
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from .core import atomic_json, clean_text, XtreamClient

RESERVE_BYTES = 512 * 1024 * 1024
from .telemetry import EventLog

ACTIVE = ('scheduled', 'recording', 'interrupted', 'cancelling')
SEGMENT_SECONDS = 15
SEGMENT_BYTES = 64 * 1024 * 1024


def account_id(config):
    if not config:
        return ''
    return hashlib.sha256(json.dumps([config[k] for k in ('server','username','password')],
                                    ensure_ascii=False).encode()).hexdigest()


class RecordingError(Exception):
    pass


class TransportClock:
    """Read MPEG-TS PCR timestamps without decoding or invoking a subprocess."""
    def __init__(self):
        self.first=None;self.last=None;self.pid=None;self.pending=b''

    def feed(self, data):
        data=self.pending+data;offset=0
        while offset+188<=len(data):
            if data[offset]!=0x47:
                offset+=1;continue
            packet=data[offset:offset+188];offset+=188
            pid=((packet[1]&31)<<8)|packet[2]
            if ((packet[3]>>4)&3) not in (2,3) or packet[4]<7 or not packet[5]&0x10:continue
            if self.pid is not None and pid!=self.pid:continue
            self.pid=pid
            base=(packet[6]<<25)|(packet[7]<<17)|(packet[8]<<9)|(packet[9]<<1)|(packet[10]>>7)
            stamp=base/90000+(((packet[10]&1)<<8)|packet[11])/27000000
            if self.first is None:self.first=stamp
            self.last=stamp
        self.pending=data[offset:]

    def duration(self, following=None):
        last=self.last if following is None else following
        if self.first is None or last is None:return None
        duration=(last-self.first)%((1<<33)/90000)
        return duration if 0<duration<=48*3600 else None


def probe_transport_duration(path):
    """Bounded reads of first/last PCRs for legacy or currently open TS files."""
    try:
        with open(path,'rb') as stream:
            first=stream.read(188*512);stream.seek(0,os.SEEK_END);size=stream.tell()
            offset=max(len(first),size-188*512);offset-=offset%188
            stream.seek(offset);last=stream.read(188*512)
        clock=TransportClock();clock.feed(first);clock.feed(last)
        return clock.duration()
    except OSError:return None


class ConflictError(RecordingError):
    def __init__(self, conflicts):
        self.conflicts=conflicts
        names=', '.join(clean_text(r['title'],60) for r in conflicts[:3])
        super().__init__('Recording connection conflict: '+names+'. Change padding, priority or cancel a timer.')


class Timers:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS recordings(
                    id TEXT PRIMARY KEY,title TEXT,channel_id TEXT,channel_name TEXT,account TEXT,
                    event_start INTEGER,event_stop INTEGER,start INTEGER,stop INTEGER,
                    state TEXT DEFAULT 'scheduled',message TEXT DEFAULT '',bytes INTEGER DEFAULT 0,
                    folder TEXT DEFAULT '',volume TEXT DEFAULT '',created INTEGER,
                    UNIQUE(account,channel_id,event_start,event_stop));
                CREATE INDEX IF NOT EXISTS recording_time ON recordings(state,start,stop);
            ''')
        with (store.directory/'.schema.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with store.connect() as db:
                columns={r[1] for r in db.execute('PRAGMA table_info(recordings)')}
                for name,kind in (('priority','INTEGER DEFAULT 0'),('rule_id',"TEXT DEFAULT ''"),('content_key',"TEXT DEFAULT ''")):
                    if name not in columns:db.execute('ALTER TABLE recordings ADD COLUMN '+name+' '+kind)
        self.options_file = store.directory/'recording-options.json'

    def options(self):
        try:
            value=json.loads(self.options_file.read_text())
            if not isinstance(value,dict):
                raise ValueError()
        except (ValueError,OSError):
            value={}
        return {'folder':str(value.get('folder','')),'volume':str(value.get('volume','')),
                'connections':self._connections(value.get('connections',1)),
                'before':120,'after':900}

    @staticmethod
    def _connections(value):
        try:return max(1,min(4,int(value)))
        except (TypeError,ValueError):return 1

    def set_folder(self, folder):
        if self.busy():
            raise RecordingError('Stop the active recording before changing its drive.')
        path=Path(folder).resolve()
        if not path.is_dir():
            raise RecordingError('Choose an existing folder on the recording drive.')
        if shutil.disk_usage(path).free < RESERVE_BYTES:
            raise RecordingError('This drive needs at least 512 MiB free, plus space for the recording.')
        marker=path/'.sofatv-volume.json'
        if marker.exists():
            try:
                token=json.loads(marker.read_text())['id']
                if not isinstance(token,str) or len(token)!=32:
                    raise ValueError()
            except (ValueError,KeyError,OSError):
                raise RecordingError('This folder has an unreadable SofaTV drive marker.') from None
        else:
            token=secrets.token_hex(16)
            try:
                atomic_json(marker,{'id':token})
            except OSError:
                raise RecordingError('This folder is not writable.') from None
        options=self.options();options.update(folder=str(path),volume=token)
        atomic_json(self.options_file,options)

    def set_connections(self, count):
        count=int(count)
        if not 1<=count<=4:
            raise RecordingError('Choose between one and four provider connections.')
        # Decreasing the budget must not invalidate existing overlap reservations.
        rows=self.list(ACTIVE)
        if self.peak(rows)>count:
            raise RecordingError('Existing recording timers overlap. Cancel one before reducing connections.')
        options=self.options();options['connections']=count
        atomic_json(self.options_file,options)

    @staticmethod
    def peak(rows):
        points=[]
        for row in rows:
            points.extend(((row['start'],1),(row['stop'],-1)))
        used=maximum=0
        for _,delta in sorted(points):
            used+=delta;maximum=max(maximum,used)
        return maximum

    @staticmethod
    def check_volume(folder, token, reserve=True):
        path=Path(folder)
        try:
            marker=json.loads((path/'.sofatv-volume.json').read_text())
            if marker.get('id')!=token:
                raise ValueError()
            if reserve and shutil.disk_usage(path).free<RESERVE_BYTES:
                raise RecordingError('Recording stopped: less than 512 MiB remains on the drive.')
        except (OSError,ValueError):
            raise RecordingError('The recording drive is missing or has changed. Reconnect the selected drive.') from None
        return path

    def list(self, states=None):
        with self.store.connect() as db:
            if states:
                sql='SELECT * FROM recordings WHERE state IN (%s) ORDER BY start'%','.join('?' for _ in states)
                rows=db.execute(sql,states).fetchall()
            else:
                rows=db.execute('SELECT * FROM recordings ORDER BY start DESC').fetchall()
        return [dict(r) for r in rows]

    def get(self, ident):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM recordings WHERE id=?',(ident,)).fetchone()
        return dict(row) if row else None

    def update(self, ident, **values):
        if set(values)-{'state','message','bytes'}:
            raise ValueError('Unsupported recording update')
        with self.store.connect() as db:
            db.execute('UPDATE recordings SET '+','.join(k+'=?' for k in values)+' WHERE id=?',
                       list(values.values())+[ident])
        if 'state' in values:
            row=self.get(ident)
            EventLog(self.store.directory).emit('recording_state',state=values['state'],bytes=max(0,values.get('bytes',0)),late_seconds=max(0,int(time.time())-row['start']) if row and values['state']=='recording' else 0)

    def busy(self, within=0, now=None):
        now=int(time.time()) if now is None else now
        return any(r['state']=='recording' or (r['start']<=now+within and r['stop']>now)
                   for r in self.list(ACTIVE))

    def schedule(self, channel, title, start, stop, config, before=120, after=900, now=None, priority=0, prefer=False, rule_id='', content_key=''):
        now=int(time.time()) if now is None else now
        start,stop=int(start),int(stop)
        before,after=int(before),int(after)
        if not config:
            raise RecordingError('Set up your provider account first.')
        if not content_key and channel.get('epg_id'):
            with self.store.connect() as db:
                programme=db.execute('SELECT start,stop FROM programmes WHERE channel=? AND start<=? AND stop>? ORDER BY start DESC LIMIT 1',(str(channel['epg_id']),start,start)).fetchone()
            if programme:
                content_key='airing:'+hashlib.sha256(json.dumps([str(channel['epg_id']),programme['start'],programme['stop']]).encode()).hexdigest()
        from .household import Household
        household=Household(self.store)
        if household.recording_conflict(channel['id'],start,stop,content_key):
            raise RecordingError('This programme is already scheduled on the other household television.')
        if not (0<=before<=10800 and 0<=after<=10800 and 0<stop-start<=48*3600
                and stop>now and start<=now+366*86400):
            raise RecordingError('Check the dates, times and recording padding.')
        options=self.options()
        if not options['folder']:
            raise RecordingError('Choose a USB recording folder in Recordings first.')
        self.check_volume(options['folder'],options['volume'])
        ident=secrets.token_hex(16)
        row={'id':ident,'title':clean_text(title or channel['name'],160),
             'channel_id':str(channel['id']),'channel_name':channel['name'],'account':account_id(config),
             'event_start':start,'event_stop':stop,'start':start-before,'stop':stop+after,
             'state':'scheduled','message':'','bytes':0,'folder':options['folder'],
             'volume':options['volume'],'created':now,'priority':max(-100,min(100,int(priority))),
             'rule_id':str(rule_id),'content_key':str(content_key)}
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            maintenance=db.execute("SELECT value FROM meta WHERE key='system_maintenance'").fetchone()
            if maintenance and maintenance[0]=='rebooting':
                raise RecordingError('The system is restarting. Schedule this recording after restart.')
            previous=db.execute('SELECT * FROM recordings WHERE account=? AND channel_id=? AND event_start=? AND event_stop=?',
                                (row['account'],row['channel_id'],start,stop)).fetchone()
            rearm=bool(previous and previous['state'] in ('cancelled','failed','missed') and previous['bytes']==0)
            if rearm:
                previous=dict(previous)
                directory=Path(previous['folder'])/('SofaTV-'+previous['id'])
                if directory.is_symlink():raise RecordingError('The previous recording folder is invalid. Reconnect the original drive before rescheduling.')
                try:
                    if any(path.is_symlink() or path.stat().st_size for path in self.files(previous)):
                        raise RecordingError('This recording has video. Keep it and use a new manual timer for another capture.')
                except OSError:
                    raise RecordingError('Reconnect the original recording drive before rescheduling this event.') from None
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_uploads'").fetchone():
                    if db.execute("SELECT 1 FROM cloud_uploads WHERE recording=? LIMIT 1",(previous['id'],)).fetchone():
                        raise RecordingError('This recording has cloud transfer history. Keep it and use a new manual timer.')
                row['id']=previous['id'];ident=previous['id']
            rows=[dict(r) for r in db.execute("SELECT * FROM recordings WHERE state IN ('scheduled','recording','interrupted','cancelling')")]
            self._reserve(db,rows,row,options['connections'],prefer)
            try:
                if rearm:
                    db.execute('UPDATE recordings SET '+','.join(key+'=?' for key in row if key!='id')+' WHERE id=?',
                               [row[key] for key in row if key!='id']+[ident])
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='recording_library'").fetchone():
                        db.execute('UPDATE recording_library SET position=0,total=0,part=0,watched=0,local_deleted=0,updated=? WHERE id=?',(int(time.time()),ident))
                else:
                    db.execute('INSERT INTO recordings('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
            except sqlite3.IntegrityError:
                raise RecordingError('This programme already has a recording entry.') from None
        return ident

    def conflicts(self, start, stop, exclude=None):
        return [r for r in self.list(ACTIVE) if r['id']!=exclude and r['start']<stop and r['stop']>start]

    def _reserve(self, db, rows, candidate, capacity, prefer=False):
        if self.peak(rows+[candidate])<=capacity:return
        overlapping=[r for r in rows if r['start']<candidate['stop'] and r['stop']>candidate['start']]
        if prefer:
            # Only explicit user approval can displace a future lower-priority timer.
            removable=sorted((r for r in overlapping if r['state']=='scheduled' and not r['bytes']
                              and r.get('priority',0)<candidate.get('priority',0)),
                             key=lambda r:(r.get('priority',0),r['start']))
            remaining=list(rows);removed=[]
            for row in removable:
                remaining=[r for r in remaining if r['id']!=row['id']];removed.append(row)
                if self.peak(remaining+[candidate])<=capacity:
                    for old in removed:
                        db.execute("UPDATE recordings SET state='cancelled',message=? WHERE id=?",
                                   ('Replaced by an explicitly preferred recording.',old['id']))
                    return
        raise ConflictError(overlapping)

    def edit(self, ident, title=None, start=None, stop=None, before=None, after=None, priority=None, prefer=False):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            value=db.execute('SELECT * FROM recordings WHERE id=?',(ident,)).fetchone()
            if not value:raise RecordingError('This recording entry no longer exists.')
            row=dict(value)
            if row['state']!='scheduled' or row['bytes']:
                raise RecordingError('Only a future unstarted timer can be edited. Use Extend for an active recording.')
            old_before=row['event_start']-row['start'];old_after=row['stop']-row['event_stop']
            first=int(row['event_start'] if start is None else start);last=int(row['event_stop'] if stop is None else stop)
            early=int(old_before if before is None else before);late=int(old_after if after is None else after)
            if not (0<last-first<=48*3600 and last>time.time() and 0<=early<=10800 and 0<=late<=10800):
                raise RecordingError('Check the dates, times and recording padding.')
            row.update(event_start=first,event_stop=last,start=first-early,stop=last+late,
                       title=clean_text(row['title'] if title is None else title,160),
                       priority=row['priority'] if priority is None else max(-100,min(100,int(priority))))
            others=[dict(r) for r in db.execute("SELECT * FROM recordings WHERE state IN ('scheduled','recording','interrupted','cancelling') AND id<>?",(ident,))]
            self._reserve(db,others,row,self.options()['connections'],prefer)
            try:
                db.execute('UPDATE recordings SET title=?,event_start=?,event_stop=?,start=?,stop=?,priority=? WHERE id=?',
                           (row['title'],first,last,row['start'],row['stop'],row['priority'],ident))
            except sqlite3.IntegrityError:raise RecordingError('This programme already has a recording entry.') from None
        return self.get(ident)

    def set_priority(self, ident, priority):
        return self.edit(ident,priority=priority)

    def extend(self, ident, seconds=1800):
        seconds=int(seconds)
        if not 1<=seconds<=10800:raise RecordingError('Extend by up to three hours at a time.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            value=db.execute('SELECT * FROM recordings WHERE id=?',(ident,)).fetchone()
            if not value or value['state'] not in ACTIVE:raise RecordingError('Only a pending or active recording can be extended.')
            row=dict(value);row['event_stop']+=seconds;row['stop']+=seconds
            if row['event_stop']-row['event_start']>48*3600:raise RecordingError('A recording cannot exceed 48 hours.')
            others=[dict(r) for r in db.execute("SELECT * FROM recordings WHERE state IN ('scheduled','recording','interrupted','cancelling') AND id<>?",(ident,))]
            self._reserve(db,others,row,self.options()['connections'])
            db.execute('UPDATE recordings SET event_stop=?,stop=? WHERE id=?',(row['event_stop'],row['stop'],ident))
        return self.get(ident)

    def record_now(self, channel, config, duration=3600, title=''):
        now=int(time.time());duration=max(1,min(48*3600,int(duration)))
        # Repeated remote Record presses refer to the existing current capture.
        # Do not consume another subscription slot or silently extend its timer.
        with self.store.connect() as db:
            existing=db.execute("SELECT id FROM recordings WHERE account=? AND channel_id=? AND state IN ('scheduled','recording','interrupted') AND start<=? AND stop>? ORDER BY start LIMIT 1",
                                (account_id(config),str(channel['id']),now,now)).fetchone()
        if existing:return existing['id']
        return self.schedule(channel,title or channel['name'],now,now+duration,config,before=0,after=0)

    def cancel(self, ident):
        row=self.get(ident)
        if not row:return
        state='cancelling' if row['state']=='recording' else 'cancelled'
        self.update(ident,state=state,message='Stopping recording safely…' if state=='cancelling' else 'Cancelled; any recorded parts were kept.')

    def recover(self, now=None):
        now=int(time.time()) if now is None else now
        for row in self.list(('recording','interrupted','scheduled','cancelling')):
            if row['state']=='cancelling':
                self.update(row['id'],state='cancelled',message='Cancelled; any recorded parts were kept.')
            elif row['stop']<=now:
                self.update(row['id'],state='partial' if row['bytes'] else 'missed',
                            message='The box was unavailable for part or all of this recording.')
            elif row['state'] in ('recording','interrupted'):
                self.update(row['id'],state='scheduled',message='Resuming after the box restarted; some content may be missing.')

    def files(self, row):
        base=self.check_volume(row['folder'],row['volume'],reserve=False)/('SofaTV-'+row['id'])
        return sorted(base.glob('part-*.ts')) if base.is_dir() else []


class Capture(threading.Thread):
    def __init__(self, timers, row, config, opener=urlopen):
        super().__init__(name='SofaTV-recording',daemon=True)
        self.timers,self.row,self.config,self.opener=timers,row,config,opener
        self.stop_event=threading.Event()

    def write_parts(self, directory, entries):
        atomic_json(directory/'parts.json',{'version':1,'parts':entries})

    def hls_offset(self, directory):
        """Continue packet timestamps across FFmpeg retries and box restarts."""
        try:known={e['filename']:e for e in json.loads((directory/'parts.json').read_text()).get('parts',[])}
        except (OSError,ValueError,TypeError,KeyError):known={}
        offset=0.0
        for part in sorted(directory.glob('part-*.ts')):
            if part.is_symlink() or not part.is_file() or not part.stat().st_size:continue
            try:
                entry=known.get(part.name,{})
                duration=float(entry.get('duration',0)) if entry.get('closed') is True and entry.get('estimated') is not True else 0
            except (TypeError,ValueError):duration=0
            if not math.isfinite(duration) or not 0<duration<=48*3600:
                duration=probe_transport_duration(part)
            if duration is None or not math.isfinite(duration) or not 0<duration<=48*3600:
                raise RecordingError('Existing recording timing could not be verified. Its saved video was kept.')
            offset+=duration
        return offset

    def hls_parts(self, directory, offset=0):
        offset=float(offset)
        if not math.isfinite(offset) or offset<0:raise RecordingError('The recording timeline is invalid.')
        entries=[]
        try:
            with (directory/'segments.csv').open(newline='') as source:
                for name,start,stop in csv.reader(source):
                    # FFmpeg's first CSV start remains zero even when output
                    # packets have a reconnect offset. Do not count that offset
                    # as video a second time in the saved HLS manifest.
                    name=Path(name).name;duration=float(stop)-max(float(start),offset)
                    if math.isfinite(duration) and duration>0 and (directory/name).is_file():
                        entries.append({'filename':name,'duration':duration,'closed':True,'estimated':False})
        except (OSError,ValueError):pass
        if entries:
            previous={}
            try:previous={e['filename']:e for e in json.loads((directory/'parts.json').read_text()).get('parts',[])}
            except (OSError,ValueError,TypeError):pass
            previous.update({e['filename']:e for e in entries})
            self.write_parts(directory,[previous[k] for k in sorted(previous)])

    def source_url(self, stream_format):
        alternate=self.config.get('_source_url')
        matching=alternate and str(self.config.get('_source_channel'))==self.row['channel_id']
        if matching and not self.config.get('_source_fallback'):
            checker=self.config.get('_source_checker')
            try:healthy=bool(checker()) if callable(checker) else True
            except Exception:healthy=False
            if healthy:
                address=urlsplit(alternate)
                if address.scheme!='http' or address.hostname!='127.0.0.1' or address.username or address.password:
                    raise RecordingError('The local recording source is invalid.')
                return alternate
            # Never return to an old shared buffer after recovery has moved to
            # the original provider. The service owns stopping the failed tuner.
            self.config['_source_fallback']=True
            disabled=self.config.get('_source_disabled')
            if disabled is not None:
                try:disabled.set()
                except Exception:pass
        if matching and self.config.get('_source_fallback'):
            original=self.config.get('_original_format',self.config.get('format','ts'))
            stream_format=original if original in ('ts','m3u8') else 'ts'
        return XtreamClient(dict(self.config,format=stream_format)).stream_url(self.row['channel_id'])

    def hls(self, directory, total, gaps):
        binary=Path(os.environ.get('SOFATV_FFMPEG','/storage/.kodi/addons/tools.ffmpeg-tools/bin/ffmpeg'))
        if not binary.is_file():
            raise RecordingError('HLS recording tools are missing from this installation.')
        environment=dict(os.environ)
        libraries=binary.parent.parent/'lib'
        if libraries.is_dir():
            environment['LD_LIBRARY_PATH']=str(libraries)+':'+environment.get('LD_LIBRARY_PATH','')
        cancelled=False
        while time.time()<self.row['stop'] and not self.stop_event.is_set():
            url=self.source_url('m3u8')
            if self.config.get('_source_fallback'):gaps=True
            self.timers.check_volume(self.row['folder'],self.row['volume'])
            number=max([int(p.stem.split('-')[-1]) for p in directory.glob('part-*.ts')]+[0])+1
            offset=self.hls_offset(directory)
            pattern=directory/'part-%04d.ts'
            # Preserve compressed video/audio. Never transcode or put credential-bearing errors in logs.
            args=[str(binary),'-nostdin','-hide_banner','-loglevel','error','-n',
                  '-rw_timeout','5000000','-i',url,'-map','0:v:0?','-map','0:a?',
                  '-c','copy','-sn','-dn','-f','segment','-segment_time',str(SEGMENT_SECONDS),
                  '-segment_format','mpegts','-reset_timestamps','0','-output_ts_offset','%.6f'%offset,'-segment_start_number',str(number),
                  '-segment_list',str(directory/'segments.csv'),'-segment_list_type','csv',str(pattern)]
            process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,env=environment)
            previous=total;check_at=0
            try:
                while process.poll() is None and time.time()<self.row['stop'] and not self.stop_event.wait(.25):
                    latest=self.timers.get(self.row['id'])
                    if not latest or latest['state'] in ('cancelled','cancelling'):
                        cancelled=True;break
                    self.row['stop']=latest['stop']
                    if time.monotonic()>=check_at:
                        if self.source_url('m3u8')!=url:
                            gaps=True;break
                        self.timers.check_volume(self.row['folder'],self.row['volume'])
                        total=sum(p.stat().st_size for p in directory.glob('part-*.ts'))
                        self.hls_parts(directory,offset=offset)
                        self.timers.update(self.row['id'],bytes=total)
                        check_at=time.monotonic()+3
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=4)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
                total=sum(p.stat().st_size for p in directory.glob('part-*.ts'))
                self.hls_parts(directory,offset=offset)
                for empty in directory.glob('part-*.ts'):
                    if not empty.stat().st_size:empty.unlink()
            if cancelled:break
            if time.time()<self.row['stop'] and not self.stop_event.is_set():
                gaps=True
                self.timers.update(self.row['id'],message='HLS stream interrupted; retrying until the timer ends.',bytes=total)
                self.stop_event.wait(2)
        return total,gaps,cancelled

    def run(self):
        row=self.row;ident=row['id'];total=row['bytes']
        gaps=bool(row['message']) or int(time.time())>row['event_start']
        cancelled=False;fatal='';last_progress=0;attempts=0
        directory=None
        try:
            base=self.timers.check_volume(row['folder'],row['volume'])
            directory=base/('SofaTV-'+ident);directory.mkdir(exist_ok=True)
            atomic_json(directory/'programme.json',{k:row[k] for k in ('title','channel_name','event_start','event_stop')})
            total=sum(p.stat().st_size for p in directory.glob('part-*.ts'))
            if self.config.get('format')=='m3u8':
                total,gaps,cancelled=self.hls(directory,total,gaps)
                return
            config=dict(self.config,format='ts')
            url=self.source_url('ts')
            while time.time()<row['stop'] and not self.stop_event.is_set():
                latest=self.timers.get(ident)
                if not latest or latest['state'] in ('cancelled','cancelling'):
                    cancelled=True;break
                self.timers.check_volume(row['folder'],row['volume'])
                number=max([int(p.stem.split('-')[-1]) for p in directory.glob('part-*.ts')]+[0])+1
                part=directory/('part-%04d.ts'%number)
                try:
                    request=Request(url,headers={'User-Agent':'SofaTV/1.0.0','Accept-Encoding':'identity'})
                    with self.opener(request,timeout=3) as response:
                        if urlsplit(response.geturl()).scheme not in ('http','https'):
                            raise RecordingError('The provider returned an unsupported recording address.')
                        chunk=response.read(188*256)
                        if not any(chunk[i:i+1]==b'G' and chunk[i+188:i+189]==b'G' for i in range(min(188,max(0,len(chunk)-188)))):
                            raise RecordingError('The provider did not return MPEG-TS. Try the HLS stream option in account setup.')
                        output=part.open('xb');part_bytes=0;part_started=time.monotonic();clock=TransportClock()
                        try:entries=json.loads((directory/'parts.json').read_text()).get('parts',[])
                        except (OSError,ValueError,TypeError):entries=[]
                        try:
                            while chunk and time.time()<row['stop'] and not self.stop_event.is_set():
                                latest=self.timers.get(ident)
                                if not latest or latest['state'] in ('cancelled','cancelling'):
                                    cancelled=True;break
                                row['stop']=latest['stop']
                                if time.monotonic()-last_progress>=3:
                                    self.timers.check_volume(row['folder'],row['volume'])
                                    self.timers.update(ident,bytes=total)
                                    last_progress=time.monotonic()
                                if part_bytes and (part_bytes>=SEGMENT_BYTES or time.monotonic()-part_started>=SEGMENT_SECONDS):
                                    output.flush();os.fsync(output.fileno());output.close()
                                    following=TransportClock();following.feed(chunk)
                                    duration=clock.duration(following.first)
                                    entries.append({'filename':part.name,'duration':duration or max(.001,time.monotonic()-part_started),
                                                    'closed':True,'estimated':duration is None})
                                    self.write_parts(directory,entries)
                                    number+=1;part=directory/('part-%04d.ts'%number)
                                    output=part.open('xb');part_bytes=0;part_started=time.monotonic();clock=TransportClock()
                                output.write(chunk);clock.feed(chunk);total+=len(chunk);part_bytes+=len(chunk)
                                chunk=response.read(188*256)
                            output.flush();os.fsync(output.fileno())
                        finally:
                            output.close()
                            if part_bytes:
                                duration=clock.duration()
                                entries.append({'filename':part.name,'duration':duration or max(.001,time.monotonic()-part_started),
                                                'closed':True,'estimated':duration is None})
                                self.write_parts(directory,entries)
                        if not chunk and time.time()<row['stop']:
                            gaps=True
                    attempts=0
                except RecordingError:
                    raise
                except Exception:
                    # urllib errors contain the credential-bearing URL; never store or log them.
                    gaps=True;attempts+=1
                    self.timers.update(ident,message='Stream interrupted; retrying until the timer ends.',bytes=total)
                if cancelled:
                    break
                if time.time()<row['stop']:
                    self.stop_event.wait(min(30,2**min(attempts,4)))
        except RecordingError as exc:
            fatal=str(exc)
        except Exception:
            fatal='Recording interrupted by a drive or stream error.'
        finally:
            latest=self.timers.get(ident)
            if latest and latest['state'] in ('cancelled','cancelling'):
                state='cancelled';message='Cancelled; recorded parts were kept.'
            elif self.stop_event.is_set():
                state='interrupted';message='Box stopped; timer will resume after restart if still in progress.'
            elif fatal:
                state='partial' if total else 'failed';message=fatal
            elif not total:
                state='failed';message='No video was received before the timer ended.'
            else:
                state='partial' if gaps else 'complete'
                message='Some content may be missing.' if gaps else 'Recording finished.'
            if directory is not None:
                final=self.timers.get(ident)
                if final:
                    try:atomic_json(directory/'programme.json',{k:final[k] for k in ('title','channel_name','event_start','event_stop')})
                    except OSError:pass
            # Make completed files visible to cloud/deletion only after closure.
            self.timers.update(ident,state=state,message=message,bytes=total)


class Recorder:
    def __init__(self, timers, opener=urlopen, household=None):
        self.timers=timers;self.workers={};self.opener=opener;self.household=household
        timers.recover()

    def tick(self, config, live_playing=False, stop_live=lambda:None, now=None, source_for=None, shared_live_channel=None, shared_live_key=None):
        now=int(time.time()) if now is None else now
        for ident,worker in list(self.workers.items()):
            if not worker.is_alive():
                worker.join();del self.workers[ident]
                if self.household:self.household.release_recording(ident)
                row=self.timers.get(ident)
                if row and row['state']=='interrupted' and row['stop']>now:
                    self.timers.update(ident,state='scheduled',message='Waiting to resume with a household provider reservation.')
            elif self.timers.get(ident)['state'] in ('cancelled','cancelling'):
                worker.stop_event.set()
            elif self.household and not self.household.recording_allowed(ident):
                worker.stop_event.set()
                self.timers.update(ident,message='Household reservation expired; stopping safely before reconnecting.')
        capacity=self.timers.options()['connections']
        shared_reserved=bool(shared_live_channel and any(str(w.row['channel_id'])==str(shared_live_channel) for w in self.workers.values()))
        for row in sorted(self.timers.list(('scheduled',)),key=lambda r:(-r.get('priority',0),r['start'])):
            if self.household and row['start']<=now+30 and row['stop']>now:
                same=str(row['channel_id'])==str(shared_live_channel) if shared_live_channel is not None else False
                self.household.request_recording(row,capacity,shared_live_key if same else None)
            if row['stop']<=now:
                self.timers.update(row['id'],state='partial' if row['bytes'] else 'missed',message='The timer ended while the box was unavailable.')
                if self.household:self.household.release_recording(row['id'])
            elif row['start']<=now and len(self.workers)<capacity:
                if row['account']!=account_id(config):
                    self.timers.update(row['id'],state='failed',message='The subscription changed. Create a new timer for the current account.')
                    continue
                if self.household and not self.household.recording_allowed(row['id']):
                    continue
                same_source=shared_live_channel is not None and str(row['channel_id'])==str(shared_live_channel)
                if live_playing and not same_source and not shared_reserved and len(self.workers)+1>=capacity:
                    if stop_live() is False:continue
                    live_playing=False
                self.timers.update(row['id'],state='recording',message=row['message'])
                source_config=source_for(row) if source_for else config
                worker=Capture(self.timers,row,source_config,self.opener)
                self.workers[row['id']]=worker;worker.start()
                if same_source:shared_reserved=True

    def can_watch(self):
        return len(self.workers)<self.timers.options()['connections']

    def shutdown(self):
        for worker in self.workers.values():worker.stop_event.set()
        for worker in self.workers.values():worker.join(5)
        if self.household:
            for ident,worker in self.workers.items():
                if not worker.is_alive():self.household.release_recording(ident)
