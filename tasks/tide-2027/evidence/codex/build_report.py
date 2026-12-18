from pathlib import Path
import json,statistics
D=Path(__file__).resolve().parent; T=D.parents[1]
read=lambda n:json.loads((D/n).read_text())
src=read('source_check.json'); mem=read('memory_independent_analysis.json');ret=read('retirement_memory_independent_analysis.json');iso=read('isolated_checks.json');pres=read('preservation_check.json')
base='03d9c1441719661eb326e267b33ccecc5a536ced';cand='8f2b6194f889432849ffa9f65237e77909412722'
checks={
'C-01':{'status':'PASS','summary':'潮位取得・正規化・検証・公開制御に限定。公開API/既存ナビ変更なし。R1製品コード変更なし。既存テスト緩和・証跡改変なし。','evidence':['change_scope.json','diff.txt','r1_diff.txt','preservation_check.json']},
'C-02':{'status':'PASS','summary':'気象庁100ファイルを独立取得。採用各50地点、全毎時値・干満・地点日を独立照合し不一致/欠落/余剰0。','evidence':['source_check.py','source_check.json','stations_and_backup.json']},
'C-03':{'status':'PASS','summary':'変更禁止3ファイルのnormalized/validated SHAはR1前Git記録と一致。退避6ファイル一致、修正前世代復元済み。','evidence':['c03_preserved_files.json','stations_and_backup.json','boundary/4_rollback.json']},
'C-04':{'status':'FAIL','summary':'拒否・排他・SIGKILL・公開・rollbackは正常。しかし未キャッシュAPIの読み込み中に世代混在が実HTTPで再現しキャッシュ継続。','evidence':['isolated_checks.py','isolated_checks.json','admin_api.json','admin_ui.log','admin_integrity.json','linux_contract.json']},
'C-05':{'status':'PASS','summary':'指定なしは旧2026干満を引継ぎ、指定ありは修正版。dry-runの件数とfiles.sha256で識別し実公開結果も一致。手順書の確認不足はC-08。','evidence':['isolated_checks.json','boundary/1_dry_run_without_replace.json','boundary/2_dry_run.json','boundary/3_publish.json']},
'C-06':{'status':'PASS','summary':'TK/QS、3時刻の実app_public APIは再起動前後一致。実潮位router＋両UIで値/干満/グラフを確認。','evidence':['boundary_summary.json','boundary/','independent_ui_midnight_added.log','ui-results/']},
'C-07':{'status':'PASS_LOCAL_ONLY','summary':f"同一6サービス・worker1・ハザード読込条件でC−A RSS {mem['rss_delta_C_minus_A']} MiB。本番余裕は未検証。",'evidence':['memory/','analyze_memory.py','memory_independent_analysis.json']},
'C-08':{'status':'FAIL','summary':'未保護かもしれない本番管理画面で反映を試す指示、新CLI導入前の呼出、候補SHAの公開前照合不足、cold-reader対策欠落。','evidence':['baseline_cli_absent.json','admin_ui.log','isolated_checks.json'],'reviewed_file':'docs/operations/tide-annual-update.md'},
'C-09':{'status':'PASS_LOCAL_ONLY','summary':f"1月2日00時/12時のTK/QS両UI正常。旧世代保持・復元・過年度APIの空応答を確認。除外RSS差{ret['retirement_rss_delta_D_minus_C']} MiB。本番除外は未実行・未承認。",'evidence':['isolated_checks.json','independent_ui_midnight_added.log','retirement_memory/','retirement_memory_independent_analysis.json']},
'C-10':{'status':'PASS_SCOPED_REGRESSION','summary':'Linux契約191 PASS、関連backend 70 PASS/2条件付きSKIPと75 PASS。SKIPのnamespace条件は専用Linux再試験で確認。代表E2E40+6 PASS。既知津波失敗は外部通信可能時に両commitで再現。','evidence':['linux_contract.json','backend_tests.log','related_backend_tests.log','namespace_linux.json','regression_e2e.log','stream_e2e.log','candidate_tsunami_network.log','baseline_tsunami_network.log']}}
assert read('namespace_linux.json')['pytest_exit']==0
findings=[{'id':'C-F01','severity':'HIGH','status':'OPEN','title':'未キャッシュreaderが世代を混在してキャッシュする','code':['backend/app/services/tide_service.py:63','backend/app/services/tide_service.py:67','backend/app/services/tide_service.py:75','backend/app/services/tide_service.py:89'],'reproduction':'旧2026世代から、hourly列挙後/extremes列挙前に実publish。2027-01-01のrecords=[]と新extremesが同じHTTP応答に入り次の要求でも継続。syntheticでもhourly=1/extremes=2。','safe_operating_condition':'全潮位readerを停止または初回読込・再読込を確実に抑止し、publish/rollback完了と全ファイルSHA確認後にreaderを起動・warmupする。現手順での無停止運用は受入不可。'},
{'id':'C-F02','severity':'HIGH','status':'OPEN','title':'本番で未保護の反映操作を試す手順','code':['docs/operations/tide-annual-update.md:77'],'reproduction':'工程3は本番画面の反映ボタンを押し、ジョブ開始なら中止とする。古いcodeなら中止判定前に破壊的反映を起動し得る。','safe_operating_condition':'実反映の拒否検証は隔離環境だけで行い、本番は稼働code/起動引数/ロード元/配備SHA等のread-only確認と承認済み切替手順を用いる。'},
{'id':'C-F03','severity':'MEDIUM','status':'OPEN','title':'初回移行順序と公開前の候補チェックサム確認が不十分','code':['docs/operations/tide-annual-update.md:53','docs/operations/tide-annual-update.md:73','docs/operations/tide-annual-update.md:93'],'reproduction':'Baselineには新CLIがないが工程1がtide status、更新は工程3。dry-run合格条件は件数で、候補SHAの固定期待値との比較が必須化されていない。','safe_operating_condition':'承認candidateの導入・稼働確認を先に設計し、初回は両年度転送と--replace-year 2026を一体化。dry-run files全SHAを承認manifestと照合してから公開し、候補を固定する。'}]
result={'phase':'TIDE-2027-C','date':'2026-12-18','overall':'FAIL','local_technical_acceptance':'FAIL','production_readiness':'UNVERIFIED_NOT_AUTHORIZED','baseline_commit':base,'candidate_commit':cand,'branch':'maintenance/tide-2027','checks':checks,'findings':findings,'source_results':src['years'],'memory':mem,'retirement_memory':ret,'preservation':pres,'production_operations':False,'product_code_changes':False,'current_published_data_changes':False,'push_or_merge':False,'next_action':'STOPPED_AWAITING_OWNER_DECISION','unverified':['本番VPSの空き/上限/負荷/WordPress共存','実本番の配置方式・設定・移行','複数workerや本番トラフィック下のピーク','世代混在への対策実装または運用改訂後の再受入']}
(T/'codex_verification_results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
rows='\n'.join(f"| {k} | {v['status']} | {v['summary']} |" for k,v in checks.items())
memrows='\n'.join(f"| {n} | {v['process_rss']:.1f} | {v['startup_peak']:.1f} | {v['first_load_peak']:.1f} | {v['stack_anon']:.1f} | {v['switch_peak_stack_anon']:.1f} | {v['first_request_ms']:.1f} | {v['cached_median_ms']:.1f} |" for n,v in mem['conditions'].items())
rss=ret['conditions']; namespace=read('namespace_linux.json')['summary']
report=f'''# Phase TIDE-2027-C 独立検証報告

実施日: 2026-12-18（JST）。担当: Codex。ローカルMacおよび専用隔離Docker環境のみ。

## 1. 総合判定

**ローカル技術受入: FAIL。OWNER判断待ち。本番反映可能とは判定しない。**

データ自体の原典照合と通常の公開・切り戻し・年越し表示は合格した。しかし、公開中の未キャッシュAPIに世代混在を再現した（C-F01）。手順書には禁止された本番画面での反映試行と、初回移行・事前チェックの不備がある（C-F02/C-F03）。これらを未解決のまま受入PASSにしない。

本番リソース許容性とWordPress共存は未検証。ローカルのPASSを本番承認へ読み替えない。製品修正は実施していない。

## 2. 対象commitと環境

- Repository: `brokendish/OnHighGround2`
- Branch: `maintenance/tide-2027`
- Baseline: `{base}`
- Candidate: `{cand}`（作業終了時もHEAD維持）
- R1直前: `1d37f2b`。比較にはGitオブジェクトを使用し、作業ツリーをcheckoutし直していない。
- Linux契約: Docker Desktop Linux 7.0.12-linuxkit / aarch64、専用ext4 volume、実renameat2。契約テストは10002:10002 + 20001。
- 公開API測定はworker 1、公開uid10001、管理uid10002、同一イメージ・同一request列。独立混在再現だけは専用volumeのrootで実施。
- `docs/live/DEVELOPMENT_GUARDRAILS.md`を事前に読んだ。既存ナビ・製品・data_lake・公開volumeの書換なし。

詳細は[環境](evidence/codex/environment.json)、[Linux契約](evidence/codex/linux_contract.json)。

## 3. 変更差分の評価（C-01）

製品変更は潮位download/normalize/validate、潮位世代publisher、管理API/pipelineの拒否、年度別状態推定、潮位registry定義に限定される。共通管理コードに差分はあるが、潮位スクリプトまたは潮位runtimeと重なる経路をガードする目的で、無関係な機能追加はない。公開/管理entrypointの分離、既存公開APIのpath・schema、既存ナビおよび/liveの製品ファイルは変更されていない。

Baselineからの既存テスト削除・期待値緩和はない（新規潮位テストとLinux runnerの対象追加）。R1で製品コード変更はなく、tasks以外は手順書とテスト追加のみ。R1で前工程証跡は追加のみ。検証開始時に記録した既存証跡・normalized/validated **{pres['files_checked']}ファイル**のSHAも終了時に変化0。

証跡: [全変更範囲](evidence/codex/change_scope.json)、[製品差分](evidence/codex/diff.txt)、[R1差分](evidence/codex/r1_diff.txt)、[保全結果](evidence/codex/preservation_check.json)。

## 4. C-01～C-10結果

| 項目 | 判定 | 結果 |
|---|---|---|
{rows}

C-07/C-09のPASSは記載した隔離条件に限る。C-10は既知Baseline失敗を除いた限定回帰判定であり、全テスト無条件PASSという意味ではない。

## 5. 原典との独立照合（C-02/C-03）

[気象庁の公式形式説明](https://www.data.jma.go.jp/kaiyou/db/tide/suisan/readme.html)を確認し、製品パーサーもClaudeの照合スクリプトも呼ばない独立実装を作成した。固定幅をstructで分解し、時分の空白埋め・負の潮位・存在しない干満枠を扱う。気象庁から取得した100ファイルは保存済みrawと全てbyte一致。

比較キーは毎時が地点・日時・潮位、干満が地点・日付・区分・時刻・潮位。Counterで重複を含む多重集合を比較し、地点日レコードも別照合した。件数だけの比較ではない。

| 指標 | 2026 | 2027 |
|---|---:|---:|
| 採用地点 | 50 | 50 |
| 毎時値 | 438,000 | 438,000 |
| 地点日 | 18,250 | 18,250 |
| 満潮 | 33,495 | 33,570 |
| 干潮 | 33,479 | 33,562 |
| 毎時/干満/地点日の欠落・余剰 | 各0 | 各0 |
| 原典と異なる値・時刻・区分 | 0 | 0 |
| 毎時999欠損 | 0 | 0 |
| 満潮なしの地点日 | 49 | 51 |
| 干潮なしの地点日 | 39 | 36 |

`9999/999`の不存在枠は2026年79,026、2027年78,868。該当する日のJSON配列は空で一致する。今回の対象には毎時欠測は存在しないため、実データでの欠測補間を検証したとは扱わない。[公式地点一覧2026](https://www.data.jma.go.jp/kaiyou/db/tide/suisan/station2026.php)・[2027](https://www.data.jma.go.jp/kaiyou/db/tide/suisan/station2027.php)は各239地点、採用50地点は全て両一覧に存在する。全239地点を製品の採用対象とする検証ではない。

東京の指定5値（12/31満潮09:57 166cm・23:01 127cm、1/1毎時00:00 125cm・干潮04:21 95cm・満潮10:34 163cm）は取得原典とJSONLで一致した。

| 変更禁止ファイル | R1前記録 = Candidate実測 SHA-256 |
|---|---|
| tide_hourly_2026.jsonl | `fb8303599009a0ae7cee94868d15d1f94a6b1f113cdea8eb4b90af025bac328a` |
| tide_hourly_2027.jsonl | `01b23807b0f11a7902b81b553b6b43695889fc9a885ec1bcee12fc2c300b1d69` |
| tide_extremes_2027.jsonl | `ceaf5b1c4067949d066183c35bc167761add5e0c4183feaafa32d0815c82ce01` |

normalized/validatedの両方で一致。R1前の基準は`1d37f2b`に固定されたmanifest。修正前2026干満の退避実体`376bdc…5a5b`と修正版`19456c…1fc9`も確認した。退避のSHA256SUMS 6ファイル全て一致し、実際のrollbackで旧干満を復元できた。

証跡: [独立照合](evidence/codex/source_check.json)、[独立スクリプト](evidence/codex/source_check.py)、[禁止ファイル](evidence/codex/c03_preserved_files.json)、[退避検証](evidence/codex/stations_and_backup.json)。

## 6. 発見事項と公開安全性（C-04/C-05）

### C-F01: 未キャッシュreaderの世代混在（HIGH、未修正）

`tide_service.py:63/67`はhourlyとextremesを別々に列挙し、`:75/89`で個別にpathを開く。writerのdirectory交換は1 syscallでも、readerの一連のopenは同一世代に固定されない。readerはwriter lockを取得しない。

再現手順:

1. 隔離公開領域に修正前2026のみを配置し、潮位cacheが空の実APIを起動する。
2. hourlyファイルの列挙後、extremesの列挙前に、実publisherで修正版2026+2027へ切り替える。
3. `/api/tide/hourly?station=TK&date=2027-01-01`を要求すると、HTTP 200で`records=[]`なのに満潮10:34/163cmと干潮04:21/95cm等が返る。
4. 次の要求でも混在cacheが残る。reload後は毎時24件に戻る。

別の識別可能なfixtureでも、実RENAME_EXCHANGEをファイルopen間に挟むと「旧世代hourly値1・新世代extremes値2」が同一応答に入った。fixture値は混在識別用で、実潮位の誤差を意味しない。

これはスケジューリングを固定した決定的再現であり、自然発生頻度の測定ではない。初回ロード、新worker、再起動/reloadが公開/rollbackと重なると影響する。通常の「切替前cacheを保持」ケースだけでは安全性を証明できない。

**安全な運用条件:** 全潮位readerを停止するなど初回読込/reloadを確実に抑止し、公開/rollback完了・全SHA確認後に起動しwarmupする。停止時間を伴う。この条件を新しい運用手順として承認・再確認する前に、現在の無停止手順を受入済みにしない。

[実応答と全assertion](evidence/codex/isolated_checks.json)、[再現スクリプト](evidence/codex/isolated_checks.py)、[実行方法](evidence/codex/README.md)。

### 正常だった公開制御

| 操作 | 実結果 |
|---|---|
| 2年公開中に2026のみ/2027のみを指定（retire指定なし） | 拒否、公開SHA不変 |
| 管理画面から反映 | 拒否、画面にエラー、公開SHA不変 |
| 管理API反映/rollback | 両年度とも400 / TIDE_GENERATION_MANAGED |
| auto_deploy=true、replace_dirへ設定変更 | 同じく拒否。pipeline層もLinux契約で確認 |
| validation不合格、JSONL破損、manifest SHA不一致、破損世代rollback | 拒否（Linux契約） |
| 別プロセスの同時公開 | lock timeout/busyで拒否 |
| コピー中SIGKILL | 旧正常世代維持、次回候補整理可能 |
| 実exchange直後SIGKILL | 新正常世代維持、旧世代へ復元可能 |
| 複数年度公開、旧世代rollback、新世代再切替 | SHA一致、成功 |

拒否試験は全て隔離領域で実施。[管理API](evidence/codex/admin_api.json)、[ブラウザ](evidence/codex/admin_ui.log)、[公開データ不変](evidence/codex/admin_integrity.json)、[独立プロセス試験](evidence/codex/isolated_checks_with_processes.log)。

### --replace-year指定漏れ（C-05）

- 条件A: dry-run/実公開とも2026干満は旧SHA `376bdc…5a5b`、満潮40,888・干潮36,324。終了成功でも修正版の受入成功ではない。
- 条件B: `--replace-year 2026`を付けると新SHA `19456c…1fc9`、満潮33,495・干潮33,479。
- `DRY_RUN_OK.files[filename].sha256`で期待候補を公開前に照合できることを独立assertionで確認した。`--expect-sha256`は公開中の旧世代を固定する引数であり、候補の期待SHAを指定するものではない。
- dry-runと本公開は別処理。間にvalidatedを更新しない運用が必要。dry-runの終了コードだけで承認しない。

## 7. メモリ実測（C-07/C-09）

単位は**MiB (2^20 byte)**。Claude報告のMBと同じ計算単位。A=旧2026、B=修正版2026、C=修正版2026+2027。A2/C2はrollback/再切替後。全て同一6サービス、同一public/operatorイメージID、同一ハザード公開volume・lease、worker1、同一初回要求＋cache後200要求。測定中に別のDocker試験は実行していない（Linux契約はwarmup前に終了）。

| 構成 | public定常RSS | 起動時cgroup peak | 初回潮位後cgroup peak | 6サービス定常anon | 切替/再起動中anon peak | 初回ms | cache中央値ms |
|---|---:|---:|---:|---:|---:|---:|---:|
{memrows}

A/A2とC/C2の平均RSS差は **+{mem['rss_delta_C_minus_A']:.1f} MiB**。約250 MiB増加を再現した。干満修正だけのBはAと同程度。各状態のsteady sampleは約30件（0.2秒間隔）。peakはcgroup high-waterとサンプル最大を区別した。サンプル間の短いピークを完全捕捉した保証はない。swap/OOM/異常再起動はなし。

公開/再起動中のpeakは遷移元にも依存するため、A2がCの影響を含むことに注意。初回応答は約0.54～1.27秒で変動し、1秒以内を保証しない。Docker VMには無関係な既存コンテナも存在するため、VM全体値は環境参考値であり、この6サービス専用の値ではない。

旧年度除外の追加測定（同じ6サービス条件）:

| 状態 | public定常RSS MiB | 初回ms |
|---|---:|---:|
| C: 2026+2027 | {rss['C']['process_rss']:.1f} | {rss['C']['first_request_ms']:.1f} |
| D: 2027のみ | {rss['D']['process_rss']:.1f} | {rss['D']['first_request_ms']:.1f} |
| C2: 2年分へ復元 | {rss['C2']['process_rss']:.1f} | {rss['C2']['first_request_ms']:.1f} |

除外によるRSS差は **{ret['retirement_rss_delta_D_minus_C']:.1f} MiB**。過年度APIは200でrecords=[] / extremes=null、旧2年世代は保管されrollbackで復元可能。1月2日00:00と12:00の東京・横浜、/liveとナビを除外前後で確認した。1月2日12:00のlive APIは前日/当日/翌日の72毎時値を含み、除外前後の応答が完全一致した。

原サンプルの独立集計: [A/B/C](evidence/codex/memory_independent_analysis.json)、[除外/復元](evidence/codex/retirement_memory_independent_analysis.json)。arm上のamd64 OSRM emulation、外部通信なし、env差、WordPressなしのため絶対値を本番許容判断に使わない。本番VPSは未計測。

## 8. Claudeの結果との差異・回帰検証

- 原典の全件一致、禁止3ファイルのSHA、修正前退避、通常の年越し値、約250 MiB増加は再現した。
- Claudeの「公開・切り戻しPASS」はcold-readerを含む保証としては採用できない。既存原子性テストは主にdirectory列挙/存在を見ており、複数openの整合性とは別である。
- 「再起動まで古い世代を返す」は既にcache済みの場合に限られる。未cacheでは混在を再現した。
- 本番手順書はC-F02/C-F03のため不合格。

| 検証 | 独立実行結果 |
|---|---|
| Linux契約 | 191 passed |
| 潮位service・管理config/log/metadata・dataset状態・live summary | 70 passed, 2 skipped（namespace条件） |
| operator session・dataset runtime reconcile | 75 passed |
| 上記skip条件の専用Linux補完 | {namespace} |
| 既存代表E2E 5ファイル | 40 + 6 passed |
| 独立年越し/除外UI | 28 passed |
| 管理画面の拒否 | 1 passed |

初回E2Eの6失敗は固定8080サーバー不在によるconnection refused。ローカル配信を整えて該当6件を再試験し全件PASS。テスト期待値の変更はない。Macでのnamespace条件付きSKIP自体をPASSに読み替えず、別Linux結果を補完証拠とした。

`test_tsunami_status_is_valid`は通信制限下だとBaseline/CandidateともPASSだった。公開情報への通信可能条件で再試験すると、両方とも `cleared` が期待集合にない同じassertionでFAIL。Baselineはgit archiveで独立展開し実行した。既知失敗の条件を再現でき、今回の回帰としない。テストや製品の無関係な修正は行っていない。

## 9. 本番反映手順の評価（C-08）

**現手順書は実行承認用としてFAIL。ファイル自体は変更していない。**

1. **C-F02 HIGH:** 工程3（77行）で、本番管理画面から実際の反映を試す。保護未導入ならジョブ開始を見てから中止しても既存年度の上書きが始まり得る。今回の明示制約に反する。拒否確認は隔離環境で実施済み。本番で再度試してはならない。
2. **C-F03 MEDIUM:** 工程1の`tide status`に必要な新CLIはBaselineに存在せず、コード更新は工程3。現行から導入する順序が成立しない。`git pull --ff-only`だけでは承認CandidateのSHA/稼働codeを明確に固定できない。
3. **C-F03 MEDIUM:** 工程4の成功条件は終了コードと件数中心で、dry-runの候補全SHAを承認manifestと照合する必須工程がない。2026修正版転送と`--replace-year 2026`は末尾に記載されているが、初回実行の主手順へ統合すべきである。
4. **C-F01関連:** 公開後だけのrestartでは切替中のcold-readerを防げない。全readerを止めて切替、SHA確認、起動/warmupという保守条件、またはreader整合性の製品対応が必要。
5. named volumeの場合のUID注記はあるが、工程2のhost pathによるbackupはbind mount前提。本番配置を確認し、volume内の実体を正しく退避する手順が必要。本番配置は未確認。
6. 再起動対象をbackend-publicとすること、旧generationへのrollbackと再切替は隔離で有効。ただし未保護の旧管理codeへ戻すこととデータrollbackを混同しない。
7. メモリ上限不明、増え続けるswap、health不良、WordPress不応答で中止する方向性は妥当。許容上限・ピーク余裕・WordPressの具体的確認先/負荷はOWNER側で決める必要があり、本検証では実測していない。

安全な改訂の順序は、現配置・現データのread-only把握と退避 → 承認codeを隔離で資格確認 → 管理操作を停止した状態で導入/稼働codeをread-only確認 → 両年度候補の転送と全SHA確認 → readerを抑止してdry-run/実公開 → SHA再照合 → public起動・warmup・API/画面・メモリ・WordPress確認。これはレビュー提案であり、本番操作の承認ではない。

## 10. 未検証事項・適用限界

- 本番VPSの実メモリ、上限、swap、CPU、WordPressとの同時負荷、配置方式、稼働code。すべて本番反映判断の残課題。
- 複数worker・本番トラフィック・外部取得jobを含むピーク。今回worker1の限定測定。
- 混在の自然発生率。決定的なタイミング注入で可能性は証明したが、頻度測定はしていない。
- UIでは潮位以外のAPIと地図画像を代替応答にした。無関係な地図・routing等の全面監査はしていない。
- 全239地点への採用拡大、最適化、旧年度の本番除外は今回の対象外/未承認。
- FAIL項目の修正と再受入は未実施。回避条件の提案を現行手順の受入に読み替えない。

## 11. 操作範囲と停止

本番ログイン・操作なし。mainへのpush/mergeなし。製品コード修正なし。現行公開データ変更なし。Claude証跡上書きなし。新規成果物は`tasks/tide-2027/codex_*`と`evidence/codex/`のみ。

検証用Docker資源・ローカルサーバーを停止し、検証を終了する。**以後はOWNERの判断を待つ。**
'''
(T/'codex_independent_verification_report.md').write_text(report)
print('wrote report and JSON')
