# Codex 独立検証証跡（TIDE-2027-C）

対象 commit: `8f2b6194f889432849ffa9f65237e77909412722`。本番接続なし。

- `source_check.py` / `source_check.json` / `source/`: 気象庁から100ファイルを新規取得。公式仕様に基づくstructによる独立パーサーで、全レコードをCounter照合。製品のnormalize/validateはimportしない。再実行時はこの証跡内の取得済み原典を使用する。
- `c03_preserved_files.json`, `stations_and_backup.json`, `integrity.json`: R1前のGit記録とのSHA照合、公式地点一覧、退避6ファイルの実測検証。
- `isolated_checks.py` / `isolated_checks.json`: Linux専用・実HTTP APIと実renameat2による世代混在の決定的再現、実データのreplace-year比較、年次除外・復元、別プロセスの競合とSIGKILL。
- `admin_server.py`, `admin_api.json`, `admin_ui.spec.js`, `admin_integrity.json`: 一時ディレクトリ内の実管理API/認証/画面。auto_deploy=true、replace_dir設定でも拒否。実管理状態や公開領域は参照先にしない。
- `ui_run.py`, `independent_ui.spec.js`, `ui_cases.json`, `ui-results/`: 両地点・両画面の年越しと1月2日00時/12時の旧年度除外前後。実潮位router、時計固定、潮位以外のAPI・地図は代替応答。期待値のデータは原典独立照合済み。
- `boundary/`: レビュー済みのClaude `evidence/r1/run_boundary.sh`を別出力先で再実行。実app_public、専用volume、network none。
- `memory/`: レビュー済みのClaude `run_memory.sh`を別出力先で再実行。専用internal network/volume、現行runtime読み取り専用。
- `run_retirement_memory.sh`, `retirement_memory/`: 同じ測定ハーネスをCodex領域内だけで派生し、2年分→2027のみ→2年分復元を測定。
- `analyze_memory.py`, `*_independent_analysis.json`: 生cgroupサンプルから独立集計。単位MiB。欠けたpublisherサンプルの0は「捕捉なし」でありメモリ不使用の証明ではない。
- `linux_contract.*`, `backend_tests.log`, `related_backend_tests.log`, `*_tsunami_*.log`: テスト出力。ネットワーク制限下では津波テストはPASS、通信可能時は両commitで同じcleared失敗。
- `regression_e2e.log`, `stream_e2e.log`: 初回40 PASS/6 connection refused。固定8080用のローカルサーバーを用意した再試験で残り6 PASS。既存テストのassertionは変更していない。
- `before_hashes.json`, `preservation_check.json`: 既存証跡、normalized/validatedの検証前後SHA照合。

## 世代混在の再現

`isolated_checks.py`は `/repo` にCandidateリポジトリのread-only mount、`/out`にこの証跡ディレクトリ、`/work`に新しい空のLinux Docker volumeを必要とする。rootはこの隔離volumeでのみ使用する。network noneでもループバックの実HTTP APIを利用できる。

```sh
# Macのリポジトリrootで実行。新規専用volumeだけを作成・削除する。
task_vol="tide-codex-repro-$$"
docker volume create "$task_vol"
trap 'docker volume rm "$task_vol"' EXIT
docker run --rm --user 0:0 --network none \
  -v "$task_vol:/work" -v "$PWD:/repo:ro" \
  -v "$PWD/tasks/tide-2027/evidence/codex:/out" \
  -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python3 \
  onhighground2-backend-public:latest /out/isolated_checks.py
```

成功出力の `PASS reproduction` は「不具合の再現assertionが成立した」という意味であり、製品の受入PASSではない。実際の判定は上位の報告書・結果JSONを参照。

テストには公開API/管理APIの時計・path・読み込みタイミングを変えるハーネスが含まれるが、製品ファイルは変更しない。原典の取得先は気象庁、画面ライブラリは既存CDNであり、OnHighGround2本番へは接続しない。
