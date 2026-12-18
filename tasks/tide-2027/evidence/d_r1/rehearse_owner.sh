#!/usr/bin/env bash
# TIDE-2027-D-R1: 潮位領域が root 所有（本番と同じ）の状態から、手順書の code block をそのまま実行する限定演習。
# 起点は本番の HEAD（9e8a424）。runtime-init の依存は本物の Compose 定義のまま残し、中身だけ何もしない command に替える。
# 使い方: rehearse_owner.sh bind <承認 commit の代わりにする SHA> <結果 directory（未作成）>
set -uo pipefail
MODE=$1; CAND=$2; ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; mkdir "$3" || exit 2; OUT="$(cd "$3" && pwd)"
TMP="$(mktemp -d)"; export DOCKER_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}" COMPOSE_PROJECT_NAME="ohg2-tide-reh-$MODE-$$" COMPOSE_FILE=docker-compose.yml:rehearsal.yml HOME="$TMP/home"
PORT=$([ "$MODE" = bind ] && echo 18092 || echo 18091); V="$COMPOSE_PROJECT_NAME"; PUB_IMG=onhighground2-backend-public:latest
REAL_DOCKER="$(docker context inspect -f '{{.Endpoints.docker.Host}}')"; export DOCKER_HOST="$REAL_DOCKER"
cleanup() { cd "$TMP/repo" 2>/dev/null && docker compose --profile operator down -v --remove-orphans >/dev/null 2>&1; docker volume rm -f "$V-data" "$V-lease" >/dev/null 2>&1; cd /; rm -rf "$TMP"; }
trap cleanup EXIT
mkdir "$HOME"; git clone -q --no-hardlinks "$ROOT" "$TMP/repo" && cd "$TMP/repo" && git checkout -q -B prod 9e8a424700ca76e10becf72c642bb4ea3d5c6004 || exit 2

# ── 本番相当の初期状態 ──
OLD=$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated); D=data_lake/validated/japan/tide/jma
mkdir -p $D data_lake/admin/{jobs,state,history,logs}; cp -R "$OLD" $D/2026; chmod -R u+w $D; echo "OPERATOR_AUTH_SECRET=$(openssl rand -hex 32)" > .env.operator
docker volume create "$V-data" >/dev/null; docker volume create "$V-lease" >/dev/null
docker run --rm --network none --user 0:0 -v "$V-data:/r" -v "$OLD:/src:ro" --entrypoint sh $PUB_IMG -c 'mkdir -p /r/backend/tide/jma /r/logs /r/cache &&
  cp /src/* /r/backend/tide/jma/ && chown -R 0:0 /r/backend/tide && mkdir /r/backend/weather && echo w > /r/backend/weather/x && chown 1000:1000 /r/backend && chmod 755 /r/backend/tide /r/backend/tide/jma && chmod 644 /r/backend/tide/jma/* && chown 10001:10001 /r/logs /r/cache'
docker run --rm --network none --user 0:0 -v "$V-lease:/l" -v "$ROOT/scripts/publish/init_lease_volume.py:/i.py:ro" --entrypoint python3 $PUB_IMG /i.py /l \
  --public-uid 10001 --public-gid 10001 --operator-uid 10002 --operator-gid 10002 --leases-gid 20001 >/dev/null
SRC=$([ "$MODE" = bind ] && echo "/var/lib/docker/volumes/$V-data/_data" || echo rt)
cat > rehearsal.yml <<Y
x-b: &b {build: !reset null, pull_policy: never, container_name: !reset null, dns: [127.0.0.1], restart: "no"}
services:
  runtime-init: {build: !reset null, pull_policy: never, container_name: !reset null, image: "onhighground2-runtime-init:latest", volumes: !override [], entrypoint: !override ["true"]}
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
docker compose --profile operator up -d runtime-init backend-public backend-operator operator-gateway > "$OUT/up.log" 2>&1 && docker compose up -d --no-deps frontend >> "$OUT/up.log" 2>&1 || { cat "$OUT/up.log"; exit 2; }

# ── 文書の code block を実行する ──
git show "$CAND:docs/operations/tide-annual-update.md" > "$TMP/doc.md"
block() { awk -v id="# block: $1" '$0==id{on=1} on&&/^```/{exit} on' "$TMP/doc.md" | sed -E \
  -e "s#^APPROVED=<.*>\$#APPROVED=$CAND#" -e "s#^BASE=.*#BASE=http://127.0.0.1:$PORT#" -e "s#^WP_URL=<.*>\$#WP_URL=http://127.0.0.1:$PORT/health#" -e "s#^PREV=<.*>\$#PREV=\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[\"previous_generation\"])' \"\$WORK/publish.json\")#"; }
FAILS=0; : > "$OUT/result.txt"
ok() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; FAILS=$((FAILS+1)); fi | tee -a "$OUT/result.txt"; [ "$2" = 0 ] || BAD=1; }
run() { local b; b="$(block "$1")"; [ -n "$b" ] || { ok "block $1 が文書にある" 1; return; }; { eval "$b"; } > "$OUT/$1.log" 2>&1; sed -i '' -e "s#$TMP#<TMP>#g" -e "s#$ROOT#<REPO>#g" "$OUT/$1.log"; }
has() { local n; n=$(grep -cE -- "$3" "$OUT/$2.log"); [ "$n" = "$4" ]; ok "$1" $?; }   # 期待する行数ちょうど
BAD=0
initat() { docker inspect -f '{{.State.StartedAt}} {{.State.FinishedAt}}' "$(dc ps -aq runtime-init)"; }
root() { docker run --rm --network none --user 0:0 -v "$V-data:/data_runtime" --entrypoint sh $PUB_IMG -c "$1"; }
run setup; has "0 基準の取得" setup 'APPROVED exists|^ +(8|2) ' 3; I0="$(initat)"
wait_up >/dev/null || { echo '演習環境が起動しない'; exit 2; }; curl -fsS -o /dev/null "$BASE/api/tide/current?lat=35.65&lon=139.77"
run 1; has "1 初期状態は root 所有（本番と同じ）" 1 '^TIDE_UID=0:0$' 1; run 1-fs; has "1 file system の表示" 1-fs '^filesystem=ext2/ext3$' 1
run 3b-check; run 3b; mv "$OUT/3b.log" "$OUT/3b_operator_running.log"; ! grep -q 'CHOWN DONE' "$OUT/3b_operator_running.log" && owner_list | diff "$WORK/owner_before" - >/dev/null; ok "3b 管理側が動いている間は変更しない" $?
run 2; run 3; has "3 退避と baseline" 3 '^MATCH 2 files$|: OK$' 5
# 想定外の entry（symlink / hard link / 余分な file）があれば確認で止まる。symlink の先は変わらない
root 'ln -s /data_runtime/backend/weather/x /data_runtime/backend/tide/jma/link'; run 3b-check; mv "$OUT/3b-check.log" "$OUT/3b-check_symlink.log"; has "3b symlink があれば確認が不合格" 3b-check_symlink '^OWNER EXPECTED$' 0
tide_only 'find /tide -xdev \( -type d -o -type f \) -exec chown -h 10002:10002 {} +'; [ "$(root 'stat -c %u:%g /data_runtime/backend/weather/x')" = 0:0 ] && outside_list | diff "$WORK/outside_before" - >/dev/null; ok "3b symlink の先と領域の外は変わらない" $?; root 'rm /data_runtime/backend/tide/jma/link; chown -R 0:0 /data_runtime/backend/tide'
root 'ln /data_runtime/backend/weather/x /data_runtime/backend/tide/jma/hard'; run 3b-check; mv "$OUT/3b-check.log" "$OUT/3b-check_hardlink.log"; has "3b hard link があれば確認が不合格" 3b-check_hardlink '^OWNER EXPECTED$' 0; root 'rm /data_runtime/backend/tide/jma/hard'
[ "$(tide_only 'ls -d /data_runtime /data_lake 2>/dev/null; ls /tide')" = jma ]; ok "3b 変更用 container からは潮位領域しか見えない" $?
run 3b-check; has "3b 確認 3 件" 3b-check '^(SAME DIRECTORY|NO SYMLINK OR MOUNT|OWNER EXPECTED)$' 3
tide_only 'chown 10002:10002 /tide /tide/jma/tide_hourly_2026.jsonl'; run 3b-rollback; mv "$OUT/3b-rollback.log" "$OUT/3b-rollback_partial.log"; has "3b 一部だけ変わった状態からの切り戻し" 3b-rollback_partial '^(OWNER RESTORED|OUTSIDE UNCHANGED|MATCH 4 files|TIDE_UID=0:0)$' 4
run 3b; has "3b 所有者だけ変わり、SHA・権限・領域外は不変、公開側 uid で全 file を読める" 3b '^(CHOWN DONE|OWNER CHANGED|OUTSIDE UNCHANGED|MATCH 4 files|TIDE_UID=10002:10002)$' 5
[ "$(dc exec -T backend-public id -u)" = 10001 ]; ok "3b 照合した process は公開側の uid 10001" $?
run 4; has "4 承認 code" 4 '^(HEAD = APPROVED|UP [0-9]+|CODE MATCH backend-public)$' 3; run 4-warmup; has "4 再起動後の公開側が新しい所有者の file を読める" 4-warmup '^WARMUP OK$' 1
mv $D/2026 "$WORK/validated_2026_old"; cp -R "$ROOT/$D/2026" "$ROOT/$D/2027" $D/; run 5; has "5 候補 8 file" 5 '^MATCH 8 files$' 1
run 3b-rollback; has "3b 工程 5 の後でも所有者を元へ戻せる" 3b-rollback '^(OWNER RESTORED|OUTSIDE UNCHANGED|MATCH 4 files|TIDE_UID=0:0)$' 4
TIDE_UID=10002:10002 tide publish --years 2026,2027 --replace-year 2026 --dry-run > "$OUT/cli_on_root_owned.log" 2>&1; [ $? != 0 ] && grep -q '所有者 uid=0' "$OUT/cli_on_root_owned.log"; ok "CLI は root 所有のままでは中止する（uid 10002）" $?
TIDE_UID=0:0; run 3b; has "3b もう一度変更" 3b '^(CHOWN DONE|OWNER CHANGED|OUTSIDE UNCHANGED|MATCH 4 files|TIDE_UID=10002:10002)$' 5
run 6; has "6 uid 10002 で dry-run と全件照合" 6 'DRY_RUN_OK|^MATCH 8 files$' 2; run 6-exchange; has "6 directory の交換" 6-exchange '^EXCHANGE OK /data_runtime/backend/tide$|^MATCH 4 files$' 2; [ -z "$(root 'ls -A /data_runtime/backend/tide | grep probe')" ]; ok "6 確認用 directory が残らない" $?
run 7; has "7 uid 10002 で公開" 7 '"PUBLISHED"' 1; run 8; has "8 公開後の照合と process" 8 '^(MATCH 8 files|SAME PROCESS)$' 3
owner_list > "$OUT/owner_published.txt"; ! grep -vq '^10002:10002 ' "$OUT/owner_published.txt"; ok "8 公開後の全 entry が 10002:10002" $?
run 9; has "9 再起動" 9 '^UP |^warmup 200 ' 2
[ "$(initat)" = "$I0" ]; ok "4・9 dc restart backend-public は runtime-init を起動しない" $?
P0="$(public_process)"; run 11; has "11 管理側の再開（docker start）" 11 '^OPERATOR HEALTHY$|^CODE MATCH backend-operator$|auto_deploy False annual_generation guarded True$' 4
[ "$(initat)" = "$I0" ] && [ "$(public_process)" = "$P0" ] && [ -z "$(dc ps -q --status running operator-gateway)" ]; ok "11 runtime-init・公開側・管理画面に影響なし" $?
docker start "$(dc ps -aq operator-gateway)" >/dev/null; [ -n "$(dc ps -q --status running operator-gateway)" ] && [ "$(initat)" = "$I0" ]; ok "11 管理画面だけを再開" $?
dc stop operator-gateway backend-operator >/dev/null 2>&1; dc start backend-operator >/dev/null 2>&1; [ "$(initat)" != "$I0" ] && echo "参考: dc start backend-operator は runtime-init を起動した" | tee -a "$OUT/result.txt" || echo "参考: dc start backend-operator は runtime-init を起動しなかった" | tee -a "$OUT/result.txt"
run rollback; has "切り戻し（所有者は 10002 のまま）" rollback 'ROLLED_BACK|^MATCH 4 files$|^UP ' 3; [ "$(dc exec -T backend-public stat -c %u:%g /data_runtime/backend/tide/jma)" = 10002:10002 ]; ok "切り戻し後の所有者" $?
shasum -a 256 "$TMP/doc.md" | cut -d' ' -f1 > "$OUT/executed_doc.sha256"; grep -c '^PASS' "$OUT/result.txt"; ! grep '^FAIL' "$OUT/result.txt"
