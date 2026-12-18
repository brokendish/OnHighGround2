"""
潮位表の年次更新（TIDE-2027）: 取得・正規化・検証、複数年度世代の公開、単年度反映による他年度消失の防止。

世代の切替は Linux の renameat2(RENAME_EXCHANGE) に依存する。この file は scripts/test/run_linux_contract.sh の
既定一式にも入り、Linux container では本物の syscall で実行される。syscall が無い環境（macOS）でのこの file の
実行では、切替の 1 手だけを test double に差し替えて残りの処理を確認する（原子性はここでは判定しない。
tests/test_tide_generation_atomic.py が Linux で判定する）。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.models.admin_dataset import DatasetDefinition, DatasetState, DeployStatus  # noqa: E402
from app.services import runtime_atomic as ra  # noqa: E402
from app.services import tide_generation as tg  # noqa: E402
from app.services import tide_service  # noqa: E402

STATIONS = ("QS", "TK")


def _script(rel: str):
    spec = importlib.util.spec_from_file_location(Path(rel).stem, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dl = _script("scripts/download/download_tide_jma.py")
norm = _script("scripts/normalize/normalize_tide_jma.py")
val = _script("scripts/validate/validate_tide_jma.py")


# ── fixture: 原典形式の 1 年分 ────────────────────────────────────────────────

def raw_text(code: str, year: int, base: int = 100, days: int | None = None) -> str:
    out, d = [], date(year, 1, 1)
    while d.year == year and (days is None or len(out) < days):
        hourly = "".join(f"{base + h:3d}" for h in range(24))
        high = "1034163" + "2359 99" + "9999999" * 2
        low = " 421 95" + "1830 -6" + "9999999" * 2
        out.append(f"{hourly}{d:%y}{d.month:2d}{d.day:2d}{code}{high}{low}")
        d += timedelta(days=1)
    return "\n".join(out) + "\n"


def _master(root: Path, codes=STATIONS) -> None:
    p = root / "data_lake/registry/station_master.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([{"station_code": c, "name": c, "lat": 35.0 + i, "lon": 139.0}
                             for i, c in enumerate(codes)]))


def build_year(root: Path, year: int, base: int = 100, codes=STATIONS) -> Path:
    """raw → normalize → validate を実 script の関数で通し、validated directory を返す。"""
    n = root / f"data_lake/normalized/japan/tide/jma/{year}"
    n.mkdir(parents=True, exist_ok=True)
    with (n / f"tide_hourly_{year}.jsonl").open("w") as fh, (n / f"tide_extremes_{year}.jsonl").open("w") as fe:
        for c in codes:
            text = raw_text(c, year, base)
            fh.writelines(json.dumps(r) + "\n" for r in norm.iter_hourly(c, text, log_errors=True))
            fe.writelines(json.dumps(r) + "\n" for r in norm.iter_extremes(c, text))
    v = root / f"data_lake/validated/japan/tide/jma/{year}"
    with patch.object(val, "_STATION_MASTER", root / "data_lake/registry/station_master.json"):
        assert val.validate(n, v)
    return v


def _swap_double(a: Path, b: Path) -> None:
    tmp = a.with_name(a.name + ".double")
    os.rename(a, tmp); os.rename(b, a); os.rename(tmp, b)


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    root = tmp_path_factory.mktemp("tide")
    _master(root)
    v = build_year(root, 2026)
    build_year(root, 2027, base=200)
    # 従来の配置（generation.json なし、manifest に sha256 なし）を再現する
    live = root / tg.RUNTIME_REL
    shutil.copytree(v, live)
    m = json.loads((live / "manifest.json").read_text()); m.pop("sha256")
    (live / "manifest.json").write_text(json.dumps(m))
    (live / ".gitkeep").touch()
    return root


@pytest.fixture
def root(prepared, tmp_path, monkeypatch):
    dst = tmp_path / "p"
    shutil.copytree(prepared, dst)
    if sys.platform != "linux":
        monkeypatch.setattr(tg, "_exchange", _swap_double)
    return dst


def live_files(root: Path) -> dict:
    d = root / tg.RUNTIME_REL
    return {p.name: p.read_bytes() for p in d.iterdir() if p.name not in (tg.GENERATION_FILE, ".gitkeep")}


def pins(root: Path) -> dict:
    d = root / tg.RUNTIME_REL
    return {p.name: tg.sha256_file(p) for p in d.glob("tide_*.jsonl")}


def publish_both(root: Path) -> dict:
    return tg.TideGenerations(root).publish(["2026", "2027"], expected=pins(root))


def no_candidate_left(root: Path) -> bool:
    store = root / "data_runtime/backend/tide/.jma_generations"
    return not list(store.glob(".candidate-*"))


# ── 取得 ─────────────────────────────────────────────────────────────────────

def _download(tmp_path, monkeypatch, fetch):
    _master(tmp_path)
    monkeypatch.setattr(dl, "_STATION_MASTER", tmp_path / "data_lake/registry/station_master.json")
    monkeypatch.setattr(dl, "_REQUEST_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(dl, "_fetch", fetch)
    monkeypatch.setattr(sys, "argv", ["x", "--raw-dir", str(tmp_path / "raw"), "--year", "2027"])
    try:
        dl.main()
        rc = 0
    except SystemExit as exc:
        rc = exc.code
    return rc, json.loads((tmp_path / "raw/download_report.json").read_text())


def test_download_success_is_recorded(tmp_path, monkeypatch):
    rc, rep = _download(tmp_path, monkeypatch, lambda url: raw_text(url[-6:-4], 2027).encode())
    assert rc == 0 and (rep["target"], rep["succeeded"], rep["failed"]) == (2, 2, 0)
    assert all(e["sha256"] and e["retrieved_at"] and e["problem"] is None for e in rep["stations"])


@pytest.mark.parametrize("bad", [
    None,                                              # 404 / 通信失敗
    raw_text("QS", 2027, days=200).encode(),           # 途中で切れた原典
    raw_text("QS", 2026).encode(),                     # 別の年
    raw_text("TK", 2027).encode(),                     # 別の地点
    "<html>エラー</html>".encode(),
])
def test_download_failure_is_not_silent(tmp_path, monkeypatch, bad):
    rc, rep = _download(tmp_path, monkeypatch,
                        lambda url: bad if "QS" in url else raw_text("TK", 2027).encode())
    assert rc == 1 and rep["failed"] == 1
    assert [e["station"] for e in rep["stations"] if e["problem"]] == ["QS"]
    assert not (tmp_path / "raw/hQS.txt").exists() and (tmp_path / "raw/hTK.txt").exists()


# ── 正規化・検証 ─────────────────────────────────────────────────────────────

def test_extremes_come_from_source_columns():
    rec = norm.iter_extremes("TK", raw_text("TK", 2027, days=1))[0]
    assert rec["high_tides"] == [{"time": "2027-01-01T10:34:00+09:00", "tide_cm": 163},
                                 {"time": "2027-01-01T23:59:00+09:00", "tide_cm": 99}]
    assert rec["low_tides"] == [{"time": "2027-01-01T04:21:00+09:00", "tide_cm": 95},
                                {"time": "2027-01-01T18:30:00+09:00", "tide_cm": -6}]


@pytest.mark.parametrize("field", ["2560100", "1034999", "10x4163"])
def test_broken_extreme_field_is_rejected(field):
    line = raw_text("TK", 2027, days=1).replace("1034163", field)
    with pytest.raises(norm.TideFormatError):
        norm.iter_extremes("TK", line)


def _edit(path: Path, fn) -> None:
    lines = path.read_text().splitlines()
    path.write_text("\n".join(fn(lines)) + "\n")


@pytest.mark.parametrize("name,fn", [
    ("hourly", lambda ls: ls[:-1]),                        # 1 時刻の欠落
    ("hourly", lambda ls: ls + [ls[0]]),                   # 重複
    ("hourly", lambda ls: [l for l in ls if '"QS"' not in l]),  # 地点の欠落
    ("hourly", lambda ls: ["{broken"] + ls[1:]),           # JSONL 破損
    ("extremes", lambda ls: ls[:-1]),
    ("extremes", lambda ls: ["{broken"] + ls[1:]),
    ("extremes", lambda ls: [ls[0].replace("10:34", "10:99")] + ls[1:]),
])
def test_validator_and_publisher_reject_bad_data(root, name, fn):
    before = live_files(root)
    n = root / "data_lake/normalized/japan/tide/jma/2027"
    v = root / "data_lake/validated/japan/tide/jma/2027"
    for d in (n, v):
        _edit(d / f"tide_{name}_2027.jsonl", fn)
    # publisher: 検証後に変わった file は sha256 で拒否する
    with pytest.raises(tg.TideGenerationError, match="sha256"):
        publish_both(root)
    # sha256 の記録まで書き換えられていても、公開側の内容検証で拒否する
    m = json.loads((v / "manifest.json").read_text())
    m["sha256"] = {p.name: tg.sha256_file(p) for p in v.glob("tide_*.jsonl")}
    (v / "manifest.json").write_text(json.dumps(m))
    with pytest.raises(tg.TideGenerationError):
        publish_both(root)
    # validator: 不合格になり、その結果でも公開できない
    with patch.object(val, "_STATION_MASTER", root / "data_lake/registry/station_master.json"):
        assert not val.validate(n, v)
    with pytest.raises(tg.TideGenerationError, match="合格していません"):
        publish_both(root)
    assert live_files(root) == before and no_candidate_left(root)


# ── 公開・切り戻し ───────────────────────────────────────────────────────────

def test_publish_keeps_2026_bytes_and_adds_2027(root):
    before = live_files(root)
    res = publish_both(root)
    after = live_files(root)
    assert res["result"] == "PUBLISHED" and tg.annual_years(root / tg.RUNTIME_REL) == ["2026", "2027"]
    for n in ("tide_hourly_2026.jsonl", "tide_extremes_2026.jsonl"):
        assert after[n] == before[n]
    assert after["manifest_2026.json"] == before["manifest.json"]  # 従来の metadata も残る
    assert {"manifest_2027.json", "validation_report_2027.json"} <= set(after)
    for p in (root / tg.RUNTIME_REL).iterdir():
        assert p.stat().st_mode & 0o777 == 0o644
    assert (root / tg.RUNTIME_REL).stat().st_mode & 0o777 == 0o755
    assert publish_both(root)["result"] == "NOOP"


def test_dry_run_changes_nothing(root):
    d = root / tg.RUNTIME_REL
    before = sorted((p.name, p.read_bytes()) for p in d.iterdir())
    r = tg.TideGenerations(root).publish(["2026", "2027"], expected=pins(root), dry_run=True)
    assert r["result"] == "DRY_RUN_OK" and no_candidate_left(root)
    assert sorted((p.name, p.read_bytes()) for p in d.iterdir()) == before


def test_first_publish_requires_matching_baseline(root):
    before = live_files(root)
    with pytest.raises(tg.TideGenerationError, match="--expect-sha256"):
        tg.TideGenerations(root).publish(["2026", "2027"])
    with pytest.raises(tg.TideGenerationError, match="期待値と一致しません"):
        tg.TideGenerations(root).publish(["2026", "2027"], expected={**pins(root), "tide_hourly_2026.jsonl": "0" * 64})
    assert live_files(root) == before


@pytest.mark.parametrize("year", ["2026", "2027"])
def test_single_year_publish_is_refused(root, year):
    publish_both(root)
    before = live_files(root)
    with pytest.raises(tg.TideGenerationError, match="消えるため拒否"):
        tg.TideGenerations(root).publish([year])
    with pytest.raises(tg.TideGenerationError, match="消えるため拒否"):
        tg.TideGenerations(root).publish([year], replace_years=[year])
    assert live_files(root) == before


def test_refetched_year_only_changes_with_explicit_replace(root):
    publish_both(root)
    before = live_files(root)
    build_year(root, 2027, base=300)  # 2027 を取得し直した（内容が変わった）
    assert live_files(root) == before
    assert tg.TideGenerations(root).publish(["2026", "2027"])["result"] == "NOOP"
    assert tg.TideGenerations(root).publish(["2026", "2027"], replace_years=["2027"])["result"] == "PUBLISHED"
    after = live_files(root)
    assert after["tide_hourly_2027.jsonl"] != before["tide_hourly_2027.jsonl"]
    assert after["tide_hourly_2026.jsonl"] == before["tide_hourly_2026.jsonl"]


def test_correcting_one_file_of_a_published_year(root):
    """公開済み 2026 年の干満だけを原典どおりに直す（TIDE-2027-B-R1）。毎時潮位は 1 byte も変えず、修正前へ戻せる。"""
    d = root / "data_lake/validated/japan/tide/jma/2026"
    live = root / tg.RUNTIME_REL
    _edit(live / "tide_extremes_2026.jsonl", lambda ls: [ln.replace("T10:34:", "T10:00:") for ln in ls])  # 修正前の公開内容
    before = live_files(root)
    t = tg.TideGenerations(root)

    t.publish(["2026", "2027"], expected=pins(root))  # 明示しない限り、修正前の内容を引き継ぐ
    assert live_files(root)["tide_extremes_2026.jsonl"] == before["tide_extremes_2026.jsonl"]

    r = t.publish(["2026", "2027"], replace_years=["2026"])
    after = live_files(root)
    assert after["tide_extremes_2026.jsonl"] == (d / "tide_extremes_2026.jsonl").read_bytes() != before["tide_extremes_2026.jsonl"]
    assert after["tide_hourly_2026.jsonl"] == before["tide_hourly_2026.jsonl"]
    t.rollback(r["previous_generation"])
    assert live_files(root)["tide_extremes_2026.jsonl"] == before["tide_extremes_2026.jsonl"]
    t.rollback(r["generation_id"])
    assert live_files(root) == after


def test_correction_on_first_publish_from_legacy_layout(root):
    """従来の配置から 1 回の公開で「修正後 2026 + 2027」へ移り、修正前の一式へ戻せる（本番で想定する経路）。"""
    _edit(root / tg.RUNTIME_REL / "tide_extremes_2026.jsonl", lambda ls: [ln.replace("T10:34:", "T10:00:") for ln in ls])
    before = live_files(root)
    t = tg.TideGenerations(root)
    with pytest.raises(tg.TideGenerationError, match="--expect-sha256"):
        t.publish(["2026", "2027"], replace_years=["2026"])
    r = t.publish(["2026", "2027"], expected=pins(root), replace_years=["2026"])
    after = live_files(root)
    assert b"T10:34:" in after["tide_extremes_2026.jsonl"] and b"T10:00:" not in after["tide_extremes_2026.jsonl"]
    assert after["tide_hourly_2026.jsonl"] == before["tide_hourly_2026.jsonl"] and "tide_hourly_2027.jsonl" in after
    t.rollback(r["previous_generation"])
    assert live_files(root) == before


def test_leap_year_rollover_retires_old_year_explicitly(root):
    publish_both(root)
    build_year(root, 2028)
    r = tg.TideGenerations(root).publish(["2027", "2028"], retire_years=["2026"])
    assert r["stats"]["2028"]["hourly_records"] == 366 * 24 * len(STATIONS)
    assert tg.annual_years(root / tg.RUNTIME_REL) == ["2027", "2028"]


def test_tampered_live_year_is_refused(root):
    publish_both(root)
    _edit(root / tg.RUNTIME_REL / "tide_hourly_2026.jsonl", lambda ls: [ls[0].replace("100", "101")] + ls[1:])
    with pytest.raises(tg.TideGenerationError, match="記録と一致しません"):
        tg.TideGenerations(root).publish(["2026", "2027"])


def test_missing_station_needs_explicit_approval(root):
    _master(root, ("QS", "TK", "ZZ"))
    with pytest.raises(tg.TideGenerationError, match="ZZ"):
        publish_both(root)
    r = tg.TideGenerations(root).publish(["2026", "2027"], expected=pins(root), allow_missing_stations=["ZZ"])
    assert r["result"] == "PUBLISHED"


@pytest.mark.parametrize("target", ["_copy_verified", "verify_year", "_exchange"])
def test_failure_midway_keeps_live(root, monkeypatch, target):
    before = live_files(root)
    expected = pins(root)
    real, calls = getattr(tg, target), []

    def boom(*a, **k):
        calls.append(1)
        if len(calls) >= (1 if target == "_exchange" else 3):
            raise OSError(28, "No space left on device")
        return real(*a, **k)

    monkeypatch.setattr(tg, target, boom)
    with pytest.raises(OSError):
        tg.TideGenerations(root).publish(["2026", "2027"], expected=expected)
    assert live_files(root) == before and no_candidate_left(root)
    monkeypatch.setattr(tg, target, real)
    assert publish_both(root)["result"] == "PUBLISHED"


def test_concurrent_publish_is_refused(root):
    publish_both(root)
    a, b = tg.TideGenerations(root), tg.TideGenerations(root, lock_timeout_s=0.3)
    with a._locked():
        with pytest.raises(tg.TideGenerationError, match="busy"):
            b.publish(["2026", "2027"])
        with pytest.raises(tg.TideGenerationError, match="busy"):
            b.rollback(ra.generate_version_id())


def test_rollback_to_2026_only_and_forward_again(root):
    original = live_files(root)
    first = publish_both(root)
    both = live_files(root)
    t = tg.TideGenerations(root)
    assert t.rollback(first["previous_generation"])["years"] == ["2026"]
    assert live_files(root) == original
    assert t.rollback(first["generation_id"])["years"] == ["2026", "2027"]
    assert live_files(root) == both


def test_rollback_refuses_damaged_generation(root):
    first = publish_both(root)
    before = live_files(root)
    old = root / "data_runtime/backend/tide/.jma_generations" / first["previous_generation"]
    _edit(old / "tide_hourly_2026.jsonl", lambda ls: ls[:-1])
    with pytest.raises(tg.TideGenerationError, match="記録と一致しません"):
        tg.TideGenerations(root).rollback(first["previous_generation"])
    assert live_files(root) == before


def test_interrupted_after_swap_keeps_previous_generation(root):
    """切替直後・退避名への変更前に落ちても、次の操作で直前世代を見つけて戻せる。"""
    with patch.object(tg.TideGenerations, "_file_away", side_effect=OSError("killed")):
        first = publish_both(root)
    assert not no_candidate_left(root)
    assert tg.TideGenerations(root).rollback(first["previous_generation"])["years"] == ["2026"]


def test_cli(root):
    cli = [sys.executable, str(ROOT / "scripts/publish/publish_tide_generation.py"), "--project-root", str(root)]
    r = subprocess.run([*cli, "status"], capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout)["live_years"] == ["2026"]
    r = subprocess.run([*cli, "publish", "--years", "2027"], capture_output=True, text=True)
    assert r.returncode == 1 and r.stderr.startswith("FAIL:")


# ── tide_service からの見え方 ────────────────────────────────────────────────

def test_service_crosses_year_boundary_and_needs_reload(root, monkeypatch):
    monkeypatch.setattr(tide_service, "_RUNTIME_BASE", root / tg.RUNTIME_REL)
    monkeypatch.setattr(tide_service, "_STATION_MASTER", root / "data_lake/registry/station_master.json")
    for n, v in (("_stations", []), ("_hourly_index", {}), ("_extremes_index", {}), ("_loaded_year", None)):
        monkeypatch.setattr(tide_service, n, v)
    assert len(tide_service.get_hourly_data("TK", "2026-12-31")) == 24
    publish_both(root)
    assert tide_service.get_hourly_data("TK", "2027-01-01") == []  # 再読込まで旧世代のまま
    tide_service.reload()
    assert len(tide_service.get_hourly_data("TK", "2027-01-01")) == 24
    now = datetime.fromisoformat("2026-12-31T23:59:30+09:00")
    assert tide_service._get_current_tide_cm("TK", now) == 123
    assert tide_service._get_next_extreme("TK", now, "high")["time"] == "2027-01-01T10:34:00+09:00"
    assert tide_service._get_next_extreme("TK", now, "low")["time"] == "2027-01-01T04:21:00+09:00"
    assert tide_service._get_current_tide_cm("TK", datetime.fromisoformat("2027-01-01T00:00:00+09:00")) == 200


# ── 管理画面 pipeline / registry ─────────────────────────────────────────────

def _registry_tide() -> list:
    defs = json.loads((ROOT / "data_lake/registry/dataset_definitions.json").read_text(encoding="utf-8"))
    return [d for d in defs if d["category"] == "tide"]


def test_registry_definitions():
    defs = {d["extra_attrs"]["year"]: d for d in _registry_tide()}
    assert {"2026", "2027"} <= set(defs)
    for y, d in defs.items():
        assert d["dataset_id"] == f"TIDE-JMA-JAPAN-{y}-001"
        assert d["auto_deploy"] is False and d["deploy_mode"] == "annual_generation"
        assert all(d[k].endswith(f"/{y}") for k in
                   ("raw_storage_path", "normalized_storage_path", "validated_storage_path"))


@pytest.mark.parametrize("overrides", [
    {},
    {"deploy_mode": "replace_dir", "auto_deploy": True},   # 古い registry のまま動いた場合
    {"deploy_mode": "copy_file"},
    {"downloader_name": None, "transformer_name": None, "validator_name": None,   # pipeline 名が違う定義
     "deploy_mode": "replace_dir"},
    {"downloader_name": None, "transformer_name": None, "validator_name": None,   # 親 directory を置き換える定義
     "deploy_mode": "replace_dir", "runtime_path": "data_runtime/backend/tide"},
])
@pytest.mark.parametrize("action", ["deploy", "rollback"])
@pytest.mark.parametrize("year", ["2026", "2027"])
def test_admin_pipeline_never_touches_shared_runtime(root, overrides, action, year):
    from app.services import pipeline_service as ps
    publish_both(root)
    before = live_files(root)
    d = next(d for d in _registry_tide() if d["extra_attrs"]["year"] == year)
    defn = DatasetDefinition(**{**d, **overrides})
    backup = root / "data_runtime/backend/tide/jma.backup"
    backup.mkdir()
    state = DatasetState(dataset_id=defn.dataset_id, backup_path=str(backup),
                         current_validated_path=str(root / defn.validated_storage_path))
    jm, ss = Mock(), Mock()
    with patch.object(ps, "_PROJECT_ROOT", root):
        fn = ps.run_deploy if action == "deploy" else ps.run_rollback
        asyncio.run(fn(Mock(job_id="j", actor_id=None, request_id=None), defn, state, jm, ss))
    assert any(c.kwargs.get("error_code") == tg.BLOCK_CODE for c in jm.update.call_args_list)
    assert live_files(root) == before


@pytest.mark.parametrize("action", ["deploy_dataset", "rollback_dataset"])
def test_admin_api_refuses(action):
    from app.api import admin_datasets as api
    defn = DatasetDefinition(**_registry_tide()[0])
    ds, ss, jm = Mock(), Mock(), Mock()
    ds.get.return_value = defn
    ss.init_from_definition.return_value = DatasetState(dataset_id=defn.dataset_id, is_deployable=True,
                                                        backup_path="/x")
    jm.has_running_job.return_value = False
    with patch.object(api, "get_definition_service", return_value=ds), \
         patch.object(api, "get_state_service", return_value=ss), \
         patch.object(api, "get_job_manager", return_value=jm):
        res = asyncio.run(getattr(api, action)(defn.dataset_id, Mock(), principal=Mock(actor_id="op")))
    assert json.loads(res.body)["error_code"] == tg.BLOCK_CODE
    jm.create.assert_not_called()


def test_fetch_pipeline_stops_before_runtime(root):
    """取得→正規化→検証の実 pipeline を 2027 で通しても、公開中の directory は変わらない。"""
    from app.services import pipeline_service as ps
    publish_both(root)
    before = live_files(root)
    defn = DatasetDefinition(**next(d for d in _registry_tide() if d["extra_attrs"]["year"] == "2027"))
    raw = root / defn.raw_storage_path
    raw.mkdir(parents=True)
    for c in STATIONS:
        (raw / f"h{c}.txt").write_text(raw_text(c, 2027, base=300))
    for sub in ("scripts/normalize/normalize_tide_jma.py", "scripts/validate/validate_tide_jma.py"):
        (root / sub).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / sub, root / sub)
    from app.services.dataset_state_service import DatasetStateService
    from app.models.admin_dataset import StorageStatus
    ss = Mock()
    ss.update_deployable.side_effect = lambda s, d: DatasetStateService.update_deployable(ss, s, d)
    state = DatasetState(dataset_id=defn.dataset_id, current_raw_path=str(raw), storage_status=StorageStatus.stored)
    jm = Mock()
    with patch.object(ps, "_PROJECT_ROOT", root), patch.object(ps, "_SCRIPTS_DIR", root / "scripts"):
        asyncio.run(ps._run_post_ingest_pipeline(Mock(job_id="j", actor_id=None, request_id=None),
                                                 defn, state, jm, ss))
    assert state.is_deployable and state.deploy_status == DeployStatus.deployable
    assert '"tide_cm": 300' in (root / defn.validated_storage_path / "tide_hourly_2027.jsonl").read_text()[:200]
    assert live_files(root) == before


def test_state_inference_is_per_year(root):
    from app.services import dataset_state_service as dss
    svc = dss.DatasetStateService.__new__(dss.DatasetStateService)
    defs = {d["extra_attrs"]["year"]: DatasetDefinition(**d) for d in _registry_tide()}
    with patch.object(dss, "_PROJECT_ROOT", root):
        got = {y: svc._infer_state_from_filesystem(defs[y]).deploy_status for y in ("2026", "2027")}
    assert got == {"2026": DeployStatus.deployed, "2027": DeployStatus.deployable}
