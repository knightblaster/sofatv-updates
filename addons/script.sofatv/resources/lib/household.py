"""Explicitly paired two-box LAN state and coordinator reservations.

Only a strict settings projection crosses the LAN. Each box independently links
its provider and pCloud accounts; tokens, stream URLs and recording paths are
never serialized. Coordinator claims fail closed when that box is unreachable.
"""
import hashlib
import http.client
import ipaddress
import json
import math
import re
import secrets
import time
from urllib.parse import urlsplit
from .profiles import Profiles, account_key, restrictions

MAX_SYNC = 1024 * 1024


def lan_address(value):
    parsed=urlsplit(str(value))
    try:address=ipaddress.ip_address(parsed.hostname or '')
    except ValueError:raise ValueError('Use a literal address on your home network') from None
    private=any(address in ipaddress.ip_network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','127.0.0.0/8')) if address.version==4 else False
    if parsed.scheme!='http' or not private or address.is_unspecified or address.is_multicast or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/'):
        raise ValueError('Use the TV address on your home network')
    port=parsed.port or 8765
    if not 1<=port<=65535:raise ValueError('Invalid TV port')
    return 'http://'+str(address)+':'+str(port)


class Household:
    def __init__(self,store,clock=time.time):
        self.store=store;self.clock=clock;self.profiles=Profiles(store)
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS household_identity(id INTEGER PRIMARY KEY CHECK(id=1),device TEXT);
                CREATE TABLE IF NOT EXISTS household_peers(device TEXT PRIMARY KEY,address TEXT,token TEXT,updated INTEGER);
                CREATE TABLE IF NOT EXISTS household_sync(device TEXT PRIMARY KEY,revision INTEGER);
                CREATE TABLE IF NOT EXISTS household_claims(kind TEXT,key TEXT PRIMARY KEY,owner TEXT,expires INTEGER,data TEXT);
                CREATE INDEX IF NOT EXISTS household_claim_expiry ON household_claims(expires);
                CREATE TABLE IF NOT EXISTS household_schedule(device TEXT,id TEXT,title TEXT,channel_id TEXT,
                event_start INTEGER,event_stop INTEGER,state TEXT,content_key TEXT,updated INTEGER,PRIMARY KEY(device,id));''')
            db.execute('INSERT OR IGNORE INTO household_identity VALUES(1,?)',(secrets.token_hex(16),))
            self.device_id=db.execute('SELECT device FROM household_identity WHERE id=1').fetchone()[0]
            db.execute("INSERT OR IGNORE INTO meta VALUES('household_revision','0')")

    def peers(self):
        with self.store.connect() as db:return [dict(r) for r in db.execute('SELECT device,address,updated FROM household_peers ORDER BY device')]

    def devices(self):return [{'device':self.device_id,'local':True}]+[dict(p,local=False) for p in self.peers()]

    def recordings(self,limit=100,offset=0):
        """Safe shared catalogue with an explicit host, never remote file paths."""
        limit=max(1,min(500,int(limit)));offset=max(0,int(offset))
        with self.store.connect() as db:
            local=[]
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='recordings'").fetchone():
                local=[dict(r,host=self.device_id,local=True) for r in db.execute('SELECT id,title,channel_id,event_start,event_stop,state,content_key FROM recordings ORDER BY event_start DESC LIMIT ?',(limit+offset,))]
            remote=[dict(dict(r),host=r['device'],local=False) for r in db.execute('SELECT * FROM household_schedule ORDER BY event_start DESC LIMIT ?',(limit+offset,))]
        return sorted(local+remote,key=lambda r:r['event_start'],reverse=True)[offset:offset+limit]

    def recording_conflict(self,channel_id,start,stop,content_key=''):
        with self.store.connect() as db:
            return db.execute("SELECT device,id FROM household_schedule WHERE state IN ('scheduled','recording','interrupted','cancelling') AND ((channel_id=? AND event_start=? AND event_stop=?) OR (?<>'' AND content_key=?)) LIMIT 1",(str(channel_id),int(start),int(stop),str(content_key),str(content_key))).fetchone() is not None

    def status(self):
        peers=self.peers();coordinator=min([self.device_id]+[p['device'] for p in peers])
        return {'device':self.device_id,'peers':peers,'paired':bool(peers),'coordinator':coordinator,
                'is_coordinator':coordinator==self.device_id,'sync_status':self.store.meta('household_sync_status','Not paired'),
                'credential_sync':False,'provider_limit':self.provider_limit()}

    def system_update_busy(self,within=600):
        """Read cached coordinator obligations without contacting another TV."""
        now=int(self.clock());within=max(0,min(86400,int(within)))
        with self.store.connect() as db:
            if db.execute('SELECT 1 FROM household_peers WHERE device<? LIMIT 1',(self.device_id,)).fetchone():return False
            if db.execute("SELECT 1 FROM household_claims WHERE owner<>? AND expires>? AND kind IN ('provider','recording') LIMIT 1",(self.device_id,now)).fetchone():return True
            return db.execute("SELECT 1 FROM household_schedule WHERE device<>? AND state IN ('scheduled','recording','interrupted','cancelling') AND event_stop>? AND event_start<=? LIMIT 1",(self.device_id,now,now+within)).fetchone() is not None

    def provider_limit(self):
        """The coordinator's recording allowance is the household ceiling."""
        try:
            path=self.store.directory/'recording-options.json'
            if path.stat().st_size>8192:return 1
            value=json.loads(path.read_text()).get('connections',1)
            return max(1,min(4,int(value)))
        except (OSError,ValueError,TypeError,AttributeError):return 1

    def add_peer(self,device,address,token):
        address=lan_address(address)
        if not isinstance(device,str) or len(device)!=32 or any(c not in '0123456789abcdef' for c in device) or device==self.device_id:raise ValueError('Invalid household device')
        if not isinstance(token,str) or not 32<=len(token)<=128 or any(ord(c)<33 or ord(c)>126 for c in token):raise ValueError('Invalid household connection')
        with self.store.connect() as db:
            if db.execute('SELECT COUNT(*) FROM household_peers WHERE device<>?',(device,)).fetchone()[0]>=1:raise ValueError('This release supports two paired TV boxes')
            db.execute('INSERT OR REPLACE INTO household_peers VALUES(?,?,?,?)',(device,address,token,int(self.clock())))
        return self.status()

    def remove_peer(self,device):
        with self.store.connect() as db:
            db.execute('DELETE FROM household_peers WHERE device=?',(str(device),))
            db.execute('DELETE FROM household_sync WHERE device=?',(str(device),))
            db.execute('DELETE FROM household_schedule WHERE device=?',(str(device),))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='companion_sessions'").fetchone():db.execute("DELETE FROM companion_sessions WHERE kind='box' AND device=?",(str(device),))
        return self.status()

    def _request(self,address,path,payload=None,token=None):
        address=lan_address(address);parsed=urlsplit(address)
        connection=http.client.HTTPConnection(parsed.hostname,parsed.port,timeout=2)
        try:
            headers={'Content-Type':'application/json','Origin':address}
            if token:headers['Authorization']='Bearer '+token
            raw=json.dumps(payload).encode() if payload is not None else None
            if raw is not None and len(raw)>MAX_SYNC:raise ValueError('Household update is too large')
            connection.request('POST' if raw is not None else 'GET',path,raw,headers)
            response=connection.getresponse();data=response.read(MAX_SYNC+1)
            if response.status!=200 or len(data)>MAX_SYNC:raise ValueError('The other television did not accept the request')
            return json.loads(data)
        except (OSError,ValueError,TypeError):raise ValueError('The other television is unavailable. Keep both boxes on the same home network.') from None
        finally:connection.close()

    def pair(self,address,code,local_address):
        address=lan_address(address);local_address=lan_address(local_address)
        if not isinstance(code,str) or len(code)!=6 or not code.isdigit():raise ValueError('Enter the six-digit code from the other television')
        from .companion import Sessions
        if Profiles.restricted(self.profiles.active()):raise ValueError('Select the household administrator profile first')
        sessions=Sessions(self.store);token,_=sessions.issue(self.profiles.active()['id'],'box')
        try:
            response=self._request(address,'/api/companion/pair',{'code':code,'kind':'box','device':self.device_id,'address':local_address,'token':token})
            self.add_peer(response['device'],address,response['token'])
            sessions.bind_device(token,response['device'])
        except Exception:
            sessions.revoke(token);raise
        self.store.set_meta('household_sync_status','Paired; ready to sync')
        return self.status()

    def _peer(self,device):
        with self.store.connect() as db:
            row=db.execute('SELECT * FROM household_peers WHERE device=?',(device,)).fetchone()
        if not row:raise ValueError('Household device is not paired')
        return dict(row)

    def export_state(self):
        from .experience import Experience
        who=account_key(self.store)
        output={'schema':1,'device':self.device_id,'revision':int(self.store.meta('household_revision','0') or 0),'profiles':[],'schedules':[],'labels':[]}
        with self.store.connect() as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            output['labels']=[dict(r) for r in db.execute('SELECT kind,id,rating,adult FROM content_labels WHERE account=? LIMIT 2000',(who,))]
            if 'recordings' in tables:
                output['schedules']=[dict(r) for r in db.execute('SELECT id,title,channel_id,event_start,event_stop,state,content_key FROM recordings ORDER BY event_start DESC LIMIT 2000')]
            for profile in self.profiles.list():
                scope=who if profile['id']=='default' else who+':'+profile['id']
                item={'id':profile['id'],'name':profile['name'],'restrictions':profile['restrictions'],'created':profile['created'],'updated':profile['updated'],'tables':{}}
                for table,columns in self._tables().items():
                    if table not in tables:continue
                    if table=='profile_favourites':rows=db.execute('SELECT id FROM profile_favourites WHERE account=? AND profile=? LIMIT 2001',(who,profile['id'])).fetchall()
                    else:
                        ordering=' ORDER BY '+('watched' if table=='recent_channels' else 'updated')+' DESC' if table in ('media_progress','recording_profile_state','recent_channels') else ''
                        rows=db.execute('SELECT '+','.join(columns)+' FROM '+table+' WHERE account=?'+ordering+' LIMIT 2001',(scope,)).fetchall()
                    if len(rows)>2000 and table not in ('media_progress','recording_profile_state','recent_channels'):raise ValueError('Household settings exceed the 2000-entry sync limit; local settings were kept')
                    item['tables'][table]=[dict(r) for r in rows[:2000]]
                output['profiles'].append(item)
        if len(json.dumps(output).encode())>MAX_SYNC:raise ValueError('Household settings exceed the sync limit')
        return output

    @staticmethod
    def _tables():
        return {'profile_favourites':['id'],'channel_options':['id','name','number','hidden','position','epg_id'],
                'group_options':['id','hidden'],'recent_channels':['id','watched'],
                'media_progress':['kind','id','position','total','updated'],
                'recording_profile_state':['id','part','watched','updated'],
                'profile_preferences':['data'],'profile_collections':['id','name','position'],
                'collection_channels':['collection','id','position'],
                'profile_watchlist':['kind','id','title','updated']}

    def import_state(self,value,authenticated_device=None):
        if not isinstance(value,dict) or value.get('schema')!=1 or len(json.dumps(value).encode())>MAX_SYNC:raise ValueError('Invalid household update')
        device=value.get('device','')
        if device==self.device_id:return {'ok':True,'changed':False}
        if authenticated_device is not None and device!=authenticated_device:raise ValueError('Household device mismatch')
        self._peer(device)
        revision=value.get('revision')
        if type(revision) is not int or revision<0 or revision>2**63-1:raise ValueError('Invalid household revision')
        profiles=value.get('profiles')
        if not isinstance(profiles,list) or len(profiles)>12:raise ValueError('Invalid household profiles')
        schedules=value.get('schedules',[])
        schedule_columns={'id','title','channel_id','event_start','event_stop','state','content_key'}
        if not isinstance(schedules,list) or len(schedules)>2000:raise ValueError('Invalid household recording catalogue')
        for row in schedules:
            if not isinstance(row,dict) or set(row)!=schedule_columns or any(not isinstance(row[k],str) or len(row[k])>512 for k in ('id','title','channel_id','state','content_key')) or type(row['event_start']) is not int or type(row['event_stop']) is not int or not 0<=row['event_start']<row['event_stop']<2**63:raise ValueError('Invalid household recording catalogue')
        cleaned=[]
        from .experience import Experience
        preference_types=Experience(self.store).prefs()
        labels=value.get('labels',[])
        if not isinstance(labels,list) or len(labels)>2000:raise ValueError('Invalid content classifications')
        for label in labels:
            if not isinstance(label,dict) or set(label)!={'kind','id','rating','adult'} or label['kind'] not in ('channel','recording','cloud','provider') or not isinstance(label['id'],str) or len(label['id'])>128 or (label['rating'] is not None and (type(label['rating']) is not int or not 0<=label['rating']<=21)) or label['adult'] not in (0,1):raise ValueError('Invalid content classifications')
        incoming=set()
        for item in profiles:
            if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not re.fullmatch('[a-zA-Z0-9_-]{1,64}',item['id']) or item['id'] in incoming or not isinstance(item.get('name'),str) or not 1<=len(item['name'])<=60 or any(type(item.get(k)) is not int or not 0<=item[k]<=2**63-1 for k in ('created','updated')):raise ValueError('Invalid household profile')
            incoming.add(item['id'])
            rule=restrictions(item.get('restrictions'));self.profiles._require_pin_for(rule);tables=item.get('tables',{})
            if not isinstance(tables,dict) or set(tables)-set(self._tables()):raise ValueError('Invalid household settings')
            for table,rows in tables.items():
                columns=self._tables()[table]
                if not isinstance(rows,list) or len(rows)>2000:raise ValueError('Invalid household settings')
                for row in rows:
                    if not isinstance(row,dict) or set(row)!=set(columns) or any(isinstance(v,(dict,list)) or (isinstance(v,str) and len(v)>16384) for v in row.values()):raise ValueError('Invalid household setting')
                    if table in ('media_progress','recording_profile_state','recent_channels'):
                        if not isinstance(row['id'],str) or len(row['id'])>128:raise ValueError('Invalid progress item')
                        stamp=row['watched'] if table=='recent_channels' else row['updated']
                        if type(stamp) is not int or not 0<=stamp<=2**63-1:raise ValueError('Invalid progress timestamp')
                        if table=='media_progress' and (not isinstance(row['kind'],str) or len(row['kind'])>32 or any(type(row[k]) not in (float,int) or not math.isfinite(row[k]) or not 0<=row[k]<=10**9 for k in ('position','total'))):raise ValueError('Invalid playback progress')
                        if table=='recording_profile_state' and (type(row['part']) is not int or not 0<=row['part']<=20000 or row['watched'] not in (0,1)):raise ValueError('Invalid recording state')
                    if table=='profile_preferences':
                        prefs=json.loads(row['data'])
                        if not isinstance(prefs,dict) or set(prefs)-set(preference_types) or any(type(v) is not type(preference_types[k]) for k,v in prefs.items()):raise ValueError('Invalid household preferences')
                        for key,allowed in (('home_rows',{'continue','favourites','live','upcoming','watchlist'}),('home_shortcuts',{'home','live','guide','library','search','watchlist','collections','profiles','sports','cloud','companion','vod','series','updates'})):
                            items=prefs.get(key,[])
                            if any(not isinstance(v,str) or v not in allowed for v in items) or len(set(items))!=len(items):raise ValueError('Invalid household Home layout')
            cleaned.append((item,rule,tables))
        who=account_key(self.store)
        with self.store.connect() as db:
            existing={r[0] for r in db.execute('SELECT id FROM household_profiles')}
            if len(existing|incoming)>12:raise ValueError('A household can have up to twelve profiles')
            db.execute('DELETE FROM household_schedule WHERE device=?',(device,))
            db.executemany('INSERT INTO household_schedule VALUES(?,?,?,?,?,?,?,?,?)',[(device,r['id'],r['title'],r['channel_id'],r['event_start'],r['event_stop'],r['state'],r['content_key'],int(self.clock())) for r in schedules])
            # Progress is merged per item even when the settings snapshot is
            # older. Watching on one box must not overwrite edits on the other.
            for item,rule,tables in cleaned:
                scope=who if item['id']=='default' else who+':'+item['id']
                for table in ('media_progress','recording_profile_state','recent_channels'):
                    if table not in tables or not db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(table,)).fetchone():continue
                    columns=self._tables()[table];keys='account,kind,id' if table=='media_progress' else 'account,id';stamp='watched' if table=='recent_channels' else 'updated'
                    query='INSERT INTO '+table+'(account,'+','.join(columns)+') VALUES('+','.join('?' for _ in range(len(columns)+1))+') ON CONFLICT('+keys+') DO UPDATE SET '+','.join(c+'=excluded.'+c for c in columns)+' WHERE excluded.'+stamp+'>='+table+'.'+stamp
                    db.executemany(query,[(scope,)+tuple(row[c] for c in columns) for row in tables[table]])
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('revision',str(time.time_ns())))
            old=db.execute('SELECT revision FROM household_sync WHERE device=?',(device,)).fetchone()
            if old and old[0]>=revision:return {'ok':True,'changed':False}
            local_revision=int(self.store.meta('household_revision','0') or 0)
            # Stable revision ordering prevents replay and sync ping-pong. A
            # newer local edit is retained; the next push carries it to the peer.
            if revision<local_revision:return {'ok':True,'changed':False,'newer_local':True}
            if 'labels' in value:
                db.execute('DELETE FROM content_labels WHERE account=?',(who,))
                db.executemany('INSERT INTO content_labels VALUES(?,?,?,?,?)',[(who,r['kind'],r['id'],r['rating'],r['adult']) for r in labels])
            for item,rule,tables in cleaned:
                scope=who if item['id']=='default' else who+':'+item['id']
                db.execute('INSERT OR REPLACE INTO household_profiles VALUES(?,?,?,?,?)',(item['id'],item['name'],json.dumps(rule),int(item.get('created',0)),int(item.get('updated',0))))
                for table,rows in tables.items():
                    if table in ('media_progress','recording_profile_state','recent_channels'):continue
                    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                    if not exists:continue
                    columns=self._tables()[table]
                    if table=='profile_favourites':
                        db.execute('DELETE FROM profile_favourites WHERE account=? AND profile=?',(who,item['id']))
                        db.executemany('INSERT OR REPLACE INTO profile_favourites VALUES(?,?,?)',[(who,item['id'],r['id']) for r in rows])
                        if item['id']=='default':
                            db.execute('DELETE FROM favourites');db.executemany('INSERT INTO favourites VALUES(?)',[(r['id'],) for r in rows])
                    else:
                        db.execute('DELETE FROM '+table+' WHERE account=?',(scope,))
                        db.executemany('INSERT OR REPLACE INTO '+table+'(account,'+','.join(columns)+') VALUES('+','.join('?' for _ in range(len(columns)+1))+')',[(scope,)+tuple(r[c] for c in columns) for r in rows])
            db.execute('INSERT OR REPLACE INTO household_sync VALUES(?,?)',(device,revision))
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('revision',str(revision)))
            db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',('household_revision',str(revision)))
        return {'ok':True,'changed':True}

    def sync(self,device=None):
        peers=[self._peer(device)] if device else [self._peer(p['device']) for p in self.peers()]
        for peer in peers:
            remote=self._request(peer['address'],'/api/companion/household/state',token=peer['token'])
            self.import_state(remote,peer['device'])
            self._request(peer['address'],'/api/companion/household/state',self.export_state(),peer['token'])
        self.store.set_meta('household_sync_status','Synced' if peers else 'Not paired')
        return self.status()

    def claim(self,kind,key,owner=None,seconds=60,data=None,capacity=1):
        if kind not in ('provider','recording') or not isinstance(key,str) or not 1<=len(key)<=256:raise ValueError('Invalid household reservation')
        owner=str(owner or self.device_id);seconds=max(5,min(300,int(seconds)));capacity=min(max(1,min(4,int(capacity))),self.provider_limit())
        if len(owner)>64 or not owner:raise ValueError('Invalid reservation owner')
        data=data or {}
        if not isinstance(data,dict) or set(data)-{'channel_id','start','stop','title'} or len(json.dumps(data))>2048:raise ValueError('Invalid reservation metadata')
        now=int(self.clock());expires=now+seconds;reservation=kind+':'+key
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE');db.execute('DELETE FROM household_claims WHERE expires<=?',(now,))
            existing=db.execute('SELECT * FROM household_claims WHERE key=?',(reservation,)).fetchone()
            if existing and existing['owner']!=owner:return {'ok':False,'reason':'Already reserved by the other television','owner':existing['owner']}
            maintenance=db.execute("SELECT value FROM meta WHERE key='system_maintenance'").fetchone()
            if owner!=self.device_id and not existing and maintenance and maintenance['value']:
                return {'ok':False,'reason':'The household coordinator is preparing a system update. Try again after maintenance.'}
            if kind=='provider' and not existing and db.execute("SELECT COUNT(*) FROM household_claims WHERE kind='provider'").fetchone()[0]>=capacity:return {'ok':False,'reason':'Household provider connection limit reached'}
            db.execute('INSERT OR REPLACE INTO household_claims VALUES(?,?,?,?,?)',(kind,reservation,owner,expires,json.dumps(data)))
        return {'ok':True,'key':key,'owner':owner,'expires':expires}

    def release(self,kind,key,owner=None):
        with self.store.connect() as db:db.execute('DELETE FROM household_claims WHERE kind=? AND key=? AND owner=?',(kind,kind+':'+str(key),str(owner or self.device_id)))
        return {'ok':True}

    def claim_provider(self,key,seconds=60,capacity=1):return self._coordinated_claim('provider',str(key),seconds,{},capacity)
    def release_provider(self,key):return self._coordinated_release('provider',str(key))
    def claim_recording(self,key,seconds=300,data=None):return self._coordinated_claim('recording',str(key),seconds,data or {},1)
    def release_recording(self,key):return self._coordinated_release('recording',str(key))

    def _coordinated_claim(self,kind,key,seconds,data,capacity):
        status=self.status()
        if status['is_coordinator']:return self.claim(kind,key,seconds=seconds,data=data,capacity=capacity)
        peer=self._peer(status['coordinator'])
        return self._request(peer['address'],'/api/companion/household/claim',{'kind':kind,'key':key,'seconds':seconds,'data':data,'capacity':capacity},peer['token'])

    def _coordinated_release(self,kind,key):
        status=self.status()
        if status['is_coordinator']:return self.release(kind,key)
        peer=self._peer(status['coordinator'])
        return self._request(peer['address'],'/api/companion/household/release',{'kind':kind,'key':key},peer['token'])


class HouseholdRuntime:
    """One bounded worker owns peer I/O; TV/capture ticks only read a cache.

    Lease renewal uses 120s coordinator reservations and a conservative 100s
    local deadline, refreshed every 30s. Unreachable coordinators never approve
    new captures; existing captures stop before their previous lease expires.
    """
    def __init__(self,store,stop_event,household=None,clock=time.monotonic):
        import threading
        self.store=store;self.stop_event=stop_event;self.household=household or Household(store)
        self.clock=clock;self.lock=threading.RLock();self.wake=threading.Event()
        self.jobs={};self.releases=[];self.next_sync=0
        self._paired=bool(self.household.peers())

    @staticmethod
    def recording_key(row):
        content=str(row.get('content_key',''))
        source=['content',content] if content else ['airing',str(row['channel_id']),int(row['event_start']),str(row.get('title','')).casefold()]
        return hashlib.sha256(json.dumps(source,separators=(',',':')).encode()).hexdigest()

    def _request_job(self,key,kind,source,capacity=1,data=None,recording_key=None):
        with self.lock:
            job=self.jobs.get(key)
            if not job:
                if len(self.jobs)>=8:return {'state':'denied','message':'Household reservation queue is full'}
                job={'key':key,'kind':kind,'source':source,'capacity':max(1,min(4,int(capacity))),'data':data or {},'state':'pending' if self._paired else 'ready','deadline':0 if self._paired else self.clock()+100,'next_try':0,'message':'Waiting for the household recording coordinator' if self._paired else 'Local provider reservation ready'}
                if recording_key is not None:job['recording_key']=recording_key
                self.jobs[key]=job;self.wake.set()
            return {'state':job['state'] if self._allowed(job) or job['state']!='ready' else 'pending','message':job['message']}

    def request_live(self,key,capacity=1,shared_recording_id=None):
        source='live:'+self.household.device_id+':'+str(key)
        if shared_recording_id is not None:
            with self.lock:
                recording=self.jobs.get('recording:'+str(shared_recording_id))
                if recording and self._allowed(recording):source=recording['source']
        return self._request_job('live:'+str(key),'live',source,capacity)

    def live_allowed(self,key):
        with self.lock:return self._allowed(self.jobs.get('live:'+str(key)))

    def release_live(self,key):self._release('live:'+str(key))

    def request_recording(self,row,capacity=1,shared_live_key=None):
        source='capture:'+self.household.device_id+':'+str(row['id'])
        if shared_live_key is not None:
            with self.lock:
                live=self.jobs.get('live:'+str(shared_live_key))
                if live and self._allowed(live):source=live['source']
        data={k:row[k] for k in ('channel_id','title')};data.update(start=row['event_start'],stop=row['event_stop'])
        return self._request_job('recording:'+str(row['id']),'recording',source,capacity,data,self.recording_key(row))

    def recording_allowed(self,ident):
        with self.lock:return self._allowed(self.jobs.get('recording:'+str(ident)))

    def release_recording(self,ident):self._release('recording:'+str(ident))

    def _allowed(self,job):return bool(job and job['state']=='ready' and self.clock()<job['deadline'])

    def _release(self,key):
        with self.lock:
            job=self.jobs.pop(key,None)
            if job:self.releases.append(job);self.releases=self.releases[-32:];self.wake.set()

    def status(self):
        with self.lock:return [{'key':j['key'],'state':j['state'] if self._allowed(j) else 'pending' if j['state']=='ready' else j['state'],'message':j['message']} for j in self.jobs.values()]

    def _release_remote(self,job):
        if job['kind']=='recording':self.household.release_recording(job.get('recording_key',job['key']))
        with self.lock:shared=any(j['source']==job['source'] for j in self.jobs.values())
        if not shared:self.household.release_provider(job['source'])

    def step(self):
        """One worker iteration; deterministic clock injection enables fault tests."""
        paired=bool(self.household.peers())
        if paired and not self._paired:
            with self.lock:
                for job in self.jobs.values():job.update(state='pending',deadline=0,next_try=0)
        self._paired=paired
        with self.lock:
            releases=self.releases;self.releases=[]
            jobs=[dict(j) for j in self.jobs.values() if j['next_try']<=self.clock()]
        for job in releases:
            try:self._release_remote(job)
            except ValueError:pass  # Remote leases still expire safely.
        for job in jobs:
            okay=False;message='The household coordinator is unavailable; playback is waiting.'
            try:
                if not self._paired:
                    okay=True
                else:
                    recording={'ok':True}
                    if job['kind']=='recording':recording=self.household.claim_recording(job.get('recording_key',job['key']),seconds=120,data=job['data'])
                    if recording.get('ok'):
                        provider=self.household.claim_provider(job['source'],seconds=120,capacity=job['capacity'])
                        okay=provider.get('ok') is True;message=provider.get('reason',message)
                        if not okay and job['kind']=='recording':self.household.release_recording(job.get('recording_key',job['key']))
                    else:message=recording.get('reason',message)
            except ValueError:pass
            with self.lock:
                current=self.jobs.get(job['key'])
                if current:
                    current['next_try']=self.clock()+(30 if okay else 5)
                    if okay:current.update(state='ready',deadline=self.clock()+100,message='Household reservation ready')
                    elif not self._allowed(current):current.update(state='denied',deadline=0,message=message)
                    else:current['message']='Household connection interrupted; retrying before the reservation expires.'
        if self.clock()>=self.next_sync:
            self.next_sync=self.clock()+60
            if self.household.peers():
                try:self.household.sync()
                except ValueError:self.store.set_meta('household_sync_status','Other TV unavailable; saved settings retained')

    def run(self):
        while not self.stop_event.is_set():
            self.step();self.wake.wait(.5);self.wake.clear()
        with self.lock:jobs=list(self.jobs.values());self.jobs.clear()
        for job in jobs:
            try:self._release_remote(job)
            except ValueError:pass
