"""潮位 module 単体の初回読み込み時間（file は page cache 済み）。引数: <source の backend> <回数>。1 回ごとに新しい process で測る。"""
import subprocess, sys
code = """
import sys, time; sys.path.insert(0, sys.argv[1])
from pathlib import Path
from app.services import tide_service as s
s._RUNTIME_BASE = Path('/tide'); s._STATION_MASTER = Path('/data_lake/registry/station_master.json')
t = time.perf_counter(); s.get_stations(); print(round((time.perf_counter() - t) * 1000)); assert len(s._hourly_index) == 50
"""
print(sys.argv[1], sorted(int(subprocess.run([sys.executable, "-c", code, sys.argv[1]], capture_output=True, text=True, check=True).stdout) for _ in range(int(sys.argv[2]))))
