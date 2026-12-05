#!/usr/bin/env python3
"""Host-only cached database benchmark on a newly isolated synthetic profile.

It records measurements, not a pass against Raspberry Pi performance budgets.
Run with nice -n 10 ionice -c 3. No production profile or network is accepted.
"""
from pathlib import Path
import argparse,contextlib,json,statistics,sys,time
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.fixtures import seed,Store,Experience,Library,Timers
from tools.qa.bridge import atomic
from resources.lib.ui_models import guide_rows,guide_start


def measure(callback,repeats=7):
    values=[];count=0
    for _ in range(repeats):
        before=time.perf_counter();result=callback();values.append((time.perf_counter()-before)*1000);count=sum(len(v) for v in result.values() if isinstance(v,list)) if isinstance(result,dict) else len(result)
    values.sort()
    return {'median_ms':round(statistics.median(values),3),'p95_ms':round(values[-1],3),'samples':len(values),'returned':count}


def benchmark(work,channels=10000,epg_channels=500,days=7,recordings=500,reuse=False):
    work=Path(work).resolve()
    profile=work/'profile'
    if reuse:
        if not (profile/'.sofatv-qa-profile').is_file() or (profile/'pcloud.json').exists():raise ValueError('Only a marked synthetic benchmark profile can be reused.')
        config=json.loads((profile/'provider.json').read_text())
        if config.get('username')!='qa' or config.get('password')!='qa' or not config.get('server','').startswith('http://127.0.0.1:'):raise ValueError('The profile is not synthetic.')
        fixture=json.loads((work/'fixture.json').read_text());preparation=None
    else:
        if work.exists():raise ValueError('Benchmark requires a new empty work directory.')
        work.mkdir(parents=True,mode=0o700);profile.mkdir(mode=0o700)
        (profile/'.sofatv-qa-profile').write_text('Synthetic benchmark only.\n')
        before=time.perf_counter();fixture=seed(profile,work,channels=channels,epg_channels=epg_channels,days=days,recordings=recordings)
        preparation=round(time.perf_counter()-before,3)
    store=Store(profile);experience=Experience(store);library=Library(store,Timers(store))
    original=store.connect
    @contextlib.contextmanager
    def bounded():
        with original() as db:
            deadline=time.monotonic()+10
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
            yield db
    store.connect=bounded
    selected=experience.channels(limit=7)
    result={'scope':'Host cached database benchmark; not Raspberry Pi, HDMI, decode or provider timing',
        'hardware_boot_tested':False,'synthetic_only':True,'fixture':{k:fixture[k] for k in ('channels','programmes','recordings')},'preparation_seconds':preparation,
        'database_mib':round(store.database.stat().st_size/1024**2,2),'operations':{
        'live_page_250':measure(lambda:experience.channels(offset=5000,limit=250)),
        'guide_7_rows':measure(lambda:guide_rows(store,selected,guide_start())),
        'recording_page_200':measure(lambda:library.items('recorded',limit=200)),
        'recording_groups':measure(lambda:library.groups('recorded',limit=200)),
        'continue_watching':measure(lambda:library.items('continue',limit=20)),
        'search':measure(lambda:experience.search('Coastal',limit=120))}}
    atomic(work/'benchmark.json',result);return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True);p.add_argument('--channels',type=int,default=10000)
    p.add_argument('--reuse',action='store_true');p.add_argument('--epg-channels',type=int,default=500);p.add_argument('--days',type=int,default=7);p.add_argument('--recordings',type=int,default=500)
    print(json.dumps(benchmark(**vars(p.parse_args())),indent=2))
