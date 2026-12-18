"""Independent aggregation of raw cgroup samples and HTTP probe measurements."""
import json,statistics,sys
from pathlib import Path
p=Path(sys.argv[1]);samples=[json.loads(l) for l in (p/'samples.jsonl').open()];out={'unit':'MiB (2**20 bytes)','sample_interval_seconds':0.2,'conditions':{}}
for name in ['A','B','C','A2','C2','D']:
    if not (p/f'{name}.json').exists():continue
    raw=json.loads((p/f'{name}.json').read_text());steady=[s for s in samples if s['phase']==name+':steady'];switch=[s for s in samples if s['phase'].split(':')[0]==name and s['phase'].split(':')[-1] in ['publish','rollback','before_restart','restart','tide']]
    v={'process_rss':raw['steady']['pid1_rss_mb'],'process_peak_rss':raw['steady']['pid1_peak_rss_mb'],'startup_peak':raw['before_tide']['cgroup_peak_mb'],'first_load_peak':raw['after_first_tide']['cgroup_peak_mb'],'first_request_ms':raw['first_call_ms'],'cached_median_ms':raw['cached_ms_median'],'cached_p95_ms':raw['cached_ms_p95'],'samples':len(steady)}
    for key in ['anon','cur','file','swap']:
        v['public_'+key]=round(statistics.median(s['c']['public'][key] for s in steady)/2**20,2)
        v['stack_'+key]=round(statistics.median(sum(c[key] for c in s['c'].values() if c) for s in steady)/2**20,2)
        v['switch_peak_stack_'+key]=round(max(sum(c[key] for c in s['c'].values() if c) for s in switch)/2**20,2)
    v['vm_used']=round(statistics.median(s['vm']['used'] for s in steady)/2**20,2)
    v['vm_swap_used']=round(max(s['vm']['swap_used'] for s in steady)/2**20,2)
    v['publisher_peak']=round(max([c['peak'] for s in switch if (c:=s['c'].get('publisher'))] or [0])/2**20,2)
    out['conditions'][name]=v
if all(x in out['conditions'] for x in ['A','C','A2','C2']):
    out['rss_delta_C_minus_A']=round(statistics.mean(out['conditions'][n]['process_rss'] for n in ['C','C2'])-statistics.mean(out['conditions'][n]['process_rss'] for n in ['A','A2']),2)
if 'D' in out['conditions']:out['retirement_rss_delta_D_minus_C']=round(out['conditions']['D']['process_rss']-out['conditions']['C']['process_rss'],2)
(p.parent/(p.name+'_independent_analysis.json')).write_text(json.dumps(out,indent=2));print(json.dumps(out,indent=2))
