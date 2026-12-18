"""R-04: 候補の照合（工程 7 の candidate_sums）の後に候補が変わった場合の、公開 CLI の本体と工程 8 の照合の結果。合成データのみ。"""
import hashlib, json, shutil, sys
from pathlib import Path
import pytest
ROOT = Path(__file__).resolve().parents[4]; sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "backend")]
from test_tide_annual_update import _swap_double, build_year, prepared  # noqa: F401
from app.services import tide_generation as tg, tide_service as s

@pytest.fixture
def env(prepared, tmp_path, monkeypatch):  # noqa: F811
    root = tmp_path / "p"; shutil.copytree(prepared, root)
    if sys.platform != "linux": monkeypatch.setattr(tg, "_exchange", _swap_double)
    monkeypatch.setattr(s, "_RUNTIME_BASE", root / tg.RUNTIME_REL); monkeypatch.setattr(s, "_STATION_MASTER", root / "data_lake/registry/station_master.json")
    for k, v in (("_stations", []), ("_hourly_index", {}), ("_extremes_index", {}), ("_loaded_year", None), ("_failed", None)): monkeypatch.setattr(s, k, v)
    t = tg.TideGenerations(root); pins = {p.name: tg.sha256_file(p) for p in t.live.glob("tide_*.jsonl")}
    approved = {n: tg.sha256_file(p) for y in ("2026", "2027") for n, p in t._validated_files(y).items()}
    return root, t, lambda: t.publish(["2026", "2027"], expected=pins, replace_years=["2026"]), approved

def live(t): return {p.name: tg.sha256_file(p) for p in t.live.iterdir() if p.name.startswith(("tide_", "manifest_", "validation_report_"))}

def test_unchanged_candidate_matches(env):
    _, t, publish, approved = env
    assert publish()["result"] == "PUBLISHED" and live(t) == approved

def test_only_jsonl_changed_is_refused(env):
    root, t, publish, _ = env; before = live(t)
    p = t.validated / "2027/tide_hourly_2027.jsonl"; p.write_bytes(p.read_bytes() + b"\n")
    with pytest.raises(tg.TideGenerationError): publish()
    assert live(t) == before

@pytest.mark.parametrize("warm", [True, False])
def test_consistently_regenerated_candidate(env, warm):
    """整形・検証を丸ごとやり直した場合: CLI は公開し、工程 8 の全件照合だけが検出する。"""
    root, t, publish, approved = env
    if warm: s.get_stations()
    build_year(root, 2027, base=777)
    assert publish()["result"] == "PUBLISHED" and live(t) != approved  # 工程 8 で検出
    served = len(s.get_hourly_data("TK", "2027-06-01"))  # 工程 8 の前後に API 要求が来た場合
    assert served == (0 if warm else 24)  # cache が空なら、照合前の候補を読み込んで返す
