"""
admin_dataset.py — データ運用管理画面のデータモデル定義

DatasetDefinition : データセットの静的定義（定義ファイルから読み込み）
DatasetState      : データセットの現在状態（実行時に管理）
Job               : 非同期ジョブ管理
DatasetHistory    : 操作履歴
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator


# ── Enum 定義 ────────────────────────────────────────────────────────────────

class InputMode(str, Enum):
    upload = "upload"
    fetch_url = "fetch_url"
    fetch_official = "fetch_official"


class StorageStatus(str, Enum):
    none = "none"
    stored = "stored"


class NormalizeStatus(str, Enum):
    not_required = "not_required"
    not_started = "not_started"
    running = "running"
    success = "success"
    failed = "failed"


class ValidationStatus(str, Enum):
    not_required = "not_required"
    not_started = "not_started"
    running = "running"
    passed = "pass"
    failed = "fail"


class DeployStatus(str, Enum):
    not_deployed = "not_deployed"
    deployable = "deployable"
    deploying = "deploying"
    deployed = "deployed"
    failed = "failed"


class OsrmRebuildStatus(str, Enum):
    not_applicable = "not_applicable"
    not_started = "not_started"
    running = "running"
    success = "success"
    failed = "failed"


class TileBuildStatus(str, Enum):
    not_applicable = "not_applicable"
    not_started = "not_started"
    running = "running"
    success = "success"
    failed = "failed"


class JobType(str, Enum):
    ingest_upload = "ingest_upload"
    ingest_fetch_url = "ingest_fetch_url"
    ingest_fetch_official = "ingest_fetch_official"
    normalize = "normalize"
    validate = "validate"
    generate = "generate"
    deploy = "deploy"
    rollback = "rollback"
    osrm_rebuild = "osrm_rebuild"
    railway_pmtiles_update = "railway_pmtiles_update"


class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    success = "success"
    failed = "failed"
    canceled = "canceled"


class JobStep(str, Enum):
    accepted = "accepted"
    download = "download"
    upload_store = "upload_store"
    normalize = "normalize"
    validate = "validate"
    derive_routing = "derive_routing"        # flood: canonical → routing artifact
    validate_routing = "validate_routing"    # flood: routing artifact 契約・被覆検証
    backup = "backup"
    deploy = "deploy"
    tile_build = "tile_build"
    rollback = "rollback"
    osrm_extract = "osrm_extract"
    osrm_partition = "osrm_partition"
    osrm_customize = "osrm_customize"
    completed = "completed"
    failed = "failed"


class OperationType(str, Enum):
    ingest = "ingest"
    normalize = "normalize"
    validate = "validate"
    generate = "generate"
    deploy = "deploy"
    rollback = "rollback"
    osrm_rebuild = "osrm_rebuild"


class SourceGroupMode(str, Enum):
    """取得原本の構成（Data Operations Console / app.services.source_group）。"""
    single = "single"                    # 1 ファイルで完結
    all_required = "all_required"        # 定義された全原本が必要（1 つでも欠ければ取込不可）
    any_of = "any_of"                    # 候補のうち 1 つ
    optional_addons = "optional_addons"  # 本体（先頭 required_source_count 件）+ 任意追加
    multi_batch = "multi_batch"          # 複数ファイルだが個別処理可能


class IngestMode(str, Enum):
    single_batch = "single_batch"  # 全原本を 1 回の取込処理で投入する（個別投入禁止）
    per_file = "per_file"          # 原本ごとに個別投入してよい


# ── DatasetDefinition ────────────────────────────────────────────────────────

class DerivedInput(BaseModel):
    """派生 dataset の入力: registry の dataset_id と、生成に使った artifact の sha256。"""
    dataset_id: str
    artifact: Literal["validated", "raw", "runtime"] = "validated"
    sha256: str


class DatasetDefinition(BaseModel):
    """データセットの静的定義。dataset_definitions.json から読み込む。"""

    dataset_id: str
    region: str
    category: str
    display_name: str
    description: str
    hint_text: str
    impact_scope: str

    accepted_input_modes: List[InputMode]
    accepted_extensions: List[str]
    max_browser_upload_mb: int = Field(ge=0)

    requires_normalize: bool
    requires_validation: bool
    requires_deploy: bool
    requires_osrm_rebuild: bool

    source_url: Optional[str] = None
    official_source_url: Optional[str] = None

    raw_storage_path: str
    normalized_storage_path: Optional[str] = None
    validated_storage_path: Optional[str] = None
    runtime_path: str

    transformer_name: Optional[str] = None
    validator_name: Optional[str] = None
    source_type: Optional[str] = None

    # "replace_dir": runtime_path ディレクトリ全体を差し替え（デフォルト）
    # "copy_file"  : runtime_path ディレクトリ内に単一ファイルをコピー（他ファイルを保持）
    # "annual_generation": 潮位表。管理画面からは反映せず、publish_tide_generation.py が複数年度を一括で切り替える
    deploy_mode: str = "replace_dir"

    # レイヤータイプ（shelter / tsunami / flood / storm_surge / inland_flood / landslide / admin_boundary）
    # インフラ系データセット（dem, osm）は null
    layer_type: Optional[str] = None

    # デプロイ後に vector tile（.mbtiles）をビルドするか
    # True の場合、validated GeoJSON から tippecanoe でタイル生成する
    requires_tile_build: bool = False

    # OSRM routing profile 情報（requires_osrm_rebuild=True の dataset のみ）
    # routing_profile: "driving" or "walking"
    # osrm_stem: OSRM インデックスファイルのベース名（例: "kanto-260214"）
    # osrm_dir: OSRM 成果物ディレクトリ（プロジェクトルート相対）
    routing_profile: Optional[str] = None
    osrm_stem: Optional[str] = None
    osrm_dir: Optional[str] = None

    # バッチダウンロード用スクリプト名（scripts/download/ 以下）
    # 設定されている場合、fetch-official は single URL curl の代わりにスクリプトを実行する
    downloader_name: Optional[str] = None

    # True の場合、normalize の出力はディレクトリ（JSONL など）。
    # _do_normalize が --output-dir を渡し、current_normalized_path にディレクトリパスを格納する。
    normalized_output_dir: bool = False

    # True の場合、normalize+validate 成功後に deploy を自動実行する。
    # 非エンジニア向けのワンクリック更新フローに使用する。
    auto_deploy: bool = False

    # 追加属性（year など、スクリプトへ渡す任意パラメータ）
    extra_attrs: Optional[dict] = None

    # ── 取得元・取込規約（Data Operations Console）────────────────────────────
    # 「このデータは何で、どこから取得し、どう取り込むべきか」の静的定義。実際の取得履歴は
    # data_lake/admin/acquisitions/<dataset_id>.json（acquisition_history.py）に分離する。
    # 未設定は「未定義」であり推測で補わない（source_group_mode=None は取込制約なし＝従来動作）。
    source_provider: Optional[str] = None       # 例: 国土交通省 国土数値情報
    source_dataset_name: Optional[str] = None   # 例: 洪水浸水想定区域 A31a/A31b
    source_year: Optional[str] = None
    source_version: Optional[str] = None
    source_group_mode: Optional[SourceGroupMode] = None
    ingest_mode: Optional[IngestMode] = None
    required_source_count: Optional[int] = Field(default=None, ge=1)
    # 原本ファイル名の glob（fnmatchcase）。"re:" 接頭辞は正規表現（fullmatch）。
    source_file_patterns: List[str] = Field(default_factory=list)
    expected_source_files: List[str] = Field(default_factory=list)  # 参考表示用の現行原本名
    # 現行原本の source identity（ACQUISITION-SOURCE-CONTRACT、2026-10-12）。原本名 → sha256。
    # 取得履歴の validity=valid は、記録した原本がこれと一致した場合だけ（source_identity.verify）。
    # 確認できた事実だけを登録する（未登録の dataset は identity 未確認のまま、推測で埋めない）。
    expected_source_sha256: Dict[str, str] = Field(default_factory=dict)
    # 上の sha256 の根拠: official_zip（公式 zip を取得して照合）/ verified_raw（公式 zip は組み立て配布で
    # 照合不能、raw の内容を canonical と照合済み）/ build_node_acquisition（OWNER 承認の原本セットを
    # build node で取り込んだ記録の sha、公式 zip との照合は未実施）
    expected_source_sha256_basis: Optional[Literal["official_zip", "verified_raw", "build_node_acquisition"]] = None
    # 派生 dataset（DERIVED-DATASET-CONTRACT、2026-10-12）: 外部の原本ではなく、registry の他 dataset の artifact から
    # 生成したもの（例: DEM から生成した raster 派生 hazard）。外部 source の代わりに、入力 artifact（dataset と
    # sha256）と生成器（script・toolchain・出力 sha256）を宣言する。Data Ops は入力 sha・上流 dataset の source・
    # 出力 sha を照合し、上流が未確認なら派生側も未確認のまま扱う（下流で上流の不明を隠さない）。
    derived_from: List["DerivedInput"] = Field(default_factory=list)
    generator: Dict[str, str] = Field(default_factory=dict)  # script / program / toolchain / output_sha256
    # atomic version の外で使う artifact（DEM 等）の整合性（DEM-RUNTIME-REPAIR、2026-10-12）。source の出典とは別軸で、
    # 実際に使っている file が登録した artifact か（sha256）、置き換え済みの旧 artifact ではないかを Data Ops が照合する。
    artifact_sha256: Optional[str] = None
    artifact_layout: Optional[str] = None
    superseded_artifacts: List[Dict[str, str]] = Field(default_factory=list)  # [{"sha256", "reason"}]
    # True: 取込で既存 canonical を置き換える（部分投入は canonical を壊すため hard guard 対象）
    ingest_replaces_canonical: bool = False
    ingest_notes: List[str] = Field(default_factory=list)
    operator_notes: List[str] = Field(default_factory=list)
    # 原本ファイル名に含まれる地域コード（都道府県コード等）の照合（provenance_validity）。
    # 両方定義された dataset だけ判定する。regex の第 1 group が地域コード。抽出できない原本は判定しない。
    expected_source_region_code: Optional[str] = None
    source_region_code_regex: Optional[str] = None
    # 地域 coverage 受入（scripts/validate/check_flood_region_coverage.py --from-definition）。
    # allow_empty は「公式原本上、境界内 feature 0 件を確認済み」のメッシュだけを明示登録する（自動追加しない）。
    coverage_required_meshes: List[str] = Field(default_factory=list)
    coverage_allow_empty_meshes: List[str] = Field(default_factory=list)
    coverage_notes: List[str] = Field(default_factory=list)
    # flood publish 時の検証方式（flood_routing_contract.VERIFY_*）。未設定は canonical_file（従来:
    # canonical 本体の sha256 を照合）。artifact_record は build node の provenance record で連鎖を照合し、
    # runtime node に canonical 本体を置かなくてよい（record 欠落・不一致は fail-closed）。
    publish_verification_mode: Optional[Literal["canonical_file", "artifact_record"]] = None
    # 表示 tile（Martin 配信 .mbtiles）の契約。frontend の表示経路から dataset ごとに確定した値だけを設定する。
    #   required       : tile が唯一の表示経路（API fallback なし / 413・422）。current に無ければ ERROR
    #   optional       : tile 優先だが API GeoJSON fallback で表示できる。current に無ければ WARNING
    #   not_applicable : tile を使わない（Data Ops は N/A）
    # 未設定で requires_tile_build=true の dataset は契約不明（UNKNOWN）として扱う。
    tile_requirement: Optional[Literal["required", "optional", "not_applicable"]] = None
    tile_notes: List[str] = Field(default_factory=list)
    # current version 内の tile の相対 path（既定の frontend/tiles/<region>/<layer_type>/<dataset_id_snake>.mbtiles
    # と異なる既存 tile を契約に結びつける場合だけ設定する。tileset_id は file 名の stem）。
    tile_rel_path: Optional[str] = None
    # public GeoJSON API（/api/hazards/<layer_type>/<region>）で全量を配信してよいか（API-EXPOSURE-CONTRACT）。
    # dataset が存在する・directory に file があることとは別の明示契約。未設定は disabled（配信しない）。
    #   enabled  : frontend の apiUrl fallback 等で全量配信する（サイズ・用途を確認済みの dataset だけ）
    #   disabled : 配信しない（404）。tile や backend 判定には影響しない
    api_exposure: Optional[Literal["enabled", "disabled"]] = None
    # 置き換えた旧 canonical（TSUNAMI-PROVENANCE）。履歴として残し、current として扱わない:
    # [{"sha256", "status": "SUPERSEDED" | "INVALIDATED", "superseded_by", "superseded_at", "reason", "backup"}]
    # publish（resolve_tsunami_source）・provenance record 生成・Data Ops は、この sha256 の canonical / runtime を拒否する。
    superseded_canonicals: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _artifact_record_is_flood_only(self):
        if self.publish_verification_mode == "artifact_record" and self.layer_type != "flood":
            raise ValueError(f"{self.dataset_id}: publish_verification_mode=artifact_record は flood 専用です"
                             f"（layer_type={self.layer_type}）")
        return self

    @property
    def browser_upload_enabled(self) -> bool:
        return self.max_browser_upload_mb > 0


# ── DatasetState ──────────────────────────────────────────────────────────────

class DatasetState(BaseModel):
    """データセットの現在状態。state/{dataset_id}.json に永続化。"""

    dataset_id: str
    current_file_name: Optional[str] = None
    current_file_size: Optional[int] = None
    current_raw_path: Optional[str] = None
    current_normalized_path: Optional[str] = None
    current_validated_path: Optional[str] = None
    current_runtime_path: Optional[str] = None

    current_tile_path: Optional[str] = None

    # 最後に normalize が成功したときのパス（中断後も消えない）
    last_successful_normalized_path: Optional[str] = None

    storage_status: StorageStatus = StorageStatus.none
    normalize_status: NormalizeStatus = NormalizeStatus.not_started
    validation_status: ValidationStatus = ValidationStatus.not_started
    deploy_status: DeployStatus = DeployStatus.not_deployed
    osrm_rebuild_status: OsrmRebuildStatus = OsrmRebuildStatus.not_applicable
    tile_build_status: TileBuildStatus = TileBuildStatus.not_applicable

    is_deployable: bool = False

    updated_at: Optional[datetime] = None
    deployed_at: Optional[datetime] = None
    last_job_id: Optional[str] = None

    # バックアップパス（ロールバック用）
    backup_path: Optional[str] = None
    backup_at: Optional[datetime] = None


# ── Job ───────────────────────────────────────────────────────────────────────

class Job(BaseModel):
    """非同期ジョブ管理。jobs/{job_id}.json に永続化。"""

    job_id: str
    dataset_id: str
    job_type: JobType
    status: JobStatus = JobStatus.queued
    step: JobStep = JobStep.accepted
    progress_message: str = ""

    requested_by: str = "system"
    created_at: datetime = Field(default_factory=datetime.utcnow)
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None

    exit_code: Optional[int] = None
    error_code: Optional[str] = None
    user_message: Optional[str] = None
    action_message: Optional[str] = None

    log_path: Optional[str] = None

    # ジョブが開始したプロセス起動を一意に識別する ID
    # cleanup_stale_running で「別プロセス起動による中断」かどうかの判断に使う
    boot_id: Optional[str] = None

    # ingest_fetch_url 用
    fetch_url: Optional[str] = None

    # Phase 2-B.3: 認証済みoperator requestのactor_id（sha256(token)先頭12hex、
    # raw tokenは含まない）とrequest_id。system起因のjobやPhase 2-B.3以前に
    # 作成された既存job JSONではNone（"unknown"への黙示置換はしない、第6節）。
    actor_id: Optional[str] = None
    request_id: Optional[str] = None


# ── DatasetHistory ────────────────────────────────────────────────────────────

class DatasetHistory(BaseModel):
    """操作履歴。history/{dataset_id}.jsonl に追記。"""

    history_id: str
    dataset_id: str
    operation_type: OperationType
    source_file_name: Optional[str] = None
    artifact_path: Optional[str] = None
    executed_at: datetime = Field(default_factory=datetime.utcnow)
    job_id: Optional[str] = None
    result: str = "success"


# ── API レスポンスモデル ───────────────────────────────────────────────────────

class DatasetSummary(BaseModel):
    """一覧画面用の軽量レスポンス。"""

    dataset_id: str
    region: str
    category: str
    layer_type: Optional[str] = None
    source_type: Optional[str] = None
    display_name: str
    hint_text: str
    impact_scope: str
    requires_normalize: bool
    requires_osrm_rebuild: bool
    accepted_input_modes: List[InputMode]
    browser_upload_enabled: bool

    # 状態
    current_file_name: Optional[str]
    current_file_size: Optional[int]
    storage_status: StorageStatus
    normalize_status: NormalizeStatus
    validation_status: ValidationStatus
    deploy_status: DeployStatus
    osrm_rebuild_status: OsrmRebuildStatus
    tile_build_status: TileBuildStatus = TileBuildStatus.not_applicable
    is_deployable: bool
    updated_at: Optional[datetime]
    deployed_at: Optional[datetime]
    last_job_id: Optional[str]

    # ジョブ実行中フラグ
    has_running_job: bool = False

    # ロールバック可能か（バックアップが存在する場合 True）
    has_backup: bool = False

    # このデータセットがそのレイヤータイプ+地域の有効データセットかどうか
    is_active: bool = False


class DatasetDetail(BaseModel):
    """詳細画面用の完全レスポンス。"""

    definition: DatasetDefinition
    state: DatasetState
    last_job: Optional[Job] = None
    history: List[DatasetHistory] = []


class JobAccepted(BaseModel):
    """ジョブ受付レスポンス。"""

    accepted: bool = True
    job_id: str
    message: str = "処理を受け付けました"


class ErrorResponse(BaseModel):
    """統一エラーレスポンス。"""

    accepted: bool = False
    error_code: str
    user_message: str
    action_message: str
