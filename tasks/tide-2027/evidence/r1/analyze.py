"""run_memory.sh の結果を集計・判定する（samples.jsonl は gzip してから渡す）。使い方: analyze.py <出力 JSON> <mem_run...>"""
import gzip, json, re, statistics as st, sys
from pathlib import Path
MB = 2**20; NEW = "19456c7c180b86cac631fe68cef28ec3b4f070703c2f5ccd3c15700cf3d11fc9"; OLD = "376bdca73c09cc65afd3e9814553241657e7463d7505c47827ea4f3e486d5a5b"
H26 = "fb8303599009a0ae7cee94868d15d1f94a6b1f113cdea8eb4b90af025bac328a"; H27 = "01b23807b0f11a7902b81b553b6b43695889fc9a885ec1bcee12fc2c300b1d69"; X27 = "ceaf5b1c4067949d066183c35bc167761add5e0c4183feaafa32d0815c82ce01"
WANT = {"A": {"tide_hourly_2026.jsonl": H26, "tide_extremes_2026.jsonl": OLD}, "B": {"tide_hourly_2026.jsonl": H26, "tide_extremes_2026.jsonl": NEW}}
WANT["C"] = {**WANT["B"], "tide_hourly_2027.jsonl": H27, "tide_extremes_2027.jsonl": X27}
WANT.update(A2=WANT["A"], C2=WANT["C"])
def first(api): return [(e["time"][11:16], e["tide_cm"]) for e in api["extremes"]["high_tides"]] if api["extremes"] else None
out = {"runs": [], "checks": []}
def ck(n, ok): out["checks"].append({"check": n, "ok": bool(ok)})
for run in map(Path, sys.argv[2:]):
    S = [json.loads(l) for l in gzip.open(run / "samples.jsonl.gz", "rt")]; J = lambda n: json.loads((run / n).read_text()); R = {"run": run.name, "conditions": {}}
    sel = lambda *p: [s for s in S if s["phase"] in p]
    tot = lambda s, k: sum(c[k] for c in s["c"].values() if c) / MB
    for c in WANT:
        got = dict(reversed(l.split()) for l in (run / f"{c}.sha256").read_text().splitlines())
        ck(f"{run.name} {c}: live checksum", got == WANT[c])
        p = J(f"{c}.json"); want = [("10:00", 166)] if c[0] == "A" else [("09:57", 166), ("23:01", 127)]
        ck(f"{run.name} {c}: 再起動後 API の東京 12/31 満潮 {want}", first(p["api"]["TK 2026-12-31"]) == want)
        ck(f"{run.name} {c}: 2027-01-01 毎時件数", p["counts"]["TK 2027-01-01"] == (24 if c[0] == "C" else 0) and p["counts"]["TK 2026-12-31"] == 24)
        via = J(f"{c}_via_nginx.json"); ck(f"{run.name} {c}: nginx 経由も同じ世代", first(via) == want)
        steady, rst = sel(f"{c}:steady"), sel(f"{c}:restart"); opst = (run / f"{c}_operator_status.txt").read_text()
        med = lambda n, k: round(st.median(s["c"][n][k] for s in steady if s["c"].get(n)) / MB, 1)
        sw = sel(f"{c}:publish", f"{c}:rollback", f"{c}:before_restart", f"{c}:restart", f"{c}:tide")
        R["conditions"][c] = {
            "public_process_rss_before_tide_mb": p["before_tide"]["pid1_rss_mb"], "public_process_rss_steady_mb": p["steady"]["pid1_rss_mb"], "public_process_peak_rss_mb": p["steady"]["pid1_peak_rss_mb"], "public_process_swap_mb": p["steady"]["pid1_swap_mb"],
            "public_container_steady_mb": {k: med("public", k) for k in ("cur", "anon", "file", "swap")},
            "public_startup_cgroup_peak_mb": p["before_tide"]["cgroup_peak_mb"], "public_cgroup_peak_after_first_tide_mb": p["after_first_tide"]["cgroup_peak_mb"],
            "public_anon_peak_during_first_tide_mb": round(max(s["c"]["public"]["anon"] for s in sel(f"{c}:tide") if s["c"]["public"]) / MB, 1),
            "first_call_ms": p["first_call_ms"], "cached_ms_median": p["cached_ms_median"], "cached_ms_p95": p["cached_ms_p95"],
            "operator_process_rss_mb": round(int(re.search(r"VmRSS:\s+(\d+)", opst)[1]) / 1024, 1), "operator_container_steady_mb": {k: med("operator", k) for k in ("cur", "anon", "file", "swap")},
            "operator_cgroup_peak_mb": med("operator", "peak"),
            "stack_steady_mb": {k: round(st.median(tot(s, k) for s in steady), 1) for k in ("cur", "anon", "file")},
            "stack_by_service_anon_mb": {n: med(n, "anon") for n in steady[-1]["c"] if steady[-1]["c"][n]},
            "stack_switch_restart_peak_mb": {k: round(max(tot(s, k) for s in sw), 1) for k in ("cur", "anon")},
            "publisher_cgroup_peak_mb": round(max([s["c"]["publisher"]["peak"] for s in sw if s["c"].get("publisher")]) / MB, 1) if any(s["c"].get("publisher") for s in sw) else None,
            "vm_used_steady_mb": round(st.median(s["vm"]["used"] for s in steady) / MB, 1), "vm_used_switch_peak_mb": round(max(s["vm"]["used"] for s in sw) / MB, 1),
            "vm_swap_used_mb": round(st.median(s["vm"]["swap_used"] for s in steady) / MB, 1), "restart_samples": len(rst)}
    for c in ("A2", "C2"): # 再起動前は旧 cache のまま
        w = [("10:00", 166)] if c == "C2" else [("09:57", 166), ("23:01", 127)]
        ck(f"{run.name} {c}: 再起動前は切り替え前の世代を返す（再起動が必要）", first(J(f"{c}_before_restart.json")["api"]["TK 2026-12-31"]) == w)
    ck(f"{run.name}: 単年公開を拒否し live 不変", all("exit=1" in (run / f"refuse_{y}.txt").read_text() for y in (2026, 2027)) and (run / "after_refuse.sha256").read_text() == (run / "C.sha256").read_text())
    ck(f"{run.name}: OOM・異常再起動なし", (run / "containers.txt").read_text().count("restart=0 oom=false") == 4)
    out["vm_total_mb"] = round(S[0]["vm"]["total"] / MB); out["runs"].append(R)
keys = [k for k in out["runs"][0]["conditions"]["A"] if not isinstance(out["runs"][0]["conditions"]["A"][k], dict)]
out["summary"] = {}
for name in "ABC":
    cs = [r["conditions"][c] for r in out["runs"] for c in (name, name + "2") if c in r["conditions"]]
    flat = [{**{k: c[k] for k in keys}, **{f"{k}.{x}": v for k in c if isinstance(c[k], dict) for x, v in c[k].items()}} for c in cs]
    out["summary"][name] = {"n": len(cs), **{k: {"median": round(st.median(v), 1), "min": min(v), "max": max(v)} for k in flat[0] if (v := [f[k] for f in flat if f.get(k) is not None])}}
out["result"] = "PASS" if all(c["ok"] for c in out["checks"]) else "FAIL"
Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
print(out["result"], len(out["checks"]), "checks", [c["check"] for c in out["checks"] if not c["ok"]], "VM", out["vm_total_mb"])
for k in out["summary"]["A"]:
    if k != "n": print(f"{k:48}", *(f"{v['median']:>8} [{v['min']}-{v['max']}]" if (v := out["summary"][n].get(k)) else "-" for n in "ABC"))
