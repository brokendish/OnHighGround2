# 潮位表の年次更新

気象庁の潮位表は 1 年分ずつ公開される。年末年始は当年と翌年の両方が必要なため、公開中の潮位データは「年度一式」を 1 つの世代として扱い、まとめて切り替える。
対象者は operator。本番での実行には OWNER の承認が要る。

| やりたいこと | 使う節 |
|---|---|
| 次の年の候補を作る（開発機） | [候補の準備](#候補の準備開発機11〜12-月) |
| 2027 年を初めて入れる（新しい公開 CLI も同時に入る） | [初回移行](#初回移行2026--2026--2027) |
| 2028 年以降を追加する | [通常の年次更新](#通常の年次更新2028-年以降) |
| 公開済みの年の誤りを直す | [公開済み年度の修正](#公開済み年度の修正) |
| 終わった年を公開から外す | [旧年度を外す](#旧年度を外す1-月-2-日以降) |
| 直前の状態へ戻す | [切り戻し](#切り戻し) |

## 仕組み

| 場所（container 内の path） | 役割 |
|---|---|
| `/data_lake/{raw,normalized,validated}/japan/tide/jma/<年>/` | 年度ごとの作業領域。管理画面の取得・整形・検証はここまで |
| `/data_runtime/backend/tide/jma/` | 公開中の世代 |
| `/data_runtime/backend/tide/.jma_generations/<世代 ID>/` | 退避済みの世代（切り戻し先） |

- 公開は `scripts/publish/publish_tide_generation.py` だけが行う。検証済みの候補と公開中の directory を 1 回の操作で入れ替えるため、途中で止まっても旧世代か新世代のどちらか一式が残る。
- 管理画面・API の「反映」「戻す」は、潮位表では `TIDE_GENERATION_MANAGED` で拒否される。**この拒否は隔離環境の test で確認するもので、本番で試してはならない。** 保護の無い code が動いていると、押した時点で公開中の年度が消える。
- 公開済みの年度は公開中の file を引き継ぐ。作業領域を直しても、`--replace-year` を付けない限り公開内容は変わらない。
- 公開 API は、1 回の読み込みを必ず 1 つの世代だけで行う。公開・切り戻しと読み込みが重なっても世代は混ざらないので、**切り替えのために `backend-public` を止める必要はない**。ただし読み込んだ世代を process 内に保持するため、新しい世代を返すには切り替え後の再起動が要る。
- **無停止ではない。** 再起動のたびに、起動が終わるまで全 API が応答しない。**1 回約 90 秒、初回移行は 2 回で合計約 3 分**を見込む（本番の host 起動時の記録が約 85 秒。単独の再起動は未計測）。初回移行以外は 1 回再起動する。

## メモリの基準

現在の本番（物理 3.9 GiB、swap 2 GiB、WordPress と同居）での値。構成が変わったら見直し、OWNER の承認を受ける。判定は工程 0 の `mem_gate`（その時点の確認）と `mem_watch`（継続した監視）で行う。

| 時点 | 進んでよい条件 |
|---|---|
| 工程 1（作業前） | MemAvailable 900 MiB 以上、swap 空き 600 MiB 以上、`mem_gate` の 15 秒間の swap 入出力が 10 MiB 未満 |
| 工程 4 の後 | MemAvailable 800 MiB 以上 |
| 工程 9〜11 | MemAvailable 600 MiB 以上 |

次のどれかになったら[切り戻す](#切り戻し)（公開前なら中止する）。

- MemAvailable 500 MiB 未満が 5 分続く。
- swap 使用量が作業前より 200 MiB 以上増える。
- 60 秒間の swap-in と swap-out の合計が 10 MiB 以上の状態が、さらに 60 秒以上続く。量は `/proc/vmstat` の差分に実際の page の大きさを掛けて求める（2026-12-19 に OWNER が変更。以前は量を問わず 1 分続けば中止だった）。
- memory PSI の some avg60 が 5% を超える。
- OOM が発生する。
- WordPress が異常、または 5 秒を超える応答が 2 回続く。

**急な低下やサービスの異常では、5 分待たずに中断する。** `mem_watch` は、MemAvailable が 300 MiB を切るか 1 分間に 200 MiB 以上減ったとき、公開 API の `/health` が 2 回続けて失敗したときに、すぐ中断の判定を出す。
切り戻し条件に当たらなくても、「進んでよい条件」を満たさない間は次へ進まず、**正常完了ともしない**（`MEM HOLD`）。10 分観察しても戻らなければ OWNER と決める。

## 候補の準備（開発機、11〜12 月）

1. 気象庁の地点一覧 `https://www.data.jma.go.jp/kaiyou/db/tide/suisan/station<年>.php` で地点の増減を確認する。
2. `data_lake/registry/dataset_definitions.json` の前年の定義を複製し、年をすべて新しい年に変える。
3. 取得・整形・検証を行う。

```bash
Y=<新しい年>; D=japan/tide/jma/$Y
python3 scripts/download/download_tide_jma.py   --raw-dir data_lake/raw/$D --year $Y
python3 scripts/normalize/normalize_tide_jma.py --input data_lake/raw/$D --output-dir data_lake/normalized/$D
python3 scripts/validate/validate_tide_jma.py   --input-dir data_lake/normalized/$D --output-dir data_lake/validated/$D
```

- **成功**: 3 つとも終了コード 0。`download_report.json` の `failed` が 0、`validation_report.json` の `passed` が true。
- **中止**: 1 地点でも取得できない。再実行すると不足分だけ取得する。地点の廃止を公式一覧で確認できた場合は、地点マスターの変更として別に扱う。
- 取得済みの原典を取り直すときは、`data_lake/raw/.../<年>/` を別の場所へ移してから実行する（既存 file は再取得しない）。
- 検証 script の合格は件数と形式の確認で、原典との一致は保証しない。正規化とは別の方法で原典と全件照合する（例: `tasks/tide-2027/evidence/r1/verify_extremes_2026.py`）。

4. **承認用の候補一覧**（公開後に並ぶ全 file の sha256）を作り、OWNER の承認を受けて Git に残す。公開前後の照合はすべてこの一覧を基準にする。初回移行の一覧は `tasks/tide-2027/evidence/c_r1/candidate_2026_2027.sha256`。

```bash
# 引き継ぐ年は前回の承認済み一覧から、新しい年は作業領域から取る
{ grep "_<残す年>\." <前回の承認済み一覧>
  (cd data_lake/validated/$D && sha256sum tide_hourly_$Y.jsonl tide_extremes_$Y.jsonl manifest.json validation_report.json |
     sed -E "s/(manifest|validation_report)\.json/\1_$Y.json/"); } | sort -k2 > <承認用の候補一覧>
```

## 初回移行（2026 → 2026 + 2027）

現在の本番には、新しい公開 CLI も管理画面の保護も無い前提で進める。repository の root で、最初から最後まで同じ shell で実行する。
どの工程も「成功」の条件を満たさなければ、次へ進まない。

### 0. 変数と関数

`APPROVED` には、OWNER が本番反映用に最終承認した commit SHA を 40 桁で入れる。branch 名や短縮 SHA は使わない。**この文書は特定の commit を承認済みとして扱わない。**
照合の基準にする 2 つの一覧は、その commit から直接取り出す（`git fetch` は作業ツリーも稼働中の code も変えない）。

```bash
# block: setup
APPROVED=<OWNER が最終承認した commit SHA（40 桁）>
BASE=http://127.0.0.1:8080
WP_URL=<同居する WordPress の URL>
PROC=/proc
WORK="$HOME/tide-$(date -u +%Y%m%dT%H%M%SZ)"; mkdir "$WORK"
git fetch origin; git cat-file -e "$APPROVED^{commit}" && echo "APPROVED exists"
CANDIDATE="$WORK/approved_candidate.sha256"   # 公開後に並ぶべき全 8 file
BASELINE="$WORK/approved_baseline.sha256"     # 移行前に公開されているはずの 2026 年の JSONL
git show "$APPROVED:tasks/tide-2027/evidence/c_r1/candidate_2026_2027.sha256" > "$CANDIDATE"
git show "$APPROVED:tasks/tide-2027/evidence/baseline_2026.sha256" | grep 'jsonl$' | sort -k2 > "$BASELINE"
wc -l "$CANDIDATE" "$BASELINE"

dc() { docker compose --profile operator "$@"; }
mount_of() {  # service の /data_runtime の実体（bind なら host の path、volume なら volume 名）
  docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data_runtime"}}{{.Type}} {{if .Name}}{{.Name}}{{else}}{{.Source}}{{end}}{{end}}{{end}}' "$(dc ps -aq "$1")"; }
live_sums() {  # 公開中の全 file。container の中から読むので、bind mount でも named volume でも同じ
  dc exec -T backend-public sh -c 'cd /data_runtime/backend/tide/jma && sha256sum tide_*.jsonl manifest*.json validation_report*.json' | sort -k2; }
candidate_sums() {  # 作業領域にある候補を、公開時の file 名で一覧にする
  for y in "$@"; do ( cd "data_lake/validated/japan/tide/jma/$y" &&
    sha256sum "tide_hourly_$y.jsonl" "tide_extremes_$y.jsonl" manifest.json validation_report.json |
    sed -E "s/(manifest|validation_report)\.json/\1_$y.json/" ); done | sort -k2; }
result_sums() {  # 公開 CLI の出力 JSON に書かれた全 file（publish なら候補、status なら公開中）
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); [print(v["sha256"]+"  "+n) for n,v in d.get("files", d.get("live_files")).items()]' "$1" | sort -k2; }
same() { diff "$1" "$2" && echo "MATCH $(($(wc -l < "$1"))) files"; }   # 違いがあれば表示して失敗する
wait_up() { for i in $(seq 300); do curl -fsS -m 2 "$BASE/health" >/dev/null 2>&1 && { echo "UP ${i}"; return 0; }; sleep 1; done; echo "NOT UP"; return 1; }
running_jobs() {  # 実行中・待機中の管理 job。1 行も出なければ無し
  dc exec -T backend-operator python3 -c 'import json,pathlib
for p in pathlib.Path("/data_lake/admin/jobs").glob("*.json"):
    j=json.loads(p.read_text())
    if j["status"] in ("queued","running"): print(j["job_id"], j["job_type"], j["dataset_id"], j["status"])'; }
code_matches() {  # 稼働中 container が読んでいる code が APPROVED と一致し、その配備より後に起動していること
  mkdir -p "$WORK/approved" && git archive "$APPROVED" backend scripts | tar -x -C "$WORK/approved" &&
  (cd "$WORK/approved/backend" && find app app_public.py app_operator.py -name '*.py' -type f -exec sha256sum {} +) |
    dc exec -T "$1" sh -c 'cd /app && sha256sum -c --quiet -' &&
  (cd "$WORK/approved/scripts" && find publish -type f -exec sha256sum {} +) |
    dc exec -T "$1" sh -c 'cd /scripts && sha256sum -c --quiet -' &&
  python3 -c 'import sys; sys.exit(sys.argv[1] <= sys.argv[2])' \
    "$(docker inspect -f '{{.State.StartedAt}}' "$(dc ps -q "$1")")" "$(cat "$WORK/deployed_at")" &&
  echo "CODE MATCH $1"; }
tide_day() {  # 公開 API が返す 1 地点・1 日分を 1 行で表示する: 地点 日付 毎時の件数 満潮 干潮
  curl -fsS "$BASE/api/tide/hourly?station=$1&date=$2" | python3 -c 'import json,sys
d=json.load(sys.stdin); f=lambda k: " ".join(t["time"][11:16]+"/"+str(t["tide_cm"]) for t in (d["extremes"] or {}).get(k, []))
print(d["station"], d["date"], len(d["records"]), "満潮", f("high_tides"), "干潮", f("low_tides"))'; }
public_process() { docker inspect -f '{{.Id}} {{.State.Status}} {{.State.StartedAt}} restarts={{.RestartCount}}' "$(dc ps -aq backend-public)"; }
same_process() {  # 工程 4 でウォームアップした公開バックエンドが、止まらずに動き続けていること
  public_process | diff "$WORK/public_process" - && echo "SAME PROCESS"; }
mem_now() {  # 空き swap空き swap使用（MiB）、swap 入出力の累計（page）、OOM の累計、PSI some avg60、swap-in・swap-out の累計（page）
  echo $(awk '/^MemAvailable/{a=$2} /^SwapTotal/{t=$2} /^SwapFree/{f=$2} END{printf "%d %d %d", a/1024, f/1024, (t-f)/1024}' "$PROC/meminfo") \
    $(awk '/^pswp(in|out) /{s+=$2} /^oom_kill /{o=$2} END{printf "%d %d", s, o}' "$PROC/vmstat") \
    $(sed -nE 's/^some .*avg60=([0-9.]+).*/\1/p' "$PROC/pressure/memory") \
    $(awk '/^pswpin /{i=$2} /^pswpout /{o=$2} END{printf "%d %d", i, o}' "$PROC/vmstat"); }
PAGE=$(getconf PAGESIZE); SWAP_LIMIT=$((10*1024*1024))   # swap 入出力の判定に使う page の大きさと、合計の基準（10 MiB）
mib() { awk -v n="$1" -v p="$PAGE" 'BEGIN{printf "%.2f", n*p/1048576}'; }   # page 数を MiB で表示する
mem_gate() {  # mem_gate <空きの下限> [swap 空きの下限]: 5 秒おきに 4 回見て、全部が条件を満たすときだけ成功
  local a f u s o p si so first="" bad=0 i
  for i in 1 2 3 4; do
    read -r a f u s o p si so <<< "$(mem_now)"; echo "空き=$a swap空き=$f swap使用=$u PSI=$p"
    [ "$a" -ge "$1" ] && [ "$f" -ge "${2:-0}" ] && awk -v p="$p" 'BEGIN{exit !(p<=5)}' || bad=1
    first=${first:-$s}; [ "$i" = 4 ] || sleep 5
  done
  s=$((s-first)); [ $((s*PAGE)) -ge "$SWAP_LIMIT" ] && bad=1
  [ "$bad" = 0 ] && echo "MEM GATE OK（swap 入出力 $(mib $s) MiB/15 秒）" || { echo "MEM GATE NG（swap 入出力 $(mib $s) MiB/15 秒）"; return 1; }; }
mem_watch() {  # mem_watch <分>: 10 秒おきに監視する。MEM OK（0）/ MEM ABORT = 切り戻す（1）/ MEM HOLD = 完了としない（2）
  local a f u s o p si so bu bo low="" io="" wp=0 ap=0 why="" min=999999 hist="" old end=$((SECONDS + $1*60)) x
  local T=() I=() O=() wi wo wmax=0 pmax=0 umax=0 u0="" i0 o0 w h
  read -r x x bu x bo x < "$WORK/mem_base" || { echo "MEM ABORT: 作業前の記録が無い"; return 1; }
  while :; do
    read -r a f u s o p si so <<< "$(mem_now)"; x=$SECONDS; [ "$a" -lt "$min" ] && min=$a
    [ -n "$u0" ] || { u0=$u; i0=$si; o0=$so; }; [ "$u" -gt "$umax" ] && umax=$u; pmax=$(awk -v a="$p" -v b="$pmax" 'BEGIN{print (a>b)?a:b}')
    if [ "$a" -lt 500 ]; then low=${low:-$x}; [ $((x-low)) -ge 300 ] && why="空き 500 MiB 未満が 5 分継続"; else low=""; fi
    # 直近 60 秒の swap-in・swap-out。60 秒以上前の記録のうち最新のものとの差（開始から 60 秒までは開始時との差）
    T+=("$x"); I+=("$si"); O+=("$so")
    while [ ${#T[@]} -gt 1 ] && [ $((x-T[1])) -ge 60 ]; do T=("${T[@]:1}"); I=("${I[@]:1}"); O=("${O[@]:1}"); done
    wi=$((si-I[0])); wo=$((so-O[0])); [ $((wi+wo)) -gt "$wmax" ] && wmax=$((wi+wo))
    if [ $(((wi+wo)*PAGE)) -ge "$SWAP_LIMIT" ]; then io=${io:-$x}; [ $((x-io)) -ge 60 ] && why="60 秒の swap 入出力 10 MiB 以上が 60 秒継続（直近 $(mib $((wi+wo))) MiB）"; else io=""; fi
    hist="$hist $a"; set -- $hist; [ $# -gt 7 ] && { shift; hist="$*"; }; old=$1
    [ $((old-a)) -ge 200 ] && why="空きが 1 分で $((old-a)) MiB 低下"
    [ "$a" -lt 300 ] && why="空き 300 MiB 未満"
    [ $((u-bu)) -ge 200 ] && why="swap 使用が作業前より $((u-bu)) MiB 増加"
    awk -v p="$p" 'BEGIN{exit !(p>5)}' && why="PSI some avg60 = $p"
    [ "$o" -gt "$bo" ] && why="OOM 発生"
    w="$(curl -s -o /dev/null -m 5 -w '%{http_code}/%{time_total}' "$WP_URL")"; [ "${w%%/*}" = 200 ] && wp=0 || { wp=$((wp+1)); [ $wp -ge 2 ] && why="WordPress の異常または 5 秒超が 2 回継続"; }
    curl -fsS -o /dev/null -m 5 "$BASE/health" 2>/dev/null && { ap=0; h=OK; } || { h=NG; ap=$((ap+1)); [ $ap -ge 2 ] && why="公開 API の異常が 2 回継続"; }
    echo "$(date +%T) 空き=$a swap空き=$f swap使用=$u PSI=$p 60秒in=$(mib $wi) out=$(mib $wo) API=$h WP=$w"
    [ -n "$why" ] && break
    [ "$x" -ge "$end" ] && break; sleep 10
  done
  echo "集計: 空き最小=$min swap使用 $u0→$u（最大 $umax、作業前 $bu） swap-in=$(mib $((si-i0))) swap-out=$(mib $((so-o0))) 60秒合計の最大=$(mib $wmax) PSI最大=$pmax"
  [ -n "$why" ] && { echo "MEM ABORT: $why"; return 1; }
  [ "$min" -ge 600 ] && echo "MEM OK（最小 $min MiB）" || { echo "MEM HOLD（最小 $min MiB、600 MiB 未満があった）"; return 2; }; }
tide_only() {  # 潮位領域だけを見せた使い捨て container で、root として command を実行する（工程 3b 専用）
  docker run --rm --network none --read-only --user 0:0 --cap-drop ALL --cap-add CHOWN --cap-add DAC_READ_SEARCH --security-opt no-new-privileges \
    --mount "type=bind,src=$TIDE_DIR,dst=/tide,bind-recursive=disabled" --entrypoint sh "$(docker inspect -f '{{.Image}}' "$(dc ps -aq backend-public)")" -c "$1"; }
owner_list() {  # 潮位領域の全 entry: 所有者 権限 種類 path（file は hard link 数も）
  dc exec -T backend-public sh -c 'cd /data_runtime/backend/tide && find . \( -type f -printf "%U:%G %m f links=%n %p\n" -o -printf "%U:%G %m %y %p\n" \)' | LC_ALL=C sort -k3; }
outside_list() {  # 潮位領域の外側の所有者と権限
  dc exec -T backend-public sh -c 'stat -c "%u:%g %a %n" /data_runtime /data_runtime/* /data_runtime/backend/*' | grep -v ' /data_runtime/backend/tide$'; }
tide() {  # 公開 CLI。潮位領域の所有者と同じ uid で実行する（違う uid では CLI が中止する）
  dc run --rm --no-deps -T --user "$TIDE_UID" --entrypoint python3 backend-operator /scripts/publish/publish_tide_generation.py "$@"; }
```

- **成功**: `APPROVED exists`、候補 8 行、移行前 2 行。

### 1. 現状の確認（何も変更しない）

```bash
# block: 1
git rev-parse HEAD; git status --short; dc ps -a
mount_of backend-public; mount_of backend-operator
TIDE_UID="$(dc exec -T backend-public stat -c '%u:%g' /data_runtime/backend/tide)"; echo "TIDE_UID=$TIDE_UID"
dc exec -T backend-public sh -c 'id; ls -lan /data_runtime/backend/tide /data_runtime/backend/tide/jma; df -h /data_runtime'
docker stats --no-stream
curl -fsS "$BASE/api/tide/hourly?station=TK&date=2026-12-31"; echo
```

```bash
# block: 1-mem
cat /proc/swaps; vmstat 5 3
mem_gate 900 600 && mem_now > "$WORK/mem_base"; cat "$WORK/mem_base"
```

```bash
# block: 1-fs
dc exec -T backend-public sh -c 'stat -f -c "filesystem=%T" /data_runtime/backend/tide; uname -r'
```

- **成功**: `mount_of` の 2 行が同じで、`bind <path>` か `volume <名前>` のどちらか。host の `data_runtime/` が公開データの実体とは限らないので、以降はこの結果だけを根拠にする。
- **成功**: `TIDE_UID` が `10002:10002`（工程 3b は行わない）か `0:0`（工程 3b で変更する）。`0:0` のままでは公開しない。
- **成功**: file system が `xfs` か `ext2/ext3`（ext4 の表示）。どちらも directory の交換に対応する。実際に交換できることは工程 6 で確認する。
- **成功**: `MEM GATE OK`（[メモリの基準](#メモリの基準)）。2 年分の保持で、公開バックエンドは約 250 MiB 増える見込み。disk の空きが 1 GB 以上ある。
- **中止**: 配置・所有者・メモリのどれかを確認できない、2 行が違う、`TIDE_UID` が上の 2 つ以外、`MEM GATE NG`、`git status` の未 commit 差分が承認 commit の変更 file と重なる。

### 2. 管理操作と競合ジョブを止める

```bash
# block: 2
running_jobs                                   # 1 行でも出たら終わるまで待つ
dc stop operator-gateway backend-operator      # 以降、工程 11 まで管理画面は使えない
dc ps -a backend-operator operator-gateway
pgrep -af 'tide_jma|publish_tide_generation' || echo "host 側の潮位処理なし"
```

```bash
# block: 2-host
crontab -l; sudo crontab -l; sudo ls /var/spool/cron/crontabs /etc/cron.d /etc/cron.hourly /etc/cron.daily /etc/cron.weekly
systemctl list-timers --all --no-pager; systemctl --user list-timers --all --no-pager
sudo grep -rlE 'tide|data_lake|data_runtime|OnHighGround2|docker' /etc/cron* /var/spool/cron /etc/systemd/system || echo "定期処理に該当なし"
```

- **成功**: ジョブが無い状態で 2 つとも停止した。
- **成功**: 作業用 user と**管理者（root）の両方の crontab**、`/etc/cron.*`、systemd timer（system と user）に、潮位・dataset・Docker を扱う処理が無い。最後の command が file 名を出したら中身を確認する。該当があれば、止め方を OWNER と決めるまで進まない。
- **中止**: 実行中のジョブを止めてしまった。内容を確認するまで進まない。
- 保護の無い旧 code の管理バックエンドは、ここから先、二度と起動しない。

### 3. 現行データの退避

```bash
# block: 3
dc exec -T backend-public tar -C /data_runtime/backend/tide/jma -cf - . > "$WORK/tide_before.tar"
live_sums > "$WORK/before.sha256"; cat "$WORK/before.sha256"
mkdir "$WORK/before" && tar -xf "$WORK/tide_before.tar" -C "$WORK/before"
(cd "$WORK/before" && sha256sum -c "$WORK/before.sha256")
grep 'jsonl$' "$WORK/before.sha256" > "$WORK/before.jsonl.sha256"; same "$BASELINE" "$WORK/before.jsonl.sha256"
```

- **成功**: 退避した全 file が `OK` で、移行前の 2026 年が記録どおり（`MATCH 2 files`）。
- **中止**: 一致しない。原因が分かるまで公開しない。値を合わせるための再生成はしない。

### 3b. 潮位領域の所有者の変更（初回移行で `TIDE_UID=0:0` のときだけ）

公開 CLI は、潮位領域の所有者と同じ uid でしか動かない。管理側と同じ `10002:10002` に 1 度だけ変更する。**本番の権限変更なので OWNER の承認が要る。**

| | |
|---|---|
| 対象 | 公開中の `/data_runtime/backend/tide` と、その中の `jma/`、`jma/` の 4 file。合計 6 entry |
| 対象外 | それ以外の全部。**`data_runtime` や `data_runtime/backend` への `chown -R` は禁止** |
| 変えないもの | 権限（directory 755、file 644）、file の内容 |

潮位領域だけを見せた container で変更するため、外側は path を間違えても変わらない。symlink はたどらず（`find` の既定と `chown -h`）、中に別の mount があっても見えない（`bind-recursive=disabled`）。

```bash
# block: 3b-check
case "$(mount_of backend-public)" in "bind /"*) TIDE_DIR="$(mount_of backend-public | sed 's/^bind //')/backend/tide";; *) TIDE_DIR="";; esac; echo "対象: $TIDE_DIR"
[ "$(tide_only 'stat -c %d:%i /tide')" = "$(dc exec -T backend-public stat -c %d:%i /data_runtime/backend/tide)" ] && echo "SAME DIRECTORY"
dc exec -T backend-public sh -c 'test "$(readlink -f /data_runtime/backend/tide/jma)" = /data_runtime/backend/tide/jma && ! grep " /data_runtime/backend" /proc/self/mountinfo && echo "NO SYMLINK OR MOUNT"'
outside_list > "$WORK/outside_before"; owner_list > "$WORK/owner_before"; cat "$WORK/owner_before"
printf '%s\n' '0:0 755 d .' '0:0 755 d ./jma' '0:0 644 f links=1 ./jma/manifest.json' '0:0 644 f links=1 ./jma/tide_extremes_2026.jsonl' \
  '0:0 644 f links=1 ./jma/tide_hourly_2026.jsonl' '0:0 644 f links=1 ./jma/validation_report.json' | diff - "$WORK/owner_before" && echo "OWNER EXPECTED"
```

- **成功**: `SAME DIRECTORY`、`NO SYMLINK OR MOUNT`、`OWNER EXPECTED` の 3 つ。変更前の所有者・group・権限は `"$WORK/owner_before"` に残る。
- **中止**: 1 つでも出ない。symlink、hard link、別の mount、想定外の file や権限がある。`volume` 方式だった場合も、この工程は使わず OWNER と決める。

```bash
# block: 3b
[ -z "$(dc ps -q --status running backend-operator operator-gateway)" ] && tide_only 'find /tide -xdev \( -type d -o -type f \) -exec chown -h 10002:10002 {} +' && echo "CHOWN DONE"
owner_list > "$WORK/owner_after"; sed 's/^0:0 /10002:10002 /' "$WORK/owner_before" | diff - "$WORK/owner_after" && echo "OWNER CHANGED"
outside_list | diff "$WORK/outside_before" - && echo "OUTSIDE UNCHANGED"
live_sums > "$WORK/owner_after.sha256"; same "$WORK/before.sha256" "$WORK/owner_after.sha256"
TIDE_UID="$(dc exec -T backend-public stat -c '%u:%g' /data_runtime/backend/tide)"; echo "TIDE_UID=$TIDE_UID"
```

- **成功**: `CHOWN DONE`、`OWNER CHANGED`（所有者だけが変わり、権限は同じ）、`OUTSIDE UNCHANGED`、`MATCH 4 files`、`TIDE_UID=10002:10002`。照合は公開バックエンドの process と同じ user で全 file を読むので、読み取り権限の確認も兼ねる。
- **切り戻し**: 1 つでも出ない。一部だけ変わった状態でも、次で全 entry を元へ戻せる。

```bash
# block: 3b-rollback
tide_only 'find /tide -xdev \( -type d -o -type f \) -exec chown -h 0:0 {} +'
owner_list | diff "$WORK/owner_before" - && echo "OWNER RESTORED"; outside_list | diff "$WORK/outside_before" - && echo "OUTSIDE UNCHANGED"
live_sums > "$WORK/owner_restored.sha256"; same "$WORK/before.sha256" "$WORK/owner_restored.sha256"
TIDE_UID="$(dc exec -T backend-public stat -c '%u:%g' /data_runtime/backend/tide)"; echo "TIDE_UID=$TIDE_UID"
```

- **成功**: `OWNER RESTORED`、`OUTSIDE UNCHANGED`、`MATCH 4 files`、`TIDE_UID=0:0`。作業は中止し、原因を OWNER に報告する。戻らない場合は公開バックエンドを再起動せず、`"$WORK/owner_before"` と退避を添えて OWNER と決める。
- 所有者の切り戻しを使うのは**工程 5 まで**。工程 6 以降は公開 CLI の管理 file が増えるので、データを切り戻す場合も所有者は `10002:10002` のままにする（公開側は読める）。
- **変更後は、管理側の code が潮位領域へ書き込めるようになる。** 反映の拒否が無い旧 code の管理バックエンドを起動すると、公開中の年度を消せる状態になる。工程 11 の確認が終わるまで起動しない。移行をやめて旧 code の管理側を再開するなら、その前に必ず所有者を戻す。

### 4. 承認済み code の導入

```bash
# block: 4
git rev-parse HEAD > "$WORK/code_before"
git diff --stat "$(cat "$WORK/code_before")" "$APPROVED" -- docker-compose.yml nginx.conf backend/Dockerfile backend/Dockerfile.operator backend/requirements.txt
git merge --ff-only "$APPROVED"; test "$(git rev-parse HEAD)" = "$APPROVED" && echo "HEAD = APPROVED"
python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat(timespec="microseconds"))' > "$WORK/deployed_at"
dc restart backend-public; wait_up                        # 1 回目の停止
code_matches backend-public
docker inspect -f '{{.Image}} {{.State.StartedAt}}{{range .Mounts}}{{println}}{{.Type}} {{.Source}} -> {{.Destination}}{{end}}' "$(dc ps -q backend-public)"
```

- **成功**: `git diff --stat` が空（image の再 build や構成変更が不要）、`HEAD = APPROVED`、`UP`、`CODE MATCH backend-public`。`/app` が、確認した repository の `backend` から mount されている。
- **中止**: `git diff --stat` に何か出る（別の反映計画が要る）、`HEAD` が違う、code が一致しない。
- 公開より先に `backend-public` を再起動するのは、世代の混在を防ぐ読み込み処理を先に動かすため。この順序を入れ替えない。

続けてウォームアップする。公開側は最初の要求で潮位を読み込むので、ここで移行前の世代を読み込ませておく。

```bash
# block: 4-warmup
printf '%s\n' 'TK 2026-12-31 24 満潮 10:00/166 干潮 04:00/74 17:00/80' 'QS 2026-12-31 24 満潮 10:00/160 干潮 03:00/74 17:00/79' > "$WORK/warmup_expected"
for s in TK QS; do tide_day "$s" 2026-12-31; done > "$WORK/warmup"
diff "$WORK/warmup_expected" "$WORK/warmup" && public_process > "$WORK/public_process" && echo "WARMUP OK"; cat "$WORK/public_process"
```

- **成功**: `WARMUP OK`。移行前の 2026 年の値（工程 3 で記録と一致したもの）が返った。潮位 API はデータを読めないときも HTTP 200 を返すので、200 だけでは成功としない。
- **中止**: 値が違う、件数が 24 でない、応答しない。公開へ進まない。

```bash
# block: 4-mem
mem_gate 800
```

- **成功**: `MEM GATE OK`。**中止**: `MEM GATE NG`。公開へ進まない。
- **これは補助の対策で、候補の固定を保証しない。** 防ぐのは、工程 8 の照合より前に来た要求が未照合の世代を読み込むことだけ。`backend-public` が再起動すれば効果は消える。候補の固定は、工程 2 の停止・確認、工程 5 の変更禁止、工程 6〜8 の全件照合で守る。
- **ここから工程 8 の照合が終わるまで、`backend-public` を再起動しない。** 異常終了・再起動したときは作業を中断し、[公開バックエンドが止まったとき](#公開バックエンドが止まったとき工程-48)へ進む。
- `backend-public` が起動しない場合は `git checkout --detach "$(cat "$WORK/code_before")"` と再起動で公開側だけを戻せる。潮位データはまだ変わっていない。**管理バックエンドは停止したままにする。**

### 5. 候補の準備

開発機から `data_lake/validated/japan/tide/jma/2026/` と `2027/` を**両方**、同じ path へ転送する。既にある 2026 年は先に `"$WORK"` へ移す。本番の管理画面や script で作り直すと `manifest.json` の sha256 が変わり、承認済み候補と一致しなくなる。

```bash
# block: 5
for y in 2026 2027; do python3 -c 'import json,sys
d="data_lake/validated/japan/tide/jma/%s/" % sys.argv[1]; r=json.load(open(d+"validation_report.json")); m=json.load(open(d+"manifest.json"))
assert r["passed"] is True and r["year"] == m["year"] == sys.argv[1] and len(m["sha256"]) == 2; print(sys.argv[1], "OK", m["station_count"], m["hourly_records"])' "$y"; done
candidate_sums 2026 2027 > "$WORK/candidate.sha256"; same "$CANDIDATE" "$WORK/candidate.sha256"
```

- **成功**: 2 年とも `OK`、`MATCH 8 files`。
- **ここから工程 8 まで、候補を変更しない。** 次の全部が条件。1 つでも保証できなければ公開しない。
  - 管理側の 2 service が停止したまま（`dc up` や `--profile operator` での起動をしない）。
  - 実行中・待機中の管理 job が無い。
  - host の定期処理（crontab、systemd timer）に、潮位・dataset の更新が無い。
  - 取得・整形・検証の script の実行、候補の転送・編集を誰もしない。

### 6. Dry-run と候補の全件照合

```bash
# block: 6
PUB=(--years 2026,2027 --replace-year 2026)
while read -r sha name; do PUB+=(--expect-sha256 "$name=$sha"); done < "$BASELINE"
tide publish "${PUB[@]}" --dry-run > "$WORK/dry_run.json"; grep '"result"' "$WORK/dry_run.json"
result_sums "$WORK/dry_run.json" > "$WORK/dry_run.sha256"; same "$CANDIDATE" "$WORK/dry_run.sha256"
```

- **成功**: `DRY_RUN_OK` **かつ** `MATCH 8 files`。
- **中止**: 終了コード 0 や `DRY_RUN_OK` だけでは公開しない。`--replace-year 2026` を忘れても `DRY_RUN_OK` になり、`tide_extremes_2026.jsonl` と `manifest_2026.json` の違いとしてだけ現れる。

続けて、この file system で directory を交換できることを確かめる。潮位領域に空の directory を 2 つ作り、公開 CLI と同じ関数で入れ替えて消す。公開中の `jma/` には触れない。

```bash
# block: 6-exchange
dc run --rm --no-deps -T --user "$TIDE_UID" --entrypoint python3 backend-operator -c 'import pathlib, shutil, tempfile
from app.services import tide_generation as tg
base = pathlib.Path("/") / tg.RUNTIME_REL.parent
d = pathlib.Path(tempfile.mkdtemp(prefix=".exchange-probe-", dir=base))
try:
    a, b = d / "a", d / "b"; a.mkdir(); b.mkdir(); (a / "A").touch(); (b / "B").touch()
    tg._exchange(a, b); assert (a / "B").exists() and (b / "A").exists(); print("EXCHANGE OK", base)
finally:
    shutil.rmtree(d)'
live_sums > "$WORK/after_probe.sha256"; same "$WORK/before.sha256" "$WORK/after_probe.sha256"
```

- **成功**: `EXCHANGE OK /data_runtime/backend/tide` と `MATCH 4 files`。XFS は Linux の仕様上この交換（`RENAME_EXCHANGE`）に対応し、隔離環境の XFS でも公開と切り戻しを確認済み。本番の host ではこの確認が初めてになる。
- **中止**: 失敗する。公開 CLI に代替手段は無く、実行しても旧世代のまま失敗する。手作業で directory を置き換えない。
- `--expect-sha256` は公開中の**旧**世代を確認する引数で、候補の内容は確認しない。

| file | 移行前（`--expect-sha256`） | 候補 |
|---|---|---|
| `tide_hourly_2026.jsonl` | `fb8303599009a0ae7cee94868d15d1f94a6b1f113cdea8eb4b90af025bac328a` | 同じ |
| `tide_extremes_2026.jsonl` | `376bdca73c09cc65afd3e9814553241657e7463d7505c47827ea4f3e486d5a5b` | `19456c7c180b86cac631fe68cef28ec3b4f070703c2f5ccd3c15700cf3d11fc9` |
| `tide_hourly_2027.jsonl` | なし | `01b23807b0f11a7902b81b553b6b43695889fc9a885ec1bcee12fc2c300b1d69` |
| `tide_extremes_2027.jsonl` | なし | `ceaf5b1c4067949d066183c35bc167761add5e0c4183feaafa32d0815c82ce01` |

`manifest_<年>.json` と `validation_report_<年>.json` の 4 件を含む全 8 件は候補一覧にある。

### 7. 一括公開

```bash
# block: 7
candidate_sums 2026 2027 > "$WORK/candidate_again.sha256"; same "$CANDIDATE" "$WORK/candidate_again.sha256" && same_process &&
  tide publish "${PUB[@]}" > "$WORK/publish.json"; grep -E '"(result|generation_id|previous_generation)"' "$WORK/publish.json"
```

- **成功**: 直前の照合が `MATCH 8 files` と `SAME PROCESS`、結果が `PUBLISHED`。`previous_generation` は切り戻しに使う。
- **中止**: `SAME PROCESS` が出ない（公開は実行されない）。[公開バックエンドが止まったとき](#公開バックエンドが止まったとき工程-48)へ進む。
- **中止**: `FAIL`。`tide status` で公開中の世代を確認する。切り替え前の失敗なら旧世代のまま。`live_years` が 2 年分なら切り替えは済んでいるので、工程 8 の照合で判断する。

### 8. 公開後の全件照合

```bash
# block: 8
live_sums > "$WORK/after.sha256"; same "$CANDIDATE" "$WORK/after.sha256"
result_sums "$WORK/publish.json" > "$WORK/publish.sha256"; same "$CANDIDATE" "$WORK/publish.sha256"
same_process
```

- **成功**: 2 つとも `MATCH 8 files` で、`SAME PROCESS`。
- **中断**: `SAME PROCESS` が出ない。照合の前に未照合の世代を読み込んだ可能性がある。[公開バックエンドが止まったとき](#公開バックエンドが止まったとき工程-48)へ進む。
- **切り戻し**: 違いがある。`backend-public` を再起動する前に切り戻す。

### 9. 再起動とウォームアップ

```bash
# block: 9
dc restart backend-public; wait_up                        # 2 回目の停止
curl -fsS -o /dev/null -w 'warmup %{http_code} %{time_total}s\n' "$BASE/api/tide/current?lat=35.65&lon=139.77"
```

```bash
# block: 9-mem
mem_gate 600
```

- **成功**: `MEM GATE OK`。`NG` なら下の監視を始めて判断する。工程 9 だけで完了としない。
- **成功**: `UP`、`warmup 200`。この最初の要求で全年度を読み込む（ローカル実測で約 1〜2 秒）。
- **切り戻し**: 5 分以内に起動しない、OOM で再起動を繰り返す。

### 10. 動作とリソースの確認

```bash
# block: 10
for s in TK QS; do for d in 2026-12-31 2027-01-01; do
  tide_day "$s" "$d"
done; done
docker stats --no-stream
```

| 期待する表示 |
|---|
| `TK 2026-12-31 24 満潮 09:57/166 23:01/127 干潮 03:33/73 17:00/80` |
| `TK 2027-01-01 24 満潮 10:34/163 干潮 04:21/95 18:30/69` |
| `QS 2026-12-31 24 満潮 09:55/160 22:59/123 干潮 03:28/73 16:58/79` |
| `QS 2027-01-01 24 満潮 10:30/158 干潮 04:13/94 18:26/69` |

```bash
# block: 10-mem
mem_watch 10
```

続けて、`/live` の潮位観測点、ナビ本体の潮位カード、同居サービス（WordPress）の応答を確認する。

- **成功**: 4 行とも一致し、画面に値が出て、`MEM OK` になり、WordPress が応答する。
- **保留**: `MEM HOLD`。次へ進まず、`mem_watch 10` をもう 1 度行う。戻らなければ OWNER と決める。
- **切り戻し**: `MEM ABORT`、値か画面が違う。東京 12-31 の満潮が `10:00/166` だけなら、修正前の世代を読んでいる。
- API の `year` は読み込んだ最初の年度を返す項目で、判定には使わない。

### 11. 管理バックエンドの再開と監視

```bash
# block: 11
docker start "$(dc ps -aq backend-operator)"
for i in $(seq 120); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$(dc ps -aq backend-operator)")" = healthy ] && { echo "OPERATOR HEALTHY"; break; }; sleep 1; done
code_matches backend-operator
dc exec -T backend-operator python3 -c 'import json, pathlib, types
from app.services.tide_generation import blocks_flat_publish
ds=[d for d in json.load(open("/data_lake/registry/dataset_definitions.json")) if d.get("category")=="tide"]
for d in ds: print(d["dataset_id"], "auto_deploy", d["auto_deploy"], d["deploy_mode"], "guarded", blocks_flat_publish(types.SimpleNamespace(**d), pathlib.Path("/")))'
running_jobs
```

- **`dc start` / `dc up` は使わない。** 依存する `runtime-init`（権限を初期化する一度だけの処理）まで起動する。`docker start` なら、止めた container だけがそのままの設定で再開する。
- **成功**: `OPERATOR HEALTHY` と `CODE MATCH backend-operator`。潮位の全 dataset が `auto_deploy False annual_generation guarded True`。実行中のジョブが無い。確認できてから `docker start "$(dc ps -aq operator-gateway)"` で管理画面を開く。
- **中止**: 1 つでも違えば `dc stop backend-operator`。管理画面は開かない。
- 判定だけを呼び出す確認で、反映は実行しない。管理画面の「反映」「戻す」は押さない。

```bash
# block: 11-mem
mem_watch 10
```

- `MEM OK` なら、30 分後に `mem_watch 1` をもう一度行い、`MEM OK` で完了（`mem_watch 30` で続けて見てもよい）。`MEM HOLD` は完了としない。`MEM ABORT` なら管理側を `dc stop` してから切り戻す。
- `"$WORK"` は OWNER の確認まで残す。

## 退避した承認済み世代の再公開

切り戻した後に、同じ世代をもう一度公開するときの手順。code・所有者・候補は変えず、世代の切り替えと再起動 1 回だけを行う。開始前の `WORK`、関数、変数（工程 0・1・6）を引き継ぎ、管理側は止めたままにする。

```bash
# block: r-check
NEXT=<再公開する世代 ID>
git rev-parse HEAD; dc ps -a --format '{{.Service}} {{.State}}'
code_matches backend-public
tide status > "$WORK/r_status.json"; grep '"generation_id"' "$WORK/r_status.json"
live_sums > "$WORK/r_before.sha256"
dc exec -T backend-public sh -c "cd /data_runtime/backend/tide/.jma_generations/$NEXT && sha256sum tide_*.jsonl manifest*.json validation_report*.json" | sort -k2 > "$WORK/r_next.sha256"
same "$CANDIDATE" "$WORK/r_next.sha256"
mem_gate 900 600 && mem_now > "$WORK/mem_base"; cat "$WORK/mem_base"
```

```bash
# block: r-mem
mem_watch 5
```

- **成功**: HEAD が承認 commit、`CODE MATCH`、`MATCH 8 files`、`MEM GATE OK`、`MEM OK`。管理側の 2 service が `exited`。1 つでも違えば公開しない。

```bash
# block: r-publish
tide rollback --generation "$NEXT" > "$WORK/republish.json"; grep -E '"(result|generation_id|previous_generation)"' "$WORK/republish.json"
live_sums > "$WORK/r_after.sha256"; same "$CANDIDATE" "$WORK/r_after.sha256"
```

- **成功**: `ROLLED_BACK`（切り替えの command の名前による表示）、`generation_id` が `NEXT`、`MATCH 8 files`。違いがあれば、再起動する前に `previous_generation` へ戻す。
- 続けて工程 9（再起動とウォームアップ）と工程 10 の値の確認を行う。
- **Stage A**: 管理側を止めたまま `mem_watch 30`。`MEM OK` のときだけ工程 11 で管理側を再開し、**Stage B** として `mem_watch 30` をもう一度行う。両方が `MEM OK` で完了。
- `MEM ABORT` なら（管理側が動いていれば止めてから）[切り戻し](#切り戻し)を行う。`PREV` は `republish.json` の `previous_generation`、照合の基準は `r_before.sha256`。

## 公開バックエンドが止まったとき（工程 4〜8）

ウォームアップから工程 8 の照合が終わるまでの間に `backend-public` が異常終了・再起動したら、**次の工程へ進まず**、公開中の世代と候補を確認する。`backend-public` が止まっていても実行できる。

```bash
# block: interrupted
public_process; dc logs --tail 50 backend-public
tide status > "$WORK/status.json"; result_sums "$WORK/status.json" > "$WORK/live_now.sha256"
echo "公開中 = 移行前?"; same "$WORK/before.sha256" "$WORK/live_now.sha256"
echo "公開中 = 承認済み候補?"; same "$CANDIDATE" "$WORK/live_now.sha256"
candidate_sums 2026 2027 > "$WORK/candidate_now.sha256"; echo "作業領域 = 承認済み候補?"; same "$CANDIDATE" "$WORK/candidate_now.sha256"
```

| 公開中の世代 | 次にすること |
|---|---|
| 移行前と一致 | まだ公開されていない。停止の原因が分かり、起動が安定してから、工程 4 のウォームアップをやり直し、工程 5 から進める |
| 承認済み候補と一致 | 公開は済み、内容も正しい。停止の原因が分かり、起動が安定してから、工程 8 の 2 つの照合を確認して工程 9 へ進む（`SAME PROCESS` は出ないままでよい） |
| どちらとも違う | [切り戻し](#切り戻し)を行う。未照合の内容を返している可能性があるため、切り戻し後の再起動まで続ける。`publish.json` が無ければ、戻す世代は `status.json` の `retained` で確認する |

- 作業領域が承認済み候補と違うときは、候補の固定が崩れている。誰が変えたか分かるまで公開しない。既に公開していたら、公開中の世代の照合結果で判断する。
- 停止の原因が分からない、または OOM なら、公開を続けず OWNER に報告する。

## 切り戻し

```bash
# block: rollback
PREV=<工程 7 の previous_generation>
tide rollback --generation "$PREV" > "$WORK/rollback.json"; grep '"result"' "$WORK/rollback.json"
live_sums > "$WORK/rolled_back.sha256"; same "$WORK/before.sha256" "$WORK/rolled_back.sha256"
dc restart backend-public; wait_up
curl -fsS "$BASE/api/tide/hourly?station=TK&date=2026-12-31"; echo
```

- **成功**: `ROLLED_BACK`、工程 3 の記録と `MATCH`、再起動後の API が切り戻した世代の値を返す（初回移行の切り戻しなら、東京の満潮は `10:00` 166cm の 1 件）。
- 切り戻した新世代も退避されるので、`publish.json` の `generation_id` を指定して同じ方法で戻せる。その場合は候補一覧と照合する。
- 退避済みの世代が壊れていると拒否される。公開中の directory を直接書き換えず、`"$WORK/tide_before.tar"` を使う手順を OWNER と決める。
- 所有者は `10002:10002` のまま戻さない（工程 3b）。
- **これはデータの切り戻しで、code は戻さない。** 移行前の code には管理画面の保護が無く、戻すと公開中の年度を消せる状態になる。code の問題が疑われる場合は、管理バックエンドを止めたまま OWNER と決める。

## 通常の年次更新（2028 年以降）

初回移行と同じ工程 0〜11 を使い、次だけを変える。`<旧年>` は公開中の年、`<新年>` は追加する年。

| 工程 | 変更点 |
|---|---|
| 0 | `CANDIDATE` は今回承認された候補一覧。`BASELINE` は前回公開時の承認済み一覧（全行） |
| 1 | 確認用 API の日付を `<旧年>-12-31` にする。`tide status` も使える |
| 3 | 照合は公開中の全 file で行う: `same "$BASELINE" "$WORK/before.sha256"` |
| 3b | 行わない。`TIDE_UID` は `10002:10002` のはずで、違えば中止する |
| 4 | 今回の commit に製品 code の変更が無ければ、`dc restart backend-public` を省き、再起動は工程 9 の 1 回だけにできる。その場合も `HEAD = APPROVED` と内容の一致は確認する（`code_matches` の起動時刻の判定だけが失敗する）。**ウォームアップは再起動を省いても必ず行う。** `warmup_expected` は、前回公開時に承認された `<旧年>-12-31` の値にする |
| 5 | 転送するのは `<新年>` だけ。`candidate_sums <新年>` を、候補一覧の `<新年>` の 4 行と照合する |
| 6 | `PUB=(--years <旧年>,<新年>)`。`--expect-sha256` と `--replace-year` は付けない。照合は候補一覧の全件で行う |
| 7 | 直前の照合も `<新年>` の 4 行で行う |
| 1・4・9〜11 | メモリの基準は、その時点の本番の構成で見直す |
| 10 | 期待値は、地点ごとに原典から書き出して承認を受けたものを使う |

## 公開済み年度の修正

公開中の file を直接書き換えない。作業領域で作り直し、原典との照合に合格したものを `--replace-year` で一式ごと切り替える。

1. 開発機で、修正前の `normalized` / `validated` を `data_lake/_backup/` へ退避し、`SHA256SUMS` を付ける。
2. 空の作業 directory に直す file だけを作り、直さない file は既存のものを byte copy する。`validate_tide_jma.py` を通し、sha256 入りの `manifest.json` を作る。
3. 正規化とは別の方法で原典と全件照合する。
4. 候補一覧を作り直して承認を受ける。直さない file の sha256 が前回の一覧と同じであることを確認する。
5. 「通常の年次更新」と同じ工程で公開する。違いは 2 つ。転送するのは `<直す年>`、`PUB=(--years <公開中の全年度> --replace-year <直す年>)`。

`--replace-year` を忘れても公開は成功する。工程 6 の全件照合だけが、修正が入らないことを公開前に検出する。

## 旧年度を外す（1 月 2 日以降）

`/live` とナビの潮位グラフは前日のデータも使うため、1 月 2 日（JST）より前には行わない。外すとメモリは 1 年分に戻り、前年の日付を指定した API は空を返す。実施には、別に OWNER の承認が要る。

「通常の年次更新」と同じ工程で、候補一覧を残す年の 4 行だけにし、`PUB=(--years <残す年> --retire-year <外す年>)` とする。候補は公開中の世代から引き継ぐため、工程 5 と工程 7 の作業領域の照合は要らない。工程 6・8 の全件照合は行う。外した年度を含む世代は退避され、切り戻せる。

## 中断したとき

切り替えの途中で process が止まっても、公開中の世代は旧・新どちらか一式のまま残る。次に公開か切り戻しを実行すると、作りかけの候補は自動で片付く。排他 lock は process の終了で外れるため、lock file（`.jma.publish.lock`）は消さない。
退避済みの世代は自動では消えない（2 年分で約 74 MB）。不要になったものは OWNER の確認後に消す。
