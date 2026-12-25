"""Account-scoped TV preferences, channel editing and cross-library discovery."""
import hashlib
import json
import re
import secrets
import time
from .core import atomic_json, clean_text
from .profiles import Profiles, account_key


def account(store):
    return account_key(store)


class Experience:
    def __init__(self, store, profile_id=None):
        self.store=store
        self.profiles=Profiles(store)
        self.profile_id=profile_id
        self.settings=store.directory/'experience.json'
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS channel_options(
                account TEXT,id TEXT,name TEXT,number INTEGER,hidden INTEGER DEFAULT 0,
                position INTEGER,epg_id TEXT,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS group_options(account TEXT,id TEXT,hidden INTEGER DEFAULT 0,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS recent_channels(account TEXT,id TEXT,watched INTEGER,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS media_progress(account TEXT,kind TEXT,id TEXT,position REAL,total REAL,updated INTEGER,PRIMARY KEY(account,kind,id));
                CREATE TABLE IF NOT EXISTS profile_preferences(account TEXT PRIMARY KEY,data TEXT);
                CREATE TABLE IF NOT EXISTS profile_collections(account TEXT,id TEXT,name TEXT,position INTEGER,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS collection_channels(account TEXT,collection TEXT,id TEXT,position INTEGER,PRIMARY KEY(account,collection,id));
                CREATE TABLE IF NOT EXISTS profile_watchlist(account TEXT,kind TEXT,id TEXT,title TEXT,updated INTEGER,PRIMARY KEY(account,kind,id));''')

        if self.settings.is_file():
            who=account(self.store)
            with store.connect() as db:exists=db.execute('SELECT 1 FROM profile_preferences WHERE account=?',(who,)).fetchone()
            if not exists:
                selected=self.profile_id
                try:
                    self.profile_id='default';legacy=self.prefs()
                finally:self.profile_id=selected
                with store.connect() as db:
                    db.execute('INSERT OR IGNORE INTO profile_preferences VALUES(?,?)',(who,json.dumps(legacy)))
                    stamp=max(int(store.meta('household_revision','0') or 0),self.settings.stat().st_mtime_ns)
                    db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('household_revision',str(stamp)))
        from .discovery import Discovery
        Discovery(self.store)

    def _changed(self):
        stamp=time.time_ns()
        with self.store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO meta VALUES(?,?)',(('revision',str(stamp)),('household_revision',str(stamp))))

    def scope(self):return self.profiles.scope(self.profile_id)

    def profile(self):return self.profiles.get(self.profile_id) if self.profile_id else self.profiles.active()

    def prefs(self):
        defaults={'large_text':False,'high_contrast':False,'startup_last':False,'timeshift':False,
                  'timeshift_minutes':30,'timeshift_megabytes':2048,'seek_seconds':30,
                  'retention_days':0,'retention_verified_only':True,'bitrate_mbps':10,
                  'home_rows':['continue','favourites','live','upcoming','watchlist'],
                  'home_shortcuts':['home','live','guide','library','search']}
        try:
            with self.store.connect() as db:
                row=db.execute('SELECT data FROM profile_preferences WHERE account=?',(self.scope(),)).fetchone()
            saved=json.loads(row[0]) if row else json.loads(self.settings.read_text()) if self.profile()['id']=='default' else {}
            if isinstance(saved,dict):
                for key,value in defaults.items():
                    if key in saved and type(saved[key]) is type(value):defaults[key]=saved[key]
        except (ValueError,OSError):pass
        defaults['timeshift_minutes']=max(5,min(180,defaults['timeshift_minutes']))
        defaults['timeshift_megabytes']=max(128,min(32768,defaults['timeshift_megabytes']))
        defaults['retention_days']=max(0,min(3650,defaults['retention_days']))
        defaults['bitrate_mbps']=max(1,min(100,defaults['bitrate_mbps']))
        defaults['seek_seconds']=max(5,min(600,defaults['seek_seconds']))
        for key,allowed in (('home_rows',{'continue','favourites','live','upcoming','watchlist'}),('home_shortcuts',{'home','live','guide','library','search','watchlist','collections','profiles','sports','cloud','companion','vod','series','updates'})):
            defaults[key]=list(dict.fromkeys(x for x in defaults[key] if isinstance(x,str) and x in allowed))
        return defaults

    def set_prefs(self, **values):
        current=self.prefs()
        if set(values)-set(current):raise ValueError('Unknown setting')
        for key,value in values.items():
            if type(value) is not type(current[key]):raise ValueError('Invalid setting value')
            if key in ('home_rows','home_shortcuts'):
                allowed={'continue','favourites','live','upcoming','watchlist'} if key=='home_rows' else {'home','live','guide','library','search','watchlist','collections','profiles','sports','cloud','companion','vod','series','updates'}
                if len(value)>len(allowed) or any(not isinstance(x,str) or x not in allowed for x in value) or len(set(value))!=len(value):raise ValueError('Invalid Home layout')
        current.update(values)
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO profile_preferences VALUES(?,?)',(self.scope(),json.dumps(current)))
        self._changed()
        return self.prefs()

    @staticmethod
    def _escape(query):return '%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'

    def _query(self, category=None, favourite=False, search='', include_hidden=False):
        who=self.scope()
        sql='''SELECT c.id,COALESCE(NULLIF(o.name,''),c.name) AS name,c.category,
               COALESCE(NULLIF(o.epg_id,''),c.epg_id) AS epg_id,COALESCE(o.number,c.num) AS num,
               CASE WHEN f.id IS NULL THEN 0 ELSE 1 END AS favourite,
               COALESCE(o.hidden,0) AS hidden,COALESCE(o.position,o.number,c.num) AS position,COALESCE(a.icon,'') AS icon
               FROM channels c LEFT JOIN channel_options o ON o.id=c.id AND o.account=?
               LEFT JOIN group_options g ON g.id=c.category AND g.account=?
               LEFT JOIN profile_favourites f ON f.id=c.id AND f.account=? AND f.profile=? LEFT JOIN channel_art a ON a.id=c.id'''
        args=[who,who,account(self.store),self.profile()['id']];where,restriction_args=self.profiles.channel_clause(self.profile_id)
        args.extend(restriction_args)
        if not include_hidden:where.extend(('COALESCE(o.hidden,0)=0','COALESCE(g.hidden,0)=0'))
        if category is not None:where.append('c.category=?');args.append(str(category))
        if favourite:where.append('f.id IS NOT NULL')
        if search:where.append("COALESCE(NULLIF(o.name,''),c.name) LIKE ? ESCAPE '\\'");args.append(self._escape(str(search)))
        if where:sql+=' WHERE '+' AND '.join(where)
        return sql,args

    def channels(self, category=None, favourite=False, search='', offset=0, limit=250, include_hidden=False):
        sql,args=self._query(category,favourite,search,include_hidden)
        sql+=' ORDER BY position,name COLLATE NOCASE LIMIT ? OFFSET ?'
        with self.store.connect() as db:rows=[dict(r) for r in db.execute(sql,args+[max(1,min(100000,int(limit))),max(0,int(offset))])]
        from .artwork import Artwork
        art=Artwork(self.store)
        for row in rows:row['icon']=art.local(row.get('icon',''))
        return rows

    def channel(self, ident):
        sql,args=self._query(include_hidden=True)
        with self.store.connect() as db:
            row=db.execute(sql+(' AND ' if ' WHERE ' in sql else ' WHERE ')+'c.id=?',args+[str(ident)]).fetchone()
        if row:
            from .artwork import Artwork
            result=dict(row);result['icon']=Artwork(self.store).local(result.get('icon',''));return result
        return None

    def categories(self):
        sql,args=self._query()
        with self.store.connect() as db:
            rows=db.execute('SELECT x.category AS id,c.name,COUNT(*) AS count FROM ('+sql+') x JOIN categories c ON c.id=x.category GROUP BY x.category ORDER BY c.name COLLATE NOCASE',args).fetchall()
        return [dict(r) for r in rows]

    def set_channel(self, ident, name=None, number=None, hidden=None, position=None, epg_id=None):
        if not self.store.channel(ident):raise ValueError('Channel no longer exists')
        if epg_id is not None and self.profiles.restricted(self.profile()):raise ValueError('Guide mappings can only be changed from an unrestricted profile')
        values={}
        if name is not None:values['name']=clean_text(name,200).strip()
        if epg_id is not None:values['epg_id']=str(epg_id).strip()[:512]
        for key,value in (('number',number),('position',position)):
            if value is not None:
                if isinstance(value,bool) or not 0<=int(value)<=999999:raise ValueError('Use a channel number from 0 to 999999')
                values[key]=int(value)
        if hidden is not None:values['hidden']=int(bool(hidden))
        if not values:return
        who=self.scope()
        with self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO channel_options(account,id) VALUES(?,?)',(who,str(ident)))
            db.execute('UPDATE channel_options SET '+','.join(key+'=?' for key in values)+' WHERE account=? AND id=?',list(values.values())+[who,str(ident)])
        self._changed()

    def set_group(self, ident, hidden):
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO group_options VALUES(?,?,?)',(self.scope(),str(ident),int(bool(hidden))))
        self._changed()

    def remember(self, ident):
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO recent_channels VALUES(?,?,?)',(self.scope(),str(ident),time.time_ns()))
        self.store.set_meta('revision',time.time_ns())

    def recent(self, limit=12):
        sql,args=self._query()
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT x.* FROM ('+sql+') x JOIN recent_channels r ON r.id=x.id AND r.account=? ORDER BY r.watched DESC LIMIT ?',args+[self.scope(),max(1,min(100,int(limit)))])]
        from .artwork import Artwork
        art=Artwork(self.store)
        for row in rows:row['icon']=art.local(row.get('icon',''))
        return rows

    def search(self, query, limit=100):
        from .discovery import Discovery
        return Discovery(self.store).search(self,query,limit)

    def pin_enabled(self):return (self.store.directory/'parental-pin.json').is_file()

    def set_pin(self, pin):
        path=self.store.directory/'parental-pin.json'
        if pin=='':
            if any(self.profiles.restricted(profile) for profile in self.profiles.list()):
                raise ValueError('Remove content restrictions from every profile before removing the household PIN')
            path.unlink(missing_ok=True);return
        if not isinstance(pin,str) or not re.fullmatch(r'[0-9]{4,8}',pin):raise ValueError('Use a PIN with four to eight digits')
        salt=secrets.token_hex(16)
        digest=hashlib.pbkdf2_hmac('sha256',pin.encode(),bytes.fromhex(salt),260000).hex()
        atomic_json(path,{'salt':salt,'hash':digest})

    def check_pin(self, pin):
        if not self.pin_enabled():return True
        now=int(time.time());locked=int(self.store.meta('pin_locked_until','0'))
        if now<locked:return False
        try:
            value=json.loads((self.store.directory/'parental-pin.json').read_text())
            digest=hashlib.pbkdf2_hmac('sha256',str(pin).encode(),bytes.fromhex(value['salt']),260000).hex()
            okay=secrets.compare_digest(digest,value['hash'])
        except (ValueError,OSError,KeyError,TypeError):return False
        failures=0 if okay else int(self.store.meta('pin_failures','0'))+1
        self.store.set_meta('pin_failures',failures)
        if failures>=5:
            self.store.set_meta('pin_locked_until',now+60);self.store.set_meta('pin_failures',0)
        return okay


    @staticmethod
    def progress_stamp(value):
        """Compare legacy second stamps with new sub-second progress ordering."""
        try:value=max(0,int(value or 0))
        except (TypeError,ValueError,OverflowError):return 0
        return value*1000000000 if value<1000000000000 else value

    @staticmethod
    def _progress_kind(kind):
        return 'recording' if str(kind) in ('recording','cloud') else str(kind)

    def media_progress(self, kind, ident):
        kind=self._progress_kind(kind);scope=self.scope();ident=str(ident)
        kinds=('recording','cloud') if kind=='recording' else (kind,)
        with self.store.connect() as db:
            rows=db.execute('SELECT kind,position,total,updated FROM media_progress WHERE account=? AND id=? AND kind IN ('+','.join('?' for _ in kinds)+')',(scope,ident)+kinds).fetchall()
            if rows:
                row=max(rows,key=lambda r:(self.progress_stamp(r['updated']),r['kind']=='recording'))
                return {key:row[key] for key in ('position','total','updated')}
            # Keep legacy default-profile playback readable without making a
            # migration write from a GUI resume query.
            if kind=='recording' and self.profile()['id']=='default':
                tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name IN ('recording_library','recordings')")}
                if len(tables)==2:
                    row=db.execute('SELECT l.position,l.total,l.updated FROM recording_library l JOIN recordings r ON r.id=l.id WHERE l.id=? AND r.account=?',(ident,account(self.store))).fetchone()
                    if row:return dict(row)
        return {'position':0,'total':0,'updated':0}

    @classmethod
    def _next_progress_stamp(cls,db,scope,kind,ident,after=0):
        kind=cls._progress_kind(kind);ident=str(ident)
        kinds=('recording','cloud') if kind=='recording' else (kind,)
        previous=db.execute('SELECT updated FROM media_progress WHERE account=? AND id=? AND kind IN ('+','.join('?' for _ in kinds)+')',(scope,ident)+kinds).fetchall()
        return max([time.time_ns(),int(after)+1]+[cls.progress_stamp(row['updated'])+1 for row in previous])

    @classmethod
    def _write_media_progress(cls,db,scope,kind,ident,position,total,after=0):
        kind=cls._progress_kind(kind);ident=str(ident)
        stamp=cls._next_progress_stamp(db,scope,kind,ident,after)
        if kind=='recording':db.execute("DELETE FROM media_progress WHERE account=? AND kind='cloud' AND id=?",(scope,ident))
        db.execute('INSERT OR REPLACE INTO media_progress VALUES(?,?,?,?,?,?)',(scope,kind,ident,position,total,stamp))
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('revision',str(stamp)))
        return stamp

    def set_media_progress(self, kind, ident, position, total):
        import math
        position,total=float(position),float(total)
        if not all(math.isfinite(x) and x>=0 for x in (position,total)):raise ValueError('Invalid playback position')
        if total:position=min(position,total)
        scope=self.scope()
        with self.store.connect() as db:
            self._write_media_progress(db,scope,kind,ident,position,total)

    def toggle_favourite(self, ident):
        self.assert_playable('channel',ident)
        return self.profiles.toggle_favourite(ident,self.profile()['id'])

    def collections(self):
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT id,name,position FROM profile_collections WHERE account=? ORDER BY position,name COLLATE NOCASE',(self.scope(),))]
        for row in rows:row['count']=len(self.collection_channels(row['id']))
        return rows

    def set_collection(self, name, channel_ids, ident=None):
        name=clean_text(name,80).strip()
        if not name or not isinstance(channel_ids,list) or len(channel_ids)>2000:raise ValueError('Enter a collection name and up to 2000 channels')
        ids=list(dict.fromkeys(str(x) for x in channel_ids))
        if any(not self.channel(x) for x in ids):raise ValueError('Choose available channels')
        ident=str(ident or secrets.token_hex(8))
        if not re.fullmatch('[a-zA-Z0-9_-]{1,64}',ident):raise ValueError('Invalid collection')
        scope=self.scope()
        with self.store.connect() as db:
            existing=db.execute('SELECT position FROM profile_collections WHERE account=? AND id=?',(scope,ident)).fetchone()
            if not existing and db.execute('SELECT COUNT(*) FROM profile_collections WHERE account=?',(scope,)).fetchone()[0]>=100:raise ValueError('A profile can have up to 100 collections')
            db.execute('INSERT OR REPLACE INTO profile_collections VALUES(?,?,?,?)',(scope,ident,name,existing[0] if existing else int(time.time())))
            db.execute('DELETE FROM collection_channels WHERE account=? AND collection=?',(scope,ident))
            db.executemany('INSERT INTO collection_channels VALUES(?,?,?,?)',[(scope,ident,x,n) for n,x in enumerate(ids)])
        self._changed()
        return ident

    def delete_collection(self, ident):
        with self.store.connect() as db:
            db.execute('DELETE FROM profile_collections WHERE account=? AND id=?',(self.scope(),str(ident)))
            db.execute('DELETE FROM collection_channels WHERE account=? AND collection=?',(self.scope(),str(ident)))
        self._changed()

    def collection_channels(self, ident, offset=0, limit=500):
        sql,args=self._query()
        with self.store.connect() as db:
            return [dict(r) for r in db.execute('SELECT x.* FROM ('+sql+') x JOIN collection_channels cc ON cc.id=x.id AND cc.account=? AND cc.collection=? ORDER BY cc.position LIMIT ? OFFSET ?',args+[self.scope(),str(ident),max(1,min(2000,int(limit))),max(0,int(offset))])]

    def allow_play(self, kind, ident):
        """Apply the same restrictions to direct IDs and queried media.

        A restricted category/channel profile fails closed when cloud/provider
        metadata cannot establish which channel/category an item belongs to.
        """
        kind={'live':'channel','local':'recording','vod':'provider','series':'provider','episode':'provider'}.get(kind,kind)
        ident=str(ident);rule=self.profile()['restrictions']
        if kind=='channel':return self.channel(ident) is not None
        if kind not in ('recording','cloud','provider'):return False
        with self.store.connect() as db:
            label=db.execute('SELECT rating,adult FROM content_labels WHERE account=? AND kind=? AND id=?',(account(self.store),kind,ident)).fetchone()
            if label:
                if label['rating'] is not None and label['rating']>rule['max_rating']:return False
                if label['adult'] and rule['max_rating']<18:return False
            rated=bool(label and label['rating'] is not None)
            if kind!='provider' and rule['block_unrated'] and not rated:return False
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if kind=='recording':
                if 'recordings' not in tables:return False
                item=db.execute('SELECT channel_id FROM recordings WHERE id=? AND account=?',(ident,account(self.store))).fetchone()
                if not item:return False
                return self.channel(item['channel_id']) is not None
            if kind=='cloud':
                if 'cloud_library_summary' not in tables:return False
                cloud_account=self._cloud_account()
                if not cloud_account:return False
                row=db.execute('SELECT data FROM cloud_library_summary WHERE recording=? AND account=?',(ident,cloud_account)).fetchone()
                if not row:return False
                try:item=json.loads(row[0])
                except (ValueError,TypeError):return False
            else:
                if 'provider_items' not in tables:return False
                parts=ident.split(':',1)
                if len(parts)!=2 or parts[0] not in ('vod','series','episode'):return False
                row=db.execute('SELECT * FROM provider_items WHERE kind=? AND id=? AND account=?',(parts[0],parts[1],account(self.store))).fetchone()
                if not row:return False
                item=dict(row)
                if parts[0]=='episode' and item.get('series_id'):
                    series_id=str(item['series_id'])
                    parent_label=db.execute("SELECT rating,adult FROM content_labels WHERE account=? AND kind='provider' AND id=?",(account(self.store),'series:'+series_id)).fetchone()
                    if parent_label:
                        if parent_label['rating'] is not None and parent_label['rating']>rule['max_rating']:return False
                        if parent_label['adult'] and rule['max_rating']<18:return False
                        rated=rated or parent_label['rating'] is not None
                    parent=db.execute("SELECT category FROM provider_items WHERE account=? AND kind='series' AND id=?",(account(self.store),series_id)).fetchone()
                    if parent:
                        if str(parent['category']) in rule['blocked_categories']:return False
                        if rule['allowed_categories'] and str(parent['category']) not in rule['allowed_categories']:return False
                if rule['block_unrated'] and not rated:return False
        channel=str(item.get('channel_id',''))
        if channel:return self.channel(channel) is not None
        category=str(item.get('category_id',item.get('category','')))
        if category in rule['blocked_categories']:return False
        if rule['allowed_categories'] and category not in rule['allowed_categories']:return False
        if rule['blocked_channels'] or rule['blocked_categories']:
            if not category:return False
        return True

    def assert_playable(self, kind, ident):
        if not self.allow_play(kind,ident):raise ValueError('This item is unavailable for this profile. Ask the household administrator.')
        return True

    def _cloud_account(self):
        try:
            value=json.loads((self.store.directory/'pcloud.json').read_text())
            if value.get('host') not in ('api.pcloud.com','eapi.pcloud.com') or int(value.get('userid',0))<=0:return None
            return value['host']+':'+str(int(value['userid']))
        except (ValueError,TypeError,OSError):return None

    def set_watchlist(self, kind, ident, title='', enabled=True):
        kind=str(kind);ident=str(ident)
        if kind not in ('channel','recording','cloud','provider','vod','series','episode') or not ident or len(ident)>128:raise ValueError('Invalid watchlist item')
        scope=self.scope()
        if enabled:self.assert_playable(kind,ident)
        with self.store.connect() as db:
            if enabled:
                if db.execute('SELECT COUNT(*) FROM profile_watchlist WHERE account=?',(scope,)).fetchone()[0]>=2000 and not db.execute('SELECT 1 FROM profile_watchlist WHERE account=? AND kind=? AND id=?',(scope,kind,ident)).fetchone():raise ValueError('The watchlist is full')
                db.execute('INSERT OR REPLACE INTO profile_watchlist VALUES(?,?,?,?,?)',(scope,kind,ident,clean_text(title,240),int(time.time())))
            else:db.execute('DELETE FROM profile_watchlist WHERE account=? AND kind=? AND id=?',(scope,kind,ident))
        self._changed()
        return bool(enabled)

    def watchlist(self, limit=100, offset=0, search=''):
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute("SELECT kind,id,title,updated FROM profile_watchlist WHERE account=? AND title LIKE ? ESCAPE '\\' ORDER BY updated DESC LIMIT ? OFFSET ?",(self.scope(),self._escape(str(search)[:200]),max(1,min(500,int(limit))),max(0,int(offset))))]
        return [r for r in rows if self.allow_play(r['kind'],r['id'])]
