#!/usr/bin/env bash
# 前工程（run_staging.sh）と R1（run_memory.sh）で、潮位読込前の RSS が違う理由の切り分け。前工程の起動条件に 1 つずつ足して比べる。
# container 単位の計測なので 2〜3 本ずつ並行。使い方: explain_baseline.sh <結果 file>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; P="ohg2-tide-r1x-$$"; IMG=onhighground2-backend-public:latest
N=(prev leases appdata osrm net)
cleanup() { for n in "${N[@]}"; do docker rm -f "$P-$n" >/dev/null 2>&1 || true; done; docker volume rm -f "$P-l" >/dev/null 2>&1 || true; docker network rm "$P-net" >/dev/null 2>&1 || true; }; trap cleanup EXIT
docker volume create "$P-l" >/dev/null; docker network create --internal "$P-net" >/dev/null
docker run --rm --network none --user 0:0 -v "$P-l:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 "$IMG" /i.py /l --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
one() { local n=$1; shift; local net=none; [ "$n" = net ] && net="$P-net"
    docker run -d --name "$P-$n" --network "$net" --user 10001:10001 --group-add 20001 -v onhighground2-data-runtime:/data_runtime:ro --tmpfs /data_runtime/logs:uid=10001,gid=10001 --tmpfs /data_runtime/cache:uid=10001,gid=10001 \
        -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -v "$ROOT/data:/data:ro" "$@" -e DEM_FILE_PATH=/data_runtime/backend/elevation/elevation.tif -e PYTHONDONTWRITEBYTECODE=1 "$IMG" >/dev/null
    for _ in $(seq 240); do docker exec "$P-$n" python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/health", timeout=2)' 2>/dev/null && break; sleep 0.5; done; sleep 4
    echo "$n $(docker exec "$P-$n" grep VmRSS /proc/1/status | awk '{printf "%.1f MB", $2/1024}')"; docker logs "$P-$n" > "$OUT.$n.log" 2>&1; docker rm -f "$P-$n" >/dev/null; }
OUT="$1"; : > "$OUT"
{ one prev & one leases -v "$P-l:/run/onhighground2/leases" & one appdata -v "$ROOT/data:/app/data:ro" & wait
  one osrm -v "$ROOT/osrm:/osrm:ro" & one net & wait; } | tee "$OUT"
