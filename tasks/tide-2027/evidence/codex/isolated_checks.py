"""Codex deterministic interleaving and real-data publication/retirement checks. Linux isolated volume only."""
import gc,json,os,shutil,sys
from pathlib import Path
from unittest.mock import patch
from datetime import datetime
sys.path.insert(0,'/repo/backend')
from app.services import tide_generation as tg,tide_service as ts
from app.api import tide,live_tide
from fastapi import FastAPI
import threading,time,urllib.request,uvicorn
class Client:
    def get(self,path):
        body=json.load(urllib.request.urlopen("http://127.0.0.1:8007"+path,timeout=60))
        return type("Response",(),{"json":lambda self:body})()
ROOT=Path('/work/check'); ROOT.mkdir(); REPO=Path('/repo'); OUT=Path('/out')
shutil.copytree(REPO/'data_lake/validated/japan/tide/jma',ROOT/'data_lake/validated/japan/tide/jma')
(ROOT/'data_lake/registry').mkdir(parents=True)
shutil.copy(REPO/'data_lake/registry/station_master.json',ROOT/'data_lake/registry/station_master.json')
old=next((REPO/'data_lake/_backup').glob('tide_2026_extremes_pre_r1_*/validated'))
live=ROOT/tg.RUNTIME_REL; shutil.copytree(old,live)
t=tg.TideGenerations(ROOT); pins={p.name:tg.sha256_file(p) for p in live.glob('tide_*.jsonl')}
res={}; a=t.publish(['2026','2027'],expected=pins,dry_run=True); b=t.publish(['2026','2027'],replace_years=['2026'],expected=pins,dry_run=True)
res['dry_without_replace']=a; res['dry_with_replace']=b
assert a['files']['tide_extremes_2026.jsonl']['sha256']==pins['tide_extremes_2026.jsonl']
assert b['files']['tide_extremes_2026.jsonl']['sha256']==tg.sha256_file(t.validated/'2026/tide_extremes_2026.jsonl')
x=t.publish(['2026','2027'],expected=pins); assert tg.sha256_file(live/'tide_extremes_2026.jsonl')==pins['tide_extremes_2026.jsonl']; res['actual_without_replace']=x
res['rollback']=t.rollback(x['previous_generation'])
ts._RUNTIME_BASE=live; ts._STATION_MASTER=ROOT/'data_lake/registry/station_master.json'
app=FastAPI();app.include_router(tide.router);app.include_router(live_tide.router);server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=8007,log_level="warning"));threading.Thread(target=server.run,daemon=True).start()
while not server.started:time.sleep(.05)
client=Client()
# Real files: switch after hourly enumeration but before extremes enumeration.
realglob=Path.glob; triggered=False

def interleave(path,pattern):
    global triggered
    if path==live and pattern=='tide_extremes_*.jsonl' and not triggered:
        triggered=True
        res['race_publication']=t.publish(['2026','2027'],replace_years=['2026'],expected=pins)
    return realglob(path,pattern)
with patch.object(Path,'glob',interleave):
    body=client.get('/api/tide/hourly?station=TK&date=2027-01-01').json()
res['mixed_api']=body
assert body['records']==[] and body['extremes']['high_tides'][0]['tide_cm']==163
res['cached_mixed_api']=client.get('/api/tide/hourly?station=TK&date=2027-01-01').json()
assert res['cached_mixed_api']==body
ts.reload(); res['after_reload']=client.get('/api/tide/hourly?station=TK&date=2027-01-01').json();assert len(res['after_reload']['records'])==24
class Fixed(datetime):
    @classmethod
    def now(cls,tz=None):
        d=datetime.fromisoformat('2027-01-02T12:00:00+09:00');return d.astimezone(tz) if tz else d.replace(tzinfo=None)
for m in [ts,tide,live_tide]: m.datetime=Fixed
before={c:client.get(f'/api/live/tide/stations/{c}').json() for c in ['TK','QS']}
res['retire']=t.publish(['2027'],retire_years=['2026']); ts.reload()
after={c:client.get(f'/api/live/tide/stations/{c}').json() for c in ['TK','QS']}
assert before==after and all(len(x['records'])==72 for x in after.values())
res['jan2_before_after_identical']=True;res['jan2_api']=after
res['past_api']=client.get('/api/tide/hourly?station=TK&date=2026-12-31').json(); assert res['past_api']['records']==[] and res['past_api']['extremes'] is None
res['retained']=t.status();assert any(g['years']==['2026','2027'] for g in res['retained']['retained'])
res['restore']=t.rollback(res['retire']['previous_generation']);ts.reload();assert len(client.get('/api/tide/hourly?station=TK&date=2026-12-31').json()['records'])==24
# Separate publisher process holds the real lock while copying, then is killed.
import multiprocessing,signal
before=tg.verify_generation(live);parent,child=multiprocessing.Pipe()
def interrupted_publish():
    original=tg._copy_verified
    def paused(*a,**k):
        original(*a,**k);child.send('copy_complete');child.recv()
    tg._copy_verified=paused
    t.publish(['2027'],retire_years=['2026'])
p=multiprocessing.get_context('fork').Process(target=interrupted_publish);p.start()
assert parent.poll(30) and parent.recv()=='copy_complete'
try:
    tg.TideGenerations(ROOT,lock_timeout_s=.1).publish(['2027'],retire_years=['2026'])
    raise AssertionError('second writer admitted')
except tg.TideGenerationError as e:
    assert 'busy' in str(e);res['concurrent_real_process']=str(e)
os.kill(p.pid,signal.SIGKILL);p.join(10);assert p.exitcode==-signal.SIGKILL
assert tg.verify_generation(live)==before
res['killed_during_copy_preserved_generation']=before['generation_id']
# Kill immediately after the real exchange syscall: new generation and old backup survive.
def killed_after_exchange():
    original=tg._exchange
    def die(*a,**k):original(*a,**k);os.kill(os.getpid(),signal.SIGKILL)
    tg._exchange=die;t.publish(['2027'],retire_years=['2026'])
p=multiprocessing.get_context('fork').Process(target=killed_after_exchange);p.start();p.join(30);assert p.exitcode==-signal.SIGKILL
assert tg.verify_generation(live)['years']==['2027']
res['kill_after_exchange_restore']=t.rollback(before['generation_id']);assert tg.verify_generation(live)==before
# A synthetic pair makes byte-generation mixing directly distinguishable, still using real RENAME_EXCHANGE.
a_dir=ROOT/'synthetic_a';b_dir=ROOT/'synthetic_b';a_dir.mkdir();b_dir.mkdir()
for d,n in [(a_dir,1),(b_dir,2)]:
    (d/'tide_hourly_2027.jsonl').write_text(json.dumps({'station':'TK','datetime':'2027-01-01T00:00:00+09:00','tide_cm':n})+'\n')
    (d/'tide_extremes_2027.jsonl').write_text(json.dumps({'station':'TK','date':'2027-01-01','high_tides':[{'time':'2027-01-01T10:00:00+09:00','tide_cm':n}],'low_tides':[]})+'\n')
realopen=Path.open; flipped=False

def open_interleave(p,*a,**kw):
    global flipped
    if p==a_dir/'tide_extremes_2027.jsonl' and not flipped:
        flipped=True;tg._exchange(a_dir,b_dir)
    return realopen(p,*a,**kw)
ts._RUNTIME_BASE=a_dir;ts._hourly_index={};ts._extremes_index={}
with patch.object(Path,'open',open_interleave):
    res['synthetic_mixed_api']=client.get('/api/tide/hourly?station=TK&date=2027-01-01').json()
assert res['synthetic_mixed_api']['records'][0]['tide_cm']==1 and res['synthetic_mixed_api']['extremes']['high_tides'][0]['tide_cm']==2
(OUT/'isolated_checks.json').write_text(json.dumps(res,indent=2,ensure_ascii=False))
print('PASS reproduction: mixed generation confirmed; replace-year, retirement and restore assertions passed')
