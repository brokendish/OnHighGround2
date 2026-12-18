"""
pipeline_service.py — データ処理パイプラインの実行サービス

各ジョブタイプに対応する非同期処理コルーチンを提供する。
ingest → normalize → validate → deploy → (osrm_rebuild)

全処理は asyncio.create_subprocess_exec を使い、stdout/stderr を
ジョブログファイルへリアルタイム書き出しする。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from app.models.admin_dataset import (
    DatasetDefinition,
    DatasetHistory,
    DatasetState,
    DeployStatus,
    Job,
    JobStatus,
    JobStep,
    JobType,
    NormalizeStatus,
    OperationType,
    OsrmRebuildStatus,
    StorageStatus,
    TileBuildStatus,
    ValidationStatus,
)
from app.services.config_definition_service import get_config_definition_service
from app.services.config_state_service import get_config_state_service
from app.services.dataset_state_service import DatasetStateService
from app.services.flood_routing_contract import (
    FloodRoutingContractError,
    routing_paths_for_canonical,
    verify_routing_for_canonical,
)
from app.services import admin_atomic_publish as aap
from app.services import source_group
from app.services import tide_generation
from app.services.acquisition_history import (
    AcquisitionMethod,
    AcquisitionRecord,
    AcquisitionStatus,
    describe_source_files,
    get_acquisition_store,
)
from app.services.docker_operation_gateway import DockerOperationError, execute_operation
from app.services.job_manager import JobManager

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = _PROJECT_ROOT / "scripts"
_OSRM_REQUIRED_SUFFIXES = (
    ".osrm",
    ".osrm.partition",
    ".osrm.mldgr",
    ".osrm.cells",
    ".osrm.fileIndex",
    ".osrm.ramIndex",
)
# Phase 2-B.3: 対象container名の固定catalogはdocker_operation_gateway.pyへ
# 一元化した（allowlistの単一の真実源）。_MARTIN_CONTAINER_NAMEはログ表示専用。
_MARTIN_CONTAINER_NAME = "evacuation-navi-martin"


# ── 共通ユーティリティ ─────────────────────────────────────────────────────────

async def _run_subprocess(
    args: list[str],
    job: Job,
    jm: JobManager,
    cwd: Optional[Path] = None,
    timeout: Optional[int] = None,
) -> int:
    """サブプロセスを実行し、stdout/stderr をジョブログへ書き出す。戻り値は returncode。

    timeout: 秒数。超過した場合はプロセスを強制終了して returncode=124 を返す。
    """
    jm.log(job, f"$ {' '.join(str(a) for a in args)}")
    try:
        proc = await asyncio.create_subprocess_exec(
            *[str(a) for a in args],
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(cwd or _PROJECT_ROOT),
        )

        async def _reader():
            async for line in proc.stdout:
                jm.log(job, line.decode("utf-8", errors="replace").rstrip())

        try:
            await asyncio.wait_for(
                asyncio.gather(_reader(), proc.wait()),
                timeout=float(timeout) if timeout else None,
            )
        except asyncio.TimeoutError:
            jm.log(job, f"[ERROR] タイムアウト ({timeout}秒) でプロセスを強制終了します")
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            return 124

        return proc.returncode
    except FileNotFoundError as exc:
        jm.log(job, f"ERROR: Command not found: {exc}")
        return 127
    except Exception as exc:
        jm.log(job, f"ERROR: {exc}")
        return 1


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _resolve_project_path(path_str: str) -> Path:
    path = Path(path_str)
    if path.is_absolute():
        return path
    return (_PROJECT_ROOT / path).resolve()


def _find_first_geojson(paths: list[Path]) -> Optional[Path]:
    for base in paths:
        if base.is_file() and base.suffix.lower() == ".geojson":
            return base
        if base.is_dir():
            candidates = sorted(p for p in base.rglob("*.geojson") if p.is_file())
            if candidates:
                return candidates[0]
    return None


def _resolve_walking_boundary_paths() -> list[Path]:
    tokyo_boundary = _find_first_geojson([
        _resolve_project_path("data_runtime/frontend/layers/tokyo/boundary"),
        _resolve_project_path("data_lake/validated/tokyo/boundary"),
        _resolve_project_path("data_lake/normalized/tokyo/boundary"),
    ])
    kanagawa_boundary = _find_first_geojson([
        _resolve_project_path("data_runtime/frontend/layers/kanagawa/boundary"),
        _resolve_project_path("data_lake/validated/kanagawa/boundary"),
        _resolve_project_path("data_lake/normalized/kanagawa/boundary"),
    ])

    missing = []
    if tokyo_boundary is None:
        missing.append("東京都境界")
    if kanagawa_boundary is None:
        missing.append("神奈川県境界")
    if missing:
        joined = " / ".join(missing)
        raise FileNotFoundError(
            f"{joined} の GeoJSON が見つかりません。管理画面で行政区域データ（東京都・神奈川県）を先に取り込み、反映してください。"
        )

    return [tokyo_boundary, kanagawa_boundary]


async def _build_walking_extract(
    source_pbf: Path,
    output_pbf: Path,
    job: Job,
    jm: JobManager,
) -> bool:
    boundary_paths = _resolve_walking_boundary_paths()
    build_script = _SCRIPTS_DIR / "extract" / "build_walking_extract.py"
    if not build_script.exists():
        raise FileNotFoundError(f"walking extract build script not found: {build_script}")

    output_dir = output_pbf.parent
    _ensure_dir(output_dir)

    cmd = [
        "python3",
        "-u",
        str(build_script),
        "--source",
        str(source_pbf),
        "--output-dir",
        str(output_dir),
        "--output-stem",
        output_pbf.stem.replace(".osm", ""),
        "--force",
    ]
    for boundary_path in boundary_paths:
        cmd.extend(["--boundary", str(boundary_path)])

    jm.log(job, f"Building walking extract from {source_pbf}")
    ret = await _run_subprocess(cmd, job, jm, timeout=3600)
    return ret == 0 and output_pbf.exists()


async def _wait_for_osrm_artifacts(
    mode_dir: Path,
    stem: str,
    job: Job,
    jm: JobManager,
    timeout_seconds: int = 7200,
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        if all((mode_dir / f"{stem}{suffix}").exists() for suffix in _OSRM_REQUIRED_SUFFIXES):
            jm.log(job, f"OSRM artifacts ready: {mode_dir / (stem + '.osrm')}")
            return True
        await asyncio.sleep(5)
    jm.log(job, f"Timed out waiting for OSRM artifacts in {mode_dir}")
    return False


def _fail(
    job: Job,
    jm: JobManager,
    error_code: str,
    user_message: str,
    action_message: str,
    exit_code: int = 1,
) -> None:
    jm.log(job, f"FAILED [{error_code}]: {user_message}")
    jm.update(
        job,
        status=JobStatus.failed,
        step=JobStep.failed,
        error_code=error_code,
        user_message=user_message,
        action_message=action_message,
        exit_code=exit_code,
    )


def _job_actor_id(job: Job) -> str:
    """Phase 2-B.3: job.actor_idはauthenticated operator requestから伝播した
    値（sha256(token)先頭12hex）。system起因・Phase 2-B.3以前のjobではNoneの
    ため"system"を明示fallbackとする（"unknown"への黙示置換はしない）。"""
    return job.actor_id or "system"


def _job_request_id(job: Job) -> str:
    return job.request_id or job.job_id


async def _run_docker_operation(
    operation_id: str, job: Job, jm: JobManager,
) -> int:
    """docker_operation_gateway.execute_operation()を呼び出し、既存の
    `_run_subprocess`と互換な戻り値（returncode相当のint）を返す。

    DockerOperationErrorはこの関数からは送出しない（呼出元の`_fail()`呼出し
    パターンをそのまま使えるよう、固定returncode相当の値へ変換する）。
    ただし`AUDIT_SINK_FAILURE_POST_EXEC`（Docker操作は完了したが完了監査の
    記録に失敗した場合）は、Docker操作自体の成否を偽装しないよう
    returncode=1を返しつつ専用のWARNログを残す（7.2節）。
    """
    try:
        result = await execute_operation(
            operation_id,
            actor_id=_job_actor_id(job),
            request_id=_job_request_id(job),
            log_line=lambda msg: jm.log(job, msg),
        )
        return result.returncode
    except DockerOperationError as exc:
        # Phase 2-B.3限定修正（CODEX P2B3-CX-002対応）: job logへは
        # exc.error_code（固定code集合、operator_audit_log.pyと同じ語彙）
        # のみを書く。DockerOperationErrorのmessage（例外textそのもの）は
        # 一切参照しない（将来gateway側の実装が変わってもここで生text化
        # しない設計とする）。
        if exc.error_code == "AUDIT_SINK_FAILURE_POST_EXEC":
            jm.log(
                job,
                f"WARN: {operation_id} はDocker側で完了した可能性がありますが、"
                "完了監査ログの記録に失敗したため成功として扱いません。",
            )
        else:
            jm.log(job, f"ERROR: {operation_id} 実行エラー error_code={exc.error_code}")
        return 1


def _append_history(
    ss: DatasetStateService,
    dataset_id: str,
    operation_type: OperationType,
    job: Job,
    result: str = "success",
    source_file_name: Optional[str] = None,
    artifact_path: Optional[str] = None,
) -> None:
    h = DatasetHistory(
        history_id=str(uuid.uuid4()),
        dataset_id=dataset_id,
        operation_type=operation_type,
        source_file_name=source_file_name,
        artifact_path=artifact_path,
        job_id=job.job_id,
        result=result,
    )
    ss.append_history(h)


# ── 取得原本セット guard / acquisition history ────────────────────────────────

def _source_set_guard(job: Job, jm: JobManager, defn: DatasetDefinition, path: Path,
                      display_name: Optional[str] = None) -> bool:
    """source_group_mode に対し原本構成が不足・不正なら job を失敗させ False（pipeline 側 hard guard）。
    UI / API と同じ判定（source_group.evaluate_stored_file）を使い、canonical には一切触れない。"""
    try:
        ev = source_group.evaluate_stored_file(defn, path, display_name)
    except Exception as exc:  # noqa: BLE001 — 判定不能は fail-closed
        jm.log(job, f"ERROR: 原本構成を判定できません: {exc}")
        _fail(job, jm, source_group.SOURCE_SET_UNEXPECTED,
              "取得原本の構成を判定できないため取り込みを中止しました。既存の canonical は変更していません。",
              "投入ファイルを確認してください。")
        return False
    for w in ev.warnings:
        jm.log(job, f"WARN: {w}")
    if ev.ok:
        if ev.enforced:
            jm.log(job, f"原本構成 OK（{ev.source_group_mode}）: {', '.join(ev.selected_files)}")
        return True
    for r in ev.blocking_reasons:
        jm.log(job, f"ERROR: {r}")
    _fail(job, jm, ev.error_code or source_group.SOURCE_SET_INCOMPLETE,
          "取得原本の構成が不足または不正なため取り込みを中止しました。既存の canonical は変更していません。",
          "必要な原本を全て揃えて 1 回の処理で投入してください（個別投入は canonical を置き換えるため禁止）。")
    return False


def _record_acquisition(job: Job, defn: DatasetDefinition, raw_path: Path,
                        acquisition: Optional[dict]) -> Optional[str]:
    """raw 保存直後に取得事実を記録する（原本名・サイズ・sha256、bundle 内原本まで）。
    記録失敗は取込を止めない（provenance が欠けたことは Data Operations Console に INCOMPLETE で出る）。"""
    acq = dict(acquisition or {})
    try:
        original = [n for n in acq.get("original_files") or [] if n]
        if defn.source_file_patterns and source_group.matches_any_pattern(defn, raw_path.name):
            member_filter = None  # raw 自体が原本
        elif len(original) > 1:
            names = set(original)
            member_filter = lambda n: n in names  # noqa: E731 — 管理画面が梱包した bundle
        elif defn.source_file_patterns:
            member_filter = lambda n: source_group.matches_any_pattern(defn, n)  # noqa: E731
        else:
            member_filter = None
        from app.services.provenance_validity import with_region_members
        member_filter = with_region_members(defn, raw_path.name, member_filter)
        files, bundle = describe_source_files(raw_path, member_filter=member_filter)
        rec = AcquisitionRecord(
            dataset_id=defn.dataset_id,
            acquisition_method=AcquisitionMethod(acq.get("method", AcquisitionMethod.upload.value)),
            source_url=acq.get("source_url"),
            final_url=acq.get("final_url"),
            source_files=files,
            bundle=bundle,
            ingest_job_id=job.job_id,
            raw_path=str(raw_path),
            actor_id=getattr(job, "actor_id", None),
            status=AcquisitionStatus.received,
        )
        store = get_acquisition_store()
        from app.services import provenance_validity
        provenance_validity.apply(defn, rec, store.all_active())
        if rec.validity.value != "valid":
            logger.warning("acquisition recorded with validity=%s: %s (%s)",
                           rec.validity.value, defn.dataset_id, rec.validity_reason)
        store.add(rec)
        return rec.acquisition_id
    except Exception as exc:  # noqa: BLE001
        logger.warning("acquisition record failed: %s: %s", defn.dataset_id, exc)
        return None


def _export_build_provenance(job: Job, defn: DatasetDefinition, state: DatasetState, jm: JobManager) -> None:
    """build node（この node に採用中の取得履歴がある）だけ、publish 直前に runtime provenance record を
    書き直す（tile 生成後なので tile sha256 も含む）。runtime node では build node から転送された record を
    上書きしない。失敗しても publish は止めない（Data Ops で LEGACY / MISMATCH と表示される）。"""
    try:
        if get_acquisition_store().active(defn.dataset_id) is None:
            jm.log(job, "runtime provenance: この node に採用中の取得履歴が無いため record を生成しない（転送済み record を使用）")
            return
        from app.services import build_provenance
        path = build_provenance.export(defn, state)
        jm.log(job, f"runtime provenance record を更新: {path}")
    except Exception as exc:  # noqa: BLE001
        jm.log(job, f"WARN: runtime provenance record を生成できません: {exc}")


def _finalize_acquisition(job: Job, defn: DatasetDefinition, acquisition_id: Optional[str]) -> None:
    """canonical 生成まで成功した取得だけを active にする（失敗した取得は active にしない）。"""
    if not acquisition_id:
        return
    try:
        if job.status == JobStatus.failed:
            get_acquisition_store().update(defn.dataset_id, acquisition_id, status=AcquisitionStatus.failed,
                                           note=f"job failed: {job.error_code}")
        else:
            get_acquisition_store().update(defn.dataset_id, acquisition_id, status=AcquisitionStatus.processed,
                                           activate=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("acquisition finalize failed: %s: %s", defn.dataset_id, exc)


# ── ingest_upload ─────────────────────────────────────────────────────────────

# raw 原本の file mode 契約（RAW-ARTIFACT-PERMISSION、2026-10-12）。raw は公開 open data（国土数値情報・
# 国土地理院等）で秘密情報を含まない。upload の一時 file（NamedTemporaryFile = 0600）を shutil.copy2 すると
# mode がそのまま引き継がれ、作成時の process umask でも変わるため、保存直後に明示的に揃える。
# 2026-04 の operator は root 実行だったため VPS に root:root 0600 の raw が残り、operator（uid 10002）から
# 読めなかった（取得履歴・出典を検証できない）。所有者は書き込んだ process のまま（chown はしない）。
RAW_FILE_MODE = 0o644


def _apply_raw_file_mode(job: Job, jm: JobManager, path: Path) -> None:
    """保存した raw の mode を RAW_FILE_MODE にする（内容は変えない）。できなければ job log に残す。"""
    try:
        os.chmod(path, RAW_FILE_MODE)
    except OSError as exc:
        logger.warning("raw file mode を %o にできない: %s: %s", RAW_FILE_MODE, path, exc)
        jm.log(job, f"WARNING: raw file mode を {RAW_FILE_MODE:o} にできません: {path}: {exc}")


async def run_ingest_upload(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
    tmp_path: Path,
    acquisition: Optional[dict] = None,
) -> None:
    """
    アップロード済みファイルをraw格納場所に保存する。
    normalize/validate が必要な場合は続けて実行する。

    acquisition: 取得事実（method / original_files / source_url）。raw 保存後に acquisition
    history へ記録する。原本セットが不足・不正なら raw 保存前に拒否する（state・canonical 不変）。
    """
    jm.update(job, status=JobStatus.running, step=JobStep.upload_store,
               progress_message="元データを保管中...")
    jm.log(job, f"=== ingest_upload start: {defn.dataset_id} ===")

    if not _source_set_guard(job, jm, defn, tmp_path):
        Path(tmp_path).unlink(missing_ok=True)
        return

    try:
        dest_dir = (_PROJECT_ROOT / defn.raw_storage_path).resolve()
        _ensure_dir(dest_dir)

        # 既存ファイルは上書き
        file_name = tmp_path.name
        dest_path = dest_dir / file_name
        shutil.copy2(tmp_path, dest_path)
        _apply_raw_file_mode(job, jm, dest_path)
        jm.log(job, f"Stored: {dest_path} ({dest_path.stat().st_size} bytes)")

        state.storage_status = StorageStatus.stored
        state.current_file_name = file_name
        state.current_file_size = dest_path.stat().st_size
        state.current_raw_path = str(dest_path)
        state.updated_at = datetime.utcnow()
        state.last_job_id = job.job_id

        # normalize/validate が不要なら即 deployable チェックへ
        if not defn.requires_normalize:
            state.normalize_status = NormalizeStatus.not_required
        if not defn.requires_validation:
            state.validation_status = ValidationStatus.not_required
        ss.save(state)

        _append_history(ss, defn.dataset_id, OperationType.ingest, job,
                        source_file_name=file_name, artifact_path=str(dest_path))

    except Exception as exc:
        _fail(job, jm, "RAW_STORE_FAILED",
              "元データの保管に失敗しました。",
              "ディスク容量または権限を確認してください。")
        return

    acquisition_id = _record_acquisition(job, defn, dest_path, acquisition or {"method": "upload"})

    # 後続パイプライン実行
    await _run_post_ingest_pipeline(job, defn, state, jm, ss)
    _finalize_acquisition(job, defn, acquisition_id)


# ── ingest_fetch_url / ingest_fetch_official ──────────────────────────────────

async def run_ingest_fetch_url(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
    fetch_url: str,
) -> None:
    jm.update(job, status=JobStatus.running, step=JobStep.download,
               progress_message="URLからデータを取得中...")
    jm.log(job, f"=== ingest_fetch_url start: {defn.dataset_id} ===")
    jm.log(job, f"URL: {fetch_url}")

    dest_dir = (_PROJECT_ROOT / defn.raw_storage_path).resolve()
    _ensure_dir(dest_dir)

    # URL からファイル名を推測
    from urllib.parse import urlparse
    parsed = urlparse(fetch_url)
    file_name = Path(parsed.path).name or f"{defn.dataset_id}_downloaded"
    dest_path = dest_dir / file_name

    ret = await _run_subprocess(
        ["curl", "-L", "--fail", "--max-time", "300", "-o", str(dest_path), fetch_url],
        job, jm,
    )

    if ret != 0:
        _fail(job, jm, "DOWNLOAD_FAILED",
              "データの取得に失敗しました。URLを確認してください。",
              "URLが正しいか、またサーバが応答しているか確認してください。",
              exit_code=ret)
        return

    await _store_downloaded(job, defn, state, jm, ss, dest_path,
                            acquisition={"method": "url", "source_url": fetch_url})


async def run_ingest_fetch_official(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    jm.update(job, status=JobStatus.running, step=JobStep.download,
               progress_message="公式サイトからデータを取得中...")
    jm.log(job, f"=== ingest_fetch_official start: {defn.dataset_id} ===")

    # バッチダウンロードスクリプトが指定されている場合はそちらを実行する
    if defn.downloader_name:
        script_path = _SCRIPTS_DIR / "download" / f"{defn.downloader_name}.py"
        if not script_path.exists():
            _fail(job, jm, "DOWNLOAD_FAILED",
                  "ダウンロードスクリプトが見つかりませんでした。",
                  f"scripts/download/{defn.downloader_name}.py が存在するか確認してください。")
            return

        raw_dir = (_PROJECT_ROOT / defn.raw_storage_path).resolve()
        _ensure_dir(raw_dir)

        cmd = ["python3", "-u", str(script_path), "--raw-dir", str(raw_dir)]
        extra = defn.extra_attrs or {}
        for key, val in extra.items():
            cmd.extend([f"--{key}", str(val)])

        jm.log(job, f"Batch downloader: {defn.downloader_name}")
        ret = await _run_subprocess(cmd, job, jm, timeout=1800)

        if ret != 0:
            _fail(job, jm, "DOWNLOAD_FAILED",
                  "一括ダウンロードに失敗しました。",
                  "ネットワーク接続またはログを確認してください。",
                  exit_code=ret)
            return

        # raw_dir 全体を参照先として扱う
        file_count = sum(1 for _ in raw_dir.glob("*.txt"))
        jm.log(job, f"Download complete: {file_count} files in {raw_dir}")
        logger.info("tide dataset download start dataset_id=%s raw_dir=%s", defn.dataset_id, raw_dir)

        state.storage_status = StorageStatus.stored
        state.current_file_name = raw_dir.name
        state.current_file_size = sum(p.stat().st_size for p in raw_dir.glob("*.txt"))
        state.current_raw_path = str(raw_dir)
        state.updated_at = datetime.utcnow()
        state.last_job_id = job.job_id

        if not defn.requires_normalize:
            state.normalize_status = NormalizeStatus.not_required
        if not defn.requires_validation:
            state.validation_status = ValidationStatus.not_required
        ss.save(state)

        _append_history(ss, defn.dataset_id, OperationType.ingest, job,
                        source_file_name=raw_dir.name, artifact_path=str(raw_dir))

        acquisition_id = None
        try:
            rec = AcquisitionRecord(
                dataset_id=defn.dataset_id, acquisition_method=AcquisitionMethod.api,
                source_url=defn.official_source_url, ingest_job_id=job.job_id, raw_path=str(raw_dir),
                actor_id=getattr(job, "actor_id", None),
                notes=[f"batch downloader: {defn.downloader_name}（{file_count} files、個別原本は raw_dir 参照）"],
            )
            acquisition_id = get_acquisition_store().add(rec).acquisition_id
        except Exception as exc:  # noqa: BLE001
            logger.warning("acquisition record failed: %s: %s", defn.dataset_id, exc)

        await _run_post_ingest_pipeline(job, defn, state, jm, ss)
        _finalize_acquisition(job, defn, acquisition_id)
        return

    # 通常の単一 URL ダウンロード
    if not defn.official_source_url:
        _fail(job, jm, "DOWNLOAD_FAILED",
              "このデータセットには公式取得URLが設定されていません。",
              "URL指定取得またはアップロードを使用してください。")
        return

    jm.log(job, f"Official URL: {defn.official_source_url}")

    dest_dir = (_PROJECT_ROOT / defn.raw_storage_path).resolve()
    _ensure_dir(dest_dir)

    from urllib.parse import urlparse
    parsed = urlparse(defn.official_source_url)
    file_name = Path(parsed.path).name or f"{defn.dataset_id}_official"
    dest_path = dest_dir / file_name

    ret = await _run_subprocess(
        ["curl", "-L", "--fail", "--max-time", "600", "-o", str(dest_path), defn.official_source_url],
        job, jm,
    )

    if ret != 0:
        _fail(job, jm, "DOWNLOAD_FAILED",
              "公式サイトからのデータ取得に失敗しました。",
              "公式サイトが応答しているか確認し、時間をおいて再試行してください。",
              exit_code=ret)
        return

    await _store_downloaded(job, defn, state, jm, ss, dest_path,
                            acquisition={"method": "url", "source_url": defn.official_source_url})


async def _store_downloaded(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
    dest_path: Path,
    acquisition: Optional[dict] = None,
) -> None:
    jm.update(job, step=JobStep.upload_store, progress_message="元データを保管中...")

    # URL 取得は raw dir へ直接ダウンロード済み。原本構成が不足・不正なら state を更新せず中止する
    # （ダウンロード済み file は削除しない・current_raw_path / canonical は変更しない）。
    if not _source_set_guard(job, jm, defn, dest_path):
        return

    if dest_path.exists():
        _apply_raw_file_mode(job, jm, dest_path)
    file_size = dest_path.stat().st_size if dest_path.exists() else 0
    jm.log(job, f"Stored: {dest_path} ({file_size} bytes)")

    state.storage_status = StorageStatus.stored
    state.current_file_name = dest_path.name
    state.current_file_size = file_size
    state.current_raw_path = str(dest_path)
    state.updated_at = datetime.utcnow()
    state.last_job_id = job.job_id

    if not defn.requires_normalize:
        state.normalize_status = NormalizeStatus.not_required
    if not defn.requires_validation:
        state.validation_status = ValidationStatus.not_required
    ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.ingest, job,
                    source_file_name=dest_path.name, artifact_path=str(dest_path))

    acquisition_id = _record_acquisition(job, defn, dest_path, acquisition)

    await _run_post_ingest_pipeline(job, defn, state, jm, ss)
    _finalize_acquisition(job, defn, acquisition_id)


# ── normalize / validate パイプライン ─────────────────────────────────────────

async def _run_post_ingest_pipeline(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    """ingest後に normalize → validate（flood は → derive routing → validate routing）を順次実行する。"""

    # 原本構成の最終 guard（normalize で canonical を置き換える前）。current_raw_path が部分投入の
    # 原本なら canonical を再生成しない。
    if defn.source_group_mode is not None and state.current_raw_path and Path(state.current_raw_path).is_file():
        if not _source_set_guard(job, jm, defn, Path(state.current_raw_path)):
            return

    if defn.requires_normalize and defn.transformer_name:
        ok = await _do_normalize(job, defn, state, jm, ss)
        if not ok:
            return

    if defn.requires_validation and defn.validator_name:
        ok = await _do_validate(job, defn, state, jm, ss)
        if not ok:
            return

    # flood: canonical / routing artifact 分離（docs/architecture/flood_canonical_routing_split.md）。
    # routing の生成・検証に失敗した場合は deployable にしない（publish 禁止）。
    if defn.layer_type == "flood":
        ok = await _do_derive_flood_routing(job, defn, state, jm, ss)
        if not ok:
            return
        ok = await _do_validate_flood_routing(job, defn, state, jm, ss)
        if not ok:
            return

    # 完了
    # ingest が成功した場合、以前の deploy が中断して "deploying" のまま
    # 残っていても deployable に戻す（stale state のリセット）
    if state.deploy_status == DeployStatus.deploying:
        state.deploy_status = DeployStatus.not_deployed
        jm.log(job, "deploy_status was stuck at 'deploying', reset to 'not_deployed'")

    ss.update_deployable(state, defn)
    state.last_job_id = job.job_id
    ss.save(state)

    # auto_deploy が有効な場合、validate 成功後にそのまま deploy まで実行する
    if defn.auto_deploy and state.is_deployable:
        jm.log(job, "=== auto_deploy: normalize/validate 完了、自動デプロイを開始 ===")
        await run_deploy(job, defn, state, jm, ss)
        return

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="取り込みが完了しました。反映ボタンから実行環境への反映が可能です。",
               exit_code=0)
    jm.log(job, "=== pipeline completed successfully ===")


async def _do_normalize(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> bool:
    jm.update(job, step=JobStep.normalize, progress_message="データを整形中...")
    jm.log(job, f"--- normalize: {defn.transformer_name} ---")

    state.normalize_status = NormalizeStatus.running
    ss.save(state)

    script_path = _SCRIPTS_DIR / "normalize" / f"{defn.transformer_name}.py"
    if not script_path.exists():
        _fail(job, jm, "NORMALIZE_FAILED",
              "整形スクリプトが見つかりませんでした。",
              f"scripts/normalize/{defn.transformer_name}.py が存在するか確認してください。")
        state.normalize_status = NormalizeStatus.failed
        ss.save(state)
        return False

    input_path = state.current_raw_path or str((_PROJECT_ROOT / defn.raw_storage_path).resolve())
    output_dir = (_PROJECT_ROOT / defn.normalized_storage_path).resolve() if defn.normalized_storage_path else None
    if output_dir:
        _ensure_dir(output_dir)

    # normalized_output_dir=True の場合はディレクトリを出力先として渡す
    if defn.normalized_output_dir:
        if not output_dir:
            output_dir = (_PROJECT_ROOT / defn.raw_storage_path).resolve() / "normalized"
            _ensure_dir(output_dir)
        output_path = output_dir
        cmd = ["python3", "-u", str(script_path),
               "--input", input_path,
               "--output-dir", str(output_path)]
    else:
        if output_dir:
            output_path = output_dir / f"{defn.dataset_id.lower()}.geojson"
        else:
            output_path = (_PROJECT_ROOT / defn.raw_storage_path).resolve() / f"{defn.dataset_id.lower()}_normalized.geojson"
        cmd = ["python3", "-u", str(script_path), "--input", input_path, "--output", str(output_path)]

    if defn.transformer_name in {
        "normalize_shelter", "normalize_tsunami",
        "normalize_storm_surge", "normalize_river_flood", "normalize_inland_flood",
    }:
        cmd.extend(["--dataset-id", defn.dataset_id])
    if defn.transformer_name == "normalize_lowland_poor_drainage":
        cmd.extend(["--region", defn.region])
    if defn.transformer_name == "normalize_boundary":
        # provenance metadata は dataset definition から渡す（normalizer に地域固定値を持たせない）
        if not defn.expected_source_region_code:
            _fail(job, jm, "NORMALIZE_FAILED",
                  "境界データの地域コードが定義されていません。",
                  "dataset definition に expected_source_region_code を設定してください。")
            state.normalize_status = NormalizeStatus.failed
            ss.save(state)
            return False
        cmd.extend(["--dataset-id", defn.dataset_id, "--region-code", defn.expected_source_region_code])
    # 避難場所データは layer_type に応じた designation を付与する
    if defn.transformer_name == "normalize_shelter":
        _DESIGNATION_MAP = {
            "evacuation_shelter": "指定避難所",
            "emergency_shelter":  "指定緊急避難場所",
            "shelter":            "指定緊急避難場所",
        }
        designation = _DESIGNATION_MAP.get(defn.layer_type or "")
        if designation:
            cmd.extend(["--designation", designation])
    # 大規模データセット（洪水など）は処理に時間がかかるため 30 分のタイムアウトを設ける
    ret = await _run_subprocess(cmd, job, jm, timeout=1800)

    if ret != 0:
        _fail(job, jm, "NORMALIZE_FAILED",
              "データの整形処理に失敗しました。",
              "入力ファイルの形式が正しいか確認してください。詳細はログを参照してください。",
              exit_code=ret)
        state.normalize_status = NormalizeStatus.failed
        ss.save(state)
        _append_history(ss, defn.dataset_id, OperationType.normalize, job, result="failed")
        return False

    state.normalize_status = NormalizeStatus.success
    state.current_normalized_path = str(output_path)
    state.last_successful_normalized_path = str(output_path)
    ss.save(state)
    _append_history(ss, defn.dataset_id, OperationType.normalize, job,
                    artifact_path=str(output_path))
    jm.log(job, f"normalize success: {output_path}")
    logger.info("tide dataset normalize completed dataset_id=%s output=%s", defn.dataset_id, output_path)
    return True


async def _do_validate(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> bool:
    jm.update(job, step=JobStep.validate, progress_message="データの内容を確認中...")
    jm.log(job, f"--- validate: {defn.validator_name} ---")

    state.validation_status = ValidationStatus.running
    ss.save(state)

    script_path = _SCRIPTS_DIR / "validate" / f"{defn.validator_name}.py"
    if not script_path.exists():
        _fail(job, jm, "VALIDATION_FAILED",
              "確認スクリプトが見つかりませんでした。",
              f"scripts/validate/{defn.validator_name}.py が存在するか確認してください。")
        state.validation_status = ValidationStatus.failed
        ss.save(state)
        return False

    # normalize後があればそちらを使用
    input_path = state.current_normalized_path or state.current_raw_path or \
        str((_PROJECT_ROOT / defn.raw_storage_path).resolve())
    output_dir = (_PROJECT_ROOT / defn.validated_storage_path).resolve() if defn.validated_storage_path else None

    # normalized_output_dir=True の場合は入力がディレクトリなので dir モードで validate する
    if defn.normalized_output_dir and Path(input_path).is_dir():
        if not output_dir:
            output_dir = Path(input_path).parent / "validated"
        _ensure_dir(output_dir)
        cmd = ["python3", "-u", str(script_path),
               "--input-dir", input_path,
               "--output-dir", str(output_dir)]
        output_path = output_dir
    else:
        if output_dir:
            _ensure_dir(output_dir)
            output_path = output_dir / f"{defn.dataset_id.lower()}.geojson"
        else:
            output_path = Path(input_path)
        cmd = ["python3", str(script_path), "--input", input_path, "--output", str(output_path)]
        if defn.layer_type in {"tsunami", "storm_surge", "flood", "inland_flood"}:
            cmd.extend(["--allowed-geometry-types", "Polygon,MultiPolygon", "--require-bbox"])
        if defn.validator_name == "validate_lowland_poor_drainage":
            cmd.extend(["--region", defn.region])

    ret = await _run_subprocess(cmd, job, jm, timeout=600)

    if ret != 0:
        _fail(job, jm, "VALIDATION_FAILED",
              "データの内容確認に失敗しました。データが正しい形式か確認してください。",
              "データの形式やジオメトリに問題がある可能性があります。ログを確認してください。",
              exit_code=ret)
        state.validation_status = ValidationStatus.failed
        ss.save(state)
        _append_history(ss, defn.dataset_id, OperationType.validate, job, result="failed")
        return False

    state.validation_status = ValidationStatus.passed
    state.current_validated_path = str(output_path)
    ss.save(state)
    _append_history(ss, defn.dataset_id, OperationType.validate, job,
                    artifact_path=str(output_path))
    jm.log(job, f"validate success: {output_path}")
    return True


# ── flood routing artifact（derive / validate） ───────────────────────────────

def _flood_canonical_path(defn: DatasetDefinition, state: DatasetState) -> Optional[Path]:
    """flood の canonical（validated GeoJSON 単一 file）を返す。無ければ None。"""
    candidates = []
    if state.current_validated_path:
        candidates.append(Path(state.current_validated_path))
    if defn.validated_storage_path:
        candidates.append((_PROJECT_ROOT / defn.validated_storage_path).resolve()
                          / f"{defn.dataset_id.lower()}.geojson")
    for c in candidates:
        if c.is_file():
            return c
    return None


def _block_flood_publish(state: DatasetState, ss: DatasetStateService) -> None:
    state.is_deployable = False
    if state.deploy_status == DeployStatus.deployable:
        state.deploy_status = DeployStatus.not_deployed
    ss.save(state)


async def _do_derive_flood_routing(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> bool:
    jm.update(job, step=JobStep.derive_routing, progress_message="経路判定用データを生成中...")
    jm.log(job, "--- derive: build_flood_routing_artifact ---")

    canonical = _flood_canonical_path(defn, state)
    script_path = _SCRIPTS_DIR / "derive" / "build_flood_routing_artifact.py"
    try:
        if canonical is None:
            raise FloodRoutingContractError("validated canonical flood GeoJSON が見つかりません")
        routing_path, _meta_path = routing_paths_for_canonical(canonical)
    except FloodRoutingContractError as exc:
        jm.log(job, f"routing derive 不可: {exc}")
        _fail(job, jm, "ROUTING_DERIVE_FAILED",
              "経路判定用データを生成できませんでした。",
              "検証済みデータの配置を確認してください。詳細はログを参照してください。")
        _block_flood_publish(state, ss)
        return False
    if not script_path.exists():
        _fail(job, jm, "ROUTING_DERIVE_FAILED",
              "経路判定用データの生成スクリプトが見つかりませんでした。",
              "scripts/derive/build_flood_routing_artifact.py が存在するか確認してください。")
        _block_flood_publish(state, ss)
        return False

    _ensure_dir(routing_path.parent)
    cmd = ["python3", "-u", str(script_path),
           "--input", str(canonical),
           "--output", str(routing_path),
           "--dataset-id", defn.dataset_id]
    ret = await _run_subprocess(cmd, job, jm, timeout=3600)
    if ret != 0:
        _fail(job, jm, "ROUTING_DERIVE_FAILED",
              "経路判定用データの生成に失敗しました。",
              "既存の判定用データは変更されていません。詳細はログを参照してください。",
              exit_code=ret)
        _block_flood_publish(state, ss)
        return False
    jm.log(job, f"routing derive success: {routing_path}")
    return True


async def _do_validate_flood_routing(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> bool:
    jm.update(job, step=JobStep.validate_routing, progress_message="経路判定用データを確認中...")
    jm.log(job, "--- validate: validate_flood_routing_artifact ---")

    canonical = _flood_canonical_path(defn, state)
    script_path = _SCRIPTS_DIR / "validate" / "validate_flood_routing_artifact.py"
    if canonical is None or not script_path.exists():
        _fail(job, jm, "ROUTING_VALIDATION_FAILED",
              "経路判定用データを確認できませんでした。",
              "検証済みデータと確認スクリプトの配置を確認してください。")
        _block_flood_publish(state, ss)
        return False
    cmd = ["python3", "-u", str(script_path),
           "--canonical", str(canonical),
           "--dataset-id", defn.dataset_id]
    ret = await _run_subprocess(cmd, job, jm, timeout=3600)
    if ret != 0:
        _fail(job, jm, "ROUTING_VALIDATION_FAILED",
              "経路判定用データの確認に失敗しました。反映できません。",
              "判定用データが検証済みデータと一致していない可能性があります。詳細はログを参照してください。",
              exit_code=ret)
        _block_flood_publish(state, ss)
        return False
    jm.log(job, "routing validation success")
    return True


# ── generate（source_type="generated" 専用） ──────────────────────────────────

async def run_generate(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    """
    生成データセット（source_type="generated"）のパイプライン。
    scripts/derive/{transformer_name}.py を実行してファイルを生成し、
    requires_validation が True の場合は続けて validate を実行する。
    """
    jm.update(job, status=JobStatus.running, step=JobStep.normalize,
               progress_message="データを生成中...")
    jm.log(job, f"=== generate start: {defn.dataset_id} ===")

    if not defn.transformer_name:
        _fail(job, jm, "GENERATE_FAILED",
              "生成スクリプトが指定されていません。",
              "dataset_definitions.json の transformer_name を確認してください。")
        return

    script_path = _SCRIPTS_DIR / "derive" / f"{defn.transformer_name}.py"
    if not script_path.exists():
        _fail(job, jm, "GENERATE_FAILED",
              "生成スクリプトが見つかりませんでした。",
              f"scripts/derive/{defn.transformer_name}.py が存在するか確認してください。")
        return

    # 出力先: validated_storage_path / "{transformer_name から generate_ を除いた名前}.geojson"
    out_dir_str = defn.validated_storage_path or defn.raw_storage_path
    out_dir = (_PROJECT_ROOT / out_dir_str).resolve()
    _ensure_dir(out_dir)
    stem = defn.transformer_name.replace("generate_", "", 1)
    out_file = out_dir / f"{stem}.geojson"

    cmd = ["python3", "-u", str(script_path), "--output", str(out_file)]
    ret = await _run_subprocess(cmd, job, jm, timeout=3600)

    if ret != 0:
        _fail(job, jm, "GENERATE_FAILED",
              "データの生成処理に失敗しました。",
              "DEMデータが存在するか確認してください。詳細はログを参照してください。",
              exit_code=ret)
        return

    if not out_file.exists():
        _fail(job, jm, "GENERATE_FAILED",
              "生成ファイルが見つかりませんでした。",
              "スクリプトの出力先を確認してください。")
        return

    state.storage_status = StorageStatus.stored
    state.normalize_status = NormalizeStatus.not_required
    state.current_raw_path = str(out_file)
    state.current_normalized_path = str(out_file)
    state.current_file_name = out_file.name
    state.current_file_size = out_file.stat().st_size
    state.updated_at = datetime.utcnow()
    state.last_job_id = job.job_id
    ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.generate, job,
                    artifact_path=str(out_file))

    # validate: 生成スクリプトは出力ファイルを書かないため current_validated_path = out_file として扱う
    if defn.requires_validation and defn.validator_name:
        jm.update(job, step=JobStep.validate, progress_message="データの内容を確認中...")
        jm.log(job, f"--- validate: {defn.validator_name} ---")

        state.validation_status = ValidationStatus.running
        ss.save(state)

        val_script = _SCRIPTS_DIR / "validate" / f"{defn.validator_name}.py"
        if not val_script.exists():
            _fail(job, jm, "VALIDATION_FAILED",
                  "確認スクリプトが見つかりませんでした。",
                  f"scripts/validate/{defn.validator_name}.py が存在するか確認してください。")
            state.validation_status = ValidationStatus.failed
            ss.save(state)
            return

        val_ret = await _run_subprocess(
            ["python3", str(val_script), "--input", str(out_file)],
            job, jm, timeout=600,
        )

        if val_ret != 0:
            _fail(job, jm, "VALIDATION_FAILED",
                  "データの内容確認に失敗しました。",
                  "生成されたデータに問題がある可能性があります。ログを確認してください。",
                  exit_code=val_ret)
            state.validation_status = ValidationStatus.failed
            ss.save(state)
            _append_history(ss, defn.dataset_id, OperationType.validate, job, result="failed")
            return

        state.validation_status = ValidationStatus.passed
        state.current_validated_path = str(out_file)
        ss.save(state)
        _append_history(ss, defn.dataset_id, OperationType.validate, job,
                        artifact_path=str(out_file))
        jm.log(job, f"validate success: {out_file}")

    # 完了
    if state.deploy_status == DeployStatus.deploying:
        state.deploy_status = DeployStatus.not_deployed
        jm.log(job, "deploy_status was stuck at 'deploying', reset to 'not_deployed'")

    ss.update_deployable(state, defn)
    state.last_job_id = job.job_id
    ss.save(state)

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="生成が完了しました。反映ボタンから実行環境への反映が可能です。",
               exit_code=0)
    jm.log(job, "=== generate completed successfully ===")


# ── deploy ────────────────────────────────────────────────────────────────────

async def run_deploy(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
    flood_routing_migration_ref: Optional[str] = None,
) -> None:
    """管理画面の「反映」。

    ATOMIC_PUBLISH_LAYER_TYPES（flood / storm_surge / pseudo_inland_flood）は正式 atomic publish
    （deploy_to_runtime_atomic.sh）を通し、activation 成功まで deployed にしない。
    flood_routing_migration_ref は初回 flood routing migration の OWNER 承認参照（API で検証済み）。
    それ以外の dataset は従来どおりの経路（OSM / tide / shelter 等の挙動は変更しない）。
    """
    jm.update(job, status=JobStatus.running, step=JobStep.backup,
               progress_message="現在のデータをバックアップ中...")
    jm.log(job, f"=== deploy start: {defn.dataset_id} ===")

    if tide_generation.blocks_flat_publish(defn, _PROJECT_ROOT):
        # 潮位表: 年度別 dataset が同じ directory を共有する。directory ごと置き換えると他年度が消えるため、
        # registry の deploy_mode / auto_deploy の値に関係なくここで止める（runtime には触れない）。
        state.deploy_status = DeployStatus.failed
        ss.save(state)
        _fail(job, jm, tide_generation.BLOCK_CODE,
              tide_generation.BLOCK_USER_MESSAGE, tide_generation.BLOCK_ACTION_MESSAGE)
        return

    if defn.layer_type in aap.ATOMIC_PUBLISH_UNSUPPORTED_LAYER_TYPES:
        # tsunami: atomic publish 未統合。flat copy だけで「反映完了」にしない（current に入らないため）。
        state.deploy_status = DeployStatus.failed
        ss.save(state)
        _fail(job, jm, "ATOMIC_PUBLISH_UNSUPPORTED",
              "このデータ種別は管理画面から実行環境へ反映できません（正式公開経路へ未統合）。",
              "津波データの公開方式（どの版を判定に使うか）の決定後に対応します。管理者に連絡してください。")
        return

    if flood_routing_migration_ref is not None and defn.layer_type not in aap.ATOMIC_PUBLISH_LAYER_TYPES:
        state.deploy_status = DeployStatus.failed
        ss.save(state)
        _fail(job, jm, "FLOOD_ROUTING_MIGRATION_NOT_APPLICABLE",
              "このデータセットでは洪水 routing 移行を指定できません。",
              "通常の反映を実行してください。")
        return

    runtime_dir = (_PROJECT_ROOT / defn.runtime_path).resolve()

    # OSM は raw を優先し、最新取得データから runtime 用成果物を作る。
    if defn.category == "osm":
        src_path_str = (
            state.current_raw_path
            or state.current_runtime_path
            or state.current_validated_path
        )
    else:
        # コピー元決定: validated > normalized > raw
        src_path_str = (
            state.current_validated_path
            or state.current_normalized_path
            or state.current_raw_path
        )
    if not src_path_str:
        state.deploy_status = DeployStatus.failed
        ss.save(state)
        _fail(job, jm, "DEPLOY_FAILED",
              "反映対象のデータが見つかりませんでした。",
              "先にデータを取り込んでください。")
        return

    src_path = Path(src_path_str)

    # flood: runtime には canonical を置かず routing artifact だけを反映する。
    # routing が無い／canonical sha256 と meta の source sha256 が不一致なら反映禁止。
    if defn.layer_type == "flood":
        try:
            canonical = _flood_canonical_path(defn, state)
            if canonical is None:
                raise FloodRoutingContractError("validated canonical flood GeoJSON が見つかりません")
            src_path, _routing_meta = await asyncio.to_thread(
                verify_routing_for_canonical, canonical, defn.dataset_id
            )
        except FloodRoutingContractError as exc:
            jm.log(job, f"routing artifact 契約違反のため反映を中止: {exc}")
            state.deploy_status = DeployStatus.failed
            state.is_deployable = False
            ss.save(state)
            _fail(job, jm, "DEPLOY_BLOCKED_ROUTING_CONTRACT",
                  "経路判定用データが検証済みデータと一致しないため反映できません。",
                  "データを再取り込みして判定用データを再生成してください。")
            return
        jm.log(job, f"flood routing artifact を反映対象にします: {src_path}")

    if defn.layer_type in aap.ATOMIC_PUBLISH_LAYER_TYPES:
        await _run_atomic_publish_deploy(job, defn, state, jm, ss, src_path, flood_routing_migration_ref)
        return

    if defn.deploy_mode == "copy_file":
        # ── copy_file モード: ディレクトリ内に単一ファイルをコピー（他ファイル保持）─
        if src_path.is_dir():
            # ディレクトリの場合は代表ファイルを探す
            candidates = list(src_path.rglob("*.geojson")) + list(src_path.rglob("*.json"))
            if not candidates:
                state.deploy_status = DeployStatus.failed
                ss.save(state)
                _fail(job, jm, "DEPLOY_FAILED",
                      "反映対象のファイルが見つかりませんでした。",
                      "先にデータを取り込んでください。")
                return
            src_file = candidates[0]
        elif src_path.is_file():
            src_file = src_path
        else:
            state.deploy_status = DeployStatus.failed
            ss.save(state)
            _fail(job, jm, "DEPLOY_FAILED",
                  "反映対象のファイルが存在しません。",
                  "先にデータを取り込んでください。")
            return

        if defn.category == "osm" and defn.osrm_stem:
            dest_file = runtime_dir / f"{defn.osrm_stem}.osm.pbf"
        else:
            dest_file = runtime_dir / src_file.name

        # Residual Finding Remediation 05 Phase B2（OWNER Section 25
        # least-privilege correction）: shelter系datasetのdirectory・active
        # destination GeoJSON・backupそれぞれについて、data_runtime/current
        # （versioned shelter mirror）と同じdirectory contract（operator_uid:
        # leases_gid, mode 0750）を維持しつつ、file側は用途別に分離する。
        # - active destination GeoJSON: operator_uid:leases_gid 0640
        #   （backend-publicのShelterRegistry fallbackが実際にreadするため）
        # - backup（*.backup.geojson）: operator_uid:operator_gid 0640
        #   （pipeline/operatorのrollback専用artifactであり、public reader
        #   の入力ではないためleases groupへ公開しない）
        # このtreeはsetgidに依存していないため、mkdir/shutil.copy2直後に
        # 明示chmod/chownしないと新規file/directoryがoperatorのprimary
        # group（operator_gid）のままになり、contractが崩れる
        # （hazard Phase B1と同型の問題）。対象はshelter系datasetのみに
        # 限定し、OSM/road/tide等の他copy_fileモードdatasetの挙動は
        # 変更しない（scope外）。
        _is_shelter_dataset = defn.layer_type in ("shelter", "evacuation_shelter", "emergency_shelter")

        def _apply_shelter_ownership(target: Path, kind: str) -> None:
            """kind: 'dir' | 'active_file' | 'backup_file'"""
            if not _is_shelter_dataset:
                return
            try:
                from app.services.runtime_publish import VERSION_DIR_MODE, VERSION_FILE_MODE
                leases_gid = int(os.environ.get("OHG2_LEASES_GID", "20001"))
                # backupはleases groupへ公開せず、operator自身のprimary group
                # （実行中processのgid、通常10002）のままにする。
                operator_gid = os.getgid()
                if kind == "dir":
                    os.chmod(target, VERSION_DIR_MODE)
                    os.chown(target, -1, leases_gid)
                elif kind == "active_file":
                    os.chmod(target, VERSION_FILE_MODE)
                    os.chown(target, -1, leases_gid)
                elif kind == "backup_file":
                    os.chmod(target, VERSION_FILE_MODE)
                    os.chown(target, -1, operator_gid)
                else:
                    raise ValueError(f"unknown kind: {kind}")
            except OSError as exc:
                jm.log(job, f"WARN: shelter runtime owner/mode是正失敗: {target}: {exc}")

        # ── バックアップ（ファイル単位）──────────────────────────────────
        jm.update(job, step=JobStep.backup, progress_message="現在のファイルをバックアップ中...")
        backup_file = runtime_dir / f"{dest_file.stem}.backup{dest_file.suffix}"
        try:
            runtime_dir.mkdir(parents=True, exist_ok=True)
            _apply_shelter_ownership(runtime_dir, "dir")
            if dest_file.exists():
                shutil.copy2(dest_file, backup_file)
                _apply_shelter_ownership(backup_file, "backup_file")
                state.backup_path = str(backup_file)
                state.backup_at = datetime.utcnow()
                ss.save(state)
                jm.log(job, f"Backup created: {backup_file}")
            else:
                jm.log(job, f"No existing file to backup at: {dest_file}")
        except Exception as exc:
            state.deploy_status = DeployStatus.failed
            ss.save(state)
            _fail(job, jm, "DEPLOY_BACKUP_FAILED",
                  "バックアップの作成に失敗しました。",
                  "ディスク容量または権限を確認してください。")
            return

        # ── ファイルコピー ──────────────────────────────────────────────
        jm.update(job, step=JobStep.deploy, progress_message="実行環境へ反映中...")
        try:
            if defn.category == "osm" and defn.routing_profile == "walking":
                with tempfile.TemporaryDirectory(prefix="ohg-walking-extract-") as tmpdir:
                    tmp_output = Path(tmpdir) / dest_file.name
                    ok = await _build_walking_extract(src_file, tmp_output, job, jm)
                    if not ok:
                        raise RuntimeError("walking extract build failed")
                    shutil.copy2(tmp_output, dest_file)
            else:
                shutil.copy2(src_file, dest_file)
            _apply_shelter_ownership(dest_file, "active_file")
            jm.log(job, f"Deployed file: {dest_file}")
        except Exception as exc:
            state.deploy_status = DeployStatus.failed
            ss.save(state)
            jm.log(job, f"DEPLOY error: {type(exc).__name__}: {exc}")
            _fail(job, jm, "DEPLOY_FAILED",
                  "実行環境への反映に失敗しました。",
                  "ディスク容量または権限を確認してください。バックアップからロールバックできます。")
            return

        state.deploy_status = DeployStatus.deployed
        if defn.category == "osm":
            state.current_validated_path = str(dest_file)
        state.current_runtime_path = str(dest_file)
        state.deployed_at = datetime.utcnow()
        state.is_deployable = False
        state.last_job_id = job.job_id
        ss.save(state)

    else:
        # ── replace_dir モード（デフォルト）: ディレクトリ全体を差し替え ─────
        # ── バックアップ ─────────────────────────────────────────────────────
        jm.update(job, step=JobStep.backup, progress_message="現在のデータをバックアップ中...")
        backup_dir = runtime_dir.parent / f"{runtime_dir.name}.backup"
        if runtime_dir.exists():
            try:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir)
                shutil.copytree(runtime_dir, backup_dir)
                state.backup_path = str(backup_dir)
                state.backup_at = datetime.utcnow()
                ss.save(state)
                jm.log(job, f"Backup created: {backup_dir}")
            except Exception as exc:
                state.deploy_status = DeployStatus.failed
                ss.save(state)
                _fail(job, jm, "DEPLOY_BACKUP_FAILED",
                      "バックアップの作成に失敗しました。",
                      "ディスク容量または権限を確認してください。")
                return

        # ── staging へコピー ────────────────────────────────────────────────
        jm.update(job, step=JobStep.deploy, progress_message="実行環境へ反映中...")
        staging_dir = runtime_dir.parent / f"{runtime_dir.name}.staging"

        try:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            if src_path.is_dir():
                shutil.copytree(src_path, staging_dir)
            elif src_path.is_file():
                staging_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, staging_dir / src_path.name)
            else:
                state.deploy_status = DeployStatus.failed
                ss.save(state)
                _fail(job, jm, "DEPLOY_FAILED",
                      "反映対象のファイルが存在しません。",
                      "先にデータを取り込んでください。")
                return

            jm.log(job, f"Staged: {staging_dir}")
        except Exception as exc:
            state.deploy_status = DeployStatus.failed
            ss.save(state)
            _fail(job, jm, "DEPLOY_FAILED",
                  "実行環境へのコピーに失敗しました。",
                  "ディスク容量または権限を確認してください。")
            return

        # ── staging → current に差し替え ─────────────────────────────────
        try:
            if runtime_dir.exists():
                shutil.rmtree(runtime_dir)
            shutil.move(str(staging_dir), str(runtime_dir))
            jm.log(job, f"Deployed to: {runtime_dir}")
        except Exception as exc:
            state.deploy_status = DeployStatus.failed
            ss.save(state)
            jm.log(job, f"DEPLOY error: {type(exc).__name__}: {exc}")
            _fail(job, jm, "DEPLOY_FAILED",
                  "実行環境への反映に失敗しました。",
                  "ディスク容量または権限を確認してください。バックアップからロールバックできます。")
            return

        state.deploy_status = DeployStatus.deployed
        state.current_runtime_path = str(runtime_dir)
        state.deployed_at = datetime.utcnow()
        state.is_deployable = False  # 再反映するには再検証が必要
        state.last_job_id = job.job_id
        ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.deploy, job,
                    artifact_path=str(runtime_dir))

    # shelter データを更新した場合は ShelterRegistry のキャッシュを即時クリアする
    if defn.layer_type in ("shelter", "evacuation_shelter", "emergency_shelter"):
        from app.services.shelter_service import get_shelter_registry
        get_shelter_registry().invalidate()
        jm.log(job, "ShelterRegistry cache invalidated")

    # data_runtime/backend/hazard/{layer_type}/ へのbackend hazard mirror反映
    # （HazardDatasetServiceのcopy_file deploy_mode解決契約を満たすため）
    if defn.layer_type in _HAZARD_BACKEND_MIRROR_TYPES:
        _reload_hazard_backend_mirror(job, defn, state, jm)

    # 潮位データを更新した場合は tide_service のキャッシュを即時リロードする
    if defn.category == "tide":
        try:
            from app.services.tide_service import reload as tide_reload
            tide_reload()
            jm.log(job, "tide runtime loaded")
        except Exception as exc:
            jm.log(job, f"WARN: tide_service reload failed: {exc}")

    # タイルビルドが必要なレイヤーはデプロイ後に非同期で実行
    if defn.requires_tile_build:
        await _do_tile_build(job, defn, state, jm, ss)

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="実行環境への反映が完了しました。",
               exit_code=0)
    jm.log(job, "=== deploy completed ===")


# ── atomic publish（管理画面反映 → deploy_to_runtime_atomic.sh） ──────────────

async def _run_atomic_publish_deploy(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
    src_path: Path,
    migration_ref: Optional[str],
) -> None:
    """
    正式 atomic publish 経路で反映する。data_runtime の flat path へは書かない。

    成功条件: wrapper exit 0（または 4 = tile mirror 警告）かつ current が新 version を指し、
    manifest が存在し（migration 時は manifest.migrations に承認参照が記録され）、
    当該 dataset の artifact が新 version に含まれること。これを満たすまで deployed にしない。
    """
    def _fail_deploy(code: str, user_message: str, action_message: str, exit_code: int = 1) -> None:
        state.deploy_status = DeployStatus.failed
        state.is_deployable = False
        ss.save(state)
        _fail(job, jm, code, user_message, action_message, exit_code=exit_code)

    root = aap.data_runtime_root()
    wrapper = _SCRIPTS_DIR / "publish" / "deploy_to_runtime_atomic.sh"
    try:
        before = aap.current_version_id(root)
        legacy = aap.legacy_flood_files_in_current(root)
        if migration_ref is not None and not legacy:
            raise aap.AtomicPublishError(
                "FLOOD_ROUTING_MIGRATION_NOT_APPLICABLE",
                "現在の実行環境は洪水 routing 形式へ移行済みのため、移行指定は使用できません",
            )
        if migration_ref is None and legacy:
            raise aap.AtomicPublishError(
                "FLOOD_ROUTING_MIGRATION_REQUIRED",
                f"洪水 routing 形式への初回移行が必要です（旧形式: {legacy[:3]}）",
            )
        regions = aap.publish_regions()
        if not wrapper.exists():
            raise aap.AtomicPublishError("ATOMIC_PUBLISH_FAILED", f"publish wrapper が見つかりません: {wrapper}")
    except aap.AtomicPublishError as exc:
        jm.log(job, f"atomic publish 前提条件エラー: {exc}")
        _fail_deploy(exc.code, str(exc), "管理者に確認してください。詳細はログを参照してください。")
        return

    mode = "洪水 routing 初回移行" if migration_ref is not None else "通常反映"
    jm.update(job, step=JobStep.deploy,
              progress_message=f"実行環境へ公開中（atomic publish・{mode}）...")
    jm.log(job, f"atomic publish: mode={mode} regions={regions} current(before)={before} source={src_path}")
    if migration_ref is not None:
        jm.log(job, f"flood routing migration OWNER approval ref: {migration_ref}")
    # 表示用 tile は publish 前に生成して data_lake/tiles（atomic publish の frontend tile 正本）へ置く。
    # これにより同じ publish の version に表示用 tile も含まれる（tile 失敗は publish を止めない）。
    if defn.requires_tile_build:
        await _do_tile_build(job, defn, state, jm, ss)
        jm.update(job, step=JobStep.deploy,
                  progress_message=f"実行環境へ公開中（atomic publish・{mode}）...")

    _export_build_provenance(job, defn, state, jm)

    state.deploy_status = DeployStatus.deploying
    ss.save(state)

    ret = await _run_subprocess(aap.build_wrapper_command(wrapper, regions, migration_ref), job, jm, timeout=3600)
    after = aap.current_version_id(root)

    if ret == aap.EXIT_DURABILITY_UNKNOWN:
        _fail_deploy("ATOMIC_PUBLISH_DURABILITY_UNKNOWN",
                     f"公開の切替は行われましたが、耐久性を確認できませんでした（current={after}）。",
                     "実行環境の状態を確認し、再公開またはロールバックを判断してください。", exit_code=ret)
        return
    if ret not in (aap.EXIT_OK, aap.EXIT_MIRROR_CONTRACT):
        unchanged = after == before
        jm.log(job, f"atomic publish failed exit={ret} current(after)={after} "
                    f"{'current は変更されていません' if unchanged else '警告: current が変化しています'}")
        _fail_deploy("ATOMIC_PUBLISH_FAILED",
                     "実行環境への公開に失敗しました。実行環境は変更されていません。" if unchanged
                     else "実行環境への公開に失敗しました（current の状態を確認してください）。",
                     "ログの検証エラーを確認してください。", exit_code=ret)
        return

    try:
        version_id = aap.verify_activation(before, migration_ref, root)
        artifact = aap.dataset_artifact_in_version(
            version_id, defn.layer_type, defn.region, None if src_path.is_dir() else src_path.name, root
        )
        if defn.layer_type == "flood":
            # 公開された routing が、反映前に契約検証した derived routing と同一であること
            from app.services.flood_routing_contract import sha256_file
            canonical = _flood_canonical_path(defn, state)
            if canonical is None:
                raise FloodRoutingContractError("validated canonical flood GeoJSON が見つかりません")
            _routing, routing_meta = await asyncio.to_thread(
                verify_routing_for_canonical, canonical, defn.dataset_id
            )
            if await asyncio.to_thread(sha256_file, artifact) != routing_meta["routing_artifact_sha256"]:
                raise aap.AtomicPublishError("ATOMIC_PUBLISH_ARTIFACT_MISMATCH",
                                             f"公開された routing artifact が derived と一致しません: {artifact}")
        elif src_path.is_file():
            # 公開された artifact が反映元の validated と同一であること（normalized の旧内容や
            # 別 dataset の file が同名で入っていないこと）
            from app.services.flood_routing_contract import sha256_file
            if await asyncio.to_thread(sha256_file, artifact) != await asyncio.to_thread(sha256_file, src_path):
                raise aap.AtomicPublishError("ATOMIC_PUBLISH_ARTIFACT_MISMATCH",
                                             f"公開された artifact が反映元と一致しません: {artifact}")
    except (aap.AtomicPublishError, FloodRoutingContractError, OSError) as exc:
        code = getattr(exc, "code", "ATOMIC_PUBLISH_VERIFY_FAILED")
        jm.log(job, f"atomic publish 事後検証エラー: {exc}")
        _fail_deploy(code, f"公開後の確認に失敗しました: {exc}", "実行環境の current と manifest を確認してください。")
        return

    state.deploy_status = DeployStatus.deployed
    state.current_runtime_path = str(artifact)
    state.deployed_at = datetime.utcnow()
    state.is_deployable = False
    state.last_job_id = job.job_id
    ss.save(state)
    _append_history(ss, defn.dataset_id, OperationType.deploy, job, artifact_path=str(artifact))
    jm.log(job, f"atomic publish succeeded: current -> versions/{version_id} artifact={artifact}")
    # 正式経路は versioned runtime（backend-public は current を lease して読む）。flat mirror
    # （_reload_hazard_backend_mirror）は atomic publish 未導入環境向けの旧経路のため、ここでは書かない。

    message = f"実行環境への公開が完了しました（version {version_id}・{mode}）。"
    if ret == aap.EXIT_MIRROR_CONTRACT:
        message += " ただしタイル配信用 mirror の権限に警告があります（ログ参照）。"
    jm.update(job, status=JobStatus.success, step=JobStep.completed,
              progress_message=message, exit_code=0)
    jm.log(job, "=== deploy completed (atomic publish) ===")


# ── backend hazard mirror反映（copy_file deploy_modeの解決契約を満たす） ──────────
# Residual Finding Remediation 02: HazardDatasetService._resolve_active_dataset()の
# copy_file deploy_mode解決は `runtime_path / validated_file.name`（＝validated
# storage内の代表fileと同名）が存在することを前提とする。旧_reload_lowland_hazard()は
# 独自命名（{region}_lowland_poor_drainage.geojson）でコピーしており、この契約と
# 一致しないファイル名を生成していた（validated側の実ファイル名は
# {region}-lowland-poor-drainage-001.geojson 等、ハイフン区切り＋連番）ため、
# registry の runtime_path を是正しても resolver が同名ファイルを見つけられず
# FileNotFoundErrorになる潜在バグがあった。validated_fileと同名でコピーするよう
# 修正し、pseudo_inland_flood にも同じ backend mirror 契約を適用する。
_HAZARD_BACKEND_MIRROR_TYPES = {"lowland_poor_drainage", "pseudo_inland_flood"}


def _reload_hazard_backend_mirror(job, defn, state, jm) -> None:
    """
    validated GeoJSON を data_runtime/backend/hazard/{layer_type}/ へコピーする。

    コピー先ファイル名は validated storage 内の代表ファイル名をそのまま使う
    （HazardDatasetService の copy_file deploy_mode 解決契約と一致させるため）。
    lowland_poor_drainage についてはメモリ上の HazardService への即時反映も行う
    （既存挙動を維持）。

    Residual Finding Remediation 05: data_runtime/current（versioned hazard
    mirror）と同じ owner/group/mode契約（operator_uid:leases_gid, dir 0750 /
    file 0640）を明示的に適用する。このdirectory tree はsetgidビットに
    依存していない（VPS実機statで確認済み）ため、新規作成directory・
    shutil.copy2後のfileともに、書込のたびに明示chown/chmodしないと
    group/modeがcontractから外れる（新規fileはcreatorのprimary group=
    operator_gidになり、public read用のleases_gidを継承しない）。
    """
    src_path_str = state.current_validated_path or state.current_normalized_path
    if not src_path_str or not Path(src_path_str).is_file():
        jm.log(job, f"WARN: {defn.layer_type} hazard reload スキップ — validated GeoJSON が存在しません")
        return

    from app.services.runtime_publish import VERSION_DIR_MODE, VERSION_FILE_MODE

    leases_gid = int(os.environ.get("OHG2_LEASES_GID", "20001"))

    src_path = Path(src_path_str)
    backend_dir = _PROJECT_ROOT / "data_runtime" / "backend" / "hazard" / defn.layer_type
    backend_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backend_dir, VERSION_DIR_MODE)
        os.chown(backend_dir, -1, leases_gid)
    except OSError as exc:
        jm.log(job, f"WARN: {defn.layer_type} backend directory owner/mode是正失敗: {exc}")
    dest = backend_dir / src_path.name

    try:
        shutil.copy2(src_path, dest)
        os.chmod(dest, VERSION_FILE_MODE)
        os.chown(dest, -1, leases_gid)
    except Exception as exc:
        jm.log(job, f"WARN: {defn.layer_type} backend ファイルコピー失敗: {exc}")
        return

    if defn.layer_type == "lowland_poor_drainage":
        try:
            from app.services.hazard_runtime_service import get_hazard_service
            svc = get_hazard_service()
            if svc is not None:
                svc.load_geojson_streaming("lowland_poor_drainage", dest, bbox_only=True)
                jm.log(job, f"hazard_service reloaded: lowland_poor_drainage/{defn.region} → {dest}")
            else:
                jm.log(job, "INFO: hazard_service 未登録 — 次回起動時に自動読み込みされます")
        except Exception as exc:
            jm.log(job, f"WARN: hazard_service reload 失敗: {exc}")
    else:
        jm.log(job, f"{defn.layer_type} backend mirror updated: {defn.region} → {dest}")


# ── tile_build ────────────────────────────────────────────────────────────────

async def _do_tile_build(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    """
    validated GeoJSON（canonical）から vector tile（.mbtiles）を生成し、配信用に配置する。

    - 生成は Martin の監視外（data_lake/tiles/.build/<job-id>/）で行う。tippecanoe の
      `<out>.tmp.mbtiles` を Martin が source として掴む（SQLITE_BUSY）ことを防ぐ。
    - 完成品は quick_check 後に data_lake/tiles/{region}/{layer_type}/{dataset_id_snake}.mbtiles へ
      atomic rename する（atomic publish の frontend tile の正本。次回 publish で version に入る）。
    - Martin 用 flat mirror（data_runtime/frontend/tiles/...）へは mbtiles_install.install_mbtiles で
      一時名 → fsync → mode/group → quick_check → atomic rename の順に配置する（途中状態を見せない）。
    - build / 配置に失敗しても既存の正常な mbtiles は変更しない。deploy ジョブは失敗扱いにしない
      （GeoJSON API が引き続き有効）。
    """
    from app.services.mbtiles_install import MbtilesInstallError, install_mbtiles, quick_check

    jm.update(job, step=JobStep.tile_build,
               progress_message="ベクタータイルをビルド中（完了まで数分かかります）...")
    jm.log(job, "--- tile_build start ---")

    state.tile_build_status = TileBuildStatus.running
    ss.save(state)

    def _fail_tile(message: str) -> None:
        jm.log(job, f"WARN: {message}（既存の mbtiles は変更していません）")
        state.tile_build_status = TileBuildStatus.failed
        ss.save(state)

    # 入力: validated → normalized の順で解決
    src_geojson = state.current_validated_path or state.current_normalized_path
    if not src_geojson or not Path(src_geojson).is_file():
        _fail_tile("tile build をスキップ — validated/normalized GeoJSON が存在しません")
        return

    tile_stem = defn.dataset_id.lower().replace("-", "_")
    tiles_root = _PROJECT_ROOT / "data_lake" / "tiles"
    lake_tile = tiles_root / defn.region / defn.layer_type / f"{tile_stem}.mbtiles"
    mirror_tile = (_PROJECT_ROOT / "data_runtime" / "frontend" / "tiles"
                   / defn.region / defn.layer_type / f"{tile_stem}.mbtiles")
    leases_gid = int(os.environ.get("OHG2_LEASES_GID", "20001"))

    # すでに最新の mbtiles が存在する場合はスキップ。ただし build スクリプトが要求する maxzoom と
    # MBTiles 内の maxzoom が一致しない、または SQLite として壊れている場合は再ビルドする。
    _EXPECTED_MAXZOOM = 16  # build_tiles_flood.sh の --maximum-zoom と合わせること

    def _mbtiles_maxzoom(path: Path) -> int | None:
        """SQLite で MBTiles の maxzoom を読む。失敗時は None を返す。"""
        try:
            import sqlite3 as _sqlite3
            with _sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as con:
                row = con.execute(
                    "SELECT value FROM metadata WHERE name='maxzoom'"
                ).fetchone()
                return int(row[0]) if row else None
        except Exception:
            return None

    need_build = True
    if lake_tile.exists() and lake_tile.stat().st_mtime >= Path(src_geojson).stat().st_mtime:
        current_maxzoom = _mbtiles_maxzoom(lake_tile)
        try:
            await asyncio.to_thread(quick_check, lake_tile)
            healthy = True
        except MbtilesInstallError as exc:
            jm.log(job, f"既存 mbtiles が不正なため再ビルドします: {exc}")
            healthy = False
        if healthy and (current_maxzoom is None or current_maxzoom >= _EXPECTED_MAXZOOM):
            jm.log(job, f"tile build スキップ — 既存 mbtiles が最新かつ maxzoom={current_maxzoom}: {lake_tile}")
            need_build = False
        elif healthy:
            jm.log(job, f"tile build 強制実行 — maxzoom 不一致 ({current_maxzoom} < {_EXPECTED_MAXZOOM}): {lake_tile}")

    if need_build:
        build_script = _SCRIPTS_DIR / "tiles" / "build_tiles_flood.sh"
        if not build_script.exists():
            _fail_tile(f"tile build スクリプトが見つかりません: {build_script}")
            return
        work_dir = tiles_root / ".build" / job.job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            built = work_dir / f"{tile_stem}.mbtiles"
            ret = await _run_subprocess(
                ["bash", str(build_script), src_geojson, str(built), defn.layer_type],
                job, jm,
                timeout=3600,
            )
            if ret != 0:
                _fail_tile(f"tile build が失敗しました (exit={ret})")
                return
            try:
                await asyncio.to_thread(quick_check, built)
            except MbtilesInstallError as exc:
                _fail_tile(f"生成した mbtiles が不正です: {exc}")
                return
            lake_tile.parent.mkdir(parents=True, exist_ok=True)
            os.replace(built, lake_tile)  # 同一 filesystem（data_lake/tiles 配下）内の atomic rename
            jm.log(job, f"tile build 完了: {lake_tile}")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    try:
        installed = await asyncio.to_thread(install_mbtiles, lake_tile, mirror_tile, leases_gid)
    except (MbtilesInstallError, OSError) as exc:
        _fail_tile(f"配信用 mbtiles の配置に失敗しました: {exc}")
        return

    state.tile_build_status = TileBuildStatus.success
    state.current_tile_path = str(mirror_tile)
    ss.save(state)
    if not installed:
        jm.log(job, f"配信用 mbtiles は最新のため配置を省略: {mirror_tile}")
        return
    jm.log(job, f"配信用 mbtiles を atomic に配置: {mirror_tile}")

    # 新 MBTiles を Martin に認識させるためコンテナを再起動する
    jm.log(job, f"--- Martin コンテナを再起動中: {_MARTIN_CONTAINER_NAME} ---")
    ret_martin = await _run_docker_operation("restart:martin", job, jm)
    if ret_martin != 0:
        jm.log(job, f"WARN: Martin コンテナの再起動に失敗しました (exit={ret_martin})。"
                    "タイルが即時反映されない場合は手動で再起動してください。")
    else:
        jm.log(job, "Martin コンテナの再起動完了。タイルが反映されました。")


# ── rollback ──────────────────────────────────────────────────────────────────

async def run_rollback(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    jm.update(job, status=JobStatus.running, step=JobStep.rollback,
               progress_message="1世代前のデータに戻しています...")
    jm.log(job, f"=== rollback start: {defn.dataset_id} ===")

    if defn.layer_type in aap.ATOMIC_PUBLISH_LAYER_TYPES | aap.ATOMIC_PUBLISH_UNSUPPORTED_LAYER_TYPES:
        # atomic publish 管理の dataset は flat backup を戻しても backend-public の判定に反映されず、
        # 表示と実 runtime が乖離する。version 単位の rollback（operator CLI）だけを正式手段とする。
        _fail(job, jm, "ROLLBACK_ATOMIC_PUBLISH_MANAGED",
              "このデータは実行環境の version 単位で管理されているため、ここからは戻せません。",
              "operator が scripts/publish/rollback_runtime.sh <version-id> で version（と tile mirror）を戻してください。")
        return

    if tide_generation.blocks_flat_publish(defn, _PROJECT_ROOT):
        _fail(job, jm, tide_generation.BLOCK_CODE,
              tide_generation.BLOCK_USER_MESSAGE, tide_generation.BLOCK_ACTION_MESSAGE)
        return

    if not state.backup_path:
        _fail(job, jm, "ROLLBACK_NOT_AVAILABLE",
              "戻せるバックアップがありません。",
              "一度も反映が行われていないか、バックアップが削除されています。")
        return

    backup_path = Path(state.backup_path)
    if not backup_path.exists():
        _fail(job, jm, "ROLLBACK_NOT_AVAILABLE",
              "バックアップが見つかりません。",
              "バックアップファイルが削除されている可能性があります。")
        return

    runtime_dir = (_PROJECT_ROOT / defn.runtime_path).resolve()

    if defn.deploy_mode == "copy_file":
        # ── copy_file モード: バックアップファイルを元のファイル名に戻す ─
        # backup_path 例: /data_runtime/backend/shelters/foo.backup.geojson
        # 元のファイル名を復元: foo.backup.geojson → foo.geojson
        backup_file = backup_path
        original_name = backup_file.stem  # "foo.backup" → stem without .suffix
        # stem は "foo.backup" のままなので suffix を除く処理
        # backup_file.name 例: "tokyo-shelter-001.backup.geojson"
        # → original: "tokyo-shelter-001.geojson"
        parts = backup_file.name.split(".")
        # format: stem + ".backup" + ext → remove the ".backup" part
        if ".backup." in backup_file.name:
            original_name = backup_file.name.replace(".backup.", ".", 1)
        else:
            original_name = backup_file.name
        dest_file = runtime_dir / original_name
        try:
            shutil.copy2(backup_file, dest_file)
            backup_file.unlink()  # バックアップ消費
            jm.log(job, f"Rolled back file: {dest_file} from {backup_file}")
        except Exception as exc:
            _fail(job, jm, "ROLLBACK_FAILED",
                  "ロールバックに失敗しました。",
                  "ディスク容量または権限を確認してください。")
            return

        state.deploy_status = DeployStatus.deployed
        state.current_runtime_path = str(dest_file)
        state.backup_path = None
        state.backup_at = None
        state.is_deployable = False
        state.last_job_id = job.job_id
        ss.save(state)

    else:
        # ── replace_dir モード: ディレクトリ全体をバックアップから復元 ──
        backup_dir = backup_path
        try:
            if runtime_dir.exists():
                shutil.rmtree(runtime_dir)
            shutil.copytree(backup_dir, runtime_dir)
            jm.log(job, f"Rolled back to: {runtime_dir} from {backup_dir}")
        except Exception as exc:
            _fail(job, jm, "ROLLBACK_FAILED",
                  "ロールバックに失敗しました。",
                  "ディスク容量または権限を確認してください。")
            return

        state.deploy_status = DeployStatus.deployed
        state.current_runtime_path = str(runtime_dir)
        state.backup_path = None  # バックアップ消費
        state.backup_at = None
        state.is_deployable = False
        state.last_job_id = job.job_id
        ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.rollback, job,
                    artifact_path=str(runtime_dir))

    # shelter データをロールバックした場合は ShelterRegistry のキャッシュを即時クリアする
    if defn.layer_type in ("shelter", "evacuation_shelter", "emergency_shelter"):
        from app.services.shelter_service import get_shelter_registry
        get_shelter_registry().invalidate()
        jm.log(job, "ShelterRegistry cache invalidated")

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="1世代前のデータに戻しました。",
               exit_code=0)
    jm.log(job, "=== rollback completed ===")


# ── osrm_rebuild ─────────────────────────────────────────────────────────────

async def run_osrm_rebuild(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    """
    OSRM再構築を実行する。
    runtime 配置済みの PBF を使って OSRM コンテナを再起動し、
    必要な .osrm 成果物が揃うまで待機する。
    """
    jm.update(job, status=JobStatus.running, step=JobStep.osrm_extract,
               progress_message="OSRMルートエンジンの再構築を開始しています...")
    jm.log(job, f"=== osrm_rebuild start: {defn.dataset_id} ===")

    state.osrm_rebuild_status = OsrmRebuildStatus.running
    ss.save(state)

    routing_profile = defn.routing_profile  # "driving" / "walking" / None
    if routing_profile == "driving":
        target_modes = ["driving"]
    elif routing_profile == "walking":
        target_modes = ["walking"]
    else:
        target_modes = ["driving", "walking"]

    jm.log(job, f"routing_profile={routing_profile!r} → modes={target_modes}")

    pbf_src = state.current_runtime_path
    if not pbf_src:
        pbf_src = state.current_validated_path
    if not pbf_src:
        pbf_src = state.current_raw_path

    pbf_path = Path(pbf_src)
    if not pbf_src or not pbf_path.exists():
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "OSM道路データが見つかりませんでした。",
              "先に道路データを取り込み、管理画面で反映してください。")
        state.osrm_rebuild_status = OsrmRebuildStatus.failed
        ss.save(state)
        return

    jm.log(job, f"OSM PBF source: {pbf_path}")

    mode_dirs: dict[str, Path] = {}
    for mode in target_modes:
        if mode == routing_profile and defn.osrm_dir:
            mode_dir = (_PROJECT_ROOT / defn.osrm_dir).resolve()
        elif mode == "driving":
            mode_dir = _resolve_project_path("data_lake/validated/tokyo/osm/driving")
        else:
            mode_dir = _resolve_project_path("data_lake/validated/tokyo/osm/walking/tokyo-kanagawa")
        mode_dir.mkdir(parents=True, exist_ok=True)
        mode_dirs[mode] = mode_dir
        stem = defn.osrm_stem if mode == routing_profile and defn.osrm_stem else (
            "kanto-260214" if mode == "driving" else "tokyo-kanagawa-260214"
        )
        dest_pbf = mode_dir / f"{stem}.osm.pbf"
        if not dest_pbf.exists() or dest_pbf.stat().st_size != pbf_path.stat().st_size:
            jm.log(job, f"Copying PBF to {dest_pbf}...")
            shutil.copy2(pbf_path, dest_pbf)

        for osrm_file in mode_dir.glob("*.osrm*"):
            osrm_file.unlink(missing_ok=True)
        jm.log(job, f"Cleared OSRM index files in {mode_dir}")

    jm.update(job, step=JobStep.osrm_extract,
               progress_message="ルートエンジンを再起動中（この処理は数分かかります）...")

    # Phase 2-B.3: allowlist operation_idは"restart:osrm:walking"/"restart:osrm:driving"の
    # 2種のみで、複数containerを1回のdocker restartへまとめる呼出しはallowlist外
    # となるため、modeごとにgatewayを個別呼出しする（第5.3節allowlist#2）。
    for mode in target_modes:
        operation_id = f"restart:osrm:{mode}"
        ret = await _run_docker_operation(operation_id, job, jm)
        if ret != 0:
            _fail(job, jm, "OSRM_REBUILD_FAILED",
                  "OSRM コンテナの再起動に失敗しました。",
                  "backend コンテナから Docker を実行できる設定か確認してください。",
                  exit_code=ret)
            state.osrm_rebuild_status = OsrmRebuildStatus.failed
            ss.save(state)
            return

    for mode in target_modes:
        stem = defn.osrm_stem if mode == routing_profile and defn.osrm_stem else (
            "kanto-260214" if mode == "driving" else "tokyo-kanagawa-260214"
        )
        jm.update(job,
                  step=JobStep.osrm_customize,
                  progress_message=f"{mode} 用 OSRM 成果物の生成完了を待機中...")
        ready = await _wait_for_osrm_artifacts(mode_dirs[mode], stem, job, jm)
        if not ready:
            _fail(job, jm, "OSRM_REBUILD_FAILED",
                  "OSRM 成果物の生成が時間内に完了しませんでした。",
                  "OSRM コンテナのログを確認してください。")
            state.osrm_rebuild_status = OsrmRebuildStatus.failed
            ss.save(state)
            return

    state.osrm_rebuild_status = OsrmRebuildStatus.success
    state.last_job_id = job.job_id
    ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.osrm_rebuild, job)

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="ルートエンジンの再構築が完了しました。",
               exit_code=0)
    jm.log(job, "=== osrm_rebuild completed ===")


# ── osrm_profile_rebuild ──────────────────────────────────────────────────────

# Phase 2-B.3: _PROFILE_CONTAINER/_PROFILE_PBF/_PROFILE_OSRMは
# docker_operation_gateway.py（allowlistの単一の真実源）へ移設した。
_PROFILE_STEM = "tokyo-kanagawa-260214"


def _read_osrm_profile_config() -> dict:
    """Config サービス経由で osrm.* ペナルティ値を読む。定義が見つからない場合はデフォルト値を返す。"""
    DEFAULTS = {
        "osrm.trunk_penalty":    0.15,
        "osrm.primary_penalty":  0.25,
        "osrm.secondary_factor": 0.80,
    }
    try:
        def_svc   = get_config_definition_service()
        state_svc = get_config_state_service()
        result = {}
        for key, fallback in DEFAULTS.items():
            defn = def_svc.get(key)
            result[key] = float(state_svc.resolve_value(defn)) if defn else fallback
        return result
    except Exception as exc:
        logger.warning("osrm profile config read failed, using defaults: %s", exc)
        return dict(DEFAULTS)


async def run_osrm_profile_rebuild(job: Job, jm: JobManager) -> None:
    """
    Config 値に基づいて foot.lua を更新し、OSRM ウォーキングエンジンを再ビルドする。

    安全方針:
    - foot.lua は更新前にメモリにバックアップし、失敗時に自動復元する
    - osrm-extract/partition/customize は docker exec で実行（コンテナ停止なし）
    - 全ステップ成功後のみ docker restart でリロード
    - osrm-extract 失敗時は .osrm ファイルに触れないため既存ルート計算は継続できる
    """
    jm.update(job, status=JobStatus.running, step=JobStep.osrm_extract,
               progress_message="OSRMプロファイル再ビルドを準備中...")
    jm.log(job, "=== osrm_profile_rebuild start ===")

    # ── Config 値取得 ─────────────────────────────────────────────────────────
    cfg = _read_osrm_profile_config()
    trunk    = cfg["osrm.trunk_penalty"]
    primary  = cfg["osrm.primary_penalty"]
    secondary = cfg["osrm.secondary_factor"]
    jm.log(job, f"Config: trunk={trunk} primary={primary} secondary={secondary}")

    # ── foot.lua 更新 ─────────────────────────────────────────────────────────
    lua_path = _PROJECT_ROOT / "osrm" / "foot.lua"
    if not lua_path.exists():
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "foot.lua が見つかりません。",
              "docker-compose.yml の osrm マウントを確認してください。")
        return

    original_lua = lua_path.read_text(encoding="utf-8")

    def restore_lua() -> None:
        try:
            lua_path.write_text(original_lua, encoding="utf-8")
            jm.log(job, "foot.lua を元の内容に復元しました")
        except Exception as exc:
            jm.log(job, f"WARNING: foot.lua 復元失敗: {exc}")

    updated = re.sub(r'local OHG_TRUNK_PENALTY\s*=\s*[\d.]+',
                     f'local OHG_TRUNK_PENALTY    = {trunk}', original_lua)
    updated = re.sub(r'local OHG_PRIMARY_PENALTY\s*=\s*[\d.]+',
                     f'local OHG_PRIMARY_PENALTY  = {primary}', updated)
    updated = re.sub(r'local OHG_SECONDARY_FACTOR\s*=\s*[\d.]+',
                     f'local OHG_SECONDARY_FACTOR = {secondary}', updated)

    if updated == original_lua:
        jm.log(job, "WARNING: foot.lua に OHG_* 定数が見つかりません。テンプレートを確認してください。")

    lua_path.write_text(updated, encoding="utf-8")
    jm.log(job, "foot.lua 更新完了")

    # ── osrm-extract ──────────────────────────────────────────────────────────
    jm.update(job, step=JobStep.osrm_extract,
               progress_message="osrm-extract を実行中（数分かかります）...")
    ret = await _run_docker_operation("exec:profile_rebuild:extract", job, jm)
    if ret != 0:
        restore_lua()
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "osrm-extract に失敗しました。既存のルートエンジンは変更されていません。",
              "foot.lua の構文またはコンテナの状態を確認してください。",
              exit_code=ret)
        return

    # ── osrm-partition ────────────────────────────────────────────────────────
    jm.update(job, step=JobStep.osrm_partition,
               progress_message="osrm-partition を実行中...")
    ret = await _run_docker_operation("exec:profile_rebuild:partition", job, jm)
    if ret != 0:
        restore_lua()
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "osrm-partition に失敗しました。",
              "ログを確認してください。",
              exit_code=ret)
        return

    # ── osrm-customize ────────────────────────────────────────────────────────
    jm.update(job, step=JobStep.osrm_customize,
               progress_message="osrm-customize を実行中...")
    ret = await _run_docker_operation("exec:profile_rebuild:customize", job, jm)
    if ret != 0:
        restore_lua()
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "osrm-customize に失敗しました。",
              "ログを確認してください。",
              exit_code=ret)
        return

    # ── docker restart（新 .osrm をリロード）──────────────────────────────────
    jm.update(job, step=JobStep.osrm_customize,
               progress_message="OSRMコンテナを再起動中...")
    ret = await _run_docker_operation("restart:profile", job, jm)
    if ret != 0:
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "OSRMコンテナの再起動に失敗しました。.osrm ファイルは更新済みです。",
              "Docker の状態を確認し、手動で再起動してください。",
              exit_code=ret)
        return

    # ── 成果物確認（restart 後に osrm-routed が起動するまで待機）────────────────
    jm.update(job, step=JobStep.osrm_customize,
               progress_message="OSRMコンテナの起動完了を確認中...")
    mode_dir = _resolve_project_path(
        "data_lake/validated/tokyo/osm/walking/tokyo-kanagawa"
    )
    ready = await _wait_for_osrm_artifacts(mode_dir, _PROFILE_STEM, job, jm, timeout_seconds=300)
    if not ready:
        _fail(job, jm, "OSRM_REBUILD_FAILED",
              "OSRMコンテナの起動確認がタイムアウトしました。",
              "コンテナログを確認してください。ルート計算は数分後に回復する可能性があります。")
        return

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="OSRMプロファイルの再ビルドが完了しました。",
               exit_code=0)
    jm.log(job, "=== osrm_profile_rebuild completed ===")


# ── 鉄道路線 PMTiles 更新 ───────────────────────────────────────────────────────

_PMTILES_MIN_BYTES = 1 * 1024 * 1024         # 1 MB
_PMTILES_MAX_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB
_OSM_PBF_MIN_BYTES = 10 * 1024 * 1024        # 10 MB
_OSM_PBF_MAX_BYTES = 5 * 1024 * 1024 * 1024  # 5 GB
_OSM_SKIP_DOWNLOAD_HOURS = 24                 # PBF が 24 時間以内なら再ダウンロードを省略


def _read_pmtiles_header(path: Path) -> Optional[dict]:
    """PMTiles v3 ヘッダ（127 バイト）から基本情報を読み出す。失敗時は None。"""
    import struct
    try:
        with path.open("rb") as f:
            hdr = f.read(127)
        if len(hdr) < 127 or hdr[:7] != b"PMTiles":
            return None
        min_zoom  = hdr[100]
        max_zoom  = hdr[101]
        min_lon   = struct.unpack_from("<i", hdr, 102)[0] / 1e7
        min_lat   = struct.unpack_from("<i", hdr, 106)[0] / 1e7
        max_lon   = struct.unpack_from("<i", hdr, 110)[0] / 1e7
        max_lat   = struct.unpack_from("<i", hdr, 114)[0] / 1e7
        return {
            "version":  hdr[7],
            "min_zoom": min_zoom,
            "max_zoom": max_zoom,
            "bounds":   [min_lon, min_lat, max_lon, max_lat],
        }
    except Exception:
        return None


async def run_railway_pmtiles_update(
    job: Job,
    defn: DatasetDefinition,
    state: DatasetState,
    jm: JobManager,
    ss: DatasetStateService,
) -> None:
    """
    鉄道路線 PMTiles 更新パイプライン。

    1. japan-latest.osm.pbf ダウンロード（24h 以内の PBF はスキップ）
    2. build_railway_pmtiles.sh で一時ディレクトリへ PMTiles 生成
    3. 検証: ファイル存在・サイズ（1MB〜5GB）・PMTiles ヘッダ
    4. atomic rename で本番パスへ反映
    失敗時は既存ファイルを保持する。
    """
    jm.update(job, status=JobStatus.running, step=JobStep.download,
               progress_message="OSM PBF ダウンロードを準備中...")
    jm.log(job, f"=== railway_pmtiles_update start: {defn.dataset_id} ===")

    # ── パス設定 ──────────────────────────────────────────────────────────────
    osm_dir  = (_PROJECT_ROOT / defn.raw_storage_path).resolve()
    osm_pbf  = osm_dir / "japan-latest.osm.pbf"
    prod_dir = (_PROJECT_ROOT / "frontend" / "layers" / "railways").resolve()
    prod_pmtiles = prod_dir / "railways_japan.pmtiles"
    staging_dir = prod_dir / ".railway_pmtiles_staging"
    staged_pmtiles = staging_dir / "railways_japan.pmtiles"
    tmp_pmtiles = prod_dir / "railways_japan.pmtiles.tmp"

    _ensure_dir(osm_dir)
    _ensure_dir(prod_dir)
    _ensure_dir(staging_dir)

    # ── STEP 1: OSM PBF ダウンロード ─────────────────────────────────────────
    skip_download = False
    if osm_pbf.exists():
        age_hours = (datetime.utcnow().timestamp() - osm_pbf.stat().st_mtime) / 3600
        if age_hours < _OSM_SKIP_DOWNLOAD_HOURS:
            jm.log(job, f"[SKIP] PBF が {age_hours:.1f}h 以内に取得済みのためダウンロードをスキップ: {osm_pbf}")
            skip_download = True

    if not skip_download:
        osm_url = defn.official_source_url
        if not osm_url:
            _fail(job, jm, "RAILWAY_PMTILES_FAILED",
                  "OSM ダウンロード URL が設定されていません。",
                  "dataset_definitions.json の official_source_url を確認してください。")
            return
        jm.log(job, f"[1/4] OSM PBF をダウンロード中: {osm_url}")
        jm.log(job, f"      保存先: {osm_pbf}")

        # partial download 対策: tmp ファイルへダウンロードして rename
        osm_pbf_tmp = osm_dir / "japan-latest.osm.pbf.tmp"
        ret = await _run_subprocess(
            ["curl", "-L", "--fail", "-s", "-S", "--progress-bar", "-o", str(osm_pbf_tmp), osm_url],
            job, jm, timeout=7200,  # 最大 2 時間
        )
        if ret != 0 or not osm_pbf_tmp.exists():
            if osm_pbf_tmp.exists():
                osm_pbf_tmp.unlink()
            _fail(job, jm, "RAILWAY_PMTILES_FAILED",
                  "OSM PBF のダウンロードに失敗しました。",
                  "ネットワーク接続および Geofabrik のサービス状態を確認してください。",
                  exit_code=ret)
            return
        osm_pbf_tmp.rename(osm_pbf)
        osm_size = osm_pbf.stat().st_size
        if osm_size < _OSM_PBF_MIN_BYTES or osm_size > _OSM_PBF_MAX_BYTES:
            _fail(job, jm, "RAILWAY_PMTILES_FAILED",
                  f"OSM PBF のサイズが異常です（{osm_size / (1024*1024):.1f} MB）。",
                  "ダウンロード元 URL と保存ファイルを確認してください。")
            return
        size_mb = osm_size / (1024 * 1024)
        jm.log(job, f"      ダウンロード完了: {size_mb:.0f} MB")

        state.storage_status = StorageStatus.stored
        state.current_file_name = osm_pbf.name
        state.current_file_size = osm_pbf.stat().st_size
        state.updated_at = datetime.utcnow()
        ss.save(state)
    else:
        osm_size = osm_pbf.stat().st_size
        if osm_size < _OSM_PBF_MIN_BYTES or osm_size > _OSM_PBF_MAX_BYTES:
            _fail(job, jm, "RAILWAY_PMTILES_FAILED",
                  f"既存 OSM PBF のサイズが異常です（{osm_size / (1024*1024):.1f} MB）。",
                  "data_lake/raw/osm/japan-latest.osm.pbf を削除して再取得してください。")
            return
        size_mb = osm_size / (1024 * 1024)
        jm.log(job, f"[1/4] OSM PBF スキップ（既存 {size_mb:.0f} MB）")

    # ── STEP 2: PMTiles 生成 ─────────────────────────────────────────────────
    jm.update(job, step=JobStep.normalize, progress_message="鉄道路線 PMTiles を生成中（数分かかります）...")
    jm.log(job, f"[2/4] build_railway_pmtiles.sh を実行中...")
    jm.log(job, f"      入力: {osm_pbf}")
    jm.log(job, f"      一時生成先: {staging_dir}")
    jm.log(job, f"      検証対象: {tmp_pmtiles}")

    # 既存 tmp ファイルを削除（前回失敗残骸）
    if tmp_pmtiles.exists():
        tmp_pmtiles.unlink()
    if staged_pmtiles.exists():
        staged_pmtiles.unlink()

    script = _SCRIPTS_DIR / "tile_build" / "build_railway_pmtiles.sh"
    if not script.exists():
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              "生成スクリプトが見つかりません。",
              f"scripts/tile_build/build_railway_pmtiles.sh が存在するか確認してください。")
        return

    ret = await _run_subprocess(
        ["bash", str(script), str(osm_pbf), str(staging_dir)],
        job, jm, timeout=7200,
    )
    if ret != 0:
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              "PMTiles の生成処理に失敗しました。",
              "ログを確認し、osmium / tippecanoe / tile-join が使用可能か確認してください。",
              exit_code=ret)
        return

    if not staged_pmtiles.exists():
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              "生成された PMTiles ファイルが見つかりません。",
              f"期待パス: {staged_pmtiles}")
        return

    # 本番ファイルと同じディレクトリ内の .tmp に移してから検証・反映する。
    # 最終 os.replace を同一ディレクトリ内で行い、旧 PMTiles を生成失敗から守る。
    staged_pmtiles.replace(tmp_pmtiles)

    # ── STEP 3: 検証 ─────────────────────────────────────────────────────────
    jm.update(job, step=JobStep.validate, progress_message="生成ファイルを検証中...")
    jm.log(job, "[3/4] 生成ファイルを検証中...")

    if not tmp_pmtiles.exists():
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              "生成された PMTiles ファイルが見つかりません。",
              f"期待パス: {tmp_pmtiles}")
        return

    file_size = tmp_pmtiles.stat().st_size
    if file_size < _PMTILES_MIN_BYTES:
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              f"PMTiles ファイルのサイズが小さすぎます（{file_size // 1024} KB）。",
              "生成処理が不完全の可能性があります。")
        return
    if file_size > _PMTILES_MAX_BYTES:
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              f"PMTiles ファイルのサイズが大きすぎます（{file_size // (1024*1024)} MB）。",
              "生成スクリプトの出力を確認してください。")
        return

    jm.log(job, f"      サイズ: {file_size / (1024*1024):.1f} MB — OK")

    hdr = _read_pmtiles_header(tmp_pmtiles)
    if hdr:
        jm.log(job, f"      zoom: {hdr['min_zoom']}〜{hdr['max_zoom']}")
        bounds = hdr["bounds"]
        jm.log(job, f"      bounds: [{bounds[0]:.2f}, {bounds[1]:.2f}, {bounds[2]:.2f}, {bounds[3]:.2f}]")
    else:
        jm.log(job, "      PMTiles ヘッダ読み取り不可（非致命的）")

    # ── STEP 4: atomic rename → 本番配置 ──────────────────────────────────────
    jm.update(job, step=JobStep.deploy, progress_message="本番ファイルへ反映中...")
    jm.log(job, f"[4/4] 本番ファイルへ反映中: {prod_pmtiles}")

    try:
        tmp_pmtiles.replace(prod_pmtiles)
    except OSError as e:
        _fail(job, jm, "RAILWAY_PMTILES_FAILED",
              "本番ファイルへの反映に失敗しました。",
              f"詳細: {e}")
        return

    deployed_size = prod_pmtiles.stat().st_size
    jm.log(job, f"      反映完了: {deployed_size / (1024*1024):.1f} MB")

    # ── 状態更新 ──────────────────────────────────────────────────────────────
    state.storage_status   = StorageStatus.stored
    state.normalize_status = NormalizeStatus.not_required
    state.validation_status = ValidationStatus.not_required
    state.deploy_status    = DeployStatus.deployed
    state.current_file_name = prod_pmtiles.name
    state.current_file_size = deployed_size
    state.current_raw_path = str(osm_pbf)
    state.current_runtime_path = str(prod_pmtiles)
    state.updated_at   = datetime.utcnow()
    state.deployed_at  = datetime.utcnow()
    state.last_job_id  = job.job_id
    ss.save(state)

    _append_history(ss, defn.dataset_id, OperationType.deploy, job,
                    artifact_path=str(prod_pmtiles))

    jm.update(job, status=JobStatus.success, step=JobStep.completed,
               progress_message="鉄道路線 PMTiles の更新が完了しました。",
               exit_code=0)
    jm.log(job, "=== railway_pmtiles_update completed ===")
