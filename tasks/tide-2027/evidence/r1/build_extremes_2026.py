#!/usr/bin/env python3
"""R1-02: 保管済みの原典から 2026 年の干満だけを作業領域に作る。毎時潮位は既存 file の byte copy（再生成しない）。
使い方: build_extremes_2026.py <project root> <空の作業 directory>"""
import hashlib, importlib.util, json, shutil, sys
from pathlib import Path
root, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
work.mkdir(parents=True)  # 既存なら止まる
spec = importlib.util.spec_from_file_location("n", root / "scripts/normalize/normalize_tide_jma.py")
norm = importlib.util.module_from_spec(spec); spec.loader.exec_module(norm)
codes = {s["station_code"] for s in json.loads((root / "data_lake/registry/station_master.json").read_text())}
raw = sorted((root / "data_lake/raw/japan/tide/jma/2026").glob("h*.txt"))
assert {p.stem[1:] for p in raw} == codes, "地点マスターと原典の地点が一致しない"
with (work / "tide_extremes_2026.jsonl").open("w", encoding="utf-8") as f:
    for p in raw:  # 順序は normalize_tide_jma.main() と同じ
        for rec in norm.iter_extremes(p.stem[1:], p.read_text(encoding="utf-8")):
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
shutil.copyfile(root / "data_lake/validated/japan/tide/jma/2026/tide_hourly_2026.jsonl", work / "tide_hourly_2026.jsonl")
for p in sorted(work.iterdir()):
    print(hashlib.sha256(p.read_bytes()).hexdigest(), p.name)
