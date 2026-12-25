"""Synthetic catalogue/UI fixtures. Never accepts account credentials."""
from pathlib import Path
import hashlib,json,math,shutil,sys,time

SOURCE=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(SOURCE/'addons/script.sofatv'))
from resources.lib.core import Store,atomic_json
from resources.lib.experience import Experience
from resources.lib.recording import Timers,account_id,probe_transport_duration
from resources.lib.library import Library
from tools.qa.media import cached_media

SCENARIOS=('standard','longtext','no-guide','empty','loading','offline','error','first-run')


def fixture_catalog(count=12,scenario='standard'):
    if scenario not in SCENARIOS:raise ValueError('Unknown synthetic scenario.')
    if not 0<=int(count)<=20000:raise ValueError('Use 0–20000 synthetic channels.')
    if scenario in ('empty','first-run'):return [('1','News & stories'),('2','Sport'),('3','Entertainment')],[]
    names=['World News','City Stories','Matchday Live','Nature & Discovery','Cinema One',
           'The Food Channel','Music Sessions','Family Time','Coastal Stories','Science Tonight',
           'Documentary Plus','Evening Sport']
    if scenario=='longtext':
        names[0]='Mga Kuwento sa Baybayin · 日本語 · العربية · café — A very long channel name for television-distance review'
        names[1]='Children & family — international stories with missing artwork and a deliberately long programme title'
    categories=[('1','News & stories'),('2','Sport'),('3','Entertainment')]
    channels=[]
    for i in range(int(count)):
        name=names[i] if i<len(names) else 'Synthetic channel %05d'%(i+1)
        channels.append((str(i+1),name,str(1 if i<2 else 2 if i in (2,11) else 3),'qa'+str(i+1),i+1))
    return categories,channels


def programme_rows(channels,at,days=1,epg_channels=48,scenario='standard'):
    if scenario in ('empty','no-guide','first-run'):return
    if not 1<=int(days)<=14 or not 0<=int(epg_channels)<=500:raise ValueError('Fixture guide bounds exceeded.')
    base=int(at)//1800*1800-1800
    count=48*int(days)+2
    for channel in channels[:int(epg_channels)]:
        for n in range(count):
            start=base+n*1800
            title=('The evening edition','Coming up next','Coastal Stories','Matchday Live')[n%4]
            if scenario=='longtext' and n%3==0:
                title='日本語・Mga kuwento・العربية — An unusually long programme title that must remain readable in details'
            description='Synthetic guide data for UI qualification. No subscription or broadcast content is supplied.'
            yield (channel[3],start,start+1800,title,description)


def seed(profile,work,scenario='standard',channels=12,days=1,epg_channels=48,recordings=8,at=None,port=18776,media=None):
    profile=Path(profile).resolve();work=Path(work).resolve()
    marker=profile/'.sofatv-qa-profile'
    if not marker.exists():raise ValueError('Refusing to seed an unmarked user profile.')
    if (profile/'pcloud.json').exists():raise ValueError('QA fixtures cannot run in a pCloud-linked profile.')
    if scenario not in SCENARIOS:raise ValueError('Unknown synthetic scenario.')
    channels=int(channels);recordings=int(recordings)
    if not 0<=recordings<=2000:raise ValueError('Use at most 2000 synthetic recordings.')
    at=int(time.time()) if at is None else int(at)
    if not 0<=int(port)<=65535:raise ValueError('Invalid loopback fixture port.')
    store=Store(profile);store.set_meta('active_profile','default')
    config={'server':'http://127.0.0.1:'+str(int(port)),'username':'qa','password':'qa','format':'ts'}
    store.save_config(config);store.take_commands()
    categories,catalog=fixture_catalog(channels,scenario)
    with store.connect() as db:
        for table in ('categories','channels','programmes','programme_metadata','programme_art','channel_art','favourites'):
            db.execute('DELETE FROM '+table)
        db.executemany('INSERT INTO categories VALUES(?,?)',categories)
        db.executemany('INSERT INTO channels VALUES(?,?,?,?,?)',catalog)
        rows=[];total=0
        for row in programme_rows(catalog,at,days,epg_channels,scenario):
            rows.append(row)
            if len(rows)>=2000:
                db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',rows);total+=len(rows);rows=[]
        if rows:db.executemany('INSERT INTO programmes VALUES(?,?,?,?,?)',rows);total+=len(rows)
        for channel in catalog[:6]:db.execute('INSERT INTO favourites VALUES(?)',(channel[0],))
    experience=Experience(store)
    with store.connect() as db:
        for table in ('recent_channels','media_progress','channel_options','group_options','profile_favourites','profile_preferences','profile_watchlist','profile_collections','collection_channels'):
            db.execute('DELETE FROM '+table)
    for channel in catalog[:6]:experience.toggle_favourite(channel[0])
    for channel in reversed(catalog[:4]):experience.remember(channel[0])
    experience.set_prefs(timeshift=False,startup_last=False,large_text=False,high_contrast=False)
    timers=Timers(store);library=Library(store,timers)
    with store.connect() as db:
        db.execute('DELETE FROM recordings');db.execute('DELETE FROM recording_library');db.execute('DELETE FROM recording_profile_state')
    drive=work/'recording-drive';drive.mkdir(parents=True,exist_ok=True,mode=0o700)
    timers.set_folder(drive);options=timers.options()
    media=Path(media).resolve() if media else None
    if media and (not media.is_file() or media.stat().st_size>32*1024*1024):raise ValueError('Use a synthetic TS clip of at most 32 MiB.')
    count=0 if scenario in ('empty','loading') or not catalog else recordings
    prepared_media=cached_media(media,work) if media and count>2 else None
    ids=[]
    for i in range(count):
        ident=hashlib.sha256(('sofatv-ui-qa-'+str(i)).encode()).hexdigest()[:32];ids.append(ident)
        channel=catalog[i%len(catalog)];start=at-7200-i*3600
        title='Coastal Stories' if i%3 in (0,1) else 'Matchday Live'
        if scenario=='longtext' and i==0:title='Mga Kuwento sa Baybayin · 日本語 · A long recording title that must fit safely in the details screen'
        state='complete' if i<count-2 else 'failed' if i==count-2 else 'scheduled'
        if state=='scheduled':start=at+6*3600
        duration=1800;stop=start+duration
        directory=drive/('SofaTV-'+ident)
        if directory.is_symlink():raise ValueError('A synthetic recording folder cannot be a symbolic link.')
        directory.mkdir(exist_ok=True)
        for old in directory.glob('part-*.ts'):
            if old.is_file() or old.is_symlink():old.unlink()
        for name in ('parts.json','programme.json'):(directory/name).unlink(missing_ok=True)
        size=0;part_duration=12.0
        if state=='complete':
            entries=[]
            if prepared_media:
                for item in prepared_media['parts']:
                    part=directory/item['filename'];shutil.copyfile(prepared_media['directory']/item['filename'],part)
                    size+=part.stat().st_size
                    entries.append({key:item[key] for key in ('filename','duration','closed','estimated')})
                part_duration=prepared_media['duration']
            else:
                part=directory/'part-0001.ts';part.write_bytes(b'G'+bytes(187));size=part.stat().st_size
                entries=[{'filename':part.name,'duration':part_duration,'closed':True,'estimated':True}]
            atomic_json(directory/'parts.json',{'version':1,'parts':entries})
            atomic_json(directory/'programme.json',{'title':title,'event_start':start,'event_stop':stop})
        row={'id':ident,'title':title,'channel_id':channel[0],'channel_name':channel[1],'account':account_id(config),
             'event_start':start,'event_stop':stop,'start':start,'stop':stop,'state':state,
             'message':'Synthetic source failure · no video captured' if state=='failed' else '',
             'bytes':size,'folder':str(drive),'volume':options['volume'],'created':at,
             'priority':0,'rule_id':'','content_key':'episode:'+str(i)}
        with store.connect() as db:
            db.execute('INSERT INTO recordings('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
            db.execute('INSERT OR REPLACE INTO programmes VALUES(?,?,?,?,?)',(channel[3],start,stop,title,'Synthetic recorded episode.'))
            db.execute('INSERT OR REPLACE INTO programme_metadata VALUES(?,?,?,?,?)',(channel[3],start,'0.'+str(i)+'.',1,'Sport' if i%3==2 else 'Drama'))
        if state=='complete':library.set_progress(ident,part_duration*.4 if i<2 else 0,part_duration,0,watched=False)
    status={'loading':'Updating channels…','offline':'Network unavailable · saved channels kept',
            'error':'Provider unavailable · check connection or retry','empty':'No channels were supplied',
            'first-run':'Connect your provider to get started.'}.get(scenario,'Channels are ready')
    store.set_meta('status',status);store.set_meta('catalog_updated',at);store.set_meta('guide_status','No matching guide information was supplied.' if scenario=='no-guide' else 'Guide updated')
    if scenario=='first-run':
        store.config_file.unlink(missing_ok=True);timers.options_file.unlink(missing_ok=True)
    store.set_meta('revision',time.time_ns())
    result={'format':1,'scenario':scenario,'channels':len(catalog),'programmes':total,'recordings':count,
            'synthetic_only':True,'media_playback_available':bool(prepared_media),'at':at,'port':int(port),
            'recording_media':({'shape_version':prepared_media['shape_version'],'source_sha256':prepared_media['source_sha256'],
                               'parts':len(prepared_media['parts']),'duration':prepared_media['duration'],'cache_hit':prepared_media['cache_hit']} if prepared_media else None),
            'recording_ids':ids,'hardware_boot_tested':False}
    atomic_json(work/'fixture.json',result)
    return result
