"""C-F01 の決定的再現。実データ・実 HTTP API・実 renameat2 で、読み込み中の全地点に公開／切り戻しを割り込ませる。
run_race.sh が、同じ script を修正前・修正後の source に対して実行する。結果は /out/<label>.json。"""
import json, logging, shutil, sys, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
label = sys.argv[1]
sys.path.insert(0, "/src/backend")
import uvicorn
from fastapi import FastAPI
from app.api import live_tide, tide
from app.services import tide_generation as tg, tide_service as ts
NOW = datetime.fromisoformat("2026-12-31T18:00:00+09:00")
class Clock(datetime):
    @classmethod
    def now(cls, tz=None): return NOW.astimezone(tz)
for m in (ts, tide, live_tide): m.datetime = Clock
ROOT = Path("/work/p"); V = "data_lake/validated/japan/tide/jma"
for y in ("2026", "2027"): shutil.copytree(f"/data_lake/validated/japan/tide/jma/{y}", ROOT / V / y)
(ROOT / "data_lake/registry").mkdir(parents=True); shutil.copy("/data_lake/registry/station_master.json", ROOT / "data_lake/registry")
shutil.copytree("/old2026", ROOT / tg.RUNTIME_REL)
t = tg.TideGenerations(ROOT); ts._RUNTIME_BASE = t.live; ts._STATION_MASTER = ROOT / "data_lake/registry/station_master.json"
if hasattr(ts, "_RETRY_AFTER_S"): ts._RETRY_AFTER_S = 0.0
app = FastAPI(); app.include_router(tide.router); app.include_router(live_tide.router)
logging.disable(logging.CRITICAL); srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8007, log_level="error")); threading.Thread(target=srv.run, daemon=True).start()
while not srv.started: time.sleep(.02)
PATHS = ["/api/tide/hourly?station=TK&date=2027-01-01", "/api/tide/hourly?station=TK&date=2026-12-31", "/api/tide/current?lat=35.65&lon=139.77", "/api/live/tide/stations/TK"]
def get(p):
    try: return json.load(urllib.request.urlopen("http://127.0.0.1:8007" + p, timeout=60))
    except urllib.error.HTTPError as e: return {"http_status": e.code}
answers = lambda: [get(p) for p in PATHS]
def clear(): ts._stations, ts._hourly_index, ts._extremes_index, ts._loaded_year = [], {}, {}, None

# tide_service の中から file system に触れる直前だけを数え、n 回目に action を割り込ませる
state = {"on": False, "n": 0, "at": None, "action": None}
def audit(ev, args):
    if not state["on"] or ev not in ("open", "os.listdir", "os.scandir"): return
    f = sys._getframe()
    while f and not f.f_code.co_filename.endswith("tide_service.py"): f = f.f_back
    if not f: return
    i = state["n"]; state["n"] += 1
    if i == state["at"]:
        state["on"] = False; state["action"](); state["on"] = True
sys.addaudithook(audit)
def cold(at=None, action=None):
    clear(); state.update(on=True, n=0, at=at, action=action); r = answers(); state["on"] = False; return r

pins = {p.name: tg.sha256_file(p) for p in t.live.glob("tide_*.jsonl")}
ref = {"old": cold()}; steps = state["n"]
res = {"label": label, "tide_service_sha256": tg.sha256_file(Path(ts.__file__)), "filesystem_steps": steps, "cases": []}
def judge(kind, at, r):
    """4 つの API の応答一式が、どちらか一方の世代のものと完全に一致するか。MIXED = 混在または不完全。"""
    which = [k for k, v in ref.items() if v == r]
    case = {"switch": kind, "before_step": at, "api_generation": which[0] if which else "MIXED"}
    if not which:
        case["hourly_2027_0101"] = {"records": len(r[0].get("records", [])), "high_tides": [x["tide_cm"] for x in (r[0].get("extremes") or {}).get("high_tides", [])]}
        case["http_errors"] = sum("http_status" in x for x in r)
    res["cases"].append(case)
# 1. 従来配置からの実際の初回公開（Codex と同じ操作）を、読み込みの途中に入れる
pub = {}
r = cold(steps // 2, lambda: pub.update(t.publish(["2026", "2027"], expected=pins, replace_years=["2026"])))
old_id, new_id = pub["previous_generation"], pub["generation_id"]
clear(); ref["new"] = answers(); assert ref["old"] != ref["new"]
judge("first_publish", steps // 2, r)
# 2. 切り戻し・再切り替えを、読み込みの全地点に入れる（live は new から始まる）
for kind, start, target in (("rollback", new_id, old_id), ("publish_again", old_id, new_id)):
    cur = tg.read_generation(t.live)["generation_id"]
    if cur != start: t.rollback(start)
    cold(); n = state["n"]
    for i in range(n):
        if tg.read_generation(t.live)["generation_id"] != start: t._activate(t.store / start, start)  # 次の回の準備（検証を省いた同じ切替処理）
        judge(kind, i, cold(i, lambda: t._activate(t.store / target, target)))
# 3. 同時初回要求（切り替えと同時）
loads, real = [], ts._load_runtime
ts._load_runtime = lambda: (loads.append(1), real())[1]
for k in range(4):
    cur = tg.read_generation(t.live)["generation_id"]; other = old_id if cur == new_id else new_id; clear(); loads.clear()
    with ThreadPoolExecutor(17) as ex:
        sw = ex.submit(lambda: (time.sleep(.2), t._activate(t.store / other, other)))
        got = list(ex.map(get, [PATHS[0], PATHS[3]] * 8)); sw.result()
    bad = [g for j, g in enumerate(got) if g not in [v[[0, 3][j % 2]] for v in ref.values()]]
    errors = sum("http_status" in g for g in got); sets = {json.dumps(g, sort_keys=True) for g in got}
    res["cases"].append({"switch": "concurrent_16_requests", "before_step": None, "api_generation": "MIXED" if bad or len(sets) != 2 else "consistent", "loads": len(loads), "http_errors": errors})
res["mixed"] = sum(c["api_generation"] == "MIXED" for c in res["cases"]); res["total"] = len(res["cases"])
Path(f"/out/{label}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n")
print(label, "steps", steps, "cases", res["total"], "MIXED", res["mixed"])
