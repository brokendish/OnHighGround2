"""TIDE-2027-C-R1 最終限定確認 R-01 / R-02。製品 code は変更せず、実 router へ実データの隔離 copy で要求を送る。
使い方: limited_checks.py <backend directory> <validated/japan/tide/jma> <registry/station_master.json> <作業 directory> <出力 JSON> <r01|r02>
_load_stations（地点マスター読込）と _read_index（JSONL 全件の解析 = 重い処理）の呼び出しを数える。"""
import json, logging, os, shutil, sys, time
from pathlib import Path
from unittest import mock
backend, data, master, work, out, part = sys.argv[1:7]
sys.path.insert(0, backend); logging.disable(logging.CRITICAL)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api import live_tide, tide
from app.services import tide_service as s
data, work = Path(data), Path(work); shutil.rmtree(work, ignore_errors=True); work.mkdir(parents=True)
app = FastAPI(); app.include_router(tide.router); app.include_router(live_tide.router)
http = TestClient(app, raise_server_exceptions=False)
R1 = hasattr(s, "consistent_read")
URLS = {"current": "/api/tide/current?lat=35.65&lon=139.77", "stations": "/api/tide/stations", "hourly": "/api/tide/hourly?station=TK&date=2026-12-31",
        "live_stations": "/api/live/tide/stations", "live_detail": "/api/live/tide/stations/TK"}
count = {"stations": 0, "parse": 0, "parse_s": 0.0}
def spy(name, key):
    real = getattr(s, name)
    def f(*a):
        count[key] += 1; t = time.perf_counter()
        try: return real(*a)
        finally:
            if key == "parse": count["parse_s"] += time.perf_counter() - t
    setattr(s, name, f)
spy("_load_stations", "stations")
if R1: spy("_read_index", "parse")
def reset():
    s._stations, s._hourly_index, s._extremes_index, s._loaded_year = [], {}, {}, None
    if R1: s._failed = None
    for k in count: count[k] = 0
def setup(name):
    d = work / name; live = d / "jma"; live.mkdir(parents=True)
    for y in ("2026", "2027"):
        for k in ("hourly", "extremes"): shutil.copyfile(data / y / f"tide_{k}_{y}.jsonl", live / f"tide_{k}_{y}.jsonl")
    record(live); shutil.copyfile(master, d / "station_master.json")
    s._RUNTIME_BASE, s._STATION_MASTER, s._LEGACY_STATION_MASTER = live, d / "station_master.json", d / "none.json"; reset()
    return live, d / "station_master.json"
def record(live): (live / "generation.json").write_text(json.dumps({"files": {p.name: {"bytes": p.stat().st_size} for p in live.glob("tide_*.jsonl")}}))
def get(key):
    r = http.get(URLS[key]); b = r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text
    brief = {"current": lambda: b["available"], "stations": lambda: [len(b["stations"]), sum(x["has_data"] for x in b["stations"])], "hourly": lambda: len(b["records"]),
             "live_stations": lambda: b["count"], "live_detail": lambda: len(b["records"])}
    return {"status": r.status_code, "value": brief[key]() if r.status_code == 200 else b}
def error(key):
    try: TestClient(app).get(URLS[key]); return None
    except Exception as e: return type(e).__name__
res = {"service_sha256": __import__("hashlib").sha256(Path(s.__file__).read_bytes()).hexdigest(), "cases": {}}
good = json.loads(Path(master).read_text())
def edit(f): m = json.loads(json.dumps(good)); f(m); return json.dumps(m)
if part == "r01":
    bad = {"正常": None, "file なし": "MISSING", "壊れた JSON": "[{\"station_code\":", "空 file": "", "UTF-8 でない": b"\xff\xfe\x00", "空配列": "[]", "読取権限なし": "PERM",
           "JSON だが配列でない": json.dumps({"a": 1}), "要素が object でない": '["TK"]', "TK の lat が欠落": edit(lambda m: next(x for x in m if x["station_code"] == "TK").pop("lat")),
           "先頭要素の station_code が欠落": edit(lambda m: m[0].pop("station_code"))}
    for i, (name, v) in enumerate(bad.items()):
        live, mp = setup(f"a{i}")
        if v == "MISSING": mp.unlink()
        elif v == "PERM": mp.chmod(0)
        elif v is not None: mp.write_bytes(v if isinstance(v, bytes) else v.encode())
        c = {}
        for k in URLS: reset(); c[k] = get(k); c[k]["parse"] = count["parse"]
        reset(); c["未処理例外"] = {k: e for k in URLS if (e := error(k))}
        mp.chmod(0o644) if mp.exists() else None
        mp.write_text(json.dumps(good)); c["修復直後（再起動なし）"] = get("live_detail")
        res["cases"][name] = c; shutil.rmtree(live.parent)
    live, mp = setup("warm"); get("live_detail"); mp.write_text("{"); res["cases"]["正常読込後に壊れた JSON へ変化"] = {k: get(k) for k in URLS}; shutil.rmtree(live.parent)
else:
    def tail(p): p.write_bytes(p.read_bytes()[:-20] + b"{broken-json-xxxxx}\n")
    def blank(live, kind):
        for p in live.glob(f"tide_{kind}_*"): p.write_text("")
    def drop_year(live): (live / "tide_extremes_2027.jsonl").unlink(); record(live)
    def wrong_year(live): shutil.copyfile(live / "tide_hourly_2026.jsonl", live / "tide_hourly_2027.jsonl"); record(live)
    cases = {"正常": lambda l, m: None, "JSONL 破損: hourly 2026 の末尾": lambda l, m: tail(l / "tide_hourly_2026.jsonl"),
             "JSONL 破損: extremes 2027 の末尾（最も遅く気付く）": lambda l, m: tail(l / "tide_extremes_2027.jsonl"),
             "必須 file 欠落: generation.json に記録あり": lambda l, m: (l / "tide_extremes_2027.jsonl").unlink(), "必須 file 欠落: 潮位 directory なし": lambda l, m: shutil.rmtree(l),
             "必須 file 欠落: JSONL が 1 つもない": lambda l, m: ([p.unlink() for p in l.glob("tide_*")], record(l)),
             "年度不一致: 毎時 2 年・干満 1 年": lambda l, m: drop_year(l), "年度不一致: 2027 の file の中身が 2026": lambda l, m: wrong_year(l),
             "地点マスター: 壊れた JSON": lambda l, m: m.write_text("{"), "地点マスター: file なし": lambda l, m: m.unlink(),
             "毎時 JSONL が全て 0 byte（干満は正常）": lambda l, m: (blank(l, "hourly"), record(l))}
    for i, (name, f) in enumerate(cases.items()):
        live, mp = setup(f"b{i}"); f(live, mp); t0 = time.perf_counter(); ms = []
        for n in range(20):
            t = time.perf_counter(); r = get("current"); ms.append(round((time.perf_counter() - t) * 1000, 1))
        res["cases"][name] = {"requests": 20, "elapsed_s": round(time.perf_counter() - t0, 2), "available": r["value"], "parse_calls": count["parse"], "parse_s": round(count["parse_s"], 2),
                              "station_master_reads": count["stations"], "first_ms": ms[0], "max_after_first_ms": max(ms[1:])}
        if "extremes 2027 の末尾" in name:  # 破損が続く間、間断なく要求が来た場合の再試行間隔
            reset(); t0 = time.perf_counter(); n = 0; slow = []
            while time.perf_counter() - t0 < 20:
                t = time.perf_counter(); get("current"); e = time.perf_counter() - t; n += 1
                if e > .3: slow.append([round(t - t0, 1), round(e, 2)])
            res["cases"][name]["20 秒間の連続要求"] = {"requests": n, "重い読込 [開始秒, 所要秒]": slow, "parse_s": round(count["parse_s"], 2)}
            from concurrent.futures import ThreadPoolExecutor
            reset(); list(ThreadPoolExecutor(16).map(lambda _: s.get_stations(), range(16))); res["cases"][name]["16 thread 同時の parse_calls"] = count["parse"]
        shutil.rmtree(live.parent, ignore_errors=True)
Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n"); print(json.dumps(res, ensure_ascii=False, indent=1))
