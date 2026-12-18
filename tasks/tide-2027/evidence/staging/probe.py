"""稼働中の public API（container 内 uvicorn, worker 1）へ要求し、応答と cgroup / process のメモリを記録する。"""
import json, sys, time, urllib.request
BASE = "http://127.0.0.1:8000"

def get(path):
    t = time.perf_counter()
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        body = json.load(r)
    return body, round((time.perf_counter() - t) * 1000, 1)

def mem():
    st = dict(l.split(":", 1) for l in open("/proc/1/status") if ":" in l)
    rd = lambda n: int(open(f"/sys/fs/cgroup/{n}").read())
    stat = dict(l.split() for l in open("/sys/fs/cgroup/memory.stat"))
    return {"pid1_rss_mb": round(int(st["VmRSS"].split()[0]) / 1024, 1), "pid1_peak_rss_mb": round(int(st["VmHWM"].split()[0]) / 1024, 1),
            "pid1_swap_mb": round(int(st["VmSwap"].split()[0]) / 1024, 1),
            "cgroup_anon_mb": round(int(stat["anon"]) / 2**20, 1), "cgroup_peak_mb": round(rd("memory.peak") / 2**20, 1)}

CUR = "/api/tide/current?lat=35.65&lon=139.77"
if sys.argv[1] == "--boundary":
    out = {}
    for c, lat, lon in (("TK", 35.65, 139.77), ("QS", 35.45, 139.65)):
        out[c] = {"current": get(f"/api/tide/current?lat={lat}&lon={lon}")[0], "live": get(f"/api/live/tide/stations/{c}")[0],
                  "hourly_default_date": get(f"/api/tide/hourly?station={c}")[0]["date"]}
        out[c]["live"]["records_by_date"] = {}
        for r in out[c]["live"].pop("records"):
            d = out[c]["live"]["records_by_date"]; d[r["datetime"][:10]] = d.get(r["datetime"][:10], 0) + 1
    print(json.dumps(out, ensure_ascii=False, indent=1)); sys.exit()
res = {"label": sys.argv[1], "before_tide": mem()}
first, ms = get(CUR); res["first_call_ms"] = ms; res["after_first_tide"] = mem()
t = sorted(get(CUR)[1] for _ in range(200)); res["cached_ms_median"], res["cached_ms_p95"] = t[100], t[190]
api = {"current": first, "stations": len(get("/api/live/tide/stations")[0]["stations"])}
for c in ("TK", "QS"):
    for d in ("2026-12-31", "2027-01-01"):
        b = get(f"/api/tide/hourly?station={c}&date={d}")[0]
        api[f"{c} {d}"] = {"hourly": len(b["records"]), "first": b["records"][:1], "extremes": b["extremes"]}
res["counts"] = {k: v["hourly"] for k, v in api.items() if isinstance(v, dict) and "hourly" in v}
time.sleep(5); res["steady"] = mem(); res["api"] = api
print(json.dumps(res, ensure_ascii=False, indent=1))
