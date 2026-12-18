#!/usr/bin/env bash
# TIDE-2027-B-R1 隔離ステージング: 公開・切り戻し・再切り替えを実行しながら、構成 A/B/C のメモリを同一条件で測る。
#   A = 修正前 2026 のみ / B = 修正後 2026 のみ / C = 修正後 2026 + 2027
# docker-compose.yml の常用 6 service（public / operator / operator-gateway / frontend / martin / osrm-walking）と同じ image・
# command を、外部へ出られない専用 network に立てる。host port なし、docker.sock なし、env file なし（認証値は使い捨て）、
# data_lake・Local runtime は read only、data_lake/admin と潮位領域は専用 volume。終了時は自分が作ったものだけを消す。
# 使い方: run_memory.sh <結果 directory（未作成）>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
mkdir "$1"; OUT="$(cd "$1" && pwd)"; HERE="$ROOT/tasks/tide-2027/evidence/r1"; STG="$ROOT/tasks/tide-2027/evidence/staging"
OLD=$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated)
PUB=onhighground2-backend-public:latest; OPR=onhighground2-backend-operator:latest
NGX=$(awk '/image: nginx/{print $2; exit}' "$ROOT/docker-compose.yml"); MAR=$(awk '/image: ghcr.io\/maplibre/{print $2; exit}' "$ROOT/docker-compose.yml")
OSR=$(awk '/^x-osrm-image/{print $3}' "$ROOT/docker-compose.yml")
ID="ohg2-tide-r1-$$"; T="$ID-tide"; L="$ID-lease"; AD="$ID-admin"; NET="$ID-net"
CS=(public operator gateway frontend martin osrm-walking sampler)
cleanup() { for c in "${CS[@]}" publisher; do docker rm -f "$ID-$c" >/dev/null 2>&1 || true; done
    docker volume rm -f "$T" "$L" "$AD" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; }
trap cleanup EXIT
phase() { echo "$1" > "$OUT/phase"; echo "$(date +%T) $1"; }
phase setup; echo '{}' > "$OUT/ids.json"
docker network create --internal "$NET" >/dev/null; for v in "$T" "$L" "$AD"; do docker volume create "$v" >/dev/null; done
docker run --rm --network none --user 0:0 -v "$T:/t" -v "$AD:/a" -v "$OLD:/src:ro" -v "$ROOT/data_lake/admin:/admin:ro" --entrypoint sh "$PUB" -c \
    'mkdir /t/jma && cp /src/*.json /src/*.jsonl /t/jma/ && chown -R 10002:10002 /t && chmod 755 /t /t/jma && chmod 644 /t/jma/* &&
     cd /admin && for x in *; do [ "$x" = logs ] || cp -r "$x" /a/; done; mkdir /a/logs; chown -R 10002:20001 /a && chmod -R u=rwX,g=rX,o= /a'
docker run --rm --network none --user 0:0 -v "$L:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 "$PUB" /i.py /l \
    --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
ids() { python3 - "$OUT/ids.json" "$@" <<'P'
import json, os, sys
p = sys.argv[1]; d = json.load(open(p)); d.update(a.split("=") for a in sys.argv[2:]); open(p + ".n", "w").write(json.dumps(d)); os.replace(p + ".n", p)
P
}
APP=(--network "$NET" --group-add 20001 -v onhighground2-data-runtime:/data_runtime:ro -v "$T:/data_runtime/backend/tide:ro" -v "$L:/run/onhighground2/leases"
    -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/data:/app/data:ro" -v "$ROOT/data:/data:ro" -v "$ROOT/scripts:/scripts:ro" -v "$ROOT/osrm:/osrm:ro"
    -v "$ROOT/backend:/app:ro" -v "$STG:/staging:ro" -e PYTHONDONTWRITEBYTECODE=1 -e OHG2_LEASE_TTL_SECONDS=30)
docker run -d --name "$ID-sampler" --network none --user 0:0 --cgroupns host -v /sys/fs/cgroup:/cg:ro -v "$OUT:/out" -v "$HERE:/r1:ro" --entrypoint python3 "$PUB" /r1/sampler.py >/dev/null
docker run -d --name "$ID-martin" --network "$NET" --network-alias martin --mount type=volume,src=onhighground2-data-runtime,dst=/tiles,volume-subpath=frontend/tiles,readonly \
    -v "$ROOT/data_lake/tiles:/tiles_fallback:ro" -v "$ROOT/config:/config:ro" "$MAR" --config /config/martin.yaml >/dev/null
O=/data_lake/validated/tokyo/osm/walking/tokyo-kanagawa/tokyo-kanagawa-260214
docker run -d --name "$ID-osrm-walking" --platform linux/amd64 --network "$NET" --network-alias osrm-walking -v "$ROOT/data_lake:/data_lake:ro" "$OSR" \
    osrm-routed --algorithm mld --threads 2 --port 5001 $O.osrm >/dev/null
docker run -d --name "$ID-operator" "${APP[@]}" --network-alias backend-operator --user 10002:10002 -v "$AD:/data_lake/admin" \
    --tmpfs /data_runtime/logs:uid=10002,gid=10002 --tmpfs /data_runtime/cache:uid=10002,gid=10002 \
    -e OPERATOR_AUTH_SECRET="$(openssl rand -hex 32)" "$OPR" >/dev/null
docker run -d --name "$ID-public" "${APP[@]}" --network-alias backend --user 10001:10001 -v "$AD:/data_lake/admin:ro" \
    --tmpfs /data_runtime/logs:uid=10001,gid=10001 --tmpfs /data_runtime/cache:uid=10001,gid=10001 -e DEM_FILE_PATH=/data_runtime/backend/elevation/elevation.tif "$PUB" >/dev/null
docker run -d --name "$ID-frontend" --network "$NET" -v "$ROOT/frontend:/usr/share/nginx/html:ro" -v "$ROOT/nginx.conf:/etc/nginx/conf.d/default.conf:ro" "$NGX" >/dev/null
docker run -d --name "$ID-gateway" --network "$NET" --read-only --tmpfs /var/cache/nginx --tmpfs /var/run --tmpfs /tmp \
    -v "$ROOT/operator/frontend-admin:/usr/share/nginx/html/admin:ro" -v "$ROOT/operator/nginx.conf:/etc/nginx/conf.d/default.conf:ro" "$NGX" >/dev/null
for c in public operator gateway frontend martin osrm-walking; do ids "$c=$(docker inspect -f '{{.Id}}' "$ID-$c")"; done
up() { for _ in $(seq 240); do docker exec "$ID-$1" python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:$2', timeout=2)" 2>/dev/null && return; sleep 0.25; done; docker logs "$ID-$1" 2>&1 | tail -30 >&2; return 1; }
restart_operator() { local s; s=$(date -u +%Y-%m-%dT%H:%M:%SZ); docker restart "$ID-operator" >/dev/null; up operator 8100/operator/health; wait_reconcile "$s"; }
wait_reconcile() { for _ in $(seq 240); do docker logs --since "$1" "$ID-operator" 2>&1 | grep -q 'runtime state reconcile' && return; sleep 0.5; done; echo "WARN reconcile の完了 log なし"; }
publisher() { # 管理側と同じ uid で、潮位領域だけ rw。sampler が追えるよう create → start
    local o=$1; shift
    docker create --name "$ID-publisher" --network none --user 10002:10002 --group-add 20001 -v "$T:/data_runtime/backend/tide" -v "$ROOT/data_lake:/data_lake:ro" \
        -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -e PYTHONDONTWRITEBYTECODE=1 --entrypoint sh "$PUB" \
        -c 'umask 0007 && exec python3 /scripts/publish/publish_tide_generation.py "$@"' sh "$@" >/dev/null
    ids "publisher=$(docker inspect -f '{{.Id}}' "$ID-publisher")"
    local rc=0; docker start -a "$ID-publisher" > "$OUT/$o" 2>&1 || rc=$?; docker rm "$ID-publisher" >/dev/null; echo "exit=$rc" >> "$OUT/$o"; return $rc; }
sums() { docker run --rm --network none --user 10001:10001 --group-add 20001 -v "$T:/t:ro" --entrypoint sh "$PUB" -c 'cd /t/jma && sha256sum tide_*' > "$OUT/$1.sha256"; }
probe() { docker exec "$ID-public" python3 /staging/probe.py "$1" > "$OUT/$1.json"; }
cond() { # 公開後の再起動 → 定常・初回・cache 後 → 管理側を含む全体の定常
    phase "$1:restart"; docker restart "$ID-public" >/dev/null; up public 8000/health; sleep 4
    phase "$1:tide"; probe "$1"
    phase "$1:operator_restart"; restart_operator; sleep 4
    phase "$1:steady"; sleep 6; docker exec "$ID-operator" grep -E 'VmRSS|VmHWM|VmSwap' /proc/1/status > "$OUT/$1_operator_status.txt"
    phase idle; sums "$1"; docker exec "$ID-frontend" wget -qO- 'http://127.0.0.1/api/tide/hourly?station=TK&date=2026-12-31' > "$OUT/$1_via_nginx.json"; }
gen() { python3 -c 'import json,sys; s=open(sys.argv[1]).read(); print(json.loads(s[s.index("{"):s.rindex("}")+1])[sys.argv[2]])' "$OUT/$1" "$2"; }

up operator 8100/operator/health; up public 8000/health; wait_reconcile 2000-01-01T00:00:00Z
phase warmup; probe warmup; docker exec "$ID-osrm-walking" true
cond A
OH=$(awk '$2=="tide_hourly_2026.jsonl"{print $1}' "$STG/../baseline_2026.sha256"); OX=$(awk '$2=="tide_extremes_2026.jsonl"{print $1}' "$STG/../baseline_2026.sha256")
PIN=(--expect-sha256 "tide_hourly_2026.jsonl=$OH" --expect-sha256 "tide_extremes_2026.jsonl=$OX")
phase B:publish; publisher B_publish.txt publish --years 2026 --replace-year 2026 "${PIN[@]}"; cond B
phase C:publish; publisher C_publish.txt publish --years 2026,2027; cond C
phase refuse; for y in 2026 2027; do if publisher "refuse_$y.txt" publish --years $y; then echo "単年公開が通った" >&2; exit 1; fi; done; sums after_refuse
phase A2:rollback; publisher A2_rollback.txt rollback --generation "$(gen B_publish.txt previous_generation)"; phase A2:before_restart; probe A2_before_restart; cond A2
phase C2:rollback; publisher C2_reswitch.txt rollback --generation "$(gen C_publish.txt generation_id)"; phase C2:before_restart; probe C2_before_restart; cond C2
phase end; publisher status.txt status
for c in public operator martin osrm-walking; do docker inspect -f '{{.Name}} restart={{.RestartCount}} oom={{.State.OOMKilled}} {{.Image}}' "$ID-$c"; docker logs "$ID-$c" 2>&1 | tail -4; done > "$OUT/containers.txt"
echo DONE
