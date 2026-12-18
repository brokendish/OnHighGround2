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
- **無停止ではない。** 再起動のたびに、起動が終わるまで全 API が応答しない（ローカル実測で約 35〜40 秒。本番は未計測）。初回移行は 2 回、それ以外は 1 回再起動する。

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
# Linux host で実行
free -m; swapon --show; vmstat 5 3
```

- **成功**: `mount_of` の 2 行が同じで、`bind <path>` か `volume <名前>` のどちらか。host の `data_runtime/` が公開データの実体とは限らないので、以降はこの結果だけを根拠にする。`TIDE_UID` が root 以外の `数字:数字`。
- **成功**: メモリの空きが `tasks/tide-2027/` の最新の実測値（2 年分の保持で公開バックエンドが約 +250 MB）を、同居サービス（WordPress）の余裕を残して上回る。disk の空きが 1 GB 以上ある。
- **中止**: 配置・所有者・メモリの上限のどれかを確認できない、2 行が違う、swap が増え続けている、`git status` の未 commit 差分が承認 commit の変更 file と重なる。

### 2. 管理操作と競合ジョブを止める

```bash
# block: 2
running_jobs                                   # 1 行でも出たら終わるまで待つ
dc stop operator-gateway backend-operator      # 以降、工程 11 まで管理画面は使えない
dc ps -a backend-operator operator-gateway
pgrep -af 'tide_jma|publish_tide_generation' || echo "host 側の潮位処理なし"
```

- **成功**: ジョブが無い状態で 2 つとも停止した。`crontab -l` と systemd timer にも潮位・dataset の更新が無い。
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

続けて `free -m` と、`/live` の潮位観測点、ナビ本体の潮位カード、同居サービス（WordPress）の応答を確認する。

- **成功**: 4 行とも一致し、画面に値が出て、メモリが工程 1 で決めた上限内に収まり、WordPress が応答する。
- **切り戻し**: 1 つでも満たさない、swap が増え続ける。東京 12-31 の満潮が `10:00/166` だけなら、修正前の世代を読んでいる。
- API の `year` は読み込んだ最初の年度を返す項目で、判定には使わない。

### 11. 管理バックエンドの再開と監視

```bash
# block: 11
dc start backend-operator; sleep 10
code_matches backend-operator
dc exec -T backend-operator python3 -c 'import json, pathlib, types
from app.services.tide_generation import blocks_flat_publish
ds=[d for d in json.load(open("/data_lake/registry/dataset_definitions.json")) if d.get("category")=="tide"]
for d in ds: print(d["dataset_id"], "auto_deploy", d["auto_deploy"], d["deploy_mode"], "guarded", blocks_flat_publish(types.SimpleNamespace(**d), pathlib.Path("/")))'
running_jobs
```

- **成功**: `CODE MATCH backend-operator`。潮位の全 dataset が `auto_deploy False annual_generation guarded True`。実行中のジョブが無い。確認できてから `dc start operator-gateway` で管理画面を開く。
- **中止**: 1 つでも違えば `dc stop backend-operator`。管理画面は開かない。
- 判定だけを呼び出す確認で、反映は実行しない。管理画面の「反映」「戻す」は押さない。
- 10〜30 分後にメモリと swap をもう一度確認し、増え続けていなければ完了。`"$WORK"` は OWNER の確認まで残す。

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
- **これはデータの切り戻しで、code は戻さない。** 移行前の code には管理画面の保護が無く、戻すと公開中の年度を消せる状態になる。code の問題が疑われる場合は、管理バックエンドを止めたまま OWNER と決める。

## 通常の年次更新（2028 年以降）

初回移行と同じ工程 0〜11 を使い、次だけを変える。`<旧年>` は公開中の年、`<新年>` は追加する年。

| 工程 | 変更点 |
|---|---|
| 0 | `CANDIDATE` は今回承認された候補一覧。`BASELINE` は前回公開時の承認済み一覧（全行） |
| 1 | 確認用 API の日付を `<旧年>-12-31` にする。`tide status` も使える |
| 3 | 照合は公開中の全 file で行う: `same "$BASELINE" "$WORK/before.sha256"` |
| 4 | 今回の commit に製品 code の変更が無ければ、`dc restart backend-public` を省き、再起動は工程 9 の 1 回だけにできる。その場合も `HEAD = APPROVED` と内容の一致は確認する（`code_matches` の起動時刻の判定だけが失敗する）。**ウォームアップは再起動を省いても必ず行う。** `warmup_expected` は、前回公開時に承認された `<旧年>-12-31` の値にする |
| 5 | 転送するのは `<新年>` だけ。`candidate_sums <新年>` を、候補一覧の `<新年>` の 4 行と照合する |
| 6 | `PUB=(--years <旧年>,<新年>)`。`--expect-sha256` と `--replace-year` は付けない。照合は候補一覧の全件で行う |
| 7 | 直前の照合も `<新年>` の 4 行で行う |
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
