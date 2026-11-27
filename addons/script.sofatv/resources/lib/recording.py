"""Persistent one-off timers and low-overhead MPEG-TS recording. No transcoding."""
import hashlib
import json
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
ACTIVE = ('scheduled', 'recording', 'interrupted')


def account_id(config):
    if not config:
        return ''
    return hashlib.sha256(json.dumps([config[k] for k in ('server','username','password')],
                                    ensure_ascii=False).encode()).hexdigest()


class RecordingError(Exception):
    pass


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
        self.options_file = store.directory/'recording-options.json'

    def options(self):
        try:
            value=json.loads(self.options_file.read_text())
            if not isinstance(value,dict):
                raise ValueError()
        except (ValueError,OSError):
            value={}
        return {'folder':str(value.get('folder','')),'volume':str(value.get('volume','')),
                'connections':max(1,min(4,int(value.get('connections',1)))),
                'before':120,'after':900}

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

    def busy(self, within=0, now=None):
        now=int(time.time()) if now is None else now
        return any(r['state']=='recording' or (r['start']<=now+within and r['stop']>now)
                   for r in self.list(ACTIVE))

    def schedule(self, channel, title, start, stop, config, before=120, after=900, now=None):
        now=int(time.time()) if now is None else now
        start,stop=int(start),int(stop)
        before,after=int(before),int(after)
        if not config:
            raise RecordingError('Set up your provider account first.')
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
             'volume':options['volume'],'created':now}
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows=[dict(r) for r in db.execute("SELECT * FROM recordings WHERE state IN ('scheduled','recording','interrupted')")]
            if self.peak(rows+[row])>options['connections']:
                raise RecordingError('This timer overlaps another recording, including its padding. Your connection limit cannot cover both.')
            try:
                db.execute('INSERT INTO recordings('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
            except sqlite3.IntegrityError:
                raise RecordingError('This programme already has a recording entry.') from None
        return ident

    def cancel(self, ident):
        self.update(ident,state='cancelled',message='Cancelled; any recorded parts were kept.')

    def recover(self, now=None):
        now=int(time.time()) if now is None else now
        for row in self.list(('recording','interrupted','scheduled')):
            if row['stop']<=now:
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

    def hls(self, directory, total, gaps):
        binary=Path(os.environ.get('SOFATV_FFMPEG','/storage/.kodi/addons/tools.ffmpeg-tools/bin/ffmpeg'))
        if not binary.is_file():
            raise RecordingError('HLS recording tools are missing from this installation.')
        environment=dict(os.environ)
        libraries=binary.parent.parent/'lib'
        if libraries.is_dir():
            environment['LD_LIBRARY_PATH']=str(libraries)+':'+environment.get('LD_LIBRARY_PATH','')
        url=XtreamClient(dict(self.config,format='m3u8')).stream_url(self.row['channel_id'])
        cancelled=False
        while time.time()<self.row['stop'] and not self.stop_event.is_set():
            self.timers.check_volume(self.row['folder'],self.row['volume'])
            number=max([int(p.stem.split('-')[-1]) for p in directory.glob('part-*.ts')]+[0])+1
            part=directory/('part-%04d.ts'%number)
            # Preserve compressed video/audio. Never transcode or put credential-bearing errors in logs.
            args=[str(binary),'-nostdin','-hide_banner','-loglevel','error','-n',
                  '-rw_timeout','5000000','-i',url,'-map','0:v:0?','-map','0:a?',
                  '-c','copy','-sn','-dn','-f','mpegts','-flush_packets','1',str(part)]
            process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,env=environment)
            previous=total;check_at=0
            try:
                while process.poll() is None and time.time()<self.row['stop'] and not self.stop_event.wait(.25):
                    latest=self.timers.get(self.row['id'])
                    if not latest or latest['state']=='cancelled':
                        cancelled=True;break
                    if time.monotonic()>=check_at:
                        self.timers.check_volume(self.row['folder'],self.row['volume'])
                        total=previous+(part.stat().st_size if part.exists() else 0)
                        self.timers.update(self.row['id'],bytes=total)
                        check_at=time.monotonic()+3
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=4)
                    except subprocess.TimeoutExpired:process.kill();process.wait()
                total=previous+(part.stat().st_size if part.exists() else 0)
                if part.exists() and not part.stat().st_size:part.unlink()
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
            url=XtreamClient(config).stream_url(row['channel_id'])
            while time.time()<row['stop'] and not self.stop_event.is_set():
                latest=self.timers.get(ident)
                if not latest or latest['state']=='cancelled':
                    cancelled=True;break
                self.timers.check_volume(row['folder'],row['volume'])
                number=max([int(p.stem.split('-')[-1]) for p in directory.glob('part-*.ts')]+[0])+1
                part=directory/('part-%04d.ts'%number)
                try:
                    request=Request(url,headers={'User-Agent':'SofaTV/0.2.0','Accept-Encoding':'identity'})
                    with self.opener(request,timeout=3) as response:
                        if urlsplit(response.geturl()).scheme not in ('http','https'):
                            raise RecordingError('The provider returned an unsupported recording address.')
                        chunk=response.read(188*256)
                        if not any(chunk[i:i+1]==b'G' and chunk[i+188:i+189]==b'G' for i in range(min(188,max(0,len(chunk)-188)))):
                            raise RecordingError('The provider did not return MPEG-TS. Try the HLS stream option in account setup.')
                        with part.open('xb') as output:
                            while chunk and time.time()<row['stop'] and not self.stop_event.is_set():
                                latest=self.timers.get(ident)
                                if not latest or latest['state']=='cancelled':
                                    cancelled=True;break
                                if time.monotonic()-last_progress>=3:
                                    self.timers.check_volume(row['folder'],row['volume'])
                                    self.timers.update(ident,bytes=total)
                                    last_progress=time.monotonic()
                                output.write(chunk);total+=len(chunk)
                                chunk=response.read(188*256)
                            output.flush();os.fsync(output.fileno())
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
            if latest and latest['state']=='cancelled':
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
            self.timers.update(ident,state=state,message=message,bytes=total)


class Recorder:
    def __init__(self, timers, opener=urlopen):
        self.timers=timers;self.workers={};self.opener=opener
        timers.recover()

    def tick(self, config, live_playing=False, stop_live=lambda:None, now=None):
        now=int(time.time()) if now is None else now
        for ident,worker in list(self.workers.items()):
            if not worker.is_alive():
                worker.join();del self.workers[ident]
            elif self.timers.get(ident)['state']=='cancelled':
                worker.stop_event.set()
        capacity=self.timers.options()['connections']
        for row in self.timers.list(('scheduled',)):
            if row['stop']<=now:
                self.timers.update(row['id'],state='partial' if row['bytes'] else 'missed',message='The timer ended while the box was unavailable.')
            elif row['start']<=now and len(self.workers)<capacity:
                if row['account']!=account_id(config):
                    self.timers.update(row['id'],state='failed',message='The subscription changed. Create a new timer for the current account.')
                    continue
                if live_playing and len(self.workers)+1>=capacity:
                    stop_live();live_playing=False
                self.timers.update(row['id'],state='recording',message=row['message'])
                worker=Capture(self.timers,row,config,self.opener)
                self.workers[row['id']]=worker;worker.start()

    def can_watch(self):
        return len(self.workers)<self.timers.options()['connections']

    def shutdown(self):
        for worker in self.workers.values():worker.stop_event.set()
        for worker in self.workers.values():worker.join(5)
