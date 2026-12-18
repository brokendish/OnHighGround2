#!/usr/bin/env python3
"""B-T01 / B-T02: 原典 h{code}.txt を normalize_tide_jma.py とは別の実装で読み、公開する JSONL と全件照合する。
使い方: verify_against_source.py <project root> <JSONL directory> <出力 JSON>"""
import calendar, collections, hashlib, json, sys
from datetime import date, timedelta
from pathlib import Path

root, data, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
master = {s["station_code"]: s["name"] for s in json.loads((root / "data_lake/registry/station_master.json").read_text())}
result = {"jsonl_dir": str(data.relative_to(root)) if data.is_relative_to(root) else str(data), "years": {}}

def slots(s):
    return sorted((f"{int(s[i:i+2]):02d}:{int(s[i+2:i+4]):02d}", int(s[i+4:i+7])) for i in range(0, 28, 7) if s[i:i+4] != "9999")

for year in ("2026", "2027"):
    ndays = 366 if calendar.isleap(int(year)) else 365
    src_h, src_e, raw_sha = {}, {}, {}
    for f in sorted((root / f"data_lake/raw/japan/tide/jma/{year}").glob("h*.txt")):
        code = f.stem[1:]; raw_sha[code] = hashlib.sha256(f.read_bytes()).hexdigest()
        for n, ln in enumerate(f.read_text("ascii").splitlines()):
            d = (date(int(year), 1, 1) + timedelta(days=n)).isoformat()
            assert ln[78:80] == code and (int(ln[72:74]), int(ln[74:76]), int(ln[76:78])) == (int(year) % 100, int(d[5:7]), int(d[8:]))
            for h in range(24):
                src_h[code, f"{d}T{h:02d}:00:00+09:00"] = int(ln[h * 3:h * 3 + 3])
            src_e[code, d] = (slots(ln[80:108]), slots(ln[108:136]))
    got_h, dup, null = {}, 0, 0
    hp, ep = data / f"tide_hourly_{year}.jsonl", data / f"tide_extremes_{year}.jsonl"
    for ln in hp.open():
        r = json.loads(ln); k = (r["station"], r["datetime"]); dup += k in got_h; null += r["tide_cm"] is None; got_h[k] = r["tide_cm"]
    got_e, dup_e = {}, 0
    for ln in ep.open():
        r = json.loads(ln); k = (r["station"], r["date"]); dup_e += k in got_e
        got_e[k] = tuple([(t["time"][11:16], t["tide_cm"]) for t in r[x]] for x in ("high_tides", "low_tides"))
    per = collections.Counter(k[0] for k in got_h); days = collections.Counter(k[0] for k in got_e)
    mism = sorted(k for k in src_e if got_e.get(k) != src_e[k])
    n_src = [sum(len(v[i]) for v in src_e.values()) for i in (0, 1)]; n_got = [sum(len(v[i]) for v in got_e.values()) for i in (0, 1)]
    result["years"][year] = {
        "files": {p.name: {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size} for p in (hp, ep)},
        "stations": len(per), "missing_stations": sorted(master.keys() - per.keys()), "unexpected_stations": sorted(per.keys() - master.keys()),
        "expected_days": ndays, "stations_with_wrong_hourly_count": [c for c in per if per[c] != ndays * 24],
        "hourly_records": len(got_h), "hourly_duplicates": dup, "hourly_nulls": null,
        "hourly_mismatch_with_source": sum(got_h.get(k) != v for k, v in src_h.items()) + len(got_h.keys() - src_h.keys()),
        "extremes_station_days": len(got_e), "extremes_duplicates": dup_e, "high_low_count_source": n_src, "high_low_count_jsonl": n_got,
        "extremes_station_days_mismatch_with_source": len(mism),
        "per_station": {c: {"name": master.get(c), "hourly": per[c], "extremes_days": days[c],
                            "high": sum(len(v[0]) for k, v in got_e.items() if k[0] == c), "low": sum(len(v[1]) for k, v in got_e.items() if k[0] == c),
                            "raw_sha256": raw_sha.get(c)} for c in sorted(per)},
        "samples": {f"{c} {d}": {"source": src_e[c, d], "jsonl": got_e[c, d], "match": got_e[c, d] == src_e[c, d],
                                 "hourly": sum(k[0] == c and k[1][:10] == d for k in got_h), "00:00": got_h[c, d + "T00:00:00+09:00"]}
                    for c in ("TK", "QS") for d in (f"{year}-01-01", f"{year}-12-31")}}
out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
for y, r in result["years"].items():
    print(y, {k: v for k, v in r.items() if k not in ("per_station", "files")})
