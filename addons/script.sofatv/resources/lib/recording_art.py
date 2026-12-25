"""Optional recording thumbnails. All generation/network work stays off the UI.

One low-priority FFmpeg job decodes one closed TS part. The UI sees only bounded,
validated cache files; a missing preview never changes recording verification.
"""
import hashlib
import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from .artwork import image_type
from .profiles import account_key

MAX_PREVIEW=512*1024
MAX_CACHE=32*1024*1024
MAX_FILES=256
LIFETIME=30*86400
_GENERATOR=threading.Lock()


class RecordingArtwork:
    def __init__(self,store,timers=None,clock=time.time):
        self.store=store;self.timers=timers;self.clock=clock;self.failed={}
        self.root=store.directory/'recording-art';self.root.mkdir(exist_ok=True,mode=0o700)
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS recording_art(account TEXT,recording TEXT,size INTEGER,
                mtime_ns INTEGER,sha256 TEXT,created INTEGER,expires INTEGER,PRIMARY KEY(account,recording))''')

    def _account(self,account):return str(account if account is not None else account_key(self.store))

    def path(self,recording,account=None):
        recording=str(recording)
        if not re.fullmatch('[a-f0-9]{32}',recording):raise ValueError('Invalid recording')
        namespace=hashlib.sha256(self._account(account).encode()).hexdigest()[:24]
        return self.root/namespace/recording/'preview.jpg'

    def local(self,recording,account=None):
        return self.batch_local([recording],account).get(str(recording),'')

    def batch_local(self,recordings,account=None,db=None):
        ids=list(dict.fromkeys(str(x) for x in recordings[:500]));result={}
        if not ids:return result
        with (contextlib.nullcontext(db) if db is not None else self.store.connect()) as connection:
            rows=connection.execute('SELECT recording,size,mtime_ns,expires FROM recording_art WHERE account=? AND recording IN ('+','.join('?' for _ in ids)+')',[self._account(account)]+ids).fetchall()
        for row in rows:
            try:
                if row['expires']<=self.clock():continue
                path=self.path(row['recording'],account)
                if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():continue
                info=path.stat()
                if info.st_size==row['size'] and info.st_mtime_ns==row['mtime_ns'] and 0<info.st_size<=MAX_PREVIEW:result[row['recording']]=str(path)
            except (OSError,ValueError):continue
        return result

    def put(self,recording,data,account=None,expected=None):
        if not isinstance(data,bytes) or not 1<=len(data)<=MAX_PREVIEW or image_type(data)!='jpg':raise ValueError('Invalid recording preview')
        if expected:
            if len(data)!=expected['size'] or hashlib.sha1(data).hexdigest()!=expected['sha1'] or hashlib.sha256(data).hexdigest()!=expected['sha256']:raise ValueError('Recording preview checksum mismatch')
        path=self.path(recording,account)
        if path.parent.is_symlink() or path.parent.parent.is_symlink():raise ValueError('Invalid preview cache')
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd,name=tempfile.mkstemp(prefix='.preview-',suffix='.jpg',dir=path.parent)
        temporary=Path(name)
        try:
            os.fchmod(fd,0o600)
            with os.fdopen(fd,'wb') as output:output.write(data);output.flush();os.fsync(output.fileno())
            os.replace(temporary,path);info=path.stat();now=int(self.clock())
            with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO recording_art VALUES(?,?,?,?,?,?,?)',(self._account(account),str(recording),len(data),info.st_mtime_ns,hashlib.sha256(data).hexdigest(),now,now+LIFETIME))
            self.cleanup()
            return str(path)
        finally:temporary.unlink(missing_ok=True)

    def cleanup(self):
        with self.store.connect() as db:
            rows=db.execute('SELECT account,recording,size,created,expires FROM recording_art ORDER BY created DESC').fetchall()
            total=count=0
            for row in rows:
                keep=row['expires']>self.clock() and count<MAX_FILES and total+row['size']<=MAX_CACHE
                if keep:total+=row['size'];count+=1;continue
                try:
                    path=self.path(row['recording'],row['account'])
                    if not path.is_symlink() and not path.parent.is_symlink() and not path.parent.parent.is_symlink():path.unlink(missing_ok=True)
                except (OSError,ValueError):pass
                db.execute('DELETE FROM recording_art WHERE account=? AND recording=?',(row['account'],row['recording']))
        return total

    def generate(self,recording,allowed=lambda:True):
        cached=self.local(recording)
        if cached:return cached
        if not allowed() or self.failed.get(str(recording),0)>self.clock() or not _GENERATOR.acquire(blocking=False):return ''
        process=None;temporary=None
        try:
            if self.timers is None:
                from .recording import Timers
                self.timers=Timers(self.store)
            row=self.timers.get(str(recording))
            if not row or row['state'] not in ('complete','partial','cancelled','failed'):return ''
            files=self.timers.files(row)
            if not files:return ''
            source=files[0]
            if source.is_symlink() or source.parent.is_symlink() or not source.is_file() or not source.stat().st_size:return ''
            before=source.stat();ffmpeg=shutil.which('ffmpeg')
            if not ffmpeg:return ''
            fd,name=tempfile.mkstemp(prefix='.frame-',suffix='.jpg',dir=self.root);os.close(fd);temporary=Path(name)
            command=[]
            if shutil.which('nice'):command+=['nice','-n','10']
            if shutil.which('ionice'):command+=['ionice','-c','3']
            command += [ffmpeg,'-hide_banner','-nostdin','-loglevel','error','-threads','1','-filter_threads','1',
                        '-protocol_whitelist','file,pipe','-f','mpegts','-ss','1','-i',str(source),'-an','-frames:v','1',
                        '-vf','scale=320:180:force_original_aspect_ratio=decrease:force_divisible_by=2',
                        '-c:v','mjpeg','-threads','1','-q:v','5','-update','1','-y',str(temporary)]
            if not allowed():return ''
            process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            deadline=time.monotonic()+12
            while process.poll() is None:
                if not allowed() or time.monotonic()>deadline:
                    process.terminate()
                    try:process.wait(timeout=2)
                    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
                    return ''
                time.sleep(.1)
            after=source.stat()
            if process.returncode or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns) or not allowed():return ''
            if not 1<=temporary.stat().st_size<=MAX_PREVIEW:return ''
            return self.put(recording,temporary.read_bytes())
        except Exception:return ''
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                try:process.wait(timeout=2)
                except subprocess.TimeoutExpired:pass
            if temporary:temporary.unlink(missing_ok=True)
            if not self.local(recording):
                if len(self.failed)>=512:self.failed.clear()
                self.failed[str(recording)]=self.clock()+900
            _GENERATOR.release()

    def warm_completed(self,allowed=lambda:True,limit=1):
        if not allowed():return 0
        account=self._account(None);now=int(self.clock())
        with self.store.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='recordings'").fetchone():return 0
            rows=db.execute("SELECT r.id FROM recordings r LEFT JOIN recording_art a ON a.recording=r.id AND a.account=? WHERE r.account=? AND r.state IN ('complete','partial','cancelled','failed') AND (a.recording IS NULL OR a.expires<=?) ORDER BY r.event_start DESC LIMIT 100",(account,account,now)).fetchall()
        warmed=attempts=0
        for row in rows:
            if not allowed() or attempts>=max(0,min(4,int(limit))):break
            if self.failed.get(row['id'],0)>self.clock():continue
            attempts+=1
            if self.generate(row['id'],allowed):warmed+=1
        return warmed
