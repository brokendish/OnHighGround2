#!/usr/bin/env bash
# TIDE-2027-B-R1: 本番で想定する経路（修正前 2026 だけの従来配置 → 1 回の公開で修正後 2026 + 2027）と年越し API。
# 隔離条件は evidence/staging/run_staging.sh と同じ（network none、Local runtime は read only、潮位領域は専用 volume）。
# 使い方: run_boundary.sh <結果 directory（未作成）> <公開世代の tar の出力先（repository の外）>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; mkdir "$1"; OUT="$(cd "$1" && pwd)"
STG="$ROOT/tasks/tide-2027/evidence/staging"; OLD=$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated)
IMG=onhighground2-backend-public:latest; ID="ohg2-tide-r1b-$$"; T="$ID-tide"; L="$ID-lease"
cleanup() { for i in 1 2 3; do docker rm -f "$ID-$i" >/dev/null 2>&1 || true; done; docker volume rm -f "$T" "$L" >/dev/null 2>&1 || true; }; trap cleanup EXIT
docker volume create "$T" >/dev/null; docker volume create "$L" >/dev/null
docker run --rm --network none --user 0:0 -v "$T:/t" -v "$OLD:/src:ro" --entrypoint sh "$IMG" -c 'mkdir /t/jma && cp /src/*.json /src/*.jsonl /t/jma/ && chown -R 10002:10002 /t && chmod 755 /t /t/jma && chmod 644 /t/jma/*'
docker run --rm --network none --user 0:0 -v "$L:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 "$IMG" /i.py /l --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
publish() { docker run --rm --network none --user 10002:10002 --group-add 20001 -v "$T:/data_runtime/backend/tide" -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" \
    -e PYTHONDONTWRITEBYTECODE=1 --entrypoint sh "$IMG" -c 'umask 0007 && exec python3 /scripts/publish/publish_tide_generation.py "$@"' sh "$@"; }
sums() { docker run --rm --network none --user 10001:10001 --group-add 20001 -v "$T:/t:ro" --entrypoint sh "$IMG" -c 'cd /t/jma && sha256sum tide_*' | tee "$OUT/$1.sha256"; }
field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$OUT/$1" "$2"; }
PIN=(); for k in hourly extremes; do PIN+=(--expect-sha256 "tide_${k}_2026.jsonl=$(awk -v f="tide_${k}_2026.jsonl" '$2==f{print $1}' "$STG/../baseline_2026.sha256")"); done
echo "[0] 修正前"; sums 0_before
echo "[1] --replace-year なし: 2026 は公開中（修正前）のまま = 修正は入らない"; publish publish --years 2026,2027 --dry-run "${PIN[@]}" > "$OUT/1_dry_run_without_replace.json"
echo "[2] dry-run"; publish publish --years 2026,2027 --replace-year 2026 --dry-run "${PIN[@]}" > "$OUT/2_dry_run.json"; sums 2_after_dry_run
echo "[3] 一括公開"; publish publish --years 2026,2027 --replace-year 2026 "${PIN[@]}" > "$OUT/3_publish.json"; sums 3_after_publish
echo "[4] 切り戻し → 再切り替え"; publish rollback --generation "$(field 3_publish.json previous_generation)" > "$OUT/4_rollback.json"; sums 4_after_rollback
publish rollback --generation "$(field 3_publish.json generation_id)" > "$OUT/4_reswitch.json"; sums 4_after_reswitch
cmp "$OUT/0_before.sha256" "$OUT/4_after_rollback.sha256"; cmp "$OUT/0_before.sha256" "$OUT/2_after_dry_run.sha256"; cmp "$OUT/3_after_publish.sha256" "$OUT/4_after_reswitch.sha256"
echo "[5] 年越し API（実物の app_public、潮位 module の時計だけ固定）→ 再起動して再確認"
start() { docker run -d --name "$ID-$1" --network none --user 10001:10001 --group-add 20001 -v onhighground2-data-runtime:/data_runtime:ro -v "$T:/data_runtime/backend/tide:ro" -v "$L:/run/onhighground2/leases" \
    --tmpfs /data_runtime/logs:uid=10001,gid=10001 --tmpfs /data_runtime/cache:uid=10001,gid=10001 -v "$ROOT/data_lake:/data_lake:ro" -v "$ROOT/backend:/app:ro" -v "$ROOT/scripts:/scripts:ro" -v "$ROOT/data:/data:ro" -v "$STG:/staging:ro" \
    -e DEM_FILE_PATH=/data_runtime/backend/elevation/elevation.tif -e PYTHONDONTWRITEBYTECODE=1 -e STAGING_NOW="$2" --entrypoint python3 "$IMG" /staging/clock_app.py >/dev/null; }
up() { for _ in $(seq 240); do docker exec "$ID-$1" python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8000/health", timeout=2)' 2>/dev/null && return; sleep 0.5; done; docker logs "$ID-$1" | tail -30 >&2; return 1; }
b() { up "$1"; docker exec "$ID-$1" python3 /staging/probe.py --boundary > "$OUT/5_$2.json"; }
one() { start "$1" "$2"; b "$1" "$3"; docker restart "$ID-$1" >/dev/null; b "$1" "$3_restarted"; docker rm -f "$ID-$1" >/dev/null; cmp "$OUT/5_$3.json" "$OUT/5_$3_restarted.json"; }
one 1 2026-12-31T18:00:00+09:00 1231_1800 & p1=$!; one 2 2026-12-31T23:59:00+09:00 1231_2359 & p2=$!; wait $p1; wait $p2   # 1 本で約 2.6 GB 使うため 2 本まで
one 3 2027-01-01T00:00:00+09:00 0101_0000
docker run --rm --network none --user 10001:10001 --group-add 20001 -v "$T:/t:ro" --entrypoint tar "$IMG" -C /t/jma -cf - . > "$2"   # 画面試験用
echo DONE
