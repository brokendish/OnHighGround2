"""Independent JMA parser: struct field layout from official readme; no product imports."""
import concurrent.futures, collections, datetime, hashlib, json, struct, urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[4]; OUT=Path(__file__).resolve().parent
master=json.loads((ROOT/'data_lake/registry/station_master.json').read_text()); codes=sorted(s['station_code'] for s in master)
layout=struct.Struct('3s'*24+'2s'*4+('4s3s'*8))
def fetch(pair):
    y,c=pair; url=f'https://www.data.jma.go.jp/kaiyou/data/db/tide/suisan/txt/{y}/{c}.txt'
    p=OUT/'source'/str(y)/f'h{c}.txt'; p.parent.mkdir(exist_ok=True); b=p.read_bytes() if p.exists() else urllib.request.urlopen(url,timeout=60).read(); p.write_bytes(b)
    old=ROOT/f'data_lake/raw/japan/tide/jma/{y}/h{c}.txt'
    return {'year':y,'station':c,'url':url,'sha256':hashlib.sha256(b).hexdigest(),'stored_raw_equal':old.read_bytes()==b}
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool: downloads=list(pool.map(fetch,[(y,c) for y in [2026,2027] for c in codes]))
result={'format_url':'https://www.data.jma.go.jp/kaiyou/db/tide/suisan/readme.html','downloads':downloads,'years':{}}
for year in [2026,2027]:
    hourly=collections.Counter(); events=collections.Counter(); days=collections.Counter(); missing=0; blanks=0; empty=collections.Counter()
    for code in codes:
        for line in (OUT/'source'/str(year)/f'h{code}.txt').read_bytes().splitlines():
            f=layout.unpack(line); yy,mm,dd=map(int,f[24:27]); station=f[27].decode(); assert station==code and 2000+yy==year
            day=datetime.date(year,mm,dd).isoformat(); days[(station,day)]+=1
            for h,value in enumerate(f[:24]):
                value=int(value); missing+=value==999
                hourly[(station,f'{day}T{h:02}:00:00+09:00',None if value==999 else value)]+=1
            for kind,fields in [('high',f[28:36]),('low',f[36:44])]:
                n=0
                for i in range(0,8,2):
                    rawtime,rawcm=fields[i:i+2]; hhmm=int(rawtime[:2])*100+int(rawtime[2:]); cm=int(rawcm)
                    if hhmm==9999:
                        assert cm==999; blanks+=1; continue
                    assert cm!=999 and hhmm//100<24 and hhmm%100<60
                    events[(station,day,kind,f'{day}T{hhmm//100:02}:{hhmm%100:02}:00+09:00',cm)]+=1; n+=1
                if n==0: empty[kind]+=1
    folder=ROOT/f'data_lake/validated/japan/tide/jma/{year}'
    ah=collections.Counter(); ae=collections.Counter(); ad=collections.Counter()
    for line in (folder/f'tide_hourly_{year}.jsonl').open():
        r=json.loads(line); ah[(r['station'],r['datetime'],r['tide_cm'])]+=1
    for line in (folder/f'tide_extremes_{year}.jsonl').open():
        r=json.loads(line); ad[(r['station'],r['date'])]+=1
        for kind in ['high','low']:
            for t in r[kind+'_tides']: ae[(r['station'],r['date'],kind,t['time'],t['tide_cm'])]+=1
    stats={'stations':len(codes),'hourly':sum(hourly.values()),'days':sum(days.values()),'high':sum(n for k,n in events.items() if k[2]=='high'),'low':sum(n for k,n in events.items() if k[2]=='low'),'missing_hourly':missing,'absent_slots':blanks,'no_event_days':dict(empty)}
    for label,a,b in [('hourly',hourly,ah),('events',events,ae),('days',days,ad)]:
        stats[label+'_missing']=sum((a-b).values()); stats[label+'_extra']=sum((b-a).values())
    stats['tokyo_boundary_events']=[k for k in events if k[0]=='TK' and k[1] in ['2026-12-31','2027-01-01']]
    result['years'][str(year)]=stats
(OUT/'source_check.json').write_text(json.dumps(result,indent=2,ensure_ascii=False))
print(json.dumps(result['years'],indent=2)); assert all(x['stored_raw_equal'] for x in downloads)
assert all(s[k]==0 for s in result['years'].values() for k in s if k.endswith(('_missing','_extra')))
