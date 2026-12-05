"""Settings-only backups and deliberately credential-free diagnostics."""
import hashlib
import base64
import fcntl
import math
import json
import os
from pathlib import Path
import platform
import sqlite3
import stat
import tempfile
import time
import zipfile
from .core import atomic_json, VERSION
from .experience import account
from .telemetry import EventLog

TABLES={'favourites':('id',),
 'channel_options':('account','id','name','number','hidden','position','epg_id'),
 'media_progress':('account','kind','id','position','total','updated'),
 'group_options':('account','id','hidden'),
 'recent_channels':('account','id','watched'),
 'recording_rules':None,'recording_library':None,'library_progress':None}
PREFERENCES=('experience.json','update-options.json')
LIMIT=8*1024*1024
JOURNAL_LIMIT=32*1024*1024


class MaintenanceError(Exception):pass


class Maintenance:
    def __init__(self,store):
        self.store=store
        self.journal=store.directory/'.restore-journal.json'

    def _sync_directory(self):
        directory=os.open(self.store.directory,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)

    def _atomic_bytes(self,path,raw):
        fd,temporary=tempfile.mkstemp(dir=self.store.directory,prefix='.restore-write-')
        try:
            os.fchmod(fd,0o600)
            with os.fdopen(fd,'wb') as output:
                output.write(raw);output.flush();os.fsync(output.fileno())
            os.replace(temporary,path);self._sync_directory()
        finally:
            if os.path.exists(temporary):os.unlink(temporary)

    def _write_preference(self,name,raw):
        if name not in PREFERENCES:raise ValueError()
        path=self.store.directory/name
        if raw is None:path.unlink(missing_ok=True);self._sync_directory()
        else:self._atomic_bytes(path,raw)

    def _prepared_tables(self,db,tables,who,missing_ok=False):
        if not isinstance(tables,dict):raise ValueError()
        prepared=[]
        for table,data in tables.items():
            if table not in TABLES or not isinstance(data,dict):raise ValueError()
            if not db.execute('SELECT 1 FROM sqlite_master WHERE name=? AND type=\'table\'',(table,)).fetchone():
                if missing_ok:continue
                raise ValueError()
            schema=list(db.execute('PRAGMA table_info('+table+')'))
            allowed=[r[1] for r in schema]
            required={r[1] for r in schema if r[5]}
            if 'account' in allowed:required.add('account')
            if TABLES[table] is not None:allowed=[c for c in allowed if c in TABLES[table]]
            columns=data['columns'];rows=data['rows']
            if (not isinstance(columns,list) or not columns or any(not isinstance(c,str) for c in columns)
                or len(set(columns))!=len(columns) or set(columns)-set(allowed) or required-set(columns)
                or not isinstance(rows,list) or len(rows)>100000):raise ValueError()
            for row in rows:
                if not isinstance(row,dict) or set(row)!=set(columns):raise ValueError()
                if 'account' in row and row['account']!=who:raise ValueError()
                for value in row.values():
                    if not isinstance(value,(str,int,float,type(None))):raise ValueError()
                    if isinstance(value,float) and not math.isfinite(value):raise ValueError()
                    if isinstance(value,int) and not -(2**63)<=value<2**63:raise ValueError()
            prepared.append((table,columns,rows))
        return prepared

    def _apply_tables(self,db,prepared,who):
        for table,columns,rows in prepared:
            if 'account' in columns:db.execute('DELETE FROM '+table+' WHERE account=?',(who,))
            else:db.execute('DELETE FROM '+table)
            # Existing rows for another account must never be replaced by a colliding ID.
            if rows:db.executemany('INSERT INTO '+table+'('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',[[row[c] for c in columns] for row in rows])

    def _recover_locked(self):
        if not self.journal.exists() and not self.journal.is_symlink():return {'recovered':False}
        journal_bytes=None
        try:
            if self.journal.is_symlink() or not self.journal.is_file() or self.journal.stat().st_size>JOURNAL_LIMIT:raise ValueError()
            journal_bytes=self.journal.read_bytes()
            value=json.loads(journal_bytes)
            if (not isinstance(value,dict) or value.get('format')!=1 or value.get('kind')!='sofatv-settings-restore'
                or value.get('account')!=account(self.store) or not isinstance(value.get('preferences'),dict)):
                raise ValueError()
            prefs={}
            for name,encoded in value['preferences'].items():
                if name not in PREFERENCES or (encoded is not None and not isinstance(encoded,str)):raise ValueError()
                raw=None if encoded is None else base64.b64decode(encoded,validate=True)
                if raw is not None and len(raw)>LIMIT:raise ValueError()
                prefs[name]=raw
            # Validate every journal entry before changing any database/file state.
            with self.store.connect() as db:
                prepared=self._prepared_tables(db,value.get('tables'),value['account'])
            with self.store.connect() as db:
                self._apply_tables(db,prepared,value['account'])
            for name,raw in prefs.items():self._write_preference(name,raw)
            self.store.set_meta('revision',time.time_ns())
            self.journal.unlink();self._sync_directory()
            return {'recovered':True}
        except Exception:
            # A directory-sync failure after unlink must not silently discard recovery evidence.
            if journal_bytes is not None and not self.journal.exists():
                try:self._atomic_bytes(self.journal,journal_bytes)
                except Exception:pass
            # Keep the journal for a future recovery attempt; no arbitrary paths or raw errors escape.

            raise MaintenanceError('Settings recovery could not finish. The recovery journal was kept; account logins and video were not changed.') from None

    def recover(self):
        with (self.store.directory/'.restore.lock').open('a+b') as lock:
            os.chmod(self.store.directory/'.restore.lock',0o600);fcntl.flock(lock,fcntl.LOCK_EX)
            return self._recover_locked()

    def backup(self,path):
        path=Path(path)
        if path.is_dir():path=path/'SofaTV-settings.zip'
        if not path.parent.is_dir() or path.suffix.lower()!='.zip':raise MaintenanceError('Choose an existing folder and a ZIP filename.')
        state={'format':1,'version':VERSION,'account':account(self.store),'created':int(time.time()),'tables':{},'preferences':{}}
        with self.store.connect() as db:
            for table in TABLES:
                if not db.execute('SELECT 1 FROM sqlite_master WHERE name=? AND type=\'table\'',(table,)).fetchone():continue
                columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
                if TABLES[table] is not None:columns=[c for c in columns if c in TABLES[table]]
                rows=[dict(r) for r in db.execute('SELECT '+','.join(columns)+' FROM '+table)]
                # Tables shared by multiple subscriptions remain account-scoped.
                if 'account' in columns:rows=[r for r in rows if r['account']==state['account']]
                state['tables'][table]={'columns':columns,'rows':rows}
        for name in PREFERENCES:
            try:
                value=json.loads((self.store.directory/name).read_text())
                if isinstance(value,dict):state['preferences'][name]=value
            except (ValueError,OSError):pass
        raw=json.dumps(state,sort_keys=True).encode()
        if len(raw)>LIMIT:raise MaintenanceError('Settings are too large to back up.')
        fd,temp=tempfile.mkstemp(dir=path.parent,prefix='.backup-')
        try:
            os.fchmod(fd,0o600);os.close(fd)
            with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:z.writestr('settings.json',raw)
            os.replace(temp,path);path.chmod(0o600)
        finally:
            if os.path.exists(temp):os.unlink(temp)
        return path

    def restore(self,path):
        path=Path(path)
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size>LIMIT:raise ValueError()
            with zipfile.ZipFile(path) as z:
                if z.namelist()!=['settings.json'] or z.getinfo('settings.json').file_size>LIMIT:raise ValueError()
                value=json.loads(z.read('settings.json'))
            if not isinstance(value,dict):raise ValueError()
            who=account(self.store)
            if value.get('format')!=1 or value.get('account')!=who:
                raise MaintenanceError('This backup belongs to a different IPTV account. Set up its account before restoring settings.')
            if not isinstance(value.get('tables'),dict) or not isinstance(value.get('preferences'),dict):raise ValueError()
            new_prefs={}
            for name,prefs in value['preferences'].items():
                if name not in PREFERENCES or not isinstance(prefs,dict):raise ValueError()
                raw=json.dumps(prefs,ensure_ascii=False,allow_nan=False).encode()
                if len(raw)>LIMIT:raise ValueError()
                new_prefs[name]=raw
            with (self.store.directory/'.restore.lock').open('a+b') as lock:
                os.chmod(self.store.directory/'.restore.lock',0o600);fcntl.flock(lock,fcntl.LOCK_EX)
                self._recover_locked()
                if account(self.store)!=who:raise ValueError()
                # All new content and all rollback content are prepared before the journal or database changes.
                with self.store.connect() as db:
                    prepared=self._prepared_tables(db,value['tables'],who,missing_ok=True)
                    old_tables={}
                    for table,_,_ in prepared:
                        columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
                        if TABLES[table] is not None:columns=[c for c in columns if c in TABLES[table]]
                        where=' WHERE account=?' if 'account' in columns else ''
                        rows=[dict(row) for row in db.execute('SELECT '+','.join(columns)+' FROM '+table+where,(who,) if where else ())]
                        old_tables[table]={'columns':columns,'rows':rows}
                    self._prepared_tables(db,old_tables,who)
                old_prefs={}
                for name in new_prefs:
                    current=self.store.directory/name
                    if current.is_symlink():raise ValueError()
                    if current.exists():
                        if not current.is_file() or current.stat().st_size>LIMIT:raise ValueError()
                        old_prefs[name]=base64.b64encode(current.read_bytes()).decode('ascii')
                    else:old_prefs[name]=None
                journal={'format':1,'kind':'sofatv-settings-restore','account':who,'created':int(time.time()),
                         'tables':old_tables,'preferences':old_prefs}
                raw=json.dumps(journal,sort_keys=True,allow_nan=False).encode()
                if len(raw)>JOURNAL_LIMIT:raise ValueError()
                self._atomic_bytes(self.journal,raw)
                try:
                    # A surviving journal always rolls this whole operation back on startup.
                    with self.store.connect() as db:self._apply_tables(db,prepared,who)
                    for name,prefs in new_prefs.items():self._write_preference(name,prefs)
                    self.store.set_meta('revision',time.time_ns())
                    self.journal.unlink();self._sync_directory()
                except Exception:
                    if not self.journal.exists():self._atomic_bytes(self.journal,raw)
                    self._recover_locked()
                    raise MaintenanceError('Settings restore failed. The original settings were recovered; account logins and video were not changed.') from None
            return {'tables':len(prepared),'logins_restored':False,'recording_files_changed':False}
        except MaintenanceError:raise
        except (OSError,ValueError,KeyError,TypeError,OverflowError,zipfile.BadZipFile,sqlite3.Error):
            raise MaintenanceError('The settings backup is invalid or could not be restored. Logins and recording files were kept.') from None

    def diagnostics(self,path):
        path=Path(path)
        if path.is_dir():path=path/'SofaTV-diagnostics.json'
        if not path.parent.is_dir():raise MaintenanceError('Choose an existing diagnostics folder.')
        value={'version':VERSION,'created_utc':int(time.time()),'architecture':platform.machine(),
               'system':platform.system(),'python':platform.python_version(),'channel_count':self.store.count(),
               'configured':bool(self.store.config()),'pcloud_configured':(self.store.directory/'pcloud.json').is_file()}
        try:value['cpu_temperature_c']=int(Path('/sys/class/thermal/thermal_zone0/temp').read_text())/1000
        except (ValueError,OSError):pass
        for table in ('recordings','cloud_uploads'):
            with self.store.connect() as db:
                if db.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone():
                    value[table+'_states']={r[0]:r[1] for r in db.execute('SELECT '+('state')+',COUNT(*) FROM '+table+' GROUP BY state')}
        value['operational_events']=EventLog(self.store.directory).recent(80)
        # No provider URLs, account names, LAN IPs, raw logs, paths or access tokens.
        atomic_json(path,value)
        return path
