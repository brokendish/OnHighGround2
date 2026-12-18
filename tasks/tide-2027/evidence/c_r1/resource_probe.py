"""container 内から測る。process = PID 1 の RSS / peak RSS、container = cgroup。単位 MiB。"""
import json, os, signal, statistics, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
U = "http://127.0.0.1:8000"; CUR = "/api/tide/current?lat=35.65&lon=139.77"; LIVE = "/api/live/tide/stations/TK"; HR = "/api/tide/hourly?station=TK&date=2026-12-31"
def get(p):
    t = time.perf_counter(); urllib.request.urlopen(U + p, timeout=60).read(); return (time.perf_counter() - t) * 1000
def mem():
    s = dict(l.split(":", 1) for l in open("/proc/1/status") if ":" in l); st = dict(l.split() for l in open("/sys/fs/cgroup/memory.stat"))
    return {"rss": int(s["VmRSS"].split()[0]) / 1024, "peak_rss": int(s["VmHWM"].split()[0]) / 1024, "anon": int(st["anon"]) / 2**20, "cgroup_peak": int(open("/sys/fs/cgroup/memory.peak").read()) / 2**20}
r = {"before_tide": mem()}
if sys.argv[1] == "single": r["first_ms"] = get(CUR)
else:
    with ThreadPoolExecutor(16) as ex: r["first_ms"] = max(ex.map(get, [CUR, LIVE, HR, CUR] * 4))
r["after_first"] = mem()
for n, p in (("current", CUR), ("hourly", HR), ("live", LIVE)):
    x = sorted(get(p) for _ in range(300)); r[f"cached_{n}_ms"] = {"median": statistics.median(x), "p95": x[285]}
time.sleep(3); r["steady"] = mem()
os.kill(1, signal.SIGUSR1)
for _ in range(200):
    time.sleep(.1)
    if os.path.exists("/tmp/reload.json"): break
r["reload"] = json.load(open("/tmp/reload.json")); print(json.dumps(r))
