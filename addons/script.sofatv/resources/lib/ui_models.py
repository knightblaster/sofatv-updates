"""Small, deterministic TV view models; no Kodi or provider calls."""
import time

GRID_SPAN=3*3600
GRID_ROWS=7
GRID_CELLS=20


def guide_start(stamp=None):
    stamp=time.time() if stamp is None else stamp
    return int(stamp)//1800*1800


def guide_rows(store, channels, start, timers=(), span=GRID_SPAN):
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
