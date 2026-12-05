"""Account-scoped TV preferences, channel editing and cross-library discovery."""
import hashlib
import json
import re
import secrets
import time
from .core import atomic_json, clean_text


def account(store):
    config=store.config()
    if not config:return ''
    return hashlib.sha256(json.dumps([config[k] for k in ('server','username','password')],ensure_ascii=False).encode()).hexdigest()


class Experience:
    def __init__(self, store):
        self.store=store
        self.settings=store.directory/'experience.json'
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS channel_options(
                account TEXT,id TEXT,name TEXT,number INTEGER,hidden INTEGER DEFAULT 0,
                position INTEGER,epg_id TEXT,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS group_options(account TEXT,id TEXT,hidden INTEGER DEFAULT 0,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS recent_channels(account TEXT,id TEXT,watched INTEGER,PRIMARY KEY(account,id));
                CREATE TABLE IF NOT EXISTS media_progress(account TEXT,kind TEXT,id TEXT,position REAL,total REAL,updated INTEGER,PRIMARY KEY(account,kind,id));''')

    def prefs(self):
        defaults={'large_text':False,'high_contrast':False,'startup_last':False,'timeshift':False,
                  'timeshift_minutes':30,'timeshift_megabytes':2048,'seek_seconds':30,
                  'retention_days':0,'retention_verified_only':True,'bitrate_mbps':10}
        try:
            saved=json.loads(self.settings.read_text())
            if isinstance(saved,dict):
                for key,value in defaults.items():
                    if key in saved and type(saved[key]) is type(value):defaults[key]=saved[key]
        except (ValueError,OSError):pass
        defaults['timeshift_minutes']=max(5,min(180,defaults['timeshift_minutes']))
        defaults['timeshift_megabytes']=max(128,min(32768,defaults['timeshift_megabytes']))
        defaults['retention_days']=max(0,min(3650,defaults['retention_days']))
        defaults['bitrate_mbps']=max(1,min(100,defaults['bitrate_mbps']))
        return defaults

    def set_prefs(self, **values):
        current=self.prefs()
        if set(values)-set(current):raise ValueError('Unknown setting')
        for key,value in values.items():
            if type(value) is not type(current[key]):raise ValueError('Invalid setting value')
        current.update(values);atomic_json(self.settings,current)
        return self.prefs()

    @staticmethod
    def _escape(query):return '%'+query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'

    def _query(self, category=None, favourite=False, search='', include_hidden=False):
        who=account(self.store)
        sql='''SELECT c.id,COALESCE(NULLIF(o.name,''),c.name) AS name,c.category,
               COALESCE(NULLIF(o.epg_id,''),c.epg_id) AS epg_id,COALESCE(o.number,c.num) AS num,
               CASE WHEN f.id IS NULL THEN 0 ELSE 1 END AS favourite,
               COALESCE(o.hidden,0) AS hidden,COALESCE(o.position,o.number,c.num) AS position,COALESCE(a.icon,'') AS icon
               FROM channels c LEFT JOIN channel_options o ON o.id=c.id AND o.account=?
               LEFT JOIN group_options g ON g.id=c.category AND g.account=?
               LEFT JOIN favourites f ON f.id=c.id LEFT JOIN channel_art a ON a.id=c.id'''
        args=[who,who];where=[]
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
            row=db.execute(sql+' WHERE c.id=?',args+[str(ident)]).fetchone()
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
        values={}
        if name is not None:values['name']=clean_text(name,200).strip()
        if epg_id is not None:values['epg_id']=str(epg_id).strip()[:512]
        for key,value in (('number',number),('position',position)):
            if value is not None:
                if isinstance(value,bool) or not 0<=int(value)<=999999:raise ValueError('Use a channel number from 0 to 999999')
                values[key]=int(value)
        if hidden is not None:values['hidden']=int(bool(hidden))
        if not values:return
        who=account(self.store)
        with self.store.connect() as db:
            db.execute('INSERT OR IGNORE INTO channel_options(account,id) VALUES(?,?)',(who,str(ident)))
            db.execute('UPDATE channel_options SET '+','.join(key+'=?' for key in values)+' WHERE account=? AND id=?',list(values.values())+[who,str(ident)])
        self.store.set_meta('revision',time.time_ns())

    def set_group(self, ident, hidden):
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO group_options VALUES(?,?,?)',(account(self.store),str(ident),int(bool(hidden))))
        self.store.set_meta('revision',time.time_ns())

    def remember(self, ident):
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO recent_channels VALUES(?,?,?)',(account(self.store),str(ident),time.time_ns()))

    def recent(self, limit=12):
        sql,args=self._query()
        with self.store.connect() as db:
            rows=[dict(r) for r in db.execute('SELECT x.* FROM ('+sql+') x JOIN recent_channels r ON r.id=x.id AND r.account=? ORDER BY r.watched DESC LIMIT ?',args+[account(self.store),max(1,min(100,int(limit)))])]
        from .artwork import Artwork
        art=Artwork(self.store)
        for row in rows:row['icon']=art.local(row.get('icon',''))
        return rows

    def search(self, query, limit=100):
        query=str(query).strip()[:200];result={'channels':[],'programmes':[],'recordings':[]}
        if not query:return result
        result['channels']=self.channels(search=query,limit=limit)
        sql,args=self._query()
        # Keep channel mapping before the programme lookup. Reordering this join
        # can scan the entire guide per channel because epg_id includes overrides.
        with self.store.connect() as db:
            result['programmes']=[dict(r) for r in db.execute('''SELECT p.*,x.id AS channel_id,x.name AS channel_name FROM ('''+sql+''') x CROSS JOIN programmes p WHERE p.channel=x.epg_id AND p.stop>? AND (p.title LIKE ? ESCAPE '\\' OR p.description LIKE ? ESCAPE '\\') ORDER BY p.start LIMIT ?''',args+[int(time.time()),self._escape(query),self._escape(query),int(limit)])]
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='recordings'").fetchone():
                result['recordings']=[dict(r) for r in db.execute("SELECT * FROM recordings WHERE account=? AND title LIKE ? ESCAPE '\\' ORDER BY event_start DESC LIMIT ?",(account(self.store),self._escape(query),int(limit)))]
        return result

    def pin_enabled(self):return (self.store.directory/'parental-pin.json').is_file()

    def set_pin(self, pin):
        path=self.store.directory/'parental-pin.json'
        if pin=='':path.unlink(missing_ok=True);return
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


    def media_progress(self, kind, ident):
        with self.store.connect() as db:
            row=db.execute('SELECT position,total,updated FROM media_progress WHERE account=? AND kind=? AND id=?',(account(self.store),str(kind),str(ident))).fetchone()
        return dict(row) if row else {'position':0,'total':0,'updated':0}

    def set_media_progress(self, kind, ident, position, total):
        import math
        position,total=float(position),float(total)
        if not all(math.isfinite(x) and x>=0 for x in (position,total)):raise ValueError('Invalid playback position')
        if total:position=min(position,total)
        with self.store.connect() as db:db.execute('INSERT OR REPLACE INTO media_progress VALUES(?,?,?,?,?,?)',(account(self.store),str(kind),str(ident),position,total,int(time.time())))
