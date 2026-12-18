# TIDE-2027-B-R1 実装報告（2026 年干満データの修正）

対象: OWNER、Codex（独立検証）。2026-12-18。branch `maintenance/tide-2027`、基準 `1d37f2b`。候補はこの報告を含む branch の先頭 commit。

## 判定

| 範囲 | 判定 |
|---|---|
| 2026 年干満の修正、原典照合、年越し、公開・切り戻し（ローカル・隔離ステージング） | **PASS** |
| メモリの追加測定（ローカル） | **測定済み** |
| 本番の空きメモリ・上限、本番反映の可否 | **未検証**。本番反映可能とは判定しない |

本番環境の操作、main への push・merge はしていない。

## 変更内容

製品 code の変更はない。前工程の正規化処理（原典の干満欄を読む）と公開処理をそのまま使った。

| 対象 | 内容 |
|---|---|
| `data_lake/{normalized,validated}/japan/tide/jma/2026/tide_extremes_2026.jsonl`（Git 管理外） | 保管済みの原典から再生成 |
| `data_lake/validated/japan/tide/jma/2026/{manifest,validation_report}.json`（Git 管理外） | 検証 script が再出力。公開処理に必要な sha256 が manifest に入った。validation_report の内容は以前と同じ |
| `tests/test_tide_annual_update.py` | 公開済み年度の一部だけを直す場合の test 2 件を追加。既存の期待値は変更なし |
| `docs/operations/tide-annual-update.md` | 公開済み年度の修正手順と、初回の本番反映で `--replace-year 2026` が必須であることを追記 |
| `tasks/tide-2027/r1_*`、`claude_r1_implementation_report.md`、`evidence/r1/` | 成果物と証跡。前工程の報告・証跡は変更なし |

毎時潮位 2 年分と 2027 年の干満は再生成していない（sha256 一致）。ローカルの公開領域（Docker volume）も変更していない。

## 修正前後

| | 修正前 | 修正後 | 原典 |
|---|---:|---:|---:|
| レコード（地点 × 日） | 18,250 | 18,250 | 18,250 |
| 満潮 | 40,888 | 33,495 | 33,495 |
| 干潮 | 36,324 | 33,479 | 33,479 |
| 時刻・潮位とも原典と一致する満潮 | 529 | 33,495 | — |
| 時刻・潮位とも原典と一致する干潮 | 499 | 33,479 | — |
| 原典と異なる地点・日 | 18,250 | 0 | — |

例: 東京 2026-12-31 の満潮は、修正前が 10:00（166cm）の 1 件、修正後が 09:57（166cm）と 23:01（127cm）。

## 前工程の報告に対する訂正

1. 前工程のメモリ値「約 1,710 → 1,970 MB」は、**公開バックエンドの process（PID 1）だけの RSS** で、Compose 全体ではない。
2. その測定では lease 用 volume を付けておらず、公開中のハザードデータが読み込まれていなかった。このため**絶対値が約 250 MB 低い**。正しくは約 1,957 → 2,206 MB。増加量（約 +250〜260 MB）は変わらない。
3. 前工程で「2026 年は変更しない」とした公開手順のままでは、今回の修正は本番に入らない。`--replace-year 2026` が必要（手順書に追記済み）。

## 未解決事項

| 項目 | 状態 |
|---|---|
| VPS の空きメモリ・上限 | 未計測。本番反映の判断には、公開バックエンドで約 +250 MB の増加を受けられることの確認が要る |
| 地点マスターの 7 地点 | 対象外。変更していない |
| `test_tsunami_status_is_valid` の失敗 | 対象外。前工程の時点で `03d9c14` でも失敗することを確認済みで、回帰ではない |
| 修正後のデータの本番への転送・反映 | OWNER 承認待ち |

## Codex への引き継ぎ

data_lake は Git に入らないため、検証はこの Mac の作業領域で行う。期待値は `r1_dataset_manifest.json` にある。

```bash
E=tasks/tide-2027/evidence/r1; B=$(ls -d data_lake/_backup/tide_2026_extremes_pre_r1_*); T=$(mktemp -d)
python3 $E/verify_extremes_2026.py data_lake/raw/japan/tide/jma/2026 $B/validated/tide_extremes_2026.jsonl \
  data_lake/validated/japan/tide/jma/2026/tide_extremes_2026.jsonl data_lake/registry/station_master.json $T/check.json
python3 $E/build_extremes_2026.py . $T/work            # 再生成の再現
$E/run_boundary.sh $T/boundary $T/live.tar             # 約 3 分。本番で想定する公開・切り戻し・年越し API
$E/run_memory.sh $T/mem                                # 約 6 分。他の container 作業と同時に動かさない
gzip $T/mem/samples.jsonl && python3 $E/analyze.py $T/analysis.json $T/mem
scripts/test/run_linux_contract.sh
```

重点的に見てほしい点:

- `verify_extremes_2026.py` の原典の読み方が、気象庁の形式説明と一致しているか（正規化処理とは別に書いたが、作成者は同じ）。
- `--replace-year` を付け忘れると、公開は成功するが修正が入らない。手順書の確認工程で気付けるか。
- メモリ測定の条件が、本番判断の材料として足りるか。
