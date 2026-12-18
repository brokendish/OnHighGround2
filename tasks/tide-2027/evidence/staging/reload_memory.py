"""潮位 module 単体のメモリ・時間。argv[1] = JSONL directory。process ごとに 1 回（初回読込 → 要求 → reload）。"""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, "/app")
from app.services import tide_service as s
s._RUNTIME_BASE = Path(sys.argv[1])
def vm(k): return round(next(int(l.split()[1]) for l in open("/proc/self/status") if l.startswith(k)) / 1024, 1)
def reset(): open("/proc/self/clear_refs", "w").write("5")
r = {"import_rss_mb": vm("VmRSS")}
t = time.perf_counter(); s.get_hourly_data("TK", "2026-12-31"); r["load_ms"] = round((time.perf_counter() - t) * 1000)
r["load_peak_mb"], r["loaded_rss_mb"] = vm("VmHWM"), vm("VmRSS")
reset(); t = time.perf_counter(); s.reload(); r["reload_ms"] = round((time.perf_counter() - t) * 1000)
r["reload_peak_mb"], r["after_reload_rss_mb"] = vm("VmHWM"), vm("VmRSS")
r["disk_bytes"] = sum(os.stat(p).st_size for p in Path(sys.argv[1]).glob("tide_*.jsonl"))
print(json.dumps(r))
