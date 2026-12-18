"""測定専用の起動: 実物の app_public に、SIGUSR1 で tide_service.reload() を thread 実行する口だけを足す（製品 code は変更しない）。"""
import json, os, signal, sys, threading, time
sys.path.insert(0, "/app"); os.umask(0o007)
import uvicorn
import app_public
from app.services import tide_service
def rss(): return {k: int(v.split()[0]) / 1024 for k, v in (l.split(":", 1) for l in open("/proc/self/status")) if k in ("VmRSS", "VmHWM")}
def reload_once():
    time.sleep(.2); open("/proc/self/clear_refs", "w").write("5"); a = rss(); t = time.perf_counter(); tide_service.reload()
    out = {"before_rss": a["VmRSS"], "reload_ms": (time.perf_counter() - t) * 1000, "peak_rss": rss()["VmHWM"]}; time.sleep(2); out["after_rss"] = rss()["VmRSS"]
    open("/tmp/reload.json.n", "w").write(json.dumps(out)); os.replace("/tmp/reload.json.n", "/tmp/reload.json")
signal.signal(signal.SIGUSR1, lambda *_: threading.Thread(target=reload_once).start())
class S(uvicorn.Server):
    def install_signal_handlers(self): pass
S(uvicorn.Config(app_public.app, host="0.0.0.0", port=8000, log_level="warning")).run()
