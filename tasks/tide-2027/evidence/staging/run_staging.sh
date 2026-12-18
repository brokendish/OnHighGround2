#!/usr/bin/env bash
# TIDE-2027 隔離ステージング（B-06 cache / B-T04 resource / B-T05 restart・rollback / B-T03 年越し API）。
#
# 本番・Local stack には触れない: 潮位領域・lease・logs・cache は専用の一時 volume / tmpfs、Local runtime volume は
# read only、network は none、container / volume は終了時に自分が作ったものだけを消す。
# 使い方: run_staging.sh <結果 directory>   （2026 の基準は data_lake/validated/japan/tide/jma/2026）
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
OUT="$(mkdir -p "$1" && cd "$1" && pwd)"
HERE="$ROOT/tasks/tide-2027/evidence/staging"
IMG=onhighground2-backend-public:latest
ID="ohg2-tide-staging-$$"
T="$ID-tide"; L="$ID-lease"; B="$ID-backend"; C="$ID-clock"
cleanup() { docker rm -f "$B" "$C-1" "$C-2" >/dev/null 2>&1 || true; docker volume rm -f "$T" "$L" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker volume create "$T" >/dev/null; docker volume create "$L" >/dev/null

# 従来の配置（2026 年だけ、generation.json なし）を作る
docker run --rm --network none --user 0:0 -v "$T:/t" -v "$ROOT/data_lake/validated/japan/tide/jma/2026:/src:ro" \
    --entrypoint sh "$IMG" -c 'mkdir /t/jma && cp /src/*.json /src/*.jsonl /t/jma/ && chown -R 10002:10002 /t && chmod 755 /t /t/jma && chmod 644 /t/jma/*'
docker run --rm --network none --user 0:0 -v "$L:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" \
    --entrypoint python3 "$IMG" /i.py /l --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null

APP_ARGS=(--network none --user 10001:10001 --group-add 20001
    -v onhighground2-data-runtime:/data_runtime:ro -v "$T:/data_runtime/backend/tide:ro"
    --tmpfs /data_runtime/logs:uid=10001,gid=10001 --tmpfs /data_runtime/cache:uid=10001,gid=10001
    -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -v "$ROOT/data:/data:ro"
    -v "$HERE:/staging:ro" -e DEM_FILE_PATH=/data_runtime/backend/elevation/elevation.tif -e PYTHONDONTWRITEBYTECODE=1)
publish() { # operator 相当の uid で、潮位領域だけを rw にして CLI を実行する
    docker run --rm --network none --user 10002:10002 --group-add 20001 -v "$T:/data_runtime/backend/tide" \
        -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -e PYTHONDONTWRITEBYTECODE=1 \
        --entrypoint sh "$IMG" -c 'umask 0007 && exec python3 /scripts/publish/publish_tide_generation.py "$@"' sh "$@"
}
wait_up() { for _ in $(seq 120); do docker exec "$1" python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/health", timeout=2)' 2>/dev/null && return; sleep 0.5; done; docker logs "$1" | tail -30 >&2; return 1; }
probe() { docker exec "$B" python3 /staging/probe.py "$1" | tee "$OUT/$1.json" | python3 -c 'import json,sys; d=json.load(sys.stdin); d.pop("api"); print(json.dumps(d, ensure_ascii=False))'; }
H=$(awk '$2=="tide_hourly_2026.jsonl"{print $1}' "$HERE/../baseline_2026.sha256"); X=$(awk '$2=="tide_extremes_2026.jsonl"{print $1}' "$HERE/../baseline_2026.sha256")

echo "[1] 2026 のみで起動"; docker run -d --name "$B" "${APP_ARGS[@]}" "$IMG" >/dev/null; wait_up "$B"; probe 1_2026_only
echo "[2] 初回公開（基準 sha256 を指定）"
publish publish --years 2026,2027 --expect-sha256 "tide_hourly_2026.jsonl=$H" --expect-sha256 "tide_extremes_2026.jsonl=$X" | tee "$OUT/2_publish.json" | grep -E '"(result|generation_id|previous_generation)"'
echo "[3] 再起動前（cache のまま）"; probe 3_after_swap_before_restart
echo "[4] backend-public 再起動後"; docker restart "$B" >/dev/null; wait_up "$B"; probe 4_2026_2027
echo "[5] 単年の公開要求は拒否"; for y in 2026 2027; do publish publish --years $y 2>&1 | tee "$OUT/5_single_$y.txt" || true; done
echo "[6] 年越し"
i=0; for now in 2026-12-31T23:59:00+09:00 2027-01-01T00:00:00+09:00; do i=$((i+1))
    docker run -d --name "$C-$i" "${APP_ARGS[@]}" -e STAGING_NOW="$now" --entrypoint python3 "$IMG" /staging/clock_app.py >/dev/null; done
for i in 1 2; do wait_up "$C-$i"; docker exec "$C-$i" python3 /staging/probe.py --boundary > "$OUT/6_boundary_$i.json"; docker rm -f "$C-$i" >/dev/null; done
echo "[7] 2026 のみへ切り戻し → 再起動"
publish rollback --generation "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["previous_generation"])' "$OUT/2_publish.json")" | tee "$OUT/7_rollback.json"
docker restart "$B" >/dev/null; wait_up "$B"; probe 7_after_rollback
publish status > "$OUT/8_status.json"
docker run --rm --network none -v "$T:/t:ro" --user 10001:10001 --entrypoint sh "$IMG" -c 'ls -lan /t /t/jma; du -sk /t/jma /t/.jma_generations/*; cd /t/jma; sha256sum tide_*' > "$OUT/8_files.txt" 2>&1 || true
docker image inspect "$IMG" --format '{{.Id}}' > "$OUT/image_id.txt"
echo DONE
