#!/usr/bin/env python3
"""R1-03: 2026 年干満を、正規化処理を使わず原典の固定長欄（気象庁「テキストデータ版」の仕様）と全件照合する。
使い方: verify_extremes_2026.py <原典 directory> <修正前 extremes> <修正後 extremes> <地点マスター> <出力 JSON>"""
import collections, hashlib, json, re, sys
from datetime import date, timedelta
from pathlib import Path
rawdir, oldp, newp, master, out = map(Path, sys.argv[1:])
codes = {s["station_code"] for s in json.loads(master.read_text())}
DAYS = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(365)]
LINE = re.compile(r"^(?P<h>(?:[ \d-]{3}){24})(?P<y>\d\d)(?P<m>[ \d]\d)(?P<d>[ \d]\d)(?P<c>\w\w)(?P<hi>(?:[ \d]{4}[ \d-]{3}){4})(?P<lo>(?:[ \d]{4}[ \d-]{3}){4})$")
src, empty = {}, collections.Counter()
for p in rawdir.glob("h*.txt"):
    lines = p.read_text("ascii").splitlines(); assert len(lines) == 365, p
    for day, ln in zip(DAYS, lines):
        m = LINE.match(ln); assert m, (p.name, day)
        assert f"20{m['y']}-{int(m['m']):02d}-{int(m['d']):02d}" == day and m["c"] == p.stem[1:]
        for kind in ("hi", "lo"):
            ev = []
            for t, cm in re.findall(r"(.{4})(.{3})", m[kind]):
                if t == "9999": assert cm == "999"; continue
                ev.append((f"{int(t[:2]):02d}:{int(t[2:]):02d}", int(cm)))
            assert ev == sorted(ev)
            src[m["c"], day, kind] = ev; empty[kind] += not ev
def load(p):
    d, dup, n = {}, 0, 0
    for ln in p.open(encoding="utf-8"):
        r = json.loads(ln); n += 1; dup += (r["station"], r["date"], "hi") in d
        for kind, k in (("hi", "high_tides"), ("lo", "low_tides")):
            for t in r[k]: assert t["time"][:10] == r["date"] and t["time"][16:] == ":00+09:00"
            d[r["station"], r["date"], kind] = [(t["time"][11:16], t["tide_cm"]) for t in r[k]]
    return d, dup, n
def compare(p):
    got, dup, n = load(p); res = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size, "records": n,
        "duplicates": dup, "missing_records": len(src.keys() - got.keys()) // 2, "surplus_records": len(got.keys() - src.keys()) // 2}
    for kind, name in (("hi", "high"), ("lo", "low")):
        ks = [k for k in src if k[2] == kind]; r = collections.Counter()
        for k in ks:
            s, g = src[k], got.get(k, [])
            r["count_source"] += len(s); r["count_jsonl"] += len(g); r["count_differs_days"] += len(s) != len(g)
            st, gt = collections.Counter(t for t, _ in s), collections.Counter(t for t, _ in g)
            r["time_not_in_jsonl"] += sum((st - gt).values()); r["time_not_in_source"] += sum((gt - st).values())
            sd = dict(s); r["level_mismatch_at_same_time"] += sum(t in sd and sd[t] != cm for t, cm in g)
            r["events_exact_match"] += len(set(s) & set(g)); r["days_exact_match"] += s == g
        res[name] = dict(r); res[name]["station_days"] = len(ks)
    bad = {k[:2] for k in src if got.get(k) != src[k]}; res["station_days_mismatch"] = len(bad); res["stations_with_mismatch"] = len({b[0] for b in bad})
    return res, got
before, old = compare(oldp); after, new = compare(newp)
ex = [("TK", "2026-12-31"), ("QS", "2026-12-31"), ("TK", "2026-01-01"), ("OS", "2026-07-01"), ("NH", "2026-09-15")]
r = {"stations": len({k[0] for k in src}), "stations_equal_master": {k[0] for k in src} == codes, "station_days": len(src) // 2,
     "source_days_without_high": empty["hi"], "source_days_without_low": empty["lo"], "before": before, "after": after,
     "examples": {f"{c} {d}": {n: {"high": x[c, d, "hi"], "low": x[c, d, "lo"]} for n, x in (("source", src), ("before", old), ("after", new))} for c, d in ex}}
r["result"] = "PASS" if r["stations_equal_master"] and not any([after["duplicates"], after["missing_records"], after["surplus_records"], after["station_days_mismatch"],
    *[after[n].get(k, 0) for n in ("high", "low") for k in ("time_not_in_jsonl", "time_not_in_source", "level_mismatch_at_same_time")]]) else "FAIL"
out.write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n")
print(json.dumps({k: v for k, v in r.items() if k != "examples"}, ensure_ascii=False, indent=1)); print(json.dumps(r["examples"]["TK 2026-12-31"], ensure_ascii=False))
