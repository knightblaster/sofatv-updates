"""Local-spool pCloud uploads. Tokens never belong in an image or release bundle.

API methods: https://docs.pcloud.com/methods/file/uploadfile.html and
https://docs.pcloud.com/methods/folder/createfolderifnotexists.html .
HTTPS POST fields carry credentials; public URLs and error messages never do.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from urllib.parse import urlencode

from .core import atomic_json

HOSTS=('api.pcloud.com','eapi.pcloud.com')
ROOT_FOLDER='SofaTV Recordings'
CHUNK=64*1024
MAX_RESPONSE=1024*1024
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
        if method not in ('userinfo','createfolderifnotexists'):
            raise CloudError('Unsupported pCloud request.')
        connection=None
        try:
            body=urlencode(dict(self.credentials(),**parameters)).encode('utf-8')
            connection=self.factory(self.config['host'],timeout=10)
            connection.request('POST','/'+method,body,{'Content-Type':'application/x-www-form-urlencoded',
                               'Content-Length':str(len(body)),'User-Agent':'SofaTV/0.3.0'})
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
                connection.putheader('User-Agent','SofaTV/0.3.0');connection.endheaders()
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
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS cloud_uploads(
                recording TEXT,filename TEXT,account TEXT,size INTEGER,mtime_ns INTEGER,
                state TEXT DEFAULT 'queued',attempts INTEGER DEFAULT 0,next_try INTEGER DEFAULT 0,
                message TEXT DEFAULT '',fileid INTEGER DEFAULT 0,
                PRIMARY KEY(recording,filename,account));
                CREATE INDEX IF NOT EXISTS cloud_upload_due ON cloud_uploads(state,next_try);''')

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

    def process_one(self, allowed=lambda:True, stop_event=None):
        config=self.config()
        if not config or not config['enabled'] or not allowed() or (stop_event and stop_event.is_set()):return False
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            value=db.execute("SELECT * FROM cloud_uploads WHERE account=? AND state IN ('queued','retry') AND next_try<=? ORDER BY recording,filename LIMIT 1",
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
            root=client.folder(0,ROOT_FOLDER)
            if not safe():raise UploadPaused('pCloud upload paused while the TV is busy.')
            folder=client.folder(root,folder_name(row))
            self.store.set_meta('cloud_status','Uploading finished recording to pCloud · local copy kept')
            check_at=[0]
            def progress(sent,total):
                now=self.clock()
                if now>=check_at[0]:
                    self.store.set_meta('cloud_status','pCloud upload %d%% · local copy kept'%(sent*100//max(1,total)))
                    check_at[0]=now+3
            result=client.upload_file(folder,path,allowed=safe,progress=progress)
            self._update(job,state='uploaded',message='Uploaded to '+ROOT_FOLDER,fileid=result['fileid'],next_try=0)
            self.store.set_meta('cloud_status','Uploaded recording file to pCloud · local copy kept')
        except UploadPaused as exc:
            self._update(job,state='queued',message=str(exc),next_try=int(self.clock())+5)
            self.store.set_meta('cloud_status','pCloud upload paused while the TV is busy')
        except Exception as exc:
            attempts=job['attempts']+1
            message=str(exc) if isinstance(exc,CloudError) else 'pCloud upload failed. Local files were kept.'
            self._update(job,state='retry',attempts=attempts,next_try=int(self.clock())+min(3600,30*2**min(attempts-1,7)),message=message)
            self.store.set_meta('cloud_status',message)
        finally:self.uploading.clear()
        return True

    def run(self, stop_event, idle=lambda:True):
        self.recover()
        next_scan=0
        while not stop_event.wait(1):
            if not idle():continue
            if self.clock()>=next_scan:
                self.enqueue_finished();next_scan=self.clock()+30
            self.process_one(idle,stop_event)
