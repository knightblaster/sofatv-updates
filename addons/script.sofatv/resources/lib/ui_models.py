"""Small, deterministic TV view models; no Kodi or provider calls."""
import time

GRID_SPAN=3*3600
GRID_ROWS=7
GRID_CELLS=20


def guide_start(stamp=None):
    stamp=time.time() if stamp is None else stamp
    return int(stamp)//1800*1800


def guide_rows(store, channels, start, timers=(), span=GRID_SPAN, connections=None):
    """Build a clipped multi-channel guide, including honest gaps in provider data."""
    stop=start+span
    channels=list(channels)[:GRID_ROWS]
    epg_ids=list(dict.fromkeys(str(c.get('epg_id','')) for c in channels if c.get('epg_id')))
    programmes={}
    if epg_ids:
        with store.connect() as db:
            sql="SELECT p.*,COALESCE(a.icon,'') AS icon FROM programmes p LEFT JOIN programme_art a ON a.channel=p.channel AND a.start=p.start WHERE p.channel IN (%s) AND p.stop>? AND p.start<? ORDER BY p.start"%','.join('?' for _ in epg_ids)
            for item in db.execute(sql,epg_ids+[start,stop]):
                p=dict(item);programmes.setdefault(p['channel'],[]).append(p)
    result=[]
    for channel in channels:
        row={'channel':channel,'cells':[]};cursor=start
        for p in programmes.get(str(channel.get('epg_id','')),[]):
            left=max(start,int(p['start']),cursor);right=min(stop,int(p['stop']))
            if right<=left:continue
            if left>cursor:
                row['cells'].append({'start':cursor,'stop':left,'title':'No guide information','programme':None,'badge':''})
            matches=[r for r in timers if str(r['channel_id'])==str(channel['id']) and r['event_start']==p['start'] and r['state'] in ('scheduled','recording','interrupted')]
            badge='REC' if any(r['state']=='recording' for r in matches) else ('SCHEDULED' if matches else '')
            if not badge and connections:
                # A warning about this box's timer budget, not a claim about
                # another household device or the provider's actual capacity.
                events=[]
                for timer in timers:
                    if timer.get('state') not in ('scheduled','recording','interrupted','cancelling'):continue
                    first=max(int(timer.get('start',timer['event_start'])),int(p['start']))
                    last=min(int(timer.get('stop',timer.get('event_stop',p['stop']))),int(p['stop']))
                    if last>first:events.extend(((first,1),(last,-1)))
                current=maximum=0
                for _,step in sorted(events):current+=step;maximum=max(maximum,current)
                if maximum>=int(connections):badge='BUSY'
            row['cells'].append({'start':left,'stop':right,'title':p['title'],'programme':p,'badge':badge})
            cursor=right
        if cursor<stop:
            row['cells'].append({'start':cursor,'stop':stop,'title':'No guide information','programme':None,'badge':''})
        if len(row['cells'])>GRID_CELLS:
            row['cells']=row['cells'][:GRID_CELLS-1]+[{'start':row['cells'][GRID_CELLS-1]['start'],'stop':stop,'title':'More programmes →','programme':None,'badge':'MORE'}]
        result.append(row)
    return result


def cell_geometry(cell, start, x=380, width=1468, span=GRID_SPAN):
    left=x+round((cell['start']-start)*width/span)
    right=x+round((cell['stop']-start)*width/span)
    return left,max(2,right-left-3)


def nearest_cell(cells, anchor):
    if not cells:return 0
    return min(range(len(cells)),key=lambda i:0 if cells[i]['start']<=anchor<cells[i]['stop'] else min(abs(cells[i]['start']-anchor),abs(cells[i]['stop']-anchor)))


def recording_subtitle(row, progress=None):
    progress=progress or {}
    stamp=time.strftime('%a %d %b · %H:%M',time.localtime(row['event_start']))
    state=str(row['state']).replace('-',' ').upper()
    return '%s · %s · %s'%(stamp,row.get('channel_name',''),state)+(' · WATCHED' if progress.get('watched') else '')


def playback_request(action,value=None):
    """Validate the small JSON-RPC surface used by the remote controls."""
    if action=='audio_delay':
        if value not in ('increment','decrement'):
            value=float(value)
            if not -10<=value<=10:raise ValueError('Audio delay must be within ten seconds')
            value=round(round(value/.025)*.025,3)
        return 'Player.SetAudioDelay',{'playerid':1,'offset':value}
    if action=='subtitle_delay':
        if value not in ('plus','minus','slider'):raise ValueError('Invalid subtitle delay action')
        return 'Input.ExecuteAction',{'action':{'plus':'subtitledelayplus','minus':'subtitledelayminus','slider':'subtitledelay'}[value]}
    if action=='audio_stream':
        if not isinstance(value,int) or value<0:raise ValueError('Invalid audio stream')
        return 'Player.SetAudioStream',{'playerid':1,'stream':value}
    if action=='subtitle':
        if value!='off' and (not isinstance(value,int) or value<0):raise ValueError('Invalid subtitle stream')
        return 'Player.SetSubtitle',{'playerid':1,'subtitle':value,'enable':value!='off'}
    if action=='viewmode':
        if value not in ('normal','original','stretch16x9'):raise ValueError('Invalid picture shape')
        return 'Player.SetViewMode',{'viewmode':value}
    raise ValueError('Unsupported playback action')


def local_art(value):
    """The GUI may display an already-cached local image, never fetch provider URLs."""
    from pathlib import Path
    if not isinstance(value,str) or not value.startswith('/') or '\x00' in value:return ''
    try:return value if Path(value).is_file() else ''
    except OSError:return ''


def safe_number(value, default=0):
    import math
    try:
        value=float(value)
        return value if math.isfinite(value) and value>=0 else default
    except (TypeError,ValueError,OverflowError):return default


def clock_text(value):
    """A compact clock, including hours for sports/long recordings."""
    seconds=int(safe_number(value));hours,seconds=divmod(seconds,3600);minutes,seconds=divmod(seconds,60)
    return ('%d:%02d:%02d'%(hours,minutes,seconds)) if hours else ('%02d:%02d'%(minutes,seconds))


def playback_view(snapshot, now=None):
    """Sanitize a service-owned playback snapshot for the native overlay."""
    snapshot=snapshot if isinstance(snapshot,dict) else {}
    now=time.time() if now is None else now
    position=safe_number(snapshot.get('position'));total=safe_number(snapshot.get('total'))
    mode=snapshot.get('mode') if snapshot.get('mode') in ('live','replay','recorded','cloud') else 'unknown'
    buffer=safe_number(snapshot.get('buffer_seconds'));behind=safe_number(snapshot.get('behind_live'))
    if total:position=min(position,total)
    stale=not snapshot or now-safe_number(snapshot.get('updated'))>15
    label={'live':'LIVE','replay':'REPLAY','recorded':'RECORDED','cloud':'PCLOUD','unknown':'PLAYBACK'}[mode]
    if snapshot.get('paused'):label+=' · PAUSED'
    if mode=='replay':detail=('About %s behind live · '%clock_text(behind) if snapshot.get('behind_live') is not None else 'Replay · ')+('%s captured'%clock_text(buffer))
    elif mode=='live':detail=('%s captured · rewind within this buffer'%clock_text(buffer)) if buffer else 'Direct live playback · local rewind is off'
    else:detail='%s remaining'%clock_text(max(0,total-position)) if total else 'Duration is not available yet'
    if snapshot.get('pressure') and snapshot.get('message') and not stale:detail=str(snapshot['message'])[:400]
    if stale:detail='Updating playback information…'
    return {'mode':mode,'label':label,'detail':detail,'elapsed':clock_text(position),
            'remaining':clock_text(max(0,total-position)) if total else '—',
            'percent':max(0,min(100,position/total*100)) if total and mode!='live' else 0,
            'timeline_visible':bool(total and mode in ('replay','recorded','cloud')),
            'seekable':bool(snapshot.get('seekable')) and not stale,'stale':stale,
            'position':position,'total':total,'paused':bool(snapshot.get('paused')),'captured':clock_text(buffer)}


def recording_badge(row, cloud_state=None):
    """Show where video really exists; never equate queued/uploaded with verified."""
    state=str(row.get('state',''));cloud_state=cloud_state or row.get('cloud_status',state)
    local=bool(row.get('available',False));verified=bool(row.get('cloud_verified')) or cloud_state in ('verified','cloud-only')
    if state=='scheduled':return 'Upcoming'
    if state in ('recording','interrupted','cancelling'):return 'Recording to USB' if local else 'Recording · waiting for video'
    if verified:return 'Backed up · On USB' if local else 'Cloud only · verified'
    if local:
        if cloud_state=='uploading':return 'On USB · Uploading'
        if cloud_state=='retry':return 'On USB · Upload needs attention'
        jobs=row.get('cloud_progress',{})
        if isinstance(jobs,dict) and jobs.get('files',0)>jobs.get('verified',0):return 'On USB · Upload pending'
        return 'On USB'
    if state in ('failed','missed'):return 'Failed · no playable video'
    return 'Drive unavailable' if row.get('bytes',0) else 'No video available'


def recording_progress(row):
    position=safe_number(row.get('position'));total=safe_number(row.get('total'))
    percent=max(0,min(100,position/total*100)) if total else 0
    label='Watched' if row.get('watched') else ('Resume at '+clock_text(position)) if position else 'Not watched'
    if total:label+=' · '+clock_text(total)
    if row.get('keep'):label+=' · Keep forever'
    return {'percent':percent,'label':label}


def group_cached_recordings(rows):
    """Group a bounded cached cloud inventory by exact programme title.

    No episode or series metadata is inferred. Local grouping uses the globally
    paged Library.groups API instead, so page boundaries cannot split a series.
    """
    groups={}
    for row in rows:
        key='title:'+' '.join(str(row.get('series_title') or row.get('title','')).casefold().split())
        item=groups.setdefault(key,{'key':key,'title':row.get('series_title') or row.get('title','Untitled recording'),
                                   'count':0,'series':bool(row.get('series_title')),'last_start':0,'rows':[]})
        item['count']+=1;item['last_start']=max(item['last_start'],int(safe_number(row.get('event_start'))));item['rows'].append(row)
    return sorted(groups.values(),key=lambda row:(-row['last_start'],row['key']))


class ActionGate:
    """Ignore held/repeated destructive actions without dropping navigation."""
    def __init__(self,interval=.7):self.interval=interval;self.last={};self.busy=False
    def accept(self,key,now=None):
        now=time.monotonic() if now is None else now
        if self.busy or now-self.last.get(key,float('-inf'))<self.interval:return False
        self.last[key]=now
        if len(self.last)>64:self.last={key:now}
        return True


HOME_ROWS=('continue','favourites','live','upcoming','watchlist')
HOME_ROW_TITLES={'continue':'Continue watching','favourites':'Favourite channels','live':'On now',
                 'upcoming':'Coming up','watchlist':'Your watchlist'}
HOME_SHORTCUTS={'home':'Home','live':'Live TV','guide':'Guide','library':'Library','search':'Search',
    'watchlist':'Watchlist','collections':'Collections','profiles':'Profiles','sports':'Sports',
    'cloud':'Cloud','companion':'Phone','vod':'Movies','series':'Series','updates':'Updates','hub':'Your TV'}


def home_layout(prefs):
    """Bounded, predictable focus slots even after imported/malformed preferences."""
    prefs=prefs if isinstance(prefs,dict) else {}
    def ordered(value,allowed,default,limit):
        if not isinstance(value,list):value=default
        result=[]
        for key in value:
            if isinstance(key,str) and key in allowed and key not in result:result.append(key)
            if len(result)==limit:break
        for key in default:
            if len(result)>=limit:break
            if key not in result:result.append(key)
        return result
    return {'rows':ordered(prefs.get('home_rows'),HOME_ROWS,list(HOME_ROWS[:4]),4),
            'shortcuts':ordered(prefs.get('home_shortcuts'),HOME_SHORTCUTS,
                                ['home','live','guide','library','search'],5)}


def discovery_rows(result):
    """A bounded, typed search union. Keys include source so IDs cannot collide."""
    rows=[];seen=set()
    for source in ('channels','programmes','recordings','cloud','vod','series','episode'):
        kind={'channels':'channel','programmes':'programme','recordings':'recording'}.get(source,source)
        for value in (result.get(source) or [])[:120]:
            if not isinstance(value,dict):continue
            row=dict(value);ident=str(row.get('id') or row.get('channel_id') or '')
            key=(kind,ident,str(row.get('start','')) if kind=='programme' else '')
            if key in seen:continue
            seen.add(key);row['kind']=kind;row['result_key']='|'.join(key);rows.append(row)
    return rows


def browse_state(items, message='', status='', refreshing=False,error=False):
    """Only report a loading state when actual service work was queued."""
    if items:return {'state':'ready','title':status or 'Ready to browse','message':message}
    if error:return {'state':'error','title':'Needs attention','message':message or 'The saved catalogue could not refresh. Try again, or return with Back.'}
    if refreshing:return {'state':'loading','title':'Loading your collection…','message':message or 'This box is updating its saved catalogue. Back returns while it works.'}
    if message:return {'state':'empty','title':'Nothing here yet','message':message}
    return {'state':'empty','title':'Your next watch is waiting','message':'Try another search, or refresh the saved catalogue.'}
