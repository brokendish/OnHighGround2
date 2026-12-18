"""
潮位の読み込みと世代切り替えの競合（TIDE-2027-C-R1 / C-F01）。1 回の読み込み・1 つの応答は必ず 1 つの世代だけでできる。

偶然に頼らず、読み込みが file system に触れる直前の全地点（audit hook）と JSONL を読む途中で、実際の公開処理による
切り替えを割り込ませ、cache 全体が「旧世代そのもの」か「新世代そのもの」であることを確認する。
Linux では実 syscall（run_linux_contract.sh）、macOS では切替の 1 手だけ test double（test_tide_annual_update.py と同じ）。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tide_annual_update import _edit, _swap_double, build_year, prepared  # noqa: E402,F401
from app.api import live_tide, tide  # noqa: E402
from app.services import tide_generation as tg, tide_service as svc  # noqa: E402

_probe = None  # 読み込み中の file system 操作の直前に呼ぶ関数（audit hook は外せないので中身を差し替える）


def _audit(event, args):
    if _probe is not None and event in ("open", "os.listdir", "os.scandir"):
        _probe()


sys.addaudithook(_audit)


class At:
    """with の中で、この thread の n 回目の操作の直前に action を 1 回だけ実行する（n=None なら数えるだけ）。"""

    def __init__(self, n=None, action=None):
        self.n, self.action, self.count, self.fired, self._busy = n, action, 0, False, False
        self._thread = threading.get_ident()

    def __call__(self):
        if self._busy or threading.get_ident() != self._thread:
            return
        if self.count == self.n:
            self._busy = True
            try:
                self.action()
                self.fired = True
            finally:
                self._busy = False
        self.count += 1

    def __enter__(self):
        global _probe
        _probe = self
        return self

    def __exit__(self, *exc):
        global _probe
        _probe = None


def clear_cache():
    svc._stations, svc._hourly_index, svc._extremes_index, svc._loaded_year, svc._failed = [], {}, {}, None, None


def cached():
    return svc._hourly_index, svc._extremes_index, svc._loaded_year


@pytest.fixture(scope="module")
def two_generations(prepared, tmp_path_factory):  # noqa: F811
    """旧 = 2026 年だけ（従来の配置から登録）、新 = 内容の違う 2026 年 + 2027 年。公開中は旧。"""
    root = tmp_path_factory.mktemp("race") / "p"
    shutil.copytree(prepared, root)
    with pytest.MonkeyPatch.context() as mp:
        if sys.platform != "linux":
            mp.setattr(tg, "_exchange", _swap_double)
        _edit(root / tg.RUNTIME_REL / "tide_extremes_2026.jsonl", lambda ls: [x.replace("163", "111") for x in ls])
        build_year(root, 2026, base=300)
        t = tg.TideGenerations(root)
        pins = {p.name: tg.sha256_file(p) for p in t.live.glob("tide_*.jsonl")}
        r = t.publish(["2026", "2027"], expected=pins, replace_years=["2026"])
        t.rollback(r["previous_generation"])
    return root, r["previous_generation"], r["generation_id"]


class Env:
    def __init__(self, root, old, new):
        self.t, self.old, self.new = tg.TideGenerations(root), old, new
        self.data = {}

    def switch(self, generation=None):
        live = (tg.read_generation(self.t.live) or {}).get("generation_id")
        target = generation or (self.new if live == self.old else self.old)
        if target != live:
            self.t.rollback(target)


@pytest.fixture
def env(two_generations, tmp_path, monkeypatch):
    src, old, new = two_generations
    root = tmp_path / "p"
    shutil.copytree(src, root)
    if sys.platform != "linux":
        monkeypatch.setattr(tg, "_exchange", _swap_double)
    monkeypatch.setattr(svc, "_RUNTIME_BASE", root / tg.RUNTIME_REL)
    monkeypatch.setattr(svc, "_STATION_MASTER", root / "data_lake/registry/station_master.json")
    monkeypatch.setattr(svc, "_RETRY_AFTER_S", 0.0, raising=False)
    e = Env(root, old, new)
    for g in (new, old):
        e.switch(g)
        clear_cache()
        svc.get_stations()
        e.data[g] = cached()
    assert e.data[old][0] != e.data[new][0] and e.data[old][1] != e.data[new][1]
    clear_cache()
    yield e
    clear_cache()


def which(env) -> str:
    """今の cache がどちらの世代そのものか。混在・部分読み込みなら失敗する。"""
    got = cached()
    hit = [g for g in (env.old, env.new) if got == env.data[g]]
    assert hit, (f"世代が混在: hourly 2027={any('2027-01-01' in r['datetime'] for r in got[0].get('TK', []))} "
                 f"extremes 2027={any('2027-01-01' == r['date'] for r in got[1].get('TK', []))}")
    return hit[0]


# ── 読み込みと切り替えの競合 ──────────────────────────────────────────────────

@pytest.mark.parametrize("direction", ["publish", "rollback"])
def test_switch_before_every_filesystem_step(env, direction):
    start = env.old if direction == "publish" else env.new
    env.switch(start)
    with At() as n:
        svc.get_stations()
    assert n.count >= 4
    for i in range(n.count):
        env.switch(start)
        clear_cache()
        with At(i, env.switch) as at:
            svc.get_stations()
        assert at.fired
        assert which(env) != start  # 全 file を開き終える前に切り替わったら、切り替え後の一式を読む


@pytest.mark.parametrize("direction", ["publish", "rollback"])
def test_switch_while_reading_lines(env, monkeypatch, direction):
    start = env.old if direction == "publish" else env.new
    real = json.loads
    lines = sum(len(x) for part in env.data[start][:2] for x in part.values())
    for at in (10, lines // 3, lines * 2 // 3, lines - 1):
        env.switch(start)
        clear_cache()
        state = {"n": 0}

        def loads(*a, **k):
            state["n"] += 1
            if state["n"] == at + 1:
                monkeypatch.setattr(json, "loads", real)
                env.switch()
            return real(*a, **k)

        monkeypatch.setattr(json, "loads", loads)
        svc.get_stations()
        monkeypatch.setattr(json, "loads", real)
        assert which(env) == start  # 読み始めた世代を最後まで読む


def test_generation_deleted_while_loading(env):
    """読み込み中に、固定した世代が退避され、さらに削除されても、どちらか一式になる。"""
    backup = env.t.base / "backup"
    with At() as n:
        svc.get_stations()
    for i in range(n.count):
        env.switch(env.old)
        clear_cache()
        shutil.copytree(env.t.live, backup)

        def switch_and_delete():
            env.switch()
            shutil.rmtree(env.t.store / env.old)

        with At(i, switch_and_delete):
            svc.get_stations()
        which(env)
        os.rename(backup, env.t.store / env.old)


# ── 同時要求・応答の一貫性 ────────────────────────────────────────────────────

def test_concurrent_first_requests_load_once(env, monkeypatch):
    loads, real = [], svc._load_runtime
    monkeypatch.setattr(svc, "_load_runtime", lambda: (loads.append(1), real())[1])
    gate = threading.Barrier(16)

    def call(_):
        gate.wait()
        return len(svc.get_hourly_data("TK", "2026-12-31")), svc.get_extremes_for_date("TK", "2026-12-31")

    with ThreadPoolExecutor(16) as ex:
        got = list(ex.map(call, range(16)))
    assert all(g == got[0] and g[0] == 24 for g in got) and len(loads) == 1
    assert which(env) == env.old


def _answers(env, generation):
    env.switch(generation)
    svc.reload()
    return (asyncio.run(tide.tide_hourly("TK", "2026-12-31")), asyncio.run(tide.get_tide_current(36.0, 139.0)),
            asyncio.run(live_tide.live_tide_station_detail("TK")))


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.fromisoformat("2026-12-31T12:00:00+09:00").astimezone(tz)


@pytest.mark.parametrize("start", ["old", "new"])
def test_reload_at_every_step_of_a_response(env, monkeypatch, start):
    for m in (svc, tide, live_tide):
        monkeypatch.setattr(m, "datetime", _Clock)
    first, second = (env.old, env.new) if start == "old" else (env.new, env.old)
    want = {g: _answers(env, g) for g in (env.old, env.new)}
    assert all(a != b for a, b in zip(want[env.old], want[env.new]))
    state = {}

    def reload_at(fn):  # 応答の組み立てで呼ばれる関数の i 回目の直前に、切り替え + 再読込を入れる
        def wrapped(*a, **k):
            state["n"] += 1
            if state["n"] == state["at"]:
                th = threading.Thread(target=lambda: (env.switch(second), svc.reload()))
                th.start()
                th.join()
            return fn(*a, **k)
        return wrapped

    for mod, names in ((tide, ("get_hourly_data", "get_extremes_for_date")),
                       (svc, ("_get_current_tide_cm", "_get_next_extreme")),
                       (live_tide, ("get_station_meta", "has_station_data", "get_hourly_data", "get_extremes_for_date",
                                    "_get_current_tide_cm", "_get_next_extreme"))):
        for n in names:
            monkeypatch.setattr(mod, n, reload_at(getattr(mod, n)))
    calls = (lambda: tide.tide_hourly("TK", "2026-12-31"), lambda: tide.get_tide_current(36.0, 139.0),
             lambda: live_tide.live_tide_station_detail("TK"))
    for which_api, call in enumerate(calls):
        state.update(n=0, at=-1)
        asyncio.run(call())
        steps = state["n"]
        assert steps >= 2
        for i in range(1, steps + 1):
            state.update(n=0, at=-1)
            env.switch(first)
            svc.reload()
            state.update(n=0, at=i)
            got = asyncio.run(call())
            assert got in (want[env.old][which_api], want[env.new][which_api]), f"応答内で世代が混在: api={which_api} step={i}"


def test_readers_stay_consistent_under_repeated_switch_and_reload(env):
    ok = [{json.dumps(a, sort_keys=True) for a in (env.data[g][0]["TK"][:24], env.data[g][1]["TK"][0])} for g in (env.old, env.new)]
    stop, errors, n = threading.Event(), [], [0]

    def reader():
        while not stop.is_set():
            r = asyncio.run(tide.tide_hourly("TK", "2026-01-01"))
            n[0] += 1
            if {json.dumps(r["records"], sort_keys=True), json.dumps(r["extremes"], sort_keys=True)} not in ok:
                errors.append(r)

    ts = [threading.Thread(target=reader) for _ in range(4)]
    for th in ts:
        th.start()
    for _ in range(6):
        env.switch()
        svc.reload()
    stop.set()
    for th in ts:
        th.join()
    assert not errors and n[0] > 20


# ── 失敗時 ───────────────────────────────────────────────────────────────────

def _break(env, how):
    if how == "line":  # 大きさは同じまま 1 行を壊す
        p = env.t.live / "tide_extremes_2026.jsonl"
        p.write_bytes(p.read_bytes()[:-2] + b"x\n")
    elif how == "size":
        p = env.t.live / "tide_hourly_2026.jsonl"
        p.write_bytes(b"".join(p.read_bytes().splitlines(True)[:-1]))
    elif how == "missing_extremes":
        (env.t.live / tg.GENERATION_FILE).unlink()
        (env.t.live / "tide_extremes_2026.jsonl").unlink()
    elif how == "no_directory":
        os.rename(env.t.live, env.t.base / "away")


@pytest.mark.parametrize("how", ["line", "size", "missing_extremes", "no_directory"])
def test_failed_load_is_never_cached_and_reload_keeps_the_good_cache(env, how):
    svc.get_stations()
    good = cached()
    _break(env, how)
    with pytest.raises(Exception):
        svc.reload()
    assert cached() == good and len(svc.get_hourly_data("TK", "2026-12-31")) == 24  # 再読込の失敗

    clear_cache()  # 正常な cache が無いとき: 「データなし」で応答し、確定しない
    assert asyncio.run(tide.tide_hourly("TK", "2026-12-31")) == {"station": "TK", "date": "2026-12-31", "records": [], "extremes": None}
    assert asyncio.run(tide.get_tide_current(36.0, 139.0))["available"] is False
    assert [s["has_data"] for s in svc.get_stations()] == [False, False]
    assert cached() == ({}, {}, None)

    if how == "no_directory":
        os.rename(env.t.base / "away", env.t.live)
    env.switch(env.new)  # 正常な世代になれば、再起動なしで回復する
    svc.get_stations()
    assert which(env) == env.new


def test_broken_generation_is_not_reread_on_every_request(env, monkeypatch):
    monkeypatch.setattr(svc, "_RETRY_AFTER_S", 60.0)
    _break(env, "line")
    reads, real = [], svc._read_index
    monkeypatch.setattr(svc, "_read_index", lambda *a: (reads.append(1), real(*a))[1])
    for _ in range(5):
        assert svc.get_hourly_data("TK", "2026-12-31") == []
    assert len(reads) == 2  # 1 回分（hourly と extremes）
    env.switch(env.new)  # 別の世代はすぐ読む
    assert len(svc.get_hourly_data("TK", "2027-01-01")) == 24


def test_open_files_are_closed(env):
    fds = "/proc/self/fd" if sys.platform == "linux" else "/dev/fd"
    before = len(os.listdir(fds))
    for _ in range(3):
        svc.reload()
    _break(env, "line")
    for _ in range(3):
        with pytest.raises(Exception):
            svc.reload()
    assert len(os.listdir(fds)) == before


def test_legacy_layout_and_read_only_directory(env):
    """generation.json が無い従来の配置を、書き込み権限なしで読める。"""
    (env.t.live / tg.GENERATION_FILE).unlink()
    for p in env.t.live.iterdir():
        p.chmod(0o444)
    env.t.live.chmod(0o555)
    try:
        svc.get_stations()
        assert which(env) == env.old
    finally:
        env.t.live.chmod(0o755)


# ── 地点マスターの異常・空の年度（TIDE-2027-C-R2） ────────────────────────────

_TK = {"station_code": "TK", "lat": 35.65, "lon": 139.77}
_BAD_MASTERS = {
    "broken_json": "[{", "empty_file": "", "not_utf8": b"\xff\xfe\x00", "missing": None, "empty_list": "[]", "not_list": '{"a": 1}', "null": "null",
    "not_objects": '["TK"]', "no_code": json.dumps([_TK, {"lat": 1, "lon": 1}]), "no_lat": json.dumps([{"station_code": "TK", "lon": 1}]),
    "text_lat": json.dumps([{**_TK, "lat": "35.65"}]), "nan_lon": json.dumps([{**_TK, "lon": float("nan")}]),
}


def _get_all():
    """全 API を実 router 経由で呼ぶ。未処理例外があればここで送出される。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(tide.router)
    app.include_router(live_tide.router)
    http = TestClient(app)
    got = {}
    for k, url in (("current", "/api/tide/current?lat=36&lon=139"), ("stations", "/api/tide/stations"),
                   ("hourly", "/api/tide/hourly?station=TK&date=2026-12-31"),
                   ("live", "/api/live/tide/stations"), ("detail", "/api/live/tide/stations/TK")):
        r = http.get(url)
        got[k] = (r.status_code, r.json())
    return got


def _assert_unavailable(got):
    assert got["current"] == (200, {"lat": 36.0, "lon": 139.0, "available": False, "source": "jma"})
    assert got["hourly"] == (200, {"station": "TK", "date": "2026-12-31", "records": [], "extremes": None})
    assert got["live"] == (200, {"count": 0, "stations": []})
    assert got["detail"][0] == 404


def _count_reads(monkeypatch):
    reads, real = [], svc._read_index
    monkeypatch.setattr(svc, "_read_index", lambda *a: (reads.append(1), real(*a))[1])
    return reads


@pytest.mark.parametrize("how", _BAD_MASTERS)
def test_bad_station_master_is_unavailable_not_500_and_never_cached(env, monkeypatch, how):
    svc.get_stations()
    good, master, text = (svc._stations, *cached()), svc._STATION_MASTER, svc._STATION_MASTER.read_text()
    monkeypatch.setattr(svc, "_LEGACY_STATION_MASTER", master.with_name("none.json"))
    bad = _BAD_MASTERS[how]
    master.unlink() if bad is None else master.write_bytes(bad if isinstance(bad, bytes) else bad.encode())

    with pytest.raises(Exception):
        svc.reload()
    assert (svc._stations, *cached()) == good  # 正常な cache は維持する
    assert _get_all()["detail"][0] == 200

    clear_cache()
    reads = _count_reads(monkeypatch)
    for _ in range(5):
        got = _get_all()
        _assert_unavailable(got)
        assert got["stations"] == (200, {"stations": []})
    assert reads == [] and (svc._stations, *cached()) == ([], {}, {}, None)  # JSONL の解析は 1 回も始めない

    master.write_text(text)
    assert _get_all()["detail"][0] == 200 and which(env) == env.old  # 再起動なしで回復


@pytest.mark.parametrize("year", ["2026", "2027", "both"])
@pytest.mark.parametrize("content", [b"", b"\n\n"])
def test_empty_hourly_is_unavailable_kept_out_of_cache_and_not_reread(env, monkeypatch, year, content):
    env.switch(env.new)
    svc.get_stations()
    good = cached()
    saved = {p: p.read_bytes() for p in env.t.live.glob(f"tide_hourly_{'*' if year == 'both' else year}.jsonl")}
    gen = env.t.live / tg.GENERATION_FILE
    saved[gen] = gen.read_bytes()
    g = json.loads(saved[gen])
    for p in saved:
        if p != gen:
            p.write_bytes(content)
            g["files"][p.name]["bytes"] = len(content)
    gen.write_text(json.dumps(g))  # 大きさの照合は通る状態にする

    with pytest.raises(svc.TideLoadError):
        svc.reload()
    assert cached() == good and len(svc.get_hourly_data("TK", "2026-12-31")) == 24

    clear_cache()
    now = [1000.0]
    monkeypatch.setattr(svc, "_RETRY_AFTER_S", 5.0)
    monkeypatch.setattr(svc.time, "monotonic", lambda: now[0])
    reads = _count_reads(monkeypatch)
    svc.get_stations()
    assert len(reads) == 1  # 毎時で失敗し、干満は読まない
    got = [svc.get_tide_info(36.0, 139.0) for _ in range(20)] + [svc.get_hourly_data("TK", "2026-12-31")]
    assert got == [{"available": False, "source": "jma"}] * 20 + [[]]
    assert len(reads) == 1 and cached() == ({}, {}, None)
    assert [s["has_data"] for s in svc.get_stations()] == [False, False]

    for p, b in saved.items():
        p.write_bytes(b)
    now[0] += 5.1
    svc.get_stations()
    assert which(env) == env.new  # 同じ directory のまま直しても、待機後に再起動なしで回復
