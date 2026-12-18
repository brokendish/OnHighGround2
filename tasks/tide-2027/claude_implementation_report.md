# Phase TIDE-2027-B 実装完了報告

## 1. 総合判定

**FAIL（受入条件 1 件が未達。OWNER の判断待ち）**。本番反映可能とは判定しない。

| 区分 | 状態 |
|---|---|
| 2027 年データの追加、単年公開による消失防止、年越し動作、切り戻し | PASS |
| B-T02 のうち 2026-12-31 の干満（東京・横浜） | **FAIL**: 「2026 年は変更しない」と「原典一致」が両立しない（14 の A） |
| 本番 VPS のメモリ | **未検証**（14 の B） |

## 2. 基準情報

- Baseline commit: `03d9c1441719661eb326e267b33ccecc5a536ced`（着手時の origin/main と一致、差異なし）
- Candidate commit: 実装 `e79ceb5d38de36144564959a97c83b226664d69a`。本報告と手順書を含む commit はその直後（branch の先頭）
- Branch: `maintenance/tide-2027`（未 push）

## 3. 変更ファイル

| file | 内容 |
|---|---|
| `backend/app/services/tide_generation.py`（新規） | 複数年度世代の検証・切替・切り戻しと、管理画面側の拒否判定 |
| `scripts/publish/publish_tide_generation.py`（新規） | operator 用 CLI（`status` / `publish` / `rollback`） |
| `backend/app/services/pipeline_service.py`、`backend/app/api/admin_datasets.py` | 潮位表の反映・戻すを拒否 |
| `backend/app/services/dataset_state_service.py`、`backend/app/models/admin_dataset.py` | 反映済みかどうかを年度ごとに判定 |
| `data_lake/registry/dataset_definitions.json` | 2027 年の定義を追加、両年の `auto_deploy` を false に変更 |
| `scripts/download/download_tide_jma.py` | 地点ごとの取得記録、1 地点でも失敗すれば終了コード 1 |
| `scripts/normalize/normalize_tide_jma.py` | 干満を原典の干満欄から読む |
| `scripts/validate/validate_tide_jma.py` | 全地点・全時刻・干満の検証、sha256 の記録 |
| `scripts/test/run_linux_contract.sh`、`tests/test_tide_*.py` | test の追加（既存 test の期待値は変更していない） |
| `docs/operations/tide-annual-update.md`、`docs/README.md`、`tasks/tide-2027/` | 手順書と記録 |

変更していないもの: `tide_service.py`、潮位 API、`/live` とナビ本体の UI、`docker-compose.yml`、潮位以外のデータ。

## 4. 既存実装の再利用

- 取得・正規化・検証の既存 script、`tide_service` の複数年読込をそのまま使用。
- lock、fsync、容量確認、Linux syscall の入口は `runtime_atomic.py` を共用。
- hazard の `versions/current` 公開機構は使っていない。潮位は対象外のデータで、`tide_service` は固定の directory を読むため、組み込むと読込側と hazard の公開契約の変更が必要になる。

## 5. 2027 年データ取得結果

- 対象 50 / 成功 50 / 失敗 0 / 除外 0。2026 年との地点差分なし。公式一覧も 239 地点で増減なし。
- 毎時潮位 438,000 件、干満 18,250 地点日（満潮 33,570、干潮 33,562）。
- 取得日時と sha256: `evidence/download_report_2027.json`。件数: `dataset_manifest.json`。
- 取得時の User-Agent は、プロジェクト名を送らないよう実行時だけ汎用値に置き換えた（script の既定値は未変更）。

## 6. 2026 年データ保全結果

作業前後、公開、切り戻しを通して sha256 の変更 0 件。基準は `evidence/baseline_2026.sha256`、退避は `data_lake/_backup/tide_2026_baseline_20261218T093542Z/`（Git 管理外）。
この基準はローカルのもの。本番と同一かは確認していない（手順書の工程 2 で照合する）。

## 7. 単年公開防止

確認した公開経路と対策:

| 経路 | 対策 |
|---|---|
| 取得後の自動反映（`auto_deploy`） | 定義を false に変更。true のままでも反映処理が拒否 |
| 管理画面・API の反映 | API と pipeline の両方で拒否 |
| 管理画面・API の戻す（単年 backup で directory を置換していた） | 同上 |
| operator CLI | 公開中の年度が指定から漏れると拒否。外すには `--retire-year` が必要 |

従来の反映処理は directory を消してから新しいものを置いていた。新方式は検証済みの候補と公開中の directory を 1 つの syscall で入れ替える。

## 8. 年越し動作

12/31 23:59 と 1/1 00:00 の API・画面とも PASS。詳細は `implementation_test_results.md`。

## 9. キャッシュ更新

切替後も `backend-public` は再起動まで古い世代を返すことを実測した。既存の `docker compose restart backend-public` を使う。再読込 API は追加していない。

## 10. リソース

1 年分の追加で常駐メモリ約 +260 MB（約 1,710 → 1,970 MB）、初回応答約 +0.5 秒、cache 後の応答は差なし、disk +37.6 MB。ローカル（aarch64）での値で、本番は未計測。

## 11. 異常系・回帰

異常系は全項目 PASS。回帰の失敗は 1 件で、baseline でも失敗する無関係なもの（実際の津波情報に依存する test）。

## 12. 本番反映手順書

`docs/operations/tide-annual-update.md`。2028 年以降も同じ手順を使う。各工程に成功・中止・切り戻しの条件を記載。

## 13. 切り戻し

隔離環境で 2 年度公開 → 2026 年のみへ切り戻し → 再起動を 2 回実演し、どちらも 2026 年の sha256 が一致した。退避した 2 年度世代へ戻せることも test で確認。

## 14. 未解決事項

**A. 2026 年の干満が原典と一致しない（OWNER の判断が必要）**
2026 年の干満は毎時値からの推定で、全 18,250 地点日が原典と異なる。時刻は正時に丸まり、深夜の干満が欠ける。例: 東京 12/31 の 23:01 満潮 127 cm が無い。従来からの状態で、今回の変更で生じたものではない。
保管済みの 2026 年原典から作り直すと、毎時潮位の sha256 は現在と同一のまま、干満は全件が原典と一致することを作業用領域で確認した。

- 案 1（推奨）: 干満 file だけの差し替えを承認する。`--replace-year 2026` で公開でき、B-T02 は PASS になる。
- 案 2: 2026 年は現状のままとし、B-T02 の該当 2 件を既知の制約として受け入れる。年内だけの影響になる。

**B. 本番のメモリ**
VPS の上限と空きが未確認。過去に `backend-public` の再起動で同居の WordPress が停止した記録がある。反映前に手順書の工程 1 で確認し、足りなければ反映しない。1 月 2 日以降は 2026 年を外せば 1 年分に戻る。それでも足りない場合は読込方式の見直しが必要で、今回は行っていない。

**C. 期限**
本番に 2027 年が反映されないまま 2027-01-01 を迎えると、潮位は「データなし」になる。

**D. その他（今回は未変更）**
- 地点マスターの座標に、公式一覧と 0.05 度以上違う地点が 7 つある。大間は経度が約 0.4 度違い、最寄り地点の判定に影響しうる（`evidence/station_list_2026_vs_2027.json`）。
- API の `year` は 2027 年の日付でも `2026` を返す（最初の年度の値）。画面では使っていない。
- 管理画面の「反映」ボタンは潮位表でも押せる。押すと理由付きで拒否される。
- 本番の `data_runtime/backend/tide` の所有者は未確認。違う uid で実行すると CLI が中止する。

## 15. Codex への引き継ぎ

```bash
python3 tasks/tide-2027/evidence/verify_against_source.py "$PWD" <JSONL directory> <出力先>
scripts/test/run_linux_contract.sh tests/test_tide_annual_update.py tests/test_tide_generation_atomic.py
tasks/tide-2027/evidence/staging/run_staging.sh <新しい結果 directory>     # 約 1 分、後始末は自動
```

- 前提: `onhighground2-backend-public:latest` image、Local の named volume `onhighground2-data-runtime`（read only で使用）、`data_lake` の 2026 / 2027 年データ（Git 管理外）。
- 画面試験は `evidence/ui/`。`serve.py` を 8791（12/31 23:59）と 8792（1/1 00:00）で起動してから `npx playwright test --config tasks/tide-2027/evidence/ui/playwright.config.js` を実行する。
- 重点確認: 切替の原子性、拒否判定（`blocks_flat_publish`）の抜け、A の判断材料、メモリの計測方法。
- macOS で `tests/test_tide_annual_update.py` を直接実行すると、切替の 1 手だけ代替実装になる。原子性の判定は Linux の結果を使う。

## 16. 本番環境操作

**未実施。** 本番へのログイン、取得、反映、再起動、mount はいずれも行っていない。main への merge と push も行っていない。
