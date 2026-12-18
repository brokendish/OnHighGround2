"""Docker VM の cgroup v2 から、ids.json に書かれた container のメモリを 0.2 秒ごとに記録する（読むだけ）。"""
import json, time
from pathlib import Path
CG, OUT = Path("/cg/docker"), Path("/out")
def mem(cid):
    d = CG / cid
    try:
        st = dict(l.split() for l in (d / "memory.stat").read_text().splitlines())
        return {"cur": int((d / "memory.current").read_text()), "peak": int((d / "memory.peak").read_text()),
                "anon": int(st["anon"]), "file": int(st["file"]), "swap": int((d / "memory.swap.current").read_text())}
    except (FileNotFoundError, ProcessLookupError, OSError, KeyError):
        return None
with (OUT / "samples.jsonl").open("w", buffering=1) as f:
    while True:
        t = time.time()
        try: ids = json.loads((OUT / "ids.json").read_text())
        except ValueError: ids = None
        if ids is not None:
            mi = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo")}
            f.write(json.dumps({"t": round(t, 2), "phase": (OUT / "phase").read_text().strip(), "c": {n: mem(i) for n, i in ids.items()},
                "vm": {"used": mi["MemTotal"] - mi["MemAvailable"], "total": mi["MemTotal"], "swap_used": mi["SwapTotal"] - mi["SwapFree"]}}) + "\n")
        time.sleep(max(0, 0.2 - (time.time() - t)))
