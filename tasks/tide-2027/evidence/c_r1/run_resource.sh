#!/usr/bin/env bash
# 修正前・修正後の公開バックエンドを同じ条件（同じ image・データ・ハザード・worker 1・要求列）で比べる。起動だけ並行し、測定は 1 つずつ行う。
# 使い方: run_resource.sh <修正前 commit> <修正後 commit> <結果 JSON>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; OUT="$3"; TMP="$(mktemp -d)"; P="ohg2-tide-res-$$"; IMG=onhighground2-backend-public:latest
trap 'docker rm -f $P-before $P-after >/dev/null 2>&1 || true; docker volume rm -f $P-l $P-t >/dev/null 2>&1 || true; rm -rf "$TMP"' EXIT
docker volume create $P-l >/dev/null; docker volume create $P-t >/dev/null
docker run --rm --network none --user 0:0 -v $P-l:/l -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 $IMG /i.py /l --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
docker run --rm --network none --user 0:0 -v $P-t:/t -v "$ROOT/data_lake/validated/japan/tide/jma:/s:ro" --entrypoint sh $IMG -c 'mkdir /t/jma && cp /s/202[67]/*.jsonl /t/jma/ && chmod -R a+rX /t'
for v in before:$1 after:$2; do mkdir "$TMP/${v%%:*}"; git -C "$ROOT" archive "${v#*:}" backend | tar -x -C "$TMP/${v%%:*}"; done
: > "$TMP/rows"
for round in 1 2 3 4; do
    mode=$([ $((round % 2)) = 1 ] && echo single || echo concurrent16)
    for v in before after; do docker run -d --name $P-$v --network none --user 10001:10001 --group-add 20001 -v onhighground2-data-runtime:/data_runtime:ro -v $P-t:/data_runtime/backend/tide:ro -v $P-l:/run/onhighground2/leases \
        --tmpfs /data_runtime/logs:uid=10001,gid=10001 --tmpfs /data_runtime/cache:uid=10001,gid=10001 -v "$ROOT/data_lake:/data_lake:ro" -v "$TMP/$v/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -v "$ROOT/data:/data:ro" \
        -v "$ROOT/tasks/tide-2027/evidence/c_r1:/m:ro" -e DEM_FILE_PATH=/data_runtime/backend/elevation/elevation.tif -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python3 $IMG /m/resource_app.py >/dev/null; done
    for v in before after; do for _ in $(seq 300); do docker exec $P-$v python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/health", timeout=2)' 2>/dev/null && break; sleep .5; done; done; sleep 3
    order="before after"; [ $round -gt 2 ] && order="after before"
    for v in $order; do echo "{\"version\":\"$v\",\"mode\":\"$mode\",\"round\":$round,\"m\":$(docker exec $P-$v python3 /m/resource_probe.py $mode)}" >> "$TMP/rows"; done
    docker rm -f $P-before $P-after >/dev/null
done
python3 - "$TMP/rows" "$OUT" "$1" "$2" <<'P'
import json, statistics, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
flat = lambda d, p="": {k2: v2 for k, v in d.items() for k2, v2 in (flat(v, p + k + ".") if isinstance(v, dict) else {p + k: v}).items()}
S = {}
for v in ("before", "after"):
    for mode in ("single", "concurrent16"):
        f = [flat(r["m"]) for r in rows if r["version"] == v and r["mode"] == mode]
        S[f"{v}/{mode}"] = {"n": len(f), **{k: round(statistics.mean(x[k] for x in f), 2) for k in f[0]}}
json.dump({"before": sys.argv[3], "after": sys.argv[4], "unit": "MiB / ms", "summary_mean": S, "rows": rows}, open(sys.argv[2], "w"), indent=1)
ks = list(S); print(f"{'':28}", *(f"{k:>20}" for k in ks)); [print(f"{m:28}", *(f"{S[k][m]:>20}" for k in ks)) for m in S[ks[0]]]
P
