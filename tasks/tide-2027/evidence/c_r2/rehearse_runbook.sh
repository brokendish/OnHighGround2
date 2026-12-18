#!/usr/bin/env bash
# TIDE-2027-C-R2: c_r1/rehearse_runbook.sh に、ウォームアップと公開バックエンド停止時の確認（R2 の行）を加えたもの。
# docs/operations/tide-annual-update.md の「初回移行」と「切り戻し」を、文書の code block をそのまま取り出して実行する。
#
# 本番の代わりに、Baseline（新 CLI・保護なし）の clone を専用の Compose project で動かし、承認 commit へ移行する。
# 既存の container・volume・data_lake には触れない（専用 clone と専用 volume、外部 DNS なし、docker.sock なし）。
# 使い方: rehearse_runbook.sh <volume|bind> <承認 commit の代わりにする SHA> <結果 directory（未作成）>
set -uo pipefail
MODE=$1; CAND=$2; ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; mkdir "$3" || exit 2; OUT="$(cd "$3" && pwd)"
TMP="$(mktemp -d)"; export DOCKER_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}" COMPOSE_PROJECT_NAME="ohg2-tide-reh-$MODE-$$" COMPOSE_FILE=docker-compose.yml:rehearsal.yml HOME="$TMP/home"
PORT=$([ "$MODE" = bind ] && echo 18092 || echo 18091); V="$COMPOSE_PROJECT_NAME"; PUB_IMG=onhighground2-backend-public:latest
REAL_DOCKER="$(docker context inspect -f '{{.Endpoints.docker.Host}}')"; export DOCKER_HOST="$REAL_DOCKER"
cleanup() { cd "$TMP/repo" 2>/dev/null && docker compose --profile operator down -v --remove-orphans >/dev/null 2>&1; docker volume rm -f "$V-data" "$V-lease" >/dev/null 2>&1; cd /; rm -rf "$TMP"; }
trap cleanup EXIT
mkdir "$HOME"; git clone -q --no-hardlinks "$ROOT" "$TMP/repo" && cd "$TMP/repo" && git checkout -q -B prod 03d9c1441719661eb326e267b33ccecc5a536ced || exit 2

# ── 本番相当の初期状態 ──
OLD=$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated); D=data_lake/validated/japan/tide/jma
mkdir -p $D data_lake/admin/{jobs,state,history,logs}; cp -R "$OLD" $D/2026; chmod -R u+w $D; echo "OPERATOR_AUTH_SECRET=$(openssl rand -hex 32)" > .env.operator
docker volume create "$V-data" >/dev/null; docker volume create "$V-lease" >/dev/null
docker run --rm --network none --user 0:0 -v "$V-data:/r" -v "$OLD:/src:ro" --entrypoint sh $PUB_IMG -c 'mkdir -p /r/backend/tide/jma /r/logs /r/cache &&
  cp /src/* /r/backend/tide/jma/ && chown -R 10002:10002 /r/backend/tide && chmod 755 /r/backend/tide /r/backend/tide/jma && chmod 644 /r/backend/tide/jma/* && chown 10001:10001 /r/logs /r/cache'
docker run --rm --network none --user 0:0 -v "$V-lease:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 $PUB_IMG /i.py /l \
  --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
SRC=$([ "$MODE" = bind ] && echo "/var/lib/docker/volumes/$V-data/_data" || echo rt)
cat > rehearsal.yml <<Y
x-b: &b {build: !reset null, pull_policy: never, container_name: !reset null, depends_on: !reset [], dns: [127.0.0.1], restart: "no"}
services:
  backend-public:
    <<: *b
    image: onhighground2-backend-public:latest
    volumes: !override ["$SRC:/data_runtime:ro", "lease:/run/onhighground2/leases", "./data_lake:/data_lake", "./backend:/app", "./scripts:/scripts:ro"]
    tmpfs: ["/data_runtime/logs:uid=10001,gid=10001", "/data_runtime/cache:uid=10001,gid=10001"]
  backend-operator:
    <<: *b
    image: onhighground2-backend-operator:latest
    group_add: !override ["20001"]
    volumes: !override ["$SRC:/data_runtime", "lease:/run/onhighground2/leases", "./data_lake:/data_lake", "./backend:/app", "./scripts:/scripts:ro"]
  operator-gateway: {container_name: !reset null, restart: "no", ports: !override []}
  frontend: {container_name: !reset null, restart: "no", depends_on: !reset [], ports: !override ["127.0.0.1:$PORT:80"], extra_hosts: ["osrm-walking:127.0.0.1", "martin:127.0.0.1"]}
networks: {default: {name: $V-net}, operator-internal: {name: $V-op}, operator-publish: {name: $V-pub}}
volumes: {rt: {name: $V-data, external: true}, lease: {name: $V-lease, external: true}}
Y
docker compose --profile operator up -d --no-deps backend-public backend-operator operator-gateway frontend > "$OUT/up.log" 2>&1 || { cat "$OUT/up.log"; exit 2; }

# ── 文書の code block を実行する ──
git show "$CAND:docs/operations/tide-annual-update.md" > "$TMP/doc.md"
block() { awk -v id="# block: $1" '$0==id{on=1} on&&/^```/{exit} on' "$TMP/doc.md" | sed -E \
  -e "s#^APPROVED=<.*>\$#APPROVED=$CAND#" -e "s#^BASE=.*#BASE=http://127.0.0.1:$PORT#" -e "s#^PREV=<.*>\$#PREV=\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[\"previous_generation\"])' \"\$WORK/publish.json\")#"; }
FAILS=0; : > "$OUT/result.txt"
ok() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; FAILS=$((FAILS+1)); fi | tee -a "$OUT/result.txt"; [ "$2" = 0 ] || BAD=1; }
run() { local b; b="$(block "$1")"; [ -n "$b" ] || { ok "block $1 が文書にある" 1; return; }; { eval "$b"; } > "$OUT/$1.log" 2>&1; sed -i '' -e "s#$TMP#<TMP>#g" -e "s#$ROOT#<REPO>#g" "$OUT/$1.log"; }
has() { local n; n=$(grep -cE -- "$3" "$OUT/$2.log"); [ "$n" = "$4" ]; ok "$1" $?; }   # 期待する行数ちょうど
BAD=0
run setup; has "0 承認 commit と基準一覧を commit から取得" setup 'APPROVED exists|^ +(8|2) ' 3
wait_up >/dev/null; curl -fsS -o /dev/null "$BASE/api/tide/current?lat=35.65&lon=139.77"
run 1; [ "$MODE" = bind ] && W="^bind /var/lib/docker/volumes/$V-data/_data\$" || W="^volume $V-data\$"
has "1 配置方式（${MODE}）を両 service で同じに判定" 1 "$W" 2; has "1 所有者 uid" 1 '^TIDE_UID=10002:10002$' 1
[ ! -e scripts/publish/publish_tide_generation.py ]; ok "1 Baseline には新 CLI が無い（工程 4 までに使っていない）" $?
echo '{"job_id":"x","job_type":"fetch","dataset_id":"TIDE","status":"running"}' > data_lake/admin/jobs/x.json; [ -n "$(running_jobs)" ]; ok "2 実行中 job を検出" $?; rm data_lake/admin/jobs/x.json
[ -z "$(running_jobs)" ]; ok "2 job なしなら空" $?
run 2; [ -z "$(dc ps -q --status running backend-operator operator-gateway)" ]; ok "2 管理側 2 service が停止" $?
run 3; has "3 移行前 2026 年が記録と一致" 3 '^MATCH 2 files$' 1; has "3 退避した 4 file が読み戻せる" 3 ': OK$' 4
code_matches backend-public >/dev/null 2>&1; [ $? != 0 ]; ok "4 導入前の code は不一致と判定" $?
run 4; has "4 HEAD・起動・稼働 code" 4 '^(HEAD = APPROVED|UP [0-9]+|CODE MATCH backend-public)$' 3
# R2: 地点マスターを読めない状態は HTTP 200 のまま「データなし」になる → ウォームアップは合格にしない。直せば再起動なしで合格する
mkdir "$WORK/m_away"; mv data_lake/registry/*station_master.json "$WORK/m_away/"; run 4-warmup; mv "$OUT/4-warmup.log" "$OUT/4-warmup_no_master.log"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/tide/hourly?station=TK&date=2026-12-31")" = 200 ] && ! grep -q 'WARMUP OK' "$OUT/4-warmup_no_master.log" && [ ! -e "$WORK/public_process" ]; ok "R2 4 HTTP 200 でも 2026 年データが無ければ不合格" $?
mv "$WORK"/m_away/* data_lake/registry/; run 4-warmup; has "R2 4 ウォームアップ（復旧後、再起動なし）" 4-warmup '^WARMUP OK$' 1
echo '# drift' >> backend/app/services/tide_service.py; code_matches backend-public >/dev/null 2>&1; [ $? != 0 ]; ok "4 稼働 code の差異を検出" $?; git checkout -q backend/app/services/tide_service.py
cp "$WORK/deployed_at" "$WORK/d"; python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat(timespec="microseconds"))' > "$WORK/deployed_at"; code_matches backend-public >/dev/null 2>&1; [ $? != 0 ]; ok "4 配備後に再起動していない process を検出" $?; mv "$WORK/d" "$WORK/deployed_at"
mv $D/2026 "$WORK/validated_2026_old"; cp -R "$ROOT/$D/2026" "$ROOT/$D/2027" $D/
run 5; has "5 候補 8 file が承認済み一覧と一致" 5 '^(MATCH 8 files|202[67] OK 50 438000)$' 3
run 6; has "6 dry-run と全件照合" 6 'DRY_RUN_OK|^MATCH 8 files$' 2
# 指定漏れ: DRY_RUN_OK にはなるが、全件照合で不合格になる
tide publish --years 2026,2027 "${PUB[@]:4}" --dry-run > "$WORK/omit.json" 2>/dev/null; result_sums "$WORK/omit.json" > "$WORK/omit.sha256"; same "$CANDIDATE" "$WORK/omit.sha256" > "$OUT/6_omitted.log" 2>&1; rc=$?
[ $rc != 0 ] && grep -q DRY_RUN_OK "$WORK/omit.json" && grep -q '^> 376bdca7.*tide_extremes_2026' "$OUT/6_omitted.log"; ok "6 --replace-year 2026 の指定漏れを公開前に検出（DRY_RUN_OK でも不合格）" $?
live_sums | diff "$WORK/before.sha256" - >/dev/null; ok "6 dry-run 2 回の後も公開中は不変" $?
# R2: 公開前に公開バックエンドが再起動した / 止まった
dc restart backend-public >/dev/null 2>&1; wait_up >/dev/null; run 7; mv "$OUT/7.log" "$OUT/7_restarted.log"; [ ! -s "$WORK/publish.json" ] && ! grep -q PUBLISHED "$OUT/7_restarted.log"; ok "R2 7 再起動を検出し公開しない" $?; rm -f "$WORK/publish.json"
dc stop backend-public >/dev/null 2>&1; run interrupted; mv "$OUT/interrupted.log" "$OUT/interrupted_before_publish.log"; has "R2 中断（公開前・停止中）: 公開中 = 移行前、候補 = 承認済み" interrupted_before_publish '^MATCH (4|8) files$' 2
dc start backend-public >/dev/null 2>&1; wait_up >/dev/null; run 4-warmup; has "R2 4 再起動後のウォームアップやり直し" 4-warmup '^WARMUP OK$' 1
# dry-run の後で候補が変わったら、工程 7 は公開しない
cp $D/2027/manifest.json "$WORK/m"; echo >> $D/2027/manifest.json; run 7; mv "$OUT/7.log" "$OUT/7_tampered.log"; [ ! -e "$WORK/publish.json" ]; ok "7 候補の変更を検出し公開しない" $?; cp "$WORK/m" $D/2027/manifest.json
curl -fsS "$BASE/api/tide/hourly?station=TK&date=2026-12-31" | grep -q 'T10:00:00'; ok "7 公開前の API は移行前の世代" $?
run 7; has "7 直前照合と公開" 7 '^MATCH 8 files$|"PUBLISHED"' 2
run 8; has "8 公開後の全件照合" 8 '^MATCH 8 files$' 2
has "R2 8 公開後の照合まで同じ process" 8 '^SAME PROCESS$' 1
[ "$(tide_day TK 2026-12-31)" = "$(head -1 "$WORK/warmup_expected")" ]; ok "R2 8 照合が終わるまで API は移行前の値（ウォームアップの効果）" $?
dc kill backend-public >/dev/null 2>&1; dc start backend-public >/dev/null 2>&1; wait_up >/dev/null; same_process > "$OUT/8_killed.log" 2>&1; [ $? != 0 ]; ok "R2 8 異常終了・再起動を検出" $?
run interrupted; mv "$OUT/interrupted.log" "$OUT/interrupted_after_publish.log"; has "R2 中断（公開後）: 公開中 = 候補 = 承認済み" interrupted_after_publish '^MATCH 8 files$' 2
curl -fsS "$BASE/api/tide/hourly?station=TK&date=2027-01-01" > "$WORK/pre.json"; ok "8 切り替え後も再起動前の API は応答する" $?
run 9; has "9 再起動とウォームアップ" 9 '^UP |^warmup 200 ' 2
run 10; n=0; while read -r l; do grep -qxF -- "$l" "$OUT/10.log" && n=$((n+1)); done < <(sed -nE 's/^\| `((TK|QS) 202[67]-.*)` \|$/\1/p' "$TMP/doc.md"); [ $n = 4 ]; ok "10 文書の期待値 4 行と API が一致" $?
run 11; has "11 管理側の稼働 code と保護（反映は実行しない）" 11 '^CODE MATCH backend-operator$|auto_deploy False annual_generation guarded True$' 3
[ -z "$(dc ps -q --status running operator-gateway)" ]; ok "11 確認が終わるまで管理画面は開かない" $?
run rollback; has "切り戻し（データ全件一致・起動）" rollback 'ROLLED_BACK|^MATCH 4 files$|^UP ' 3; has "切り戻し後の API は移行前の世代" rollback 'T10:00:00' 1
[ "$(git rev-parse HEAD)" = "$CAND" ]; ok "切り戻しで code は戻していない" $?
NEW=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["generation_id"])' "$WORK/publish.json"); tide rollback --generation "$NEW" >/dev/null 2>&1; live_sums > "$WORK/re.sha256"; same "$CANDIDATE" "$WORK/re.sha256" >/dev/null; ok "新世代へ再切り替え" $?
dc logs --no-color backend-public 2>&1 | grep -iE 'tide' | grep -v 'HTTP/' | tail -5 > "$OUT/public_tide.log"; cp "$TMP/doc.md" "$OUT/executed_doc.md"; shasum -a 256 "$OUT/executed_doc.md" | cut -d' ' -f1 > "$OUT/executed_doc.sha256"; rm "$OUT/executed_doc.md"
grep -c '^PASS' "$OUT/result.txt"; ! grep '^FAIL' "$OUT/result.txt"
