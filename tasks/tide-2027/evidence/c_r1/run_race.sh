#!/usr/bin/env bash
# race_http.py を修正前・修正後の source に対して隔離 container（network none、専用 volume、operator の uid）で実行する。
# 使い方: run_race.sh <修正前 commit> <修正後 commit> <結果 directory>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; mkdir -p "$3"; OUT="$(cd "$3" && pwd)"; TMP="$(mktemp -d)"; P="ohg2-tide-race-$$"
trap 'docker rm -f $P-before $P-after >/dev/null 2>&1 || true; docker volume rm -f $P-before $P-after >/dev/null 2>&1 || true; rm -rf "$TMP"' EXIT
one() { mkdir "$TMP/$1"; git -C "$ROOT" archive "$2" backend | tar -x -C "$TMP/$1"; docker volume create "$P-$1" >/dev/null
    docker run --rm --network none -v "$P-$1:/work" --user 0:0 --entrypoint chown onhighground2-backend-public:latest 10002:10002 /work
    docker run --rm --name "$P-$1" --network none --user 10002:10002 -v "$P-$1:/work" -v "$TMP/$1:/src:ro" -v "$ROOT/data_lake:/data_lake:ro" \
        -v "$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated):/old2026:ro" -v "$ROOT/tasks/tide-2027/evidence/c_r1:/t:ro" -v "$OUT:/out" \
        -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python3 onhighground2-backend-public:latest /t/race_http.py "$1"; }
one before "$1" & a=$!; one after "$2" & b=$!; wait $a; wait $b
