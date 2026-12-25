"""Local-spool pCloud uploads. Tokens never belong in an image or release bundle.

API methods: https://docs.pcloud.com/methods/file/uploadfile.html and
https://docs.pcloud.com/methods/folder/createfolderifnotexists.html .
HTTPS POST fields carry credentials; public URLs and error messages never do.
"""
import hashlib
import contextlib
import functools
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from urllib.parse import urlencode, urlsplit
from email.utils import parsedate_to_datetime
import tempfile

from .core import atomic_json
from .telemetry import EventLog

HOSTS=('api.pcloud.com','eapi.pcloud.com')
ROOT_FOLDER='SofaTV Recordings'
CHUNK=64*1024
MAX_RESPONSE=8*1024*1024
FINAL_STATES=('complete','partial','cancelled','failed')


class CloudError(Exception):
    """Only fixed, credential-free messages may cross into the TV interface."""


class UploadPaused(CloudError):
    pass


def validate_config(values):
    if not isinstance(values,dict):raise CloudError('Enter the pCloud account connection.')
    host=str(values.get('host','api.pcloud.com')).strip().lower()
    if host not in HOSTS:raise CloudError('Choose the pCloud US or EU server.')
    token=values.get('token','')
    if not isinstance(token,str) or not token or len(token)>4096 or any(ord(c)<33 for c in token):
        raise CloudError('Enter a valid pCloud access token.')
    token_type=values.get('token_type','access_token')
    if token_type not in ('access_token','auth'):raise CloudError('Unsupported pCloud token type.')
    return {'host':host,'token':token,'token_type':token_type,'enabled':bool(values.get('enabled',True))}


def identity(config):
    return config['host']+':'+str(config['userid'])


def snapshot(value):
    return (value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns)


def folder_name(row):
    title=re.sub(r'[\\/\x00-\x1f\x7f]', '_', str(row['title'])).strip(' .')[:70] or 'Recording'
    return time.strftime('%Y-%m-%d %H-%M',time.gmtime(row['event_start']))+' '+title+' '+row['id']


def valid_content_host(host):
    return (isinstance(host,str) and bool(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,240}[a-zA-Z0-9])?',host))
            and (host=='pcloud.com' or host.endswith('.pcloud.com'))
            and '..' not in host)


def file_digests(path, allowed=lambda:True):
    path=Path(path)
    if path.is_symlink():raise CloudError('Recording checksum needs a regular file.')
    hashes={'sha1':hashlib.sha1(),'sha256':hashlib.sha256()}
    before=path.stat();total=0
    with path.open('rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):raise CloudError('Recording checksum needs a regular file.')
        for block in iter(lambda:source.read(CHUNK),b''):
            if not allowed():raise UploadPaused('pCloud verification paused while the TV is busy.')
            total+=len(block)
            for digest in hashes.values():digest.update(block)
        if snapshot(before)!=snapshot(os.fstat(source.fileno())) or snapshot(before)!=snapshot(path.stat()):
            raise CloudError('The recording changed during verification. Local files were kept.')
    return dict(size=total,**{key:digest.hexdigest() for key,digest in hashes.items()})


def network_serialized(method):
    @functools.wraps(method)
    def call(self,*args,**kwargs):
        owner=getattr(self,'cloud',self)
        with owner.network_operation():return method(self,*args,**kwargs)
    return call


class PCloudClient:
    def __init__(self, config, connection_factory=http.client.HTTPSConnection):
        self.config=validate_config(config)
        self.factory=connection_factory

    def credentials(self):
        return {self.config['token_type']:self.config['token']}

    def _response(self, connection):
        response=connection.getresponse()
        if response.status!=200:raise CloudError('pCloud could not accept the upload. It will retry later.')
        raw=response.read(MAX_RESPONSE+1)
        if len(raw)>MAX_RESPONSE:raise CloudError('pCloud returned an oversized response.')
        try:
            value=json.loads(raw)
            code=value['result']
            if not isinstance(value,dict) or not isinstance(code,int):raise ValueError()
        except (ValueError,KeyError,TypeError):
            raise CloudError('pCloud returned an invalid response.') from None
        if code!=0:
            if code in (1000,2000,2094):raise CloudError('pCloud authorization failed. Reconnect the account.')
            if code==2008:raise CloudError('The pCloud account is full. Free cloud space and retry.')
            raise CloudError('pCloud refused the request (code %d). Retry or reconnect the account.'%code)
        return value

    def call(self, method, **parameters):
        if method not in ('userinfo','createfolderifnotexists','checksumfile','listfolder','getfilelink','deletefile','deletefolder'):
            raise CloudError('Unsupported pCloud request.')
        connection=None
        try:
            body=urlencode(dict(self.credentials(),**parameters)).encode('utf-8')
            connection=self.factory(self.config['host'],timeout=10)
            connection.request('POST','/'+method,body,{'Content-Type':'application/x-www-form-urlencoded',
                               'Content-Length':str(len(body)),'User-Agent':'SofaTV/1.0.0'})
            return self._response(connection)
        except CloudError:raise
        except Exception:
            raise CloudError('pCloud connection failed. Local recordings were kept; upload will retry.') from None
        finally:
            if connection:connection.close()

    def verify(self):
        value=self.call('userinfo')
        try:
            userid=int(value['userid'])
            if userid<=0:raise ValueError()
        except (KeyError,TypeError,ValueError):
            raise CloudError('pCloud did not return an account identity.') from None
        return {'userid':userid,'quota':int(value.get('quota',0)),'usedquota':int(value.get('usedquota',0))}

    def folder(self, parent, name):
        value=self.call('createfolderifnotexists',folderid=int(parent),name=name)
        try:
            meta=value['metadata'];ident=int(meta['folderid'])
            if ident<=0 or meta.get('isfolder') is not True:raise ValueError()
        except (KeyError,TypeError,ValueError):
            raise CloudError('pCloud did not return the recording folder.') from None
        return ident

    def checksum(self, fileid):
        return self.call('checksumfile',fileid=int(fileid))

    def verify_file(self, fileid, path, allowed=lambda:True):
        digests=file_digests(path,allowed)
        result=self.checksum(fileid)
        algorithm='sha256' if self.config['host']=='eapi.pcloud.com' else 'sha1'
        remote=result.get(algorithm,'')
        try:
            metadata=result['metadata']
            if (int(metadata['fileid'])!=int(fileid) or int(metadata['size'])!=digests['size']
                    or metadata['name']!=Path(path).name or remote!=digests[algorithm]):
                raise ValueError()
        except (KeyError,TypeError,ValueError):
            raise CloudError('pCloud checksum verification failed. The local recording was kept.') from None
        return digests

    def list_folder(self, folder):
        value=self.call('listfolder',folderid=int(folder),noshares=1)
        try:
            meta=value['metadata']
            if meta.get('isfolder') is not True or int(meta['folderid'])!=int(folder) or not isinstance(meta['contents'],list):raise ValueError()
            return meta['contents']
        except (KeyError,TypeError,ValueError):
            raise CloudError('pCloud did not return a valid recording library.') from None

    def file_link(self, fileid):
        value=self.call('getfilelink',fileid=int(fileid))
        try:
            host=value['hosts'][0];path=value['path']
            expires=parsedate_to_datetime(value['expires']).timestamp()
            if not valid_content_host(host) or not isinstance(path,str) or not path.startswith('/') or path.startswith('//') or any(ord(c)<33 or ord(c)>126 for c in path) or '#' in path or '\\' in path or expires<=time.time()+15:
                raise ValueError()
        except (KeyError,IndexError,TypeError,ValueError,OverflowError):
            raise CloudError('pCloud returned an invalid or expired playback link.') from None
        return {'url':'https://'+host+path,'expires':expires}

    def fetch_bytes(self, fileid, limit=MAX_RESPONSE):
        link=self.file_link(fileid);parsed=urlsplit(link['url']);connection=None
        try:
            connection=self.factory(parsed.hostname,timeout=10)
            connection.request('GET',parsed.path+('?' + parsed.query if parsed.query else ''),headers={'User-Agent':'SofaTV/1.0.0'})
            response=connection.getresponse()
            if response.status!=200:raise CloudError('The cloud recording could not be read.')
            raw=response.read(limit+1)
            if len(raw)>limit:raise CloudError('The cloud recording metadata is too large.')
            return raw
        except CloudError:raise
        except Exception:raise CloudError('The cloud recording could not be read.') from None
        finally:
            if connection:connection.close()

    def download_file(self, fileid, target, expected, allowed=lambda:True):
        target=Path(target);target.parent.mkdir(parents=True,exist_ok=True)
        link=self.file_link(fileid);parsed=urlsplit(link['url']);connection=None;temporary=None
        try:
            connection=self.factory(parsed.hostname,timeout=10)
            connection.request('GET',parsed.path+('?' + parsed.query if parsed.query else ''),headers={'User-Agent':'SofaTV/1.0.0'})
            response=connection.getresponse()
            if response.status!=200:raise CloudError('pCloud did not return the recording file.')
            fd,name=tempfile.mkstemp(prefix='.download-',dir=target.parent);temporary=Path(name)
            hashes={'sha1':hashlib.sha1(),'sha256':hashlib.sha256()};total=0
            with os.fdopen(fd,'wb') as output:
                while True:
                    if not allowed():raise UploadPaused('Cloud download paused while the TV is busy.')
                    block=response.read(CHUNK)
                    if not block:break
                    total+=len(block)
                    if total>int(expected['size']):raise CloudError('Cloud recording size does not match its verified manifest.')
                    output.write(block)
                    for digest in hashes.values():digest.update(block)
                output.flush();os.fsync(output.fileno())
            if total!=int(expected['size']) or any(hashes[k].hexdigest()!=expected[k] for k in hashes):
                raise CloudError('Cloud recording checksum does not match its verified manifest.')
            os.replace(temporary,target);temporary=None
            return target
        except CloudError:raise
        except Exception:raise CloudError('Cloud download interrupted. Existing local files were kept.') from None
        finally:
            if connection:connection.close()
            if temporary:temporary.unlink(missing_ok=True)

    def upload_file(self, folder, path, allowed=lambda:True, progress=lambda sent,total:None):
        """Stream a single file with bounded memory; pause closes the request.

        nopartial prevents incomplete server files. Retrying the same deterministic
        name overwrites identical data, rather than producing duplicate names.
        """
        path=Path(path)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}',path.name):
            raise CloudError('The recording filename is invalid.')
        connection=None
        try:
            descriptor=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
            with os.fdopen(descriptor,'rb') as source:
                initial=os.fstat(source.fileno())
                if not stat.S_ISREG(initial.st_mode):raise CloudError('Recording upload needs a regular file.')
                boundary='SofaTV'+secrets.token_hex(20)
                fields=dict(self.credentials(),folderid=int(folder),nopartial=1)
                prefix=b''
                for name,value in fields.items():
                    prefix+=('--'+boundary+'\r\nContent-Disposition: form-data; name="'+name+'"\r\n\r\n'+str(value)+'\r\n').encode('utf-8')
                prefix+=('--'+boundary+'\r\nContent-Disposition: form-data; name="file"; filename="'+path.name+'"\r\nContent-Type: application/octet-stream\r\n\r\n').encode('ascii')
                suffix=('\r\n--'+boundary+'--\r\n').encode('ascii')
                if not allowed():raise UploadPaused('pCloud upload paused while the TV is busy.')
                connection=self.factory(self.config['host'],timeout=10)
                connection.putrequest('POST','/uploadfile')
                connection.putheader('Content-Type','multipart/form-data; boundary='+boundary)
                connection.putheader('Content-Length',str(len(prefix)+initial.st_size+len(suffix)))
                connection.putheader('User-Agent','SofaTV/1.0.0');connection.endheaders()
                connection.send(prefix)
                sent=0
                while sent<initial.st_size:
                    if not allowed():raise UploadPaused('pCloud upload paused while the TV is busy.')
                    block=source.read(min(CHUNK,initial.st_size-sent))
                    if not block:raise CloudError('The recording file changed. Local files were kept.')
                    connection.send(block);sent+=len(block);progress(sent,initial.st_size)
                if snapshot(os.fstat(source.fileno()))!=snapshot(initial) or snapshot(path.stat())!=snapshot(initial):
                    raise CloudError('The recording file changed. Local files were kept.')
                if not allowed():raise UploadPaused('pCloud upload paused while the TV is busy.')
                connection.send(suffix)
                value=self._response(connection)
                try:
                    meta=value['metadata'][0]
                    if meta['name']!=path.name or int(meta['size'])!=initial.st_size or int(meta['fileid'])<=0:
                        raise ValueError()
                except (KeyError,IndexError,TypeError,ValueError):
                    raise CloudError('pCloud did not confirm the complete recording file.') from None
                return {'fileid':int(meta['fileid']),'size':initial.st_size}
        except CloudError:raise
        except Exception:
            raise CloudError('pCloud upload interrupted. Local files were kept; upload will retry.') from None
        finally:
            if connection:connection.close()


class Cloud:
    """Persisted per-file queue. Call run() in a single background service thread."""
    def __init__(self, store, timers, client_factory=PCloudClient, clock=time.time):
        self.store,self.timers,self.client_factory,self.clock=store,timers,client_factory,clock
        self.config_file=store.directory/'pcloud.json'
        self.uploading=threading.Event()
        self.busy=threading.Event()
        self.control_lock=threading.RLock()
        self._network_depth=0
        with (store.directory/'.cloud-schema.lock').open('a+b') as schema_lock:
            fcntl.flock(schema_lock,fcntl.LOCK_EX)
            with store.connect() as db:
                db.executescript('''CREATE TABLE IF NOT EXISTS cloud_uploads(
                    recording TEXT,filename TEXT,account TEXT,size INTEGER,mtime_ns INTEGER,
                    state TEXT DEFAULT 'queued',attempts INTEGER DEFAULT 0,next_try INTEGER DEFAULT 0,
                    message TEXT DEFAULT '',fileid INTEGER DEFAULT 0,
                    PRIMARY KEY(recording,filename,account));
                    CREATE INDEX IF NOT EXISTS cloud_upload_due ON cloud_uploads(state,next_try);''')
                columns={row[1] for row in db.execute('PRAGMA table_info(cloud_uploads)')}
                for name,declaration in (('verified','INTEGER DEFAULT 0'),('sha1',"TEXT DEFAULT ''"),('sha256',"TEXT DEFAULT ''"),('folderid','INTEGER DEFAULT 0')):
                    if name not in columns:db.execute('ALTER TABLE cloud_uploads ADD COLUMN '+name+' '+declaration)
                db.execute("UPDATE cloud_uploads SET state='verify' WHERE state='uploaded' AND verified=0")
                db.executescript("""CREATE TABLE IF NOT EXISTS cloud_manifests(
                    recording TEXT,account TEXT,folderid INTEGER,fileid INTEGER,signature TEXT,
                    PRIMARY KEY(recording,account));
                    CREATE TABLE IF NOT EXISTS cloud_locations(account TEXT,recording TEXT,folderid INTEGER,PRIMARY KEY(account,recording));
                CREATE TABLE IF NOT EXISTS cloud_library_summary(recording TEXT,account TEXT,data TEXT,refreshed INTEGER,PRIMARY KEY(recording,account));
                CREATE TABLE IF NOT EXISTS cloud_previews(recording TEXT,account TEXT,folderid INTEGER,fileid INTEGER,
                    size INTEGER,sha1 TEXT,sha256 TEXT,PRIMARY KEY(recording,account));
                CREATE TABLE IF NOT EXISTS cloud_library(
                    recording TEXT,account TEXT,folderid INTEGER,manifest_fileid INTEGER,data TEXT,refreshed INTEGER,
                    PRIMARY KEY(recording,account));""")


    @contextlib.contextmanager
    def network_operation(self, timeout=12):
        if not self.control_lock.acquire(timeout=timeout):
            raise CloudError('pCloud is finishing another operation. Retry in a moment.')
        try:
            self._network_depth+=1;self.busy.set()
            yield
        finally:
            self._network_depth-=1
            if self._network_depth==0:self.busy.clear()
            self.control_lock.release()

    def config(self):
        try:
            value=json.loads(self.config_file.read_text());result=validate_config(value)
            result['userid']=int(value['userid'])
            if result['userid']<=0:raise ValueError()
            return result
        except (OSError,ValueError,TypeError,KeyError,CloudError):return None

    def options(self):
        config=self.config()
        return {'connected':bool(config),'enabled':bool(config and config['enabled']),
                'host':config['host'] if config else HOSTS[0],'folder':ROOT_FOLDER,
                'status':self.store.meta('cloud_status','pCloud is not connected' if not config else 'Ready to upload finished recordings')}

    def set_config(self, values, verify=True):
        config=validate_config(values)
        if verify:
            user=self.client_factory(config).verify();config['userid']=int(user['userid'])
        else:
            try:config['userid']=int(values['userid'])
            except (KeyError,TypeError,ValueError):raise CloudError('pCloud account identity is required.') from None
        if config['userid']<=0:raise CloudError('pCloud account identity is invalid.')
        atomic_json(self.config_file,config)
        self.store.set_meta('cloud_status','pCloud connected · finished recordings upload when idle')
        return self.options()

    def disconnect(self):
        self.config_file.unlink(missing_ok=True)
        self.store.set_meta('cloud_status','pCloud disconnected · local recordings kept')

    def set_enabled(self, enabled):
        config=self.config()
        if not config:raise CloudError('Connect pCloud first.')
        config['enabled']=bool(enabled);atomic_json(self.config_file,config)
        self.store.set_meta('cloud_status','pCloud uploads enabled' if enabled else 'pCloud uploads paused')

    def recover(self):
        with self.store.connect() as db:
            db.execute("UPDATE cloud_uploads SET state='queued',next_try=0,message='Resuming after restart' WHERE state='uploading'")

    def jobs(self, recording=None, limit=100):
        config=self.config()
        if not config:return []
        with self.store.connect() as db:
            sql='SELECT * FROM cloud_uploads WHERE account=?';args=[identity(config)]
            if recording:sql+=' AND recording=?';args.append(recording)
            sql+=' ORDER BY recording,filename LIMIT ?';args.append(int(limit))
            return [dict(r) for r in db.execute(sql,args)]

    def retry_now(self):
        with self.store.connect() as db:
            db.execute("UPDATE cloud_uploads SET next_try=0 WHERE state='retry'")

    def enqueue_finished(self):
        config=self.config()
        if not config or not config['enabled']:return 0
        count=0
        for row in self.timers.list(FINAL_STATES):
            try:
                files=self.timers.files(row)
                if files:files.append(files[0].parent/'programme.json')
                with self.store.connect() as db:
                    for path in files:
                        if path.is_symlink():continue
                        info=path.stat()
                        if not stat.S_ISREG(info.st_mode) or info.st_size<=0:continue
                        cursor=db.execute('''INSERT OR IGNORE INTO cloud_uploads
                            (recording,filename,account,size,mtime_ns) VALUES(?,?,?,?,?)''',
                            (row['id'],path.name,identity(config),info.st_size,info.st_mtime_ns))
                        count+=cursor.rowcount
            except (OSError,CloudError,ValueError):continue
            except Exception:
                # Missing/replaced recording drive is safe to retry when reattached.
                continue
        return count

    def _update(self, job, **values):
        with self.store.connect() as db:
            db.execute('UPDATE cloud_uploads SET '+','.join(k+'=?' for k in values)+
                       ' WHERE recording=? AND filename=? AND account=?',
                       list(values.values())+[job['recording'],job['filename'],job['account']])
        if 'state' in values and values['state']!=job.get('state'):
            EventLog(self.store.directory).emit('cloud_state',state=values['state'],verified=bool(values.get('verified',False)),attempts=max(0,int(values.get('attempts',job.get('attempts',0)))))

    def _folder_for(self, row, client, account=None, allowed=lambda:True):
        account=account or identity(self.config())
        with self.store.connect() as db:
            values={entry['recording']:entry['folderid'] for entry in db.execute(
                'SELECT recording,folderid FROM cloud_locations WHERE account=? AND recording IN (?,?)',
                (account,'',row['id']))}
        if row['id'] in values:return values[row['id']]
        root=values.get('')
        if not root:root=client.folder(0,ROOT_FOLDER)
        if not allowed():raise UploadPaused('pCloud folder preparation paused while the TV is busy.')
        folder=client.folder(root,folder_name(row))
        with self.store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO cloud_locations VALUES(?,?,?)',
                ((account,'',root),(account,row['id'],folder)))
        return folder

    @network_serialized
    def process_one(self, allowed=lambda:True, stop_event=None):
        config=self.config()
        if not config or not config['enabled'] or not allowed() or (stop_event and stop_event.is_set()):return False
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            value=db.execute("SELECT * FROM cloud_uploads WHERE account=? AND state IN ('queued','retry','verify') AND next_try<=? ORDER BY recording,filename LIMIT 1",
                             (identity(config),int(self.clock()))).fetchone()
            if not value:return False
            job=dict(value)
            db.execute("UPDATE cloud_uploads SET state='uploading' WHERE recording=? AND filename=? AND account=?",
                       (job['recording'],job['filename'],job['account']))
        self.uploading.set()
        def safe():
            current=self.config()
            return (not (stop_event and stop_event.is_set()) and allowed() and current is not None
                    and current['enabled'] and current==config)
        try:
            if not safe():raise UploadPaused('pCloud upload paused while the TV is busy.')
            row=self.timers.get(job['recording'])
            if not row or row['state'] not in FINAL_STATES:raise UploadPaused('Recording is not ready to upload.')
            files=self.timers.files(row)
            if not files:raise CloudError('Reconnect the recording drive to finish pCloud uploads.')
            path=files[0].parent/job['filename']
            # The queue never manufactures paths from external/provider filenames.
            if not (re.fullmatch(r'part-[0-9]+\.ts',job['filename']) or job['filename']=='programme.json') or path.is_symlink():
                raise CloudError('The queued recording filename is invalid.')
            info=path.stat()
            if info.st_size!=job['size'] or info.st_mtime_ns!=job['mtime_ns']:
                raise CloudError('A queued recording changed. Local files were kept; cloud copy was not marked complete.')
            client=self.client_factory(config)
            if not safe():raise UploadPaused('pCloud upload paused while the TV is busy.')
            folder=self._folder_for(row,client,job['account'],safe)
            self.store.set_meta('cloud_status','Uploading finished recording to pCloud · local copy kept')
            check_at=[0]
            def progress(sent,total):
                now=self.clock()
                if now>=check_at[0]:
                    self.store.set_meta('cloud_status','pCloud upload %d%% · local copy kept'%(sent*100//max(1,total)))
                    check_at[0]=now+3
            if job['state']=='verify' and job['fileid']:
                result={'fileid':job['fileid']}
            else:
                result=client.upload_file(folder,path,allowed=safe,progress=progress)
            hashes=client.verify_file(result['fileid'],path,allowed=safe)
            self._update(job,state='uploaded',verified=1,sha1=hashes['sha1'],sha256=hashes['sha256'],folderid=folder,
                         message='Verified copy in '+ROOT_FOLDER,fileid=result['fileid'],next_try=0)
            try:self.publish_manifest(row,client,folder,safe)
            except CloudError:
                # Verified part checkpoints survive a failed metadata publication.
                self.store.set_meta('cloud_library_status','Recording files verified · library publication will retry')
            self.store.set_meta('cloud_status','Verified pCloud recording file · local copy kept')
        except UploadPaused as exc:
            self._update(job,state='queued',message=str(exc),next_try=int(self.clock())+5)
            self.store.set_meta('cloud_status','pCloud upload paused while the TV is busy')
        except Exception as exc:
            # A removed/renamed remote folder must be rediscovered on a later retry.
            with self.store.connect() as db:
                db.execute('DELETE FROM cloud_locations WHERE account=? AND recording IN (?,?)',(job['account'],'',job['recording']))
            attempts=job['attempts']+1
            message=str(exc) if isinstance(exc,CloudError) else 'pCloud upload failed. Local files were kept.'
            self._update(job,state='retry',attempts=attempts,next_try=int(self.clock())+min(3600,30*2**min(attempts-1,7)),message=message)
            self.store.set_meta('cloud_status',message)
        finally:self.uploading.clear()
        return True

    def is_verified(self, recording):
        config=self.config()
        if not config:return False
        with self.store.connect() as db:
            row=db.execute("""SELECT COUNT(*) total,
                SUM(CASE WHEN state='uploaded' AND verified=1 THEN 1 ELSE 0 END) good,
                SUM(CASE WHEN filename LIKE 'part-%' THEN 1 ELSE 0 END) parts
                FROM cloud_uploads WHERE recording=? AND account=?""",(recording,identity(config))).fetchone()
        return bool(row['parts'] and row['total']==row['good'])

    def progress(self, recording):
        config=self.config()
        if not config:return {'files':0,'verified':0,'bytes':0,'uploaded_bytes':0}
        with self.store.connect() as db:
            row=db.execute("""SELECT COUNT(*) files,COALESCE(SUM(size),0) bytes,
                COALESCE(SUM(CASE WHEN state='uploaded' AND verified=1 THEN 1 ELSE 0 END),0) verified,
                COALESCE(SUM(CASE WHEN state='uploaded' AND verified=1 THEN size ELSE 0 END),0) uploaded_bytes
                FROM cloud_uploads WHERE recording=? AND account=?""",(recording,identity(config))).fetchone()
        return dict(row)

    def status(self, recording):
        row=self.timers.get(recording)
        try:local=bool(row and self.timers.files(row))
        except Exception:local=False
        jobs=self.jobs(recording,limit=25000)
        config=self.config()
        if not local:
            with self.store.connect() as db:
                cached=db.execute('SELECT 1 FROM cloud_library WHERE recording=? AND account=?',(recording,identity(config) if config else '')).fetchone()
            if cached:return 'cloud-only'
        if self.is_verified(recording):return 'verified' if local else 'cloud-only'
        if any(job['state']=='uploading' for job in jobs):return 'uploading'
        if any(job['state']=='retry' for job in jobs):return 'retry'
        return 'local' if local else 'unavailable'

    @network_serialized
    def publish_preview(self,row,client,folder,allowed=lambda:True):
        """Optional verified JPEG; kept outside the video checkpoint queue."""
        from .recording_art import RecordingArtwork,MAX_PREVIEW
        if not allowed():raise UploadPaused('Recording preview paused while the TV is busy.')
        path=RecordingArtwork(self.store,self.timers).local(row['id'])
        if not path:return False
        path=Path(path)
        if path.is_symlink() or not 1<=path.stat().st_size<=MAX_PREVIEW:return False
        hashes=file_digests(path,allowed);config=self.config()
        if not config:return False
        account=identity(config)
        with self.store.connect() as db:
            old=db.execute('SELECT * FROM cloud_previews WHERE recording=? AND account=?',(row['id'],account)).fetchone()
        if old and old['folderid']==folder and old['sha256']==hashes['sha256']:return True
        result=client.upload_file(folder,path,allowed=allowed)
        verified=client.verify_file(result['fileid'],path,allowed=allowed)
        if any(verified.get(k)!=hashes[k] for k in ('size','sha1','sha256')):raise CloudError('Recording preview verification failed.')
        if not allowed() or self.config()!=config:raise UploadPaused('Recording preview paused while the TV is busy.')
        with self.store.connect() as db:
            db.execute('INSERT OR REPLACE INTO cloud_previews VALUES(?,?,?,?,?,?,?)',(row['id'],account,int(folder),int(result['fileid']),hashes['size'],hashes['sha1'],hashes['sha256']))
        return True

    @network_serialized
    def publish_manifest(self, row, client, folder, allowed=lambda:True):
        if not allowed():raise UploadPaused('pCloud library publication paused while the TV is busy.')
        jobs=self.jobs(row['id'],limit=25000)
        if not jobs or not all(job['state']=='uploaded' and job['verified'] for job in jobs):return False
        parts=[{key:job[key] for key in ('filename','fileid','size','sha1','sha256')} for job in jobs if job['filename'].startswith('part-')]
        if not parts:return False
        durations={}
        try:
            local=self.timers.files(row)
            index=local[0].parent/'parts.json' if local else None
            if index and index.stat().st_size<=MAX_RESPONSE:
                data=json.loads(index.read_text())
                for entry in data.get('parts',[]):
                    duration=float(entry['duration'])
                    if 0<duration<=48*3600:durations[entry['filename']]=(duration,bool(entry.get('estimated',False)))
        except (OSError,ValueError,TypeError,KeyError,IndexError):pass
        total=sum(part['size'] for part in parts)
        for part in parts:
            fallback=max(.1,(row['event_stop']-row['event_start'])*part['size']/max(1,total))
            part['duration'],part['estimated']=durations.get(part['filename'],(fallback,True))
        manifest={'schema':1,'id':row['id'],'title':row['title'],'channel_name':row['channel_name'],
                  'event_start':row['event_start'],'event_stop':row['event_stop'],'state':row['state'],
                  'folderid':int(folder),'parts':parts,'size':sum(part['size'] for part in parts)}
        try:self.publish_preview(row,client,folder,allowed)
        except Exception:pass  # Artwork never blocks verified video publication.
        with self.store.connect() as db:
            preview=db.execute('SELECT fileid,size,sha1,sha256 FROM cloud_previews WHERE recording=? AND account=? AND folderid=?',(row['id'],identity(self.config()),int(folder))).fetchone()
        if preview:manifest['preview']=dict(dict(preview),filename='preview.jpg')
        blob=json.dumps(manifest,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
        signature=hashlib.sha256(blob).hexdigest();account=identity(self.config())
        with self.store.connect() as db:
            current=db.execute('SELECT signature FROM cloud_manifests WHERE recording=? AND account=?',(row['id'],account)).fetchone()
        if current and current['signature']==signature:return True
        directory=self.store.directory/'cloud-manifests'/row['id'];directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=directory/'sofatv-recording.json';atomic_json(path,manifest)
        try:
            result=client.upload_file(folder,path,allowed=allowed)
            client.verify_file(result['fileid'],path,allowed=allowed)
            with self.store.connect() as db:
                db.execute('INSERT OR REPLACE INTO cloud_manifests VALUES(?,?,?,?,?)',(row['id'],account,folder,result['fileid'],signature))
                db.execute('INSERT OR REPLACE INTO cloud_library VALUES(?,?,?,?,?,?)',(row['id'],account,folder,result['fileid'],json.dumps(manifest),int(self.clock())))
                summary={key:value for key,value in manifest.items() if key!='parts'}
                summary['parts_count']=len(parts);summary['duration']=sum(part['duration'] for part in parts)
                db.execute('INSERT OR REPLACE INTO cloud_library_summary VALUES(?,?,?,?)',(row['id'],account,json.dumps(summary),int(self.clock())))
            return True
        finally:path.unlink(missing_ok=True)

    def run(self, stop_event, idle=lambda:True):
        self.recover()
        next_scan=next_publish=0
        next_refresh=self.clock()+30
        while not stop_event.wait(1):
            if not idle():continue
            if self.clock()>=next_scan:
                self.enqueue_finished();next_scan=self.clock()+30
            try:self.process_one(idle,stop_event)
            except CloudError:self.store.set_meta('cloud_status','pCloud is busy with another operation; uploads will retry')
            # Publish once after all file checkpoints verify; bounded retry prevents an idle busy loop.
            if self.clock()>=next_publish and idle() and not self.uploading.is_set():
                next_publish=self.clock()+30
                for row in self.timers.list(FINAL_STATES):
                    if not idle():break
                    if self.is_verified(row['id']):
                        try:
                            config=self.config()
                            if not config or not config['enabled']:break
                            jobs=self.jobs(row['id'],limit=25000)
                            folder=next(job['folderid'] for job in jobs if job['folderid'])
                            client=self.client_factory(config)
                            self.publish_manifest(row,client,folder,idle)
                        except Exception:pass
            if self.clock()>=next_refresh and idle() and not self.uploading.is_set():
                next_refresh=self.clock()+15*60
                try:
                    from .cloud_library import CloudLibrary
                    CloudLibrary(self).refresh(idle)
                except Exception:
                    self.store.set_meta('cloud_library_status','Cloud library unavailable · cached recordings kept')
