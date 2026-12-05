#!/usr/bin/env python3
"""Bounded native endurance smoke/soak. Synthetic marked QA profiles only."""
from pathlib import Path
import argparse,collections,contextlib,hashlib,json,math,sqlite3,statistics,sys,time,urllib.request
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import Bridge,atomic,marker
from tools.qa.run import Journey,percentile,capture_signature
from tools.qa.prepare import check_runtime
from tools.qa.fixtures import Store
from resources.lib.telemetry import filtered


def guard(work):
    work=marker(work);prepared=json.loads((work/'prepare-result.json').read_text());fixture=json.loads((work/'fixture.json').read_text())
    runtime=check_runtime(prepared['runtime']);profile=runtime/'userdata/addon_data/script.sofatv'
    if not (profile/'.sofatv-qa-profile').is_file() or (profile/'pcloud.json').exists():raise ValueError('Only an unlinked synthetic QA profile may run endurance.')
    config=Store(profile).config()
    expected={'server':'http://127.0.0.1:'+str(fixture['port']),'username':'qa','password':'qa','format':'ts'}
    if config!=expected or fixture.get('synthetic_only') is not True:raise ValueError('Real credentials or a non-loopback provider are forbidden in endurance.')
    return work,profile,fixture


def duration_seconds(minutes):
    value=float(minutes)
    if not math.isfinite(value) or not .01<=value<=10080:raise ValueError('Choose 0.01–10080 minutes; default is a five-minute smoke test.')
    return value*60


def command_snapshot(profile):
    """Keep evidence of a consumed UI command without logging its payload."""
    with contextlib.closing(sqlite3.connect((Path(profile)/'catalog.sqlite').resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as db:
        row=db.execute("SELECT seq FROM sqlite_sequence WHERE name='commands'").fetchone()
        pending=[{'id':ident,'kind':kind,'channel':payload if kind=='play' and payload.isdecimal() else None}
                 for ident,kind,payload in db.execute("SELECT id,kind,payload FROM commands WHERE kind IN ('play','stop','play-recording') ORDER BY id DESC LIMIT 8")]
    return {'last_command_sequence':row[0] if row else 0,'pending_playback_commands':pending}


def summary(samples):
    good=[v for v in samples if isinstance(v.get('rss_mib'),(int,float))]
    result={'samples':len(samples),'rss_first_mib':good[0]['rss_mib'] if good else None,'rss_last_mib':good[-1]['rss_mib'] if good else None,
      'rss_max_mib':max(v['rss_mib'] for v in good) if good else None,
      'maximum_temperature_c':max((v['temperature_c'] for v in samples if isinstance(v.get('temperature_c'),(int,float))),default=None),
      'temperature_subject':'desktop host; not Pi qualification'}
    if len(good)>=2:
        x=[v['elapsed_seconds']/3600 for v in good];y=[v['rss_mib'] for v in good];mx=statistics.mean(x);my=statistics.mean(y)
        denominator=sum((v-mx)**2 for v in x)
        result['rss_trend_mib_per_hour']=round(sum((a-mx)*(b-my) for a,b in zip(x,y))/denominator,3) if denominator else None
    else:result['rss_trend_mib_per_hour']=None
    result['memory_leak_conclusion']='not_established_by_smoke; review long-run trend after warmup'
    return result


class Events:
    """Count observed bounded diagnostic records across inode-preserving rotation."""
    def __init__(self,profile):self.profile=Path(profile);self.offsets={};self.counts=collections.Counter();self.tune=[]
    def scan(self,prime=False):
        present=set()
        for name in ('events.previous.jsonl','events.jsonl'):
            path=self.profile/name
            try:
                if path.is_symlink():continue
                st=path.stat()
                if st.st_size>1024*1024:continue
                key=(st.st_dev,st.st_ino);present.add(key);offset=self.offsets.get(key,0)
                if prime:self.offsets[key]=st.st_size;continue
                if offset>st.st_size:offset=0
                with path.open('rb') as stream:stream.seek(offset);raw=stream.read(1024*1024)
                complete=raw.rfind(b'\n')+1
                for line in raw[:complete].splitlines():
                    try:
                        value=json.loads(line);event=value['event'];fields=filtered(event,value['fields'])
                        if fields is None:continue
                        self.counts[event]+=1
                        if 'state' in fields:self.counts[event+':'+fields['state']]+=1
                        if event=='tune_started' and 'elapsed_ms' in fields:self.tune.append(fields['elapsed_ms'])
                    except (ValueError,KeyError,TypeError):continue
                self.offsets[key]=offset+complete
            except OSError:continue
        self.offsets={k:v for k,v in self.offsets.items() if k in present}
        return dict(self.counts)


class Soak:
    def __init__(self,work,output,minutes=5,play_seconds=2):
        self.work,self.profile,self.fixture=guard(work);self.output=Path(output).resolve();self.output.mkdir(parents=True,exist_ok=True)
        self.requested=duration_seconds(minutes);self.play_seconds=max(.1,min(30,float(play_seconds)))
        self.bridge=Bridge(work);self.actor=Journey(work,self.output/'journey-work')
        self.samples=collections.deque(maxlen=2048);self.total_samples=0;self.rss_first=None;self.rss_max=None;self.temp_max=None;self.failures=[];self.total_failures=0;self.cycles=0;self.restarts=0;self.last_pid=None;self.events=Events(self.profile)
        self.activation_trace=collections.deque(maxlen=128);self.attempts=0;self.live_attempts=0;self.live_starts=0;self.phase='not_started';self.begin=None
    def trace(self,phase,activation=False):
        self.phase=phase
        entry={'phase':phase,'cycle_attempt':self.attempts,'elapsed_seconds':round(time.monotonic()-self.begin,3) if self.begin is not None else None}
        if activation:
            native=self.bridge.request({'op':'state','controls':[1101]},timeout=2)
            entry['native_state']=capture_signature(native);entry['favourites_control']={key:native.get('controls',{}).get('1101',{}).get(key) for key in ('size','selected','selected_label','visible','enabled')}
            entry['command_intent']=command_snapshot(self.profile);self.events.scan();entry['event_counts']=dict(self.events.counts)
        self.activation_trace.append(entry);return entry
    def failure_evidence(self):
        evidence={'phase':self.phase}
        try:
            value=self.bridge.request({'op':'state','controls':[1101]},timeout=2)
            evidence['native_state']=capture_signature(value)
            evidence['favourites_control']={key:value.get('controls',{}).get('1101',{}).get(key) for key in ('size','selected','selected_label','visible','enabled')}
            evidence['playback_properties']={key:value.get('properties',{}).get(key) for key in ('current-channel','current-recording','running')}
        except Exception as exc:evidence['native_state_unavailable']=type(exc).__name__
        try:evidence['command_intent']=command_snapshot(self.profile)
        except (OSError,sqlite3.Error) as exc:evidence['command_intent_unavailable']=type(exc).__name__
        try:evidence['failure_metrics']=self.bridge.request({'op':'metrics'},timeout=2)
        except Exception as exc:evidence['failure_metrics_unavailable']=type(exc).__name__
        try:
            with urllib.request.urlopen('http://127.0.0.1:'+str(self.fixture['port'])+'/stats',timeout=1) as response:value=json.loads(response.read(4096))
            evidence['provider_stats']={key:value.get(key) for key in ('active','peak','opened') if type(value.get(key)) is int}
        except Exception as exc:evidence['provider_stats_unavailable']=type(exc).__name__
        self.events.scan();evidence['event_counts']=dict(self.events.counts)
        return evidence
    def players(self):return self.bridge.rpc('Player.GetActivePlayers') or []
    def wait_players(self,wanted,limit=20):
        deadline=time.monotonic()+limit
        while time.monotonic()<deadline:
            if bool(self.players())==wanted:return
            time.sleep(.1)
        raise AssertionError('Synthetic playback did not '+('start' if wanted else 'stop'))
    def cycle(self,deadline):
        self.trace('guide_navigation')
        self.actor.home();self.actor.open_nav(403,'guide',1000);self.actor.key('back');self.actor.home()
        if time.monotonic()>=deadline:return
        self.trace('library_navigation')
        self.actor.open_nav(409,'library',900);self.actor.key('back');self.actor.home()
        if time.monotonic()>=deadline:return
        if self.fixture.get('media_playback_available'):
            self.actor.navigate(1101,'SofaTV.xml');self.trace('live_before_select',activation=True)
            self.live_attempts+=1;self.actor.key('ok');self.trace('live_select_sent',activation=True)
            self.trace('live_wait_start');self.wait_players(True);self.live_starts+=1;self.trace('live_started')
            end=min(deadline,time.monotonic()+self.play_seconds)
            while time.monotonic()<end:time.sleep(min(.1,max(0,end-time.monotonic())))
            self.trace('live_stop_sent');self.bridge.builtin('RunScript(script.sofatv,stop)');self.wait_players(False)
            self.actor.home();self.trace('cycle_complete')
    def run(self):
        begin=time.monotonic();self.begin=begin;deadline=begin+self.requested;consecutive=0;interrupted=False
        self.events.scan(prime=True)
        try:
            while time.monotonic()<deadline:
                try:
                    self.attempts+=1
                    self.cycle(deadline);self.cycles+=1;consecutive=0
                    sample=self.bridge.request({'op':'metrics'});sample['elapsed_seconds']=round(time.monotonic()-begin,3)
                    if self.last_pid is not None and sample.get('pid')!=self.last_pid:self.restarts+=1
                    self.last_pid=sample.get('pid');self.samples.append(sample);self.total_samples+=1
                    if isinstance(sample.get('rss_mib'),(int,float)):
                        if self.rss_first is None:self.rss_first=sample['rss_mib']
                        self.rss_max=max(self.rss_max or 0,sample['rss_mib'])
                    if isinstance(sample.get('temperature_c'),(int,float)):self.temp_max=max(self.temp_max or 0,sample['temperature_c'])
                    self.events.scan()
                except Exception as exc:
                    consecutive+=1;self.total_failures+=1;self.failures.append({'elapsed_seconds':round(time.monotonic()-begin,3),'kind':type(exc).__name__,'message':str(exc)[:1200],'evidence':self.failure_evidence()})
                    self.failures=self.failures[-1000:]
                    if consecutive>=3:break
                self.write(begin,complete=False)
        except KeyboardInterrupt:interrupted=True
        finally:
            try:self.bridge.builtin('RunScript(script.sofatv,stop)')
            except Exception:pass
        self.events.scan();result=self.write(begin,complete=True,interrupted=interrupted)
        return result
    def write(self,begin,complete,interrupted=False):
        elapsed=time.monotonic()-begin;duration_complete=elapsed>=self.requested
        resources=summary(list(self.samples));resources.update(samples_observed=self.total_samples,retained_samples=len(self.samples),
            trend_scope='most recent 2048 samples maximum',rss_first_mib=self.rss_first,rss_max_mib=self.rss_max,maximum_temperature_c=self.temp_max)
        result={'format':1,'kind':'seven-day-desktop-soak' if self.requested>=7*24*3600 else 'native-endurance-smoke',
          'requested_seconds':self.requested,'actual_elapsed_seconds':round(elapsed,3),'completed_requested_duration':duration_complete,
          'seven_day_duration_completed':bool(self.requested>=7*24*3600 and elapsed>=7*24*3600),
          'status':('interrupted' if interrupted else 'failed' if self.total_failures or not duration_complete else 'passed') if complete else 'running',
          'cycles':self.cycles,'failures':self.failures,'failure_count':self.total_failures,'process_restarts_observed':self.restarts,
          'cycle_attempts':self.attempts,'live_activation_attempts':self.live_attempts,'live_playback_starts':self.live_starts,'activation_trace':list(self.activation_trace),
          'confirmed_crashes':'not_inferred_from_timeout; inspect retained native log if a request fails',
          'synthetic_only':True,'live_playback':'exercised' if self.live_starts else 'attempted_no_playback_started' if self.live_attempts else 'not_run_no_synthetic_clip',
          'scenario':self.fixture['scenario'],'fixture_sha256':hashlib.sha256((self.work/'fixture.json').read_bytes()).hexdigest(),
          'resource_summary':resources,'samples':list(self.samples),'diagnostic_events_observed':dict(self.events.counts),
          'tune_median_ms':statistics.median(self.events.tune) if self.events.tune else None,
          'tune_p95_ms':percentile(self.events.tune,.95),'hardware_boot_tested':False,'physical_seven_day_soak':'not_run',
          'scope':'Bounded desktop synthetic UI/player endurance; cannot qualify Pi thermals, Wi-Fi, CEC, real provider or physical power loss.'}
        atomic(self.output/'endurance.json',result);return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True);p.add_argument('--output',required=True)
    p.add_argument('--duration-minutes',type=float,default=5);p.add_argument('--play-seconds',type=float,default=2);a=p.parse_args()
    result=Soak(a.work,a.output,a.duration_minutes,a.play_seconds).run();print(json.dumps(result,indent=2));raise SystemExit(0 if result['status']=='passed' else 1)
