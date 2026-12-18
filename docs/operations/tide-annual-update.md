# 潮位表の年次更新

気象庁の潮位表は 1 年分ずつ公開される。年末年始は当年と翌年の両方が必要なため、公開中の潮位データは
「年度一式」を 1 つの世代として扱い、まとめて切り替える。対象者は operator。本番での実行には OWNER の承認が要る。

## 仕組み

| 場所 | 役割 |
|---|---|
| `data_lake/{raw,normalized,validated}/japan/tide/jma/<年>/` | 年度ごとの作業領域。管理画面の取得・整形・検証はここまで |
| `data_runtime/backend/tide/jma/` | 公開中の世代。`tide_service` が全年度の JSONL を読む |
| `data_runtime/backend/tide/.jma_generations/<世代 ID>/` | 退避済みの世代（切り戻し先） |

- 管理画面・API の「反映」「戻す」は、潮位表では `TIDE_GENERATION_MANAGED` で拒否される。registry の `auto_deploy` / `deploy_mode` の値には依存しない。
- 公開は `scripts/publish/publish_tide_generation.py` だけが行う。全年度を検証した候補と公開中の directory を 1 回の操作で入れ替えるため、データが無い時間はできない。失敗時は公開中の世代がそのまま残る。
- 公開済みの年度は公開中の file をそのまま引き継ぐ。作業領域で取得し直しても、`--replace-year` を付けない限り公開内容は変わらない。
- 公開 API はデータを process 内に保持する。**切り替え後に `backend-public` を再起動するまで、API は古い世代を返す。** 管理側 process の再読込では更新されない。

以下では `<旧年>` = 公開中の年、`<新年>` = 追加する年とする。コマンドは repository の root で実行する。

```bash
tide() {  # data_runtime/backend/tide の所有者と同じ uid で実行する（違う uid では CLI が中止する）
  docker compose --profile operator run --rm --no-deps -T --user "$TIDE_UID" \
    --entrypoint python3 backend-operator /scripts/publish/publish_tide_generation.py "$@"
}
TIDE_UID="$(stat -c '%u:%g' data_runtime/backend/tide)"   # data_runtime が named volume の環境では 10002:10002
```

## 準備（開発機、11〜12 月）

1. 気象庁の地点一覧 `https://www.data.jma.go.jp/kaiyou/db/tide/suisan/station<年>.php` で地点の増減を確認する。
2. `data_lake/registry/dataset_definitions.json` の前年の定義を複製し、年をすべて `<新年>` に変える。
3. 取得・整形・検証を行う。

```bash
Y=<新年>; D=japan/tide/jma/$Y
python3 scripts/download/download_tide_jma.py   --raw-dir data_lake/raw/$D --year $Y
python3 scripts/normalize/normalize_tide_jma.py --input data_lake/raw/$D --output-dir data_lake/normalized/$D
python3 scripts/validate/validate_tide_jma.py   --input-dir data_lake/normalized/$D --output-dir data_lake/validated/$D
```

- **成功**: 3 つとも終了コード 0。`download_report.json` の `failed` が 0、`validation_report.json` の `passed` が true。
- **中止**: 1 地点でも取得できない場合は終了コード 1 になる。再実行すると不足分だけ取得する。地点の廃止を公式一覧で確認できた場合は、地点マスターの変更として別に扱う。
- 取得済みの原典を取り直すときは、`data_lake/raw/.../<年>/` を別の場所へ移してから実行する（既存 file は再取得しない）。

## 本番反映

### 1. 事前確認

```bash
git status --short; docker compose ps
free -m; docker stats --no-stream; df -h data_runtime
tide status
curl -s 'http://127.0.0.1:8080/api/tide/hourly?station=TK'
```

- **成功**: `tide status` の `live_years` が想定どおり。空きメモリ・容量が、直近の `resource_measurement.json` の増加量（2026+2027 年の実測で約 +250〜260 MB、disk は候補を含めて約 +150 MB と CLI が求める空き 512 MB）を、同居サービスの余裕を残して上回る。公開バックエンドと全 service の絶対値は `tasks/tide-2027/r1_resource_measurement.json` を見る。
- **中止**: メモリの上限や空きを確認できない、swap が増え続けている、`tide status` が失敗する、`data_runtime/backend/tide` の所有者が不明。

### 2. 現行データの退避とチェックサム

```bash
B="data_lake/_backup/tide_$(date -u +%Y%m%dT%H%M%SZ)"; mkdir "$B"
cp -p data_runtime/backend/tide/jma/* "$B"/ && (cd "$B" && sha256sum * > SHA256SUMS && cat SHA256SUMS)
```

- **成功**: `tide status` の sha256 と一致し、前回の記録（2026 年は `tasks/tide-2027/evidence/baseline_2026.sha256`）とも一致する。
- **中止**: 一致しない。原因が分かるまで公開しない。値を合わせるための再生成はしない。

### 3. 単年公開による上書きの防止

```bash
git pull --ff-only
docker compose --profile operator restart backend-operator
```

管理画面で潮位表の「反映」を押し、拒否されることを確認する。

- **成功**: `TIDE_GENERATION_MANAGED` で拒否され、`tide status` が変わらない。
- **中止**: 反映ジョブが始まる。古い code が動いているため、ここから先へ進まない。**この工程が終わるまで、管理画面で潮位表を操作しない。**

### 4. 候補の準備と検証

`data_lake/validated/japan/tide/jma/<新年>/` を本番へ転送する（または管理画面の「公式サイトから取得」で作る）。どちらの場合も sha256 が準備時の `manifest.json` と一致することを確認する。

```bash
tide publish --years <旧年>,<新年> --dry-run \
  --expect-sha256 tide_hourly_<旧年>.jsonl=<sha256> --expect-sha256 tide_extremes_<旧年>.jsonl=<sha256>
```

`--expect-sha256` は、公開中の世代に `generation.json` が無い初回だけ必須。

- **成功**: `DRY_RUN_OK`。全年度の地点数と件数が想定どおり。
- **中止**: `FAIL`。公開中のデータは変わっていない。

### 5. 両年度の一括切り替え

`--dry-run` を外して同じコマンドを実行し、`previous_generation` を記録する（切り戻しに使う）。

- **成功**: `PUBLISHED`。`tide status` の `live_years` が両年度、`<旧年>` の sha256 が工程 2 と同じ。
- **中止**: `FAIL`。まず `tide status` で公開中の世代を確認する。切り替え前の失敗なら旧世代のまま。`live_years` が新世代になっていれば切り替えは済んでいるので、`tide status` の sha256 を確認して続行か切り戻しを決める。

### 6. 公開バックエンドの再起動

```bash
docker compose restart backend-public
```

- **成功**: healthcheck が healthy。
- **切り戻し**: 5 分以内に healthy にならない、OOM で再起動を繰り返す。

### 7. 確認

```bash
for s in TK QS; do for d in <旧年>-12-31 <新年>-01-01; do
  curl -s "http://127.0.0.1:8080/api/tide/hourly?station=$s&date=$d" |
    python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["station"], d["date"], len(d["records"]), d["extremes"])'
done; done
docker stats --no-stream; free -m
```

`/live` の潮位観測点とナビ本体の潮位カードも開く。最初の要求で全年度を読み込むため、その応答だけ 1 秒前後かかる。メモリは**この最初の要求の後**に測る。

- **成功**: 4 件とも 24 件で、`<新年>` の干満が原典と一致する。画面に値が出る。メモリが工程 1 で決めた上限内で、同居サービス（WordPress）も応答する。
- **切り戻し**: 1 件でも欠ける、画面に出ない、メモリが上限を超える、swap が増え続ける、同居サービスが応答しない。

API の `year` は読み込んだ最初の年度を返す項目で、判定には使わない。

### 8. 判定

すべて成功なら完了。10〜30 分後にメモリと swap をもう一度確認する。

## 切り戻し

```bash
tide rollback --generation <工程 5 の previous_generation>
docker compose restart backend-public
tide status
```

- **成功**: `ROLLED_BACK`。sha256 が工程 2 と一致し、工程 7 の `<旧年>` の確認が通る。切り戻した新世代も退避されるので、後から同じ方法で戻せる。
- 退避済みの世代が壊れていると拒否される。その場合は公開中の directory を直接書き換えず、工程 2 の退避を使う手順を OWNER と決める。

## 年明け: 古い年度を外す

`/live` とナビの潮位グラフは前日のデータも使う。1 月 2 日（JST）以降であれば、前年を外してメモリを 1 年分に戻せる。外すと前年の日付を指定した API は空を返す。

```bash
tide publish --years <新年> --retire-year <旧年>
docker compose restart backend-public
```

## 公開済みの年度を修正する

公開済みの年度の誤りを直すときも、公開中の file を直接書き換えない。作業領域で作り直し、原典との照合に合格したものを `--replace-year` で一式ごと切り替える。

1. 修正前の `normalized` / `validated` を `data_lake/_backup/` へ退避し、`SHA256SUMS` を付ける。
2. 空の作業 directory に直す file だけを作り、直さない file は既存のものを byte copy する。`validate_tide_jma.py` を通し、sha256 入りの `manifest.json` を作る。
3. 正規化とは別の方法で原典と全件照合する（例: `tasks/tide-2027/evidence/r1/verify_extremes_2026.py`）。**検証 script の合格は件数と形式の確認で、原典との一致は保証しない。**
4. `tide publish --years <全年度> --replace-year <直す年>`（`generation.json` が無い初回は `--expect-sha256` も付ける。値は**修正前**の sha256）。直さない file の sha256 が変わっていないことを確認し、`backend-public` を再起動する。

`--replace-year` を付け忘れると、公開は成功するが修正は入らない。公開後に必ず sha256 を確認する。

### 2026 年の干満（初回の本番反映で必須）

2026 年の干満は、2026-12-18 に気象庁の原典へ合わせて修正した（それまでは毎時潮位からの推定値で、時刻が正時に丸められ、一部の干満が欠けていた）。2027 年を追加する初回の本番反映では、工程 4・5 のコマンドに `--replace-year 2026` を加える。

| file | 修正前（`--expect-sha256` に指定、工程 2 で確認） | 公開後（工程 5 で確認） |
|---|---|---|
| `tide_hourly_2026.jsonl` | `fb8303599009a0ae7cee94868d15d1f94a6b1f113cdea8eb4b90af025bac328a` | 同じ |
| `tide_extremes_2026.jsonl` | `376bdca73c09cc65afd3e9814553241657e7463d7505c47827ea4f3e486d5a5b` | `19456c7c180b86cac631fe68cef28ec3b4f070703c2f5ccd3c15700cf3d11fc9` |

- 転送するのは `data_lake/validated/japan/tide/jma/{2026,2027}/` の両方。2026 年は `manifest.json` と `validation_report.json` も必要。
- 工程 5 の「`<旧年>` の sha256 が工程 2 と同じ」は、この回に限り毎時潮位だけに当てはまる。
- 工程 7 では、東京 2026-12-31 の干満が満潮 09:57（166cm）・23:01（127cm）、干潮 03:33（73cm）・17:00（80cm）になる。満潮が 10:00 の 1 件だけなら修正前の世代を読んでいる（再起動漏れ、または `--replace-year` の付け忘れ）。
- 切り戻すと、2026 年の干満も修正前の値へ戻る。

## 中断したとき

切り替えの途中で process が止まっても、公開中の世代は旧・新どちらか一式のまま残る。次に公開か切り戻しを実行すると、作りかけの候補は自動で片付く。排他 lock は process の終了で外れるため、lock file（`.jma.publish.lock`）は消さない。
退避済みの世代は自動では消えない（2 年分で約 74 MB）。不要になったものは OWNER の確認後に消す。
