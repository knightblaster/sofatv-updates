"""Settings-only backups and deliberately credential-free diagnostics."""
import hashlib
import base64
import fcntl
import math
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
import stat
import tempfile
import time
import zipfile
from .core import atomic_json, VERSION
from .profiles import account_key, restrictions, Profiles, MAX_PROFILES
from .telemetry import EventLog

TABLES={'favourites':('id',),
 'channel_options':('account','id','name','number','hidden','position','epg_id'),
 'media_progress':('account','kind','id','position','total','updated'),
 'group_options':('account','id','hidden'),
 'recent_channels':('account','id','watched'),
 'recording_rules':('id','account','kind','title','options','enabled','created','message'),
 'recording_library':('id','position','total','part','watched','keep','local_deleted','updated'),
 'library_progress':('account','id','position','total','part','watched','updated'),
 'household_profiles':('id','name','restrictions','created','updated'),
 'profile_favourites':('account','profile','id'),
 'profile_preferences':('account','data'),
 'profile_collections':('account','id','name','position'),
 'collection_channels':('account','collection','id','position'),
 'profile_watchlist':('account','kind','id','title','updated'),
 'recording_profile_state':('account','id','part','watched','updated'),
 'content_labels':('account','kind','id','rating','adult')}
PROFILE_TABLES=frozenset(('channel_options','media_progress','group_options','recent_channels','library_progress',
    'profile_preferences','profile_collections','collection_channels','profile_watchlist','recording_profile_state'))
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

    @staticmethod
    def _profile_id(value):
        return isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}',value) is not None

    def _profile_ids(self,db,tables=None,extra=None):
        if tables is not None and 'household_profiles' in tables:
            data=tables['household_profiles']
            if not isinstance(data,dict) or not isinstance(data.get('rows'),list):raise ValueError()
            identifiers=[row.get('id') if isinstance(row,dict) else None for row in data['rows']]
            if not 1<=len(identifiers)<=MAX_PROFILES or 'default' not in identifiers or len(set(identifiers))!=len(identifiers):raise ValueError()
        elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_profiles'").fetchone():
            identifiers=[row[0] for row in db.execute('SELECT id FROM household_profiles')]
        else:identifiers=['default']
        if any(not self._profile_id(value) for value in identifiers):raise ValueError()
        if extra is not None:
            if not isinstance(extra,list) or len(extra)>MAX_PROFILES*2 or any(not self._profile_id(value) for value in extra):raise ValueError()
            identifiers+=extra
        return set(identifiers)

    def _where(self,db,table,columns,who,profile_ids):
        if 'account' in columns:
            namespaces=[who]
            if table in PROFILE_TABLES:namespaces += [who+':'+ident for ident in sorted(profile_ids) if ident!='default']
            return ' WHERE account IN ('+','.join('?' for _ in namespaces)+')',namespaces
        if table in ('recording_library','library_progress'):
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recordings'").fetchone():return ' WHERE 0',[]
            return ' WHERE id IN (SELECT id FROM recordings WHERE account=?)',[who]
        return '',[]

    def _restore_authorized(self,db,prepared):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='household_profiles'").fetchone():
            active=self.store.meta('active_profile','default')
            row=db.execute('SELECT restrictions FROM household_profiles WHERE id=?',(active,)).fetchone()
            if not row:row=db.execute("SELECT restrictions FROM household_profiles WHERE id='default'").fetchone()
            if row and Profiles.restricted({'restrictions':restrictions(json.loads(row[0]))}):
                raise MaintenanceError('Select the household administrator profile before restoring settings.')
        for table,columns,rows in prepared:
            if table=='household_profiles':
                for row in rows:
                    rule=restrictions(json.loads(row['restrictions']))
                    if Profiles.restricted({'restrictions':rule}) and not (self.store.directory/'parental-pin.json').is_file():
                        raise MaintenanceError('Set a household PIN before restoring profiles with content restrictions.')
            elif table=='profile_preferences':
                from .experience import Experience
                expected=Experience(self.store).prefs()
                for row in rows:
                    prefs=json.loads(row['data'])
                    if not isinstance(prefs,dict) or set(prefs)-set(expected) or any(type(value) is not type(expected[key]) for key,value in prefs.items()):raise ValueError()

    def _prepared_tables(self,db,tables,who,missing_ok=False,profile_ids=None):
        if not isinstance(tables,dict):raise ValueError()
        profile_ids=self._profile_ids(db,tables,profile_ids)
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
                if 'account' in row:
                    namespace=row['account']
                    valid=namespace==who
                    if table in PROFILE_TABLES and isinstance(namespace,str) and namespace.startswith(who+':'):
                        suffix=namespace[len(who)+1:];valid=suffix!='default' and suffix in profile_ids
                    if not valid:raise ValueError()
                if table=='profile_favourites' and row.get('profile') not in profile_ids:raise ValueError()
                if table=='household_profiles':
                    if not self._profile_id(row.get('id')) or not isinstance(row.get('name'),str) or not 1<=len(row['name'])<=60:raise ValueError()
                    restrictions(json.loads(row['restrictions']))
                if table in ('recording_library','library_progress') and 'account' not in columns:
                    if not db.execute("SELECT 1 FROM recordings WHERE id=? AND account=?",(row.get('id'),who)).fetchone():raise ValueError()
                if table=='content_labels':
                    if row.get('kind') not in ('channel','recording','cloud','provider') or not isinstance(row.get('id'),str) or len(row['id'])>128:raise ValueError()
                    rating=row.get('rating')
                    if rating is not None and (type(rating) is not int or not 0<=rating<=21):raise ValueError()
                    if row.get('adult') not in (0,1):raise ValueError()
                for value in row.values():
                    if not isinstance(value,(str,int,float,type(None))):raise ValueError()
                    if isinstance(value,float) and not math.isfinite(value):raise ValueError()
                    if isinstance(value,int) and not -(2**63)<=value<2**63:raise ValueError()
            prepared.append((table,columns,rows))
        return prepared

    def _apply_tables(self,db,prepared,who,profile_ids=None):
        if profile_ids is not None and (not isinstance(profile_ids,list) or len(profile_ids)>MAX_PROFILES*2 or any(not self._profile_id(value) for value in profile_ids)):raise ValueError()
        profiles=set(profile_ids) if profile_ids is not None else {'default'}
        for table,_,rows in prepared:
            if table=='household_profiles':
                profiles.update(self._profile_ids(db));profiles.update(row['id'] for row in rows)
            elif table in PROFILE_TABLES:
                profiles.update(row['account'][len(who)+1:] for row in rows if isinstance(row.get('account'),str) and row['account'].startswith(who+':'))
        for table,columns,rows in prepared:
            where,args=self._where(db,table,columns,who,profiles)
            db.execute('DELETE FROM '+table+where,args)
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
                or value.get('account')!=account_key(self.store) or not isinstance(value.get('preferences'),dict)):
                raise ValueError()
            prefs={}
            for name,encoded in value['preferences'].items():
                if name not in PREFERENCES or (encoded is not None and not isinstance(encoded,str)):raise ValueError()
                raw=None if encoded is None else base64.b64decode(encoded,validate=True)
                if raw is not None and len(raw)>LIMIT:raise ValueError()
                prefs[name]=raw
            # Validate every journal entry before changing any database/file state.
            with self.store.connect() as db:
                prepared=self._prepared_tables(db,value.get('tables'),value['account'],profile_ids=value.get('profile_ids'))
            with self.store.connect() as db:
                self._apply_tables(db,prepared,value['account'],profile_ids=value.get('profile_ids'))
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
        state={'format':1,'version':VERSION,'account':account_key(self.store),'created':int(time.time()),'tables':{},'preferences':{}}
        budget=0
        with self.store.connect() as db:
            profiles=self._profile_ids(db)
            for table in TABLES:
                if not db.execute('SELECT 1 FROM sqlite_master WHERE name=? AND type=\'table\'',(table,)).fetchone():continue
                columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
                if TABLES[table] is not None:columns=[c for c in columns if c in TABLES[table]]
                where,args=self._where(db,table,columns,state['account'],profiles)
                rows=[]
                for record in db.execute('SELECT '+','.join(columns)+' FROM '+table+where,args):
                    row=dict(record);budget+=len(json.dumps(row,ensure_ascii=False,allow_nan=False).encode())
                    if budget>LIMIT or len(rows)>=100000:raise MaintenanceError('Settings are too large to back up.')
                    rows.append(row)
                state['tables'][table]={'columns':columns,'rows':rows}
        for name in PREFERENCES:
            try:
                preference=self.store.directory/name
                if preference.is_symlink() or preference.stat().st_size>LIMIT:raise MaintenanceError('A settings file is invalid or too large to back up.')
                value=json.loads(preference.read_text())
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
            who=account_key(self.store)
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
                if account_key(self.store)!=who:raise ValueError()
                # All new content and all rollback content are prepared before the journal or database changes.
                with self.store.connect() as db:
                    prepared=self._prepared_tables(db,value['tables'],who,missing_ok=True)
                    self._restore_authorized(db,prepared)
                    if 'household_profiles' in value['tables']:
                        profile_ids=sorted(self._profile_ids(db)|self._profile_ids(db,value['tables']))
                    else:
                        # Original backups contain only default-profile data.
                        # They cannot erase profile namespaces added in 2.0.
                        affected={'default'}
                        for table,_,rows in prepared:
                            if table in PROFILE_TABLES:
                                affected.update(row['account'][len(who)+1:] for row in rows if isinstance(row.get('account'),str) and row['account'].startswith(who+':'))
                        profile_ids=sorted(affected)
                    old_tables={}
                    for table,_,_ in prepared:
                        columns=[r[1] for r in db.execute('PRAGMA table_info('+table+')')]
                        if TABLES[table] is not None:columns=[c for c in columns if c in TABLES[table]]
                        where,args=self._where(db,table,columns,who,profile_ids)
                        rows=[dict(row) for row in db.execute('SELECT '+','.join(columns)+' FROM '+table+where,args)]
                        old_tables[table]={'columns':columns,'rows':rows}
                    self._prepared_tables(db,old_tables,who,profile_ids=profile_ids)
                old_prefs={}
                for name in new_prefs:
                    current=self.store.directory/name
                    if current.is_symlink():raise ValueError()
                    if current.exists():
                        if not current.is_file() or current.stat().st_size>LIMIT:raise ValueError()
                        old_prefs[name]=base64.b64encode(current.read_bytes()).decode('ascii')
                    else:old_prefs[name]=None
                journal={'format':1,'kind':'sofatv-settings-restore','account':who,'created':int(time.time()),
                         'tables':old_tables,'preferences':old_prefs,'profile_ids':profile_ids}
                raw=json.dumps(journal,sort_keys=True,allow_nan=False).encode()
                if len(raw)>JOURNAL_LIMIT:raise ValueError()
                self._atomic_bytes(self.journal,raw)
                try:
                    # A surviving journal always rolls this whole operation back on startup.
                    with self.store.connect() as db:self._apply_tables(db,prepared,who,profile_ids=profile_ids)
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
