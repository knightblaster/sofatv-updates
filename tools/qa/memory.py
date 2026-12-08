#!/usr/bin/env python3
"""Analyze recorded native memory evidence; never launches Kodi or forces GC.

Input schema sofatv-memory-run-v1 uses monotonic elapsed_seconds, HOST pid and
start_ticks, MiB memory metrics, and complete serial cycle intervals. A
quiescent sample means stable post-Stop Home, no player/recording/queued play
or provider video connection, for at least policy.quiescence_seconds.

Required metadata: started_at_utc, complete, workload_id, policy_sha256,
source_before/source_after, forced_gc, heap_trim, process_restarts,
functional_failures, allocator_environment_before/after, and runtime
{kodi_version,python_version,libc,architecture}. Fingerprints are a SHA256 or
a nonempty map of source file names to SHA256. Lifecycle fields are numeric
counts, never inferred zeros when the native probe could not measure them.
"""
from pathlib import Path
import argparse,datetime as dt,hashlib,json,math,statistics

MAX_FILE_BYTES=32*1024*1024
MAX_SAMPLES=20000
MAX_CYCLES=20000
METRICS=('rss_mib','pss_mib','private_dirty_mib')
LIFECYCLES=('fds','threads','children','interpreters')


def number(value):
    return type(value) in (int,float) and math.isfinite(value)


def utc(value):
    if not isinstance(value,str):raise ValueError('An aware timestamp string is required.')
    result=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:raise ValueError('UTC timestamps must include an offset.')
    return result


def fingerprint(value):
    def sha(text):return isinstance(text,str) and len(text)==64 and all(c in '0123456789abcdef' for c in text.lower())
    return sha(value) or isinstance(value,dict) and bool(value) and all(isinstance(k,str) and sha(v) for k,v in value.items())


def validate_policy(policy):
    if not isinstance(policy,dict):raise ValueError('Expected a policy object.')
    if policy.get('schema')!='sofatv-memory-policy-v1':raise ValueError('Unsupported policy schema.')
    utc(policy['created_at_utc'])
    for key in ('warmup_seconds','minimum_measurement_seconds','minimum_complete_cycles','sample_interval_seconds',
                'maximum_sample_gap_seconds','minimum_sample_coverage','quiescence_seconds','late_window_seconds',
                'endpoint_median_window_seconds','maximum_late_growth_mib','maximum_late_growth_fraction',
                'maximum_late_slope_mib_per_minute'):
        if not number(policy.get(key)) or policy[key]<0:raise ValueError('Invalid policy value: '+key)
    if policy['warmup_seconds']!=600 or policy['minimum_measurement_seconds']<3600 or policy['minimum_complete_cycles']<120:
        raise ValueError('Acceptance v1 requires fixed600s warmup, at least3600s measured and120 complete cycles.')
    if not 0<policy['sample_interval_seconds']<=policy['maximum_sample_gap_seconds']:raise ValueError('Invalid sampling policy.')
    if not 0<policy['minimum_sample_coverage']<=1 or policy['late_window_seconds']<1800:raise ValueError('Insufficient coverage or late window.')
    if not 0<policy['endpoint_median_window_seconds']<=policy['late_window_seconds']/2 or policy['quiescence_seconds']<10:
        raise ValueError('Invalid quiescent median policy.')
    if not set(METRICS)<=set(policy.get('memory_metrics',[])):raise ValueError('RSS, PSS and private dirty are required.')
    tolerances=policy.get('required_lifecycle_tolerances',{})
    if not set(LIFECYCLES)<=set(tolerances) or any(type(v) is not int or v<0 for v in tolerances.values()):raise ValueError('Invalid lifecycle policy.')
    if not isinstance(policy.get('workload_id'),str) or not policy['workload_id']:raise ValueError('A workload identity is required.')


def linear_slope(rows,key):
    xs=[r['elapsed_seconds']/60 for r in rows];ys=[r[key] for r in rows]
    xm,ym=statistics.mean(xs),statistics.mean(ys);den=sum((x-xm)**2 for x in xs)
    return sum((x-xm)*(y-ym) for x,y in zip(xs,ys))/den if den else None


def interval_summary(rows,key,endpoint):
    if len(rows)<2:return None
    first,last=rows[0]['elapsed_seconds'],rows[-1]['elapsed_seconds']
    beginning=[r[key] for r in rows if r['elapsed_seconds']<=first+endpoint]
    ending=[r[key] for r in rows if r['elapsed_seconds']>=last-endpoint]
    base=statistics.median(beginning);final=statistics.median(ending)
    return {'samples':len(rows),'observed_seconds':round(last-first,3),'baseline_median_mib':round(base,6),
            'final_median_mib':round(final,6),'growth_mib':round(final-base,6),
            'slope_mib_per_minute':linear_slope(rows,key),'endpoint_sample_counts':[len(beginning),len(ending)]}


def analyze(run,policy,policy_sha256):
    """Return passed, failed, or incomplete; missing data never earns a pass."""
    checks=[];details={}
    def check(name,status,detail):checks.append({'name':name,'status':status,'detail':detail})
    def required(name,present,valid=True,detail=None):
        check(name,'incomplete' if not present else 'passed' if valid else 'failed',detail)
    def result():
        status='failed' if any(c['status']=='failed' for c in checks) else 'incomplete' if any(c['status']=='incomplete' for c in checks) else 'passed'
        return {'schema':'sofatv-memory-result-v1','status':status,'qualified':status=='passed',
                'policy_id':policy.get('policy_id') if isinstance(policy,dict) else None,'policy_sha256':policy_sha256,'checks':checks,**details,
                'scope':'Bounded desktop memory evidence for the declared workload/runtime; not proof of zero leaks or Pi/seven-day qualification.',
                'physical_pi_tested':False,'seven_day_qualified':False}
    try:validate_policy(policy)
    except (ValueError,KeyError,TypeError) as exc:
        check('policy','failed',str(exc));return result()
    if not isinstance(run,dict):check('input','failed','Expected a JSON object.');return result()
    if run.get('schema')!='sofatv-memory-run-v1':
        check('canonical_evidence','incomplete','Legacy/unknown input lacks the fixed warmup, lifecycle and quiescent protocol.')
        samples=run.get('samples',[])
        values=[r.get('rss_mib') for r in samples if isinstance(r,dict) and number(r.get('rss_mib'))]
        if values:details['legacy_observation']={'rss_first_mib':values[0],'rss_last_mib':values[-1],'rss_growth_mib':values[-1]-values[0],
            'reported_elapsed_seconds':run.get('actual_elapsed_seconds'),'interpretation':'Observed growth requires attribution; cold/short samples cannot establish a post-warmup plateau or a leak.'}
        check('measurement_duration','incomplete','At least600s warmup plus3600s measured data are required.')
        return result()
    required('policy_identity','policy_sha256' in run,run.get('policy_sha256')==policy_sha256,'Policy bytes must match the version fixed before the run.')
    try:
        declared=utc(run['started_at_utc'])>=utc(policy['created_at_utc'])
        check('policy_predeclared','passed' if declared else 'failed','Policy must exist before candidate endurance begins.')
    except (KeyError,TypeError,ValueError):check('policy_predeclared','incomplete','Missing/invalid aware started_at_utc.')
    required('workload','workload_id' in run,run.get('workload_id')==policy['workload_id'],run.get('workload_id'))
    check('completed_record','passed' if run.get('complete') is True else 'incomplete' if run.get('complete') in (None,False) else 'failed','A running/truncated record is not final evidence.')
    for flag in ('forced_gc','heap_trim'):
        required(flag,flag in run,type(run.get(flag)) is bool and run[flag] is False,'Explicit false is required.')
    for counter in ('process_restarts','functional_failures'):
        required(counter,counter in run,type(run.get(counter)) is int and run[counter]==0,'No restarted process or failed functional cycle may be hidden.')
    source_present=fingerprint(run.get('source_before')) and fingerprint(run.get('source_after'))
    required('source_frozen',source_present,run.get('source_before')==run.get('source_after'),'Before/after source fingerprints must match.')
    before,after=run.get('allocator_environment_before'),run.get('allocator_environment_after')
    environment_present=isinstance(before,dict) and isinstance(after,dict) and 'MALLOC_ARENA_MAX' in before and 'MALLOC_ARENA_MAX' in after
    required('allocator_configuration',environment_present,before==after,{'before_arena_max':before.get('MALLOC_ARENA_MAX') if isinstance(before,dict) else None,'after_arena_max':after.get('MALLOC_ARENA_MAX') if isinstance(after,dict) else None})
    runtime=run.get('runtime',{})
    runtime_keys=('kodi_version','python_version','libc','architecture')
    required('runtime_identity',isinstance(runtime,dict) and all(isinstance(runtime.get(k),str) and runtime[k] for k in runtime_keys),True,{k:runtime.get(k) for k in runtime_keys} if isinstance(runtime,dict) else None)
    samples,cycles=run.get('samples'),run.get('cycles')
    if not isinstance(samples,list) or not isinstance(cycles,list):
        check('recorded_samples_and_cycles','incomplete','Both lists are required.');return result()
    if len(samples)>MAX_SAMPLES or len(cycles)>MAX_CYCLES:
        check('bounded_input','failed','Evidence exceeds the sample/cycle limit.');return result()
    if not samples:check('recorded_samples','incomplete','No memory samples.');return result()
    previous=-1;identities=set();missing_identity=0;missing_memory=0;missing_quiescent=0
    for row in samples:
        if not isinstance(row,dict) or not number(row.get('elapsed_seconds')) or row['elapsed_seconds']<0 or row['elapsed_seconds']<=previous:
            check('sample_order','failed','Sample times must be finite, nonnegative and strictly increasing.');return result()
        previous=row['elapsed_seconds']
        if type(row.get('pid')) is int and row['pid']>0 and type(row.get('start_ticks')) is int and row['start_ticks']>0:identities.add((row['pid'],row['start_ticks']))
        else:missing_identity+=1
        for metric in METRICS:
            if metric not in row or row[metric] is None:missing_memory+=1
            elif not number(row[metric]) or row[metric]<0:
                check('memory_values','failed','Negative/nonfinite/non-numeric '+metric);return result()
        if 'quiescent' not in row or type(row['quiescent']) is not bool:missing_quiescent+=1
    required('quiescent_flags',not missing_quiescent,True,{'missing_boolean_flags':missing_quiescent})
    required('same_process_identity',not missing_identity,len(identities)==1,{'identities':[list(v) for v in sorted(identities)],'missing_samples':missing_identity})
    if len(identities)>1:check('process_changed','failed','PID reuse/restart is not one sustained process.')
    required('memory_metrics_complete',not missing_memory,True,{'missing_metric_values':missing_memory})
    warm=policy['warmup_seconds'];end=samples[-1]['elapsed_seconds'];measured=[r for r in samples if r['elapsed_seconds']>=warm]
    duration=max(0,end-warm)
    check('measurement_duration','passed' if duration>=policy['minimum_measurement_seconds'] else 'incomplete',{'warmup_seconds':warm,'measured_seconds':duration,'required_measured_seconds':policy['minimum_measurement_seconds']})
    if samples[0]['elapsed_seconds']>policy['sample_interval_seconds']:check('warmup_observed','incomplete','Sampling began after the declared warmup start.')
    else:check('warmup_observed','passed','Cold-to-warmup boundary retained.')
    if len(measured)>=2:
        gaps=[b['elapsed_seconds']-a['elapsed_seconds'] for a,b in zip(measured,measured[1:])]
        gaps += [max(0,measured[0]['elapsed_seconds']-warm)]
        coverage=min(1,len(measured)/(duration/policy['sample_interval_seconds']+1))
        enough=max(gaps)<=policy['maximum_sample_gap_seconds'] and coverage>=policy['minimum_sample_coverage']
        check('sample_coverage','passed' if enough else 'incomplete',{'coverage':coverage,'maximum_gap_seconds':max(gaps)})
    else:check('sample_coverage','incomplete','Too few measured samples.')
    seen=set();qualified=[];last_end=-1
    for cycle in cycles:
        if not isinstance(cycle,dict) or 'id' not in cycle or str(cycle['id']) in seen:
            check('cycle_intervals','failed','Cycle identities must be unique.');return result()
        seen.add(str(cycle['id']));start,stop=cycle.get('started_seconds'),cycle.get('completed_seconds')
        if not number(start) or not number(stop) or start<0 or stop<=start or start<last_end:
            check('cycle_intervals','failed','Cycles must be finite, serial, nonoverlapping intervals.');return result()
        last_end=stop
        if cycle.get('complete') is True and start>=warm and stop<=end:qualified.append(cycle)
    check('complete_original_cycles','passed' if len(qualified)>=policy['minimum_complete_cycles'] else 'incomplete',{'qualified_cycles':len(qualified),'required':policy['minimum_complete_cycles']})
    quiet=[r for r in measured if r.get('quiescent') is True and number(r.get('quiescent_seconds')) and r['quiescent_seconds']>=policy['quiescence_seconds'] and all(number(r.get(k)) for k in METRICS)]
    quiet_cycles=sum(any(c['started_seconds']<=r['elapsed_seconds']<=c['completed_seconds'] for r in quiet) for c in qualified)
    check('cycle_quiescent_coverage','passed' if quiet_cycles==len(qualified) and qualified else 'incomplete',{'complete_cycles_with_quiescent_sample':quiet_cycles,'complete_cycles':len(qualified)})
    details['evidence_counts']={'samples':len(samples),'measured_samples':len(measured),'quiescent_samples':len(quiet),'qualified_cycles':len(qualified)}
    midpoint=warm+duration/2
    half_counts=[sum(c['started_seconds']<midpoint for c in qualified),sum(c['started_seconds']>=midpoint for c in qualified)]
    check('workload_in_both_halves','passed' if all(half_counts) else 'incomplete',{'complete_cycles_by_half':half_counts})
    if len(quiet)<3:
        check('quiescent_evidence','incomplete','At least three measured post-Stop quiescent samples are required.');return result()
    endpoint=policy['endpoint_median_window_seconds'];late_start=end-policy['late_window_seconds']
    late=[r for r in quiet if r['elapsed_seconds']>=late_start]
    sections={'measurement':quiet,'first_half':[r for r in quiet if r['elapsed_seconds']<midpoint],
              'second_half':[r for r in quiet if r['elapsed_seconds']>=midpoint],'late_window':late}
    details['memory']={metric:{name:interval_summary(rows,metric,endpoint) for name,rows in sections.items()} for metric in METRICS}
    late_complete=duration>=policy['late_window_seconds'] and len(late)>=3 and late[0]['elapsed_seconds']<=late_start+endpoint and late[-1]['elapsed_seconds']>=end-endpoint
    if not late_complete:check('late_window_coverage','incomplete','A full late window with quiescent endpoints is required.')
    else:
        check('late_window_coverage','passed',{'start_seconds':late_start,'end_seconds':end,'samples':len(late)})
        for metric in METRICS:
            value=details['memory'][metric]['late_window'];budget=max(policy['maximum_late_growth_mib'],value['baseline_median_mib']*policy['maximum_late_growth_fraction'])
            check(metric+'_late_growth','passed' if value['growth_mib']<=budget else 'failed',{'growth_mib':value['growth_mib'],'maximum_growth_mib':budget})
            slope=value['slope_mib_per_minute']
            check(metric+'_late_slope','passed' if slope is not None and slope<=policy['maximum_late_slope_mib_per_minute'] else 'failed',{'slope_mib_per_minute':slope,'maximum':policy['maximum_late_slope_mib_per_minute']})
    initial=[r for r in quiet if r['elapsed_seconds']<=warm+endpoint];final=[r for r in quiet if r['elapsed_seconds']>=end-endpoint]
    details['lifecycles']={}
    for name,tolerance in policy['required_lifecycle_tolerances'].items():
        valid=lambda r:isinstance(r.get('lifecycle'),dict) and type(r['lifecycle'].get(name)) is int and r['lifecycle'][name]>=0
        if not initial or not final or not all(valid(r) for r in quiet):
            check('lifecycle_'+name,'incomplete','Required baseline/final counts are unavailable.');continue
        first=statistics.median(r['lifecycle'][name] for r in initial);last=statistics.median(r['lifecycle'][name] for r in final)
        details['lifecycles'][name]={'baseline_median':first,'final_median':last,'growth':last-first,'allowed_growth':tolerance}
        check('lifecycle_'+name,'passed' if last-first<=tolerance else 'failed',details['lifecycles'][name])
    details['optional_lifecycles']={name:'recorded' if all(isinstance(r.get('lifecycle'),dict) and type(r['lifecycle'].get(name)) is int for r in quiet) else 'not_measured' for name in policy.get('optional_lifecycle_counts',[])}
    return result()


def read_json(path):
    path=Path(path)
    if not path.is_file() or path.stat().st_size>MAX_FILE_BYTES:raise ValueError('Missing/oversized evidence file.')
    return json.loads(path.read_text())


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--input',required=True);parser.add_argument('--policy',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args();policy_path=Path(args.policy)
    if policy_path.stat().st_size>65536:raise ValueError('Policy exceeds64KiB.')
    policy_bytes=policy_path.read_bytes()
    result=analyze(read_json(args.input),json.loads(policy_bytes),hashlib.sha256(policy_bytes).hexdigest())
    Path(args.output).write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
    return 0 if result['status']=='passed' else 2 if result['status']=='incomplete' else 1


if __name__=='__main__':raise SystemExit(main())
