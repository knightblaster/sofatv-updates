"""Authenticated LAN companion. No endpoint reads account credentials.

Phone sessions are scoped to the profile present at pairing; TV PIN approval is
required to escape a restricted profile. Cookies are HttpOnly/SameSite=Strict,
mutations require a fresh session CSRF token and same-origin JSON requests.
"""
from collections import OrderedDict, deque
import hashlib
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit
from .experience import Experience
from .household import Household, lan_address
from .profiles import Profiles

SESSION_SECONDS=30*86400
COOKIE='sofatv_companion'


class Sessions:
    def __init__(self,store,clock=time.time):
        self.store=store;self.clock=clock
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS companion_sessions(
                token TEXT PRIMARY KEY,csrf TEXT,profile TEXT,kind TEXT,device TEXT,created INTEGER,expires INTEGER);
                CREATE INDEX IF NOT EXISTS companion_session_expiry ON companion_sessions(expires);''')

    @staticmethod
    def digest(value):return hashlib.sha256(str(value).encode()).hexdigest()

    def issue(self,profile,kind='phone',device=''):
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(24);now=int(self.clock())
        with self.store.connect() as db:
            db.execute('DELETE FROM companion_sessions WHERE expires<=?',(now,))
            if db.execute('SELECT COUNT(*) FROM companion_sessions').fetchone()[0]>=24:
                # A newly paired phone must not silently disconnect a TV box.
                oldest=db.execute("SELECT token FROM companion_sessions WHERE kind='phone' ORDER BY created LIMIT 1").fetchone()
                if oldest is None:raise ValueError('Remove an unused connection before pairing another device')
                db.execute('DELETE FROM companion_sessions WHERE token=?',(oldest[0],))
            db.execute('INSERT INTO companion_sessions VALUES(?,?,?,?,?,?,?)',(self.digest(token),self.digest(csrf),str(profile),kind,str(device),now,now+SESSION_SECONDS))
        return token,csrf

    def get(self,token):
        if not isinstance(token,str) or not 32<=len(token)<=128:return None
        now=int(self.clock())
        with self.store.connect() as db:
            row=db.execute('SELECT csrf,profile,kind,device,created,expires FROM companion_sessions WHERE token=? AND expires>?',(self.digest(token),now)).fetchone()
            if not row:return None
            result=dict(row)
            # Actively paired boxes renew their authentication, independently of
            # phone-session expiry. A box offline beyond30days must pair again.
            if result['kind']=='box' and result['expires']-now<SESSION_SECONDS//2:
                result['expires']=now+SESSION_SECONDS
                db.execute('UPDATE companion_sessions SET expires=? WHERE token=?',(result['expires'],self.digest(token)))
        return result

    def csrf(self,token):
        value=secrets.token_urlsafe(24)
        with self.store.connect() as db:db.execute('UPDATE companion_sessions SET csrf=? WHERE token=?',(self.digest(value),self.digest(token)))
        return value

    def revoke(self,token):
        with self.store.connect() as db:db.execute('DELETE FROM companion_sessions WHERE token=?',(self.digest(token),))

    def list(self):
        with self.store.connect() as db:
            return [dict(r) for r in db.execute('SELECT token AS token_id,profile,kind,device,created,expires FROM companion_sessions WHERE expires>? ORDER BY created DESC',(int(self.clock()),))]

    def revoke_id(self,token_id):
        # Local TV management only; this method is intentionally not routed to
        # any phone endpoint, and never exposes the bearer token itself.
        with self.store.connect() as db:db.execute('DELETE FROM companion_sessions WHERE token=?',(str(token_id),))

    def bind_device(self,token,device):
        with self.store.connect() as db:db.execute('UPDATE companion_sessions SET device=? WHERE token=?',(str(device),self.digest(token)))


class Companion:
    def __init__(self,store,gate,health=None,schedule=None,clock=time.time):
        self.store=store;self.gate=gate;self.clock=clock;self.sessions=Sessions(store,clock)
        self.household=Household(store,clock);self.health_callback=health;self.schedule_callback=schedule
        self.rate_lock=threading.Lock();self.rates=OrderedDict()

    def rate(self,key,budget=90):
        now=self.clock()
        with self.rate_lock:
            events=self.rates.pop(key,deque())
            while events and events[0]<now-60:events.popleft()
            allowed=len(events)<budget
            if allowed:events.append(now)
            self.rates[key]=events
            while len(self.rates)>256:self.rates.popitem(last=False)
        return allowed

    @staticmethod
    def token(headers):
        authorization=headers.get('Authorization','')
        if authorization.startswith('Bearer '):return authorization[7:]
        for part in headers.get('Cookie','').split(';'):
            key,sep,value=part.strip().partition('=')
            if sep and key==COOKIE:return value
        return ''

    def dispatch(self,method,path,headers,values=None,client=''):
        """Return (status, JSON value, extra headers), called by LAN handler."""
        if not self.rate('ip:'+client):return 429,{'error':'Please wait a minute before trying again.'},{}
        parsed=urlsplit(path);route=parsed.path;values=values or {};extra={}
        try:
            if method=='POST' and route=='/api/companion/pair':
                if not self.rate('pair:'+client,8):return 429,{'error':'Pairing is temporarily rate limited.'},{}
                with self.gate.lock:
                    if not self.gate.accept(values.get('code','')):return 403,{'error':'The TV code is incorrect or expired. Open phone pairing on the television.'},{}
                    profile=Profiles(self.store).active();kind=values.get('kind','phone')
                    if kind not in ('phone','box'):raise ValueError('Invalid pairing type')
                    if kind=='box':
                        if Profiles.restricted(profile):raise ValueError('Select the household administrator profile on the television first')
                        self.household.add_peer(values.get('device'),values.get('address'),values.get('token'))
                    token,csrf=self.sessions.issue(profile['id'],kind,values.get('device',''))
                    self.gate.close()
                result={'ok':True,'profile':profile,'csrf':csrf,'device':self.household.device_id,'expires_in':SESSION_SECONDS}
                if kind=='box':result['token']=token
                else:extra['Set-Cookie']=COOKIE+'='+token+'; HttpOnly; SameSite=Strict; Path=/api/companion; Max-Age='+str(SESSION_SECONDS)
                return 200,result,extra
            token=self.token(headers);session=self.sessions.get(token)
            if not session:return 401,{'error':'Pair this phone using the code shown on the television.'},{}
            if not self.rate('session:'+self.sessions.digest(token)):return 429,{'error':'Please wait a minute before trying again.'},{}
            peer=route.startswith('/api/companion/household/')
            if peer and session['kind']!='box':return 403,{'error':'This route is reserved for a paired TV box.'},{}
            if peer and not any(row['device']==session['device'] for row in self.household.peers()):
                return 401,{'error':'This TV box has been unpaired. Pair it again from the television.'},{}
            if peer:self.household._peer(session['device'])
            if not peer and session['kind']!='phone':return 403,{'error':'This session is reserved for household synchronization.'},{}
            if method=='POST' and session['kind']=='phone':
                csrf=headers.get('X-SofaTV-CSRF','')
                if not csrf or not secrets.compare_digest(self.sessions.digest(csrf),session['csrf']):return 403,{'error':'Reload this page before making changes.'},{}
            experience=Experience(self.store,session['profile'])
            query=parse_qs(parsed.query,max_num_fields=12)
            limit=max(1,min(100,int(query.get('limit',['50'])[0])));offset=max(0,min(100000,int(query.get('offset',['0'])[0])))
            if method=='GET':
                if route=='/api/companion/session':return 200,{'ok':True,'profile':experience.profile(),'csrf':self.sessions.csrf(token)},{}
                if route=='/api/companion/status':return 200,self._status(experience),{}
                if route=='/api/companion/profiles':return 200,{'profiles':Profiles(self.store).list(),'active':experience.profile()['id']},{}
                if route=='/api/companion/channels':return 200,{'items':experience.channels(search=query.get('q',[''])[0][:200],offset=offset,limit=limit,include_hidden=query.get('hidden',['0'])[0]=='1'),'offset':offset},{}
                if route=='/api/companion/guide':
                    channels=experience.channels(offset=offset,limit=min(limit,50))
                    for channel in channels:
                        channel['programmes']=[{k:p[k] for k in ('channel','start','stop','title','description')} for p in self.store.programmes(channel['epg_id'],limit=4)]
                        channel.pop('icon',None)
                    return 200,{'items':channels,'offset':offset},{}
                if route=='/api/companion/search':
                    value=experience.search(query.get('q',[''])[0][:200],min(limit,50));return 200,self._public_search(value),{}
                if route=='/api/companion/watchlist':return 200,{'items':experience.watchlist(limit,offset)},{}
                if route=='/api/companion/collections':return 200,{'items':experience.collections()},{}
                if route=='/api/companion/household/state':return 200,self.household.export_state(),{}
            elif method=='POST':
                if route=='/api/companion/logout':
                    self.sessions.revoke(token);return 200,{'ok':True},{'Set-Cookie':COOKIE+'=; HttpOnly; SameSite=Strict; Path=/api/companion; Max-Age=0'}
                if route=='/api/companion/channel':
                    ident=str(values.get('id',''));experience.assert_playable('channel',ident)
                    changes={key:values[key] for key in ('name','number','hidden','position','epg_id') if key in values}
                    experience.set_channel(ident,**changes);return 200,{'ok':True},{}
                if route=='/api/companion/favourite':return 200,{'ok':True,'favourite':experience.toggle_favourite(str(values.get('id','')))},{}
                if route=='/api/companion/watchlist':return 200,{'ok':True,'enabled':experience.set_watchlist(str(values.get('kind','')),str(values.get('id','')),str(values.get('title','')),values.get('enabled',True) is True)},{}
                if route=='/api/companion/preferences':
                    preferences=values.get('preferences',{})
                    if not isinstance(preferences,dict):raise ValueError('Invalid preferences')
                    return 200,{'ok':True,'preferences':experience.set_prefs(**preferences)},{}
                if route=='/api/companion/collection':
                    if values.get('delete') is True:experience.delete_collection(values.get('id',''));return 200,{'ok':True},{}
                    ident=experience.set_collection(values.get('name',''),values.get('channel_ids',[]),values.get('id'))
                    return 200,{'ok':True,'id':ident},{}
                if route=='/api/companion/schedule':
                    ident=str(values.get('channel_id',''));experience.assert_playable('channel',ident)
                    start,stop=int(values.get('start',0)),int(values.get('stop',0));now=int(self.clock())
                    if not now-86400<=start<=now+31*86400 or not start<stop<=start+48*3600:raise ValueError('Choose a valid programme time')
                    if not self.schedule_callback:raise ValueError('Recording scheduling is currently unavailable')
                    # Scheduling is synchronous so conflicts cannot become a false
                    # success response. Callback must return only timer ID/state.
                    result=self.schedule_callback({'channel_id':ident,'start':start,'stop':stop,'title':str(values.get('title','Programme'))[:240],'profile_id':session['profile']})
                    safe={k:result[k] for k in ('id','state') if k in result} if isinstance(result,dict) else {}
                    return 200,{'ok':True,'timer':safe},{}
                if route=='/api/companion/household/state':return 200,self.household.import_state(values,session['device']),{}
                if route=='/api/companion/household/claim':
                    if not self.household.status()['is_coordinator']:raise ValueError('This TV is not the household coordinator')
                    return 200,self.household.claim(values.get('kind'),values.get('key'),owner=session['device'],seconds=values.get('seconds',60),data=values.get('data',{}),capacity=values.get('capacity',1)),{}
                if route=='/api/companion/household/release':return 200,self.household.release(values.get('kind'),values.get('key'),session['device']),{}
            return 404,{'error':'Not found'},{}
        except (ValueError,TypeError,KeyError,OverflowError):return 400,{'error':'Check the selected item or settings and try again.'},{}
        except Exception:return 500,{'error':'SofaTV could not complete the request. Try again on the television.'},{}

    @staticmethod
    def _public_search(value):
        allowed={'id','media_id','kind','title','name','channel','channel_id','channel_name','start','stop','event_start','event_stop','description','category','num','favourite','hidden','position','container','year','plot','epg_id','state'}
        return {key:[{k:v for k,v in row.items() if k in allowed} for row in rows] if isinstance(rows,list) else rows for key,rows in value.items()}

    def _status(self,experience):
        health={}
        if self.health_callback:
            supplied=self.health_callback()
            if isinstance(supplied,dict):
                # Fixed vocabulary prevents accidental publication of a full
                # diagnostic/configuration object by future service callbacks.
                for key in ('ready','network_online','recording','timeshift','disk_free','temperature','decoder','active_timers','cloud_pending'):
                    value=supplied.get(key)
                    if isinstance(value,(bool,int,float)) or (key=='decoder' and value in ('hardware','software','unknown')):health[key]=value
        sql,args=experience._query()
        with self.store.connect() as db:count=db.execute('SELECT COUNT(*) FROM ('+sql+')',args).fetchone()[0]
        return {'profile':experience.profile(),'channels':count,'household':self.household.status(),'health':health}
