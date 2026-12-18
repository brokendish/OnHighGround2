import json,os,shutil,subprocess,sys,tempfile,time,urllib.request
from pathlib import Path
from datetime import datetime
ROOT=Path(__file__).resolve().parents[4]; OUT=Path(__file__).resolve().parent
master={s['station_code']:s for s in json.loads((ROOT/'data_lake/registry/station_master.json').read_text())}
children=[]; logs=[]
with tempfile.TemporaryDirectory(prefix='tide-codex-ui-') as tmp:
    tmp=Path(tmp); both=tmp/'both'; retired=tmp/'retired';both.mkdir();retired.mkdir()
    for year in [2026,2027]:
        for p in (ROOT/f'data_lake/validated/japan/tide/jma/{year}').glob('tide_*.jsonl'):
            shutil.copyfile(p,both/p.name)
            if year==2027:shutil.copyfile(p,retired/p.name)
    cases=[]
    dates=['2026-12-31T18:00:00+09:00','2026-12-31T23:59:00+09:00','2027-01-01T00:00:00+09:00','2027-01-02T12:00:00+09:00','2027-01-02T12:00:00+09:00','2027-01-02T00:00:00+09:00','2027-01-02T00:00:00+09:00']
    hs={}; es={}
    for p in both.glob('tide_hourly*'):
        for l in p.open():
            r=json.loads(l)
            if r['station'] in ['TK','QS']:hs[(r['station'],r['datetime'])]=r['tide_cm']
    for p in both.glob('tide_extremes*'):
        for l in p.open():
            r=json.loads(l)
            if r['station'] in ['TK','QS']:
                for kind in ['high','low']:es.setdefault((r['station'],kind),[]).extend(r[kind+'_tides'])
    try:
        for i,now in enumerate(dates):
            port=8870+i; data=retired if i in (4,6) else both
            log=(OUT/f'ui_server_{i}.log').open('w');logs.append(log)
            children.append(subprocess.Popen([sys.executable,str(ROOT/'tasks/tide-2027/evidence/ui/serve.py'),str(port),str(data),now],stdout=log,stderr=log,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}))
            for code in ['TK','QS']:
                s=master[code];case={'port':port,'now':now,'retired':i in (4,6),'code':code,'name':s['name'],'lat':s['lat'],'lon':s['lon'],'cm':str(hs[(code,now[:13]+':00:00+09:00')])}
                for k in ['high','low']:case[k]=next(x for x in sorted(es[(code,k)],key=lambda x:x['time']) if x['time']>now)
                cases.append(case)
        (OUT/'ui_cases.json').write_text(json.dumps(cases,ensure_ascii=False,indent=2))
        for i in range(len(dates)):
            for n in range(100):
                try:urllib.request.urlopen(f'http://127.0.0.1:{8870+i}/',timeout=1);break
                except Exception:time.sleep(.2)
            else:raise RuntimeError('server startup failed')
        result=subprocess.run(['node_modules/.bin/playwright','test','--config',str(OUT/'independent_ui.config.js')],cwd=ROOT)
        sys.exit(result.returncode)
    finally:
        for p in children:p.terminate()
        for p in children:p.wait(timeout=10)
        for f in logs:f.close()
