#!/usr/bin/env bash
# 専用 image file の loop mount（XFS）で、手順書の交換確認と公開 CLI（uid 10002）を実行する。引数: 承認 commit の代わりにする SHA
# loop mount のため、この container だけ privileged（network なし、専用 volume だけ）。終了時に umount して volume を消す。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"; V="ohg2-tide-xfs-$$"; TMP="$(mktemp -d)"
trap 'docker volume rm -f "$V" >/dev/null; rm -rf "$TMP"' EXIT
git -C "$ROOT" archive "$1" backend scripts data_lake/registry | tar -x -C "$TMP"; git -C "$ROOT" show "$1:docs/operations/tide-annual-update.md" > "$TMP/doc.md"
awk '/^# block: 6-exchange$/{on=1} on&&/^live_sums/{exit} on' "$TMP/doc.md" | sed -E "1d; 2s/^.* -c '//; \$s/'\$//" > "$TMP/probe.py"
docker volume create "$V" >/dev/null
docker run --rm -v "$V:/v" alpine:latest sh -c 'apk add -q xfsprogs && truncate -s 1G /v/x.img && mkfs.xfs -q /v/x.img'
OLD=$(ls -d "$ROOT"/data_lake/_backup/tide_2026_extremes_pre_r1_*/validated)
docker run --rm --privileged --network none --user 0:0 -v "$V:/v" -v "$TMP:/s:ro" -v "$OLD:/old:ro" -v "$ROOT/data_lake/validated/japan/tide/jma:/new:ro" --entrypoint bash onhighground2-backend-operator:latest -ec '
mkdir -p /x /data_runtime /data_lake; mount -o loop /v/x.img /x; trap "cd /; umount /data_runtime; umount /x" EXIT
mkdir -p /x/rt/backend/tide/jma /data_lake/validated/japan/tide; mount --bind /x/rt /data_runtime; ln -s /new /data_lake/validated/japan/tide/jma; cp -r /s/data_lake/registry /data_lake/
cp /old/*.json* /data_runtime/backend/tide/jma/; chmod 755 /x /x/rt /x/rt/backend /x/rt/backend/tide /x/rt/backend/tide/jma; chmod 644 /data_runtime/backend/tide/jma/*
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/s/backend; as() { setpriv --reuid 10002 --regid 10002 --clear-groups "$@"; }; T=/data_runtime/backend/tide
echo "filesystem=$(stat -f -c %T $T) kernel=$(uname -r)"; sums() { (cd $T/jma; sha256sum tide_*.jsonl); }
find $T -xdev \( -type d -o -type f \) -exec chown -h 10002:10002 {} +
as python3 /s/probe.py; before=$(sums)
EX=$(sums | sed -E "s/^([0-9a-f]+) +(.*)/--expect-sha256 \2=\1/"); CLI="as python3 /s/scripts/publish/publish_tide_generation.py --project-root /"
$CLI publish --years 2026,2027 --replace-year 2026 $EX > /tmp/p.json; grep -o "\"PUBLISHED\"" /tmp/p.json; sums
PREV=$(python3 -c "import json; print(json.load(open(\"/tmp/p.json\"))[\"previous_generation\"])"); $CLI rollback --generation "$PREV" | grep -o "\"ROLLED_BACK\""
[ "$(sums)" = "$before" ] && echo "切り戻し後の SHA-256 は公開前と一致"; ls -A $T'
