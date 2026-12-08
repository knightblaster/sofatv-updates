"""Recorded workload evidence must detect retention and missing qualification.

These are synthetic traces of distinct lifetime/resource behaviors, not native
memory measurements. The native runner supplies the actual acceptance evidence.
"""
from pathlib import Path
import copy,json,sys,unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.qa.memory import analyze

SHA='a'*64

def policy():
    return {'schema':'sofatv-memory-policy-v1','policy_id':'fixed-before-run',
      'created_at_utc':'2026-12-08T00:00:00+00:00','workload_id':'full-original-cycle',
      'warmup_seconds':600,'minimum_measurement_seconds':3600,'minimum_complete_cycles':120,
      'sample_interval_seconds':5,'maximum_sample_gap_seconds':15,'minimum_sample_coverage':.95,
      'quiescence_seconds':10,'late_window_seconds':1800,'endpoint_median_window_seconds':60,
      'memory_metrics':['rss_mib','pss_mib','private_dirty_mib'],
      'maximum_late_growth_mib':16,'maximum_late_growth_fraction':.03,'maximum_late_slope_mib_per_minute':.1,
      'required_lifecycle_tolerances':{'fds':2,'threads':2,'children':0,'interpreters':0},
      'optional_lifecycle_counts':['windows','monitors']}


def evidence():
    samples=[]
    for second in range(0,4201,5):
        samples.append({'elapsed_seconds':second,'pid':100,'start_ticks':123,
          'rss_mib':300,'pss_mib':200,'private_dirty_mib':150,
          'quiescent':True,'quiescent_seconds':15,
          'lifecycle':{'fds':40,'threads':30,'children':0,'interpreters':4}})
    return {'schema':'sofatv-memory-run-v1','started_at_utc':'2026-12-08T01:00:00+00:00',
      'complete':True,'policy_sha256':SHA,'workload_id':'full-original-cycle',
      'source_before':{'addons/product.py':SHA},'source_after':{'addons/product.py':SHA},
      'allocator_environment_before':{'MALLOC_ARENA_MAX':'2'},'allocator_environment_after':{'MALLOC_ARENA_MAX':'2'},
      'forced_gc':False,'heap_trim':False,'process_restarts':0,'functional_failures':0,
      'runtime':{'kodi_version':'20.5','python_version':'3.11','libc':'glibc 2.39','architecture':'x86_64'},
      'samples':samples,'cycles':[{'id':i,'started_seconds':600+i*30,'completed_seconds':630+i*30,'complete':True} for i in range(120)]}


class MemoryAcceptanceTests(unittest.TestCase):
    def assess(self,run=None,p=None):return analyze(evidence() if run is None else run,policy() if p is None else p,SHA)
    def check_status(self,result,name,status):
        self.assertEqual(next(c['status'] for c in result['checks'] if c['name']==name),status,result)
    def test_full_plateau_with_all_lifecycle_counts_qualifies_desktop_only(self):
        result=self.assess();self.assertEqual(result['status'],'passed')
        self.assertFalse(result['physical_pi_tested']);self.assertFalse(result['seven_day_qualified'])
        self.assertEqual(result['optional_lifecycles'],{'windows':'not_measured','monitors':'not_measured'})
    def test_fixed_cold_warmup_can_grow_before_a_sustained_plateau(self):
        run=evidence()
        for row in run['samples']:
            if row['elapsed_seconds']<600:
                for key in ('rss_mib','pss_mib','private_dirty_mib'):row[key]*=row['elapsed_seconds']/600
        self.assertEqual(self.assess(run)['status'],'passed')
        p=policy();p['warmup_seconds']=1200
        self.check_status(self.assess(run,p),'policy','failed')
    def test_short_legacy_rc1_growth_is_incomplete_not_a_no_leak_pass(self):
        result=self.assess({'samples':[{'rss_mib':300},{'rss_mib':700}],'actual_elapsed_seconds':300})
        self.assertEqual(result['status'],'incomplete');self.assertEqual(result['legacy_observation']['rss_growth_mib'],400)
    def test_duration_comes_from_samples_and_complete_cycles_not_claimed_counters(self):
        run=evidence();run['samples']=run['samples'][:61];run['claimed_seconds']=4200;run['claimed_cycles']=120
        result=self.assess(run);self.assertEqual(result['status'],'incomplete')
        self.check_status(result,'measurement_duration','incomplete');self.check_status(result,'complete_original_cycles','incomplete')
    def test_running_record_and_119_cycles_are_incomplete(self):
        for changed in ('complete','cycles'):
            run=evidence()
            if changed=='complete':run['complete']=False
            else:run['cycles'].pop()
            self.assertEqual(self.assess(run)['status'],'incomplete')
    def test_cycles_crossing_warmup_do_not_count(self):
        run=evidence();run['cycles'][0]['started_seconds']=590
        self.check_status(self.assess(run),'complete_original_cycles','incomplete')
    def test_early_work_then_a_long_idle_period_cannot_qualify(self):
        run=evidence()
        for i,cycle in enumerate(run['cycles']):cycle.update(started_seconds=600+i*5,completed_seconds=605+i*5)
        self.check_status(self.assess(run),'workload_in_both_halves','incomplete')
    def test_retained_memory_staircase_fails_each_actual_metric(self):
        run=evidence()
        for row in run['samples']:
            growth=max(0,(row['elapsed_seconds']-600)//30)*.5
            for key in ('rss_mib','pss_mib','private_dirty_mib'):row[key]+=growth
        result=self.assess(run);self.assertEqual(result['status'],'failed')
        for key in ('rss_mib','pss_mib','private_dirty_mib'):
            self.check_status(result,key+'_late_growth','failed');self.check_status(result,key+'_late_slope','failed')
    def test_shared_rss_cannot_hide_private_retention(self):
        run=evidence()
        for row in run['samples']:row['private_dirty_mib']+=max(0,row['elapsed_seconds']-600)/60
        result=self.assess(run);self.check_status(result,'rss_mib_late_slope','passed')
        self.check_status(result,'private_dirty_mib_late_slope','failed')
    def test_active_playback_peaks_are_not_mistaken_for_retained_quiescent_memory(self):
        run=evidence()
        for row in run['samples']:
            if row['elapsed_seconds']%30<15:
                row['quiescent']=False
                for key in ('rss_mib','pss_mib','private_dirty_mib'):row[key]+=800
        self.assertEqual(self.assess(run)['status'],'passed')
    def test_same_pid_with_new_start_ticks_is_a_restart(self):
        for key in ('pid','start_ticks'):
            run=evidence();run['samples'][-1][key]+=1
            self.check_status(self.assess(run),'process_changed','failed')
    def test_forced_gc_trim_restarts_and_functional_failures_invalidate_evidence(self):
        for key,value in (('forced_gc',True),('heap_trim',True),('process_restarts',1),('functional_failures',1)):
            run=evidence();run[key]=value
            self.assertEqual(self.assess(run)['status'],'failed',key)
        run=evidence();del run['heap_trim'];self.assertEqual(self.assess(run)['status'],'incomplete')
    def test_source_allocator_policy_and_workload_provenance_must_match(self):
        mutations=[('source_after',{'addons/product.py':'b'*64}),('allocator_environment_after',{'MALLOC_ARENA_MAX':'4'}),
                   ('policy_sha256','b'*64),('started_at_utc','2026-12-07T23:59:00+00:00'),('workload_id','easier-idle-control')]
        for key,value in mutations:
            run=evidence();run[key]=value;self.assertEqual(self.assess(run)['status'],'failed',key)
    def test_sparse_or_missing_measured_data_cannot_qualify(self):
        for kind in ('gap','memory','lifecycle','quiescent','no-cycle-idle'):
            run=evidence()
            if kind=='gap':del run['samples'][200:210]
            elif kind=='memory':del run['samples'][200]['pss_mib']
            elif kind=='lifecycle':run['samples'][200]['lifecycle']=None
            elif kind=='quiescent':del run['samples'][200]['quiescent']
            else:
                for row in run['samples']:
                    if 900<=row['elapsed_seconds']<=930:row['quiescent']=False
            self.assertEqual(self.assess(run)['status'],'incomplete',kind)
    def test_lifecycle_retention_is_checked_after_objects_should_have_been_released(self):
        for name,growth in (('fds',3),('threads',3),('children',1),('interpreters',1)):
            run=evidence()
            for row in run['samples']:
                if row['elapsed_seconds']>3000:row['lifecycle'][name]+=growth
            self.check_status(self.assess(run),'lifecycle_'+name,'failed')
    def test_unreliable_python_block_counters_are_diagnostic_not_a_leak_gate(self):
        run=evidence()
        for row in run['samples']:row['diagnostic']={'allocated_blocks':250000+int(row['elapsed_seconds']*1000)}
        self.assertEqual(self.assess(run)['status'],'passed')
    def test_invalid_samples_or_duplicate_cycles_fail_without_crashing(self):
        for kind in ('nan','negative','time','duplicate','nonmonotone-after-missing-flag'):
            run=evidence()
            if kind=='nan':run['samples'][-1]['pss_mib']=float('nan')
            elif kind=='negative':run['samples'][-1]['rss_mib']=-1
            elif kind=='time':run['samples'][-1]['elapsed_seconds']=0
            elif kind=='duplicate':run['cycles'][-1]['id']=0
            else:del run['samples'][1]['quiescent'];run['samples'][-1]['elapsed_seconds']=0
            self.assertEqual(self.assess(run)['status'],'failed',kind)
    def test_report_excludes_unrelated_runtime_or_environment_secrets(self):
        run=evidence();run['runtime']['token']='private-value';run['allocator_environment_before']['TOKEN']='private-value';run['allocator_environment_after']['TOKEN']='private-value'
        self.assertNotIn('private-value',json.dumps(self.assess(run)))
    def test_malformed_metadata_produces_a_result_instead_of_an_uncaught_exception(self):
        for bad in (None,[],17):self.assertEqual(analyze(evidence(),bad,SHA)['status'],'failed')
        for bad in (None,[],17):
            run=evidence();run['started_at_utc']=bad
            self.assertEqual(self.assess(run)['status'],'incomplete')


if __name__=='__main__':unittest.main()
