"""
tide_service.py — 潮汐情報サービス（気象庁潮位表 runtime JSONL 参照）

deploy 済みの JSONL (data_runtime/backend/tide/jma/{year}/) を読み込み、
現在地から最寄観測地点の潮位情報を返す。

データが存在しない場合は available=False を返し、
アプリ本体・防災判断には影響させない。

公開処理（tide_generation.py）は runtime directory を世代ごと入れ替える。読み込みは directory を fd で固定し、
1 回の読み込みを 1 つの世代だけで完結させ、全て読み終えてから cache を一括で差し替える。
複数の関数を組み合わせて 1 つの応答を作る側は consistent_read() の中で呼ぶ。
"""
import json
import logging
import math
import os
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)

JST = timezone(timedelta(hours=9))

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_RUNTIME_BASE = _PROJECT_ROOT / "data_runtime" / "backend" / "tide" / "jma"
_STATION_MASTER = _PROJECT_ROOT / "data_lake" / "registry" / "station_master.json"
_LEGACY_STATION_MASTER = _PROJECT_ROOT / "data_lake" / "registry" / "tide_station_master.json"

_stations: list[dict] = []
_hourly_index: dict[str, list[dict]] = {}   # station_code → sorted hourly records
_extremes_index: dict[str, list[dict]] = {} # station_code → sorted extremes records
_loaded_year: Optional[str] = None

_ANNUAL_RE = re.compile(r"^tide_(hourly|extremes)_(.+)\.jsonl$")
_OPEN_ATTEMPTS = 3
_RETRY_AFTER_S = 5.0


class TideLoadError(RuntimeError):
    """1 世代分を揃えて読めなかった（cache は変更していない）。"""


class _View(NamedTuple):
    """ある時点の cache 一式。差し替えは新しい object で行うため、持っている間に中身は変わらない。"""
    stations: list
    hourly: dict
    extremes: dict
    year: Optional[str]


_load_lock = threading.Lock()   # 読み込みは同時に 1 つ（重複読み込みの防止）
_cache_lock = threading.Lock()  # cache 4 変数の一括差し替え・一括参照（読み込み中は持たない）
_pinned: ContextVar[Optional[_View]] = ContextVar("tide_pinned_view", default=None)
_failed: Optional[tuple] = None  # 読めなかった世代の (directory の ID, 時刻)。要求のたびに読み直さない


# ── ロード ────────────────────────────────────────────────────────────────────

def _load_stations() -> list[dict]:
    station_master = _STATION_MASTER if _STATION_MASTER.exists() else _LEGACY_STATION_MASTER
    if not station_master.exists():
        logger.warning("tide: station_master not found: %s", _STATION_MASTER)
        return []
    with station_master.open(encoding="utf-8") as f:
        stations = json.load(f)
    if not isinstance(stations, list) or not all(map(_is_station, stations)):
        raise TideLoadError("station_master の構造が不正（station_code / lat / lon を持つ地点の配列ではない）")
    return stations


def _is_station(s) -> bool:
    return (isinstance(s, dict) and isinstance(s.get("station_code"), str) and s["station_code"] != ""
            and type(s.get("lat")) in (int, float) and -90 <= s["lat"] <= 90
            and type(s.get("lon")) in (int, float) and -180 <= s["lon"] <= 180)


def _stations_or_empty() -> list[dict]:
    """読み込み失敗時の応答用。station_master 自体が失敗の原因でも例外を出さない。"""
    try:
        return _load_stations()
    except Exception:
        return []


def _open_generation() -> tuple[tuple, dict[str, dict]]:
    """公開中の directory を fd で固定し、中の年度 file を全て開く。戻り値は (directory の ID, 種別 → 年 → file)。

    path を毎回たどると、途中の切り替えで別世代の file を開いてしまう。fd は directory の実体を指すため、
    入れ替え（rename）の後も同じ世代を参照する。開き終えた file は、世代が削除されても最後まで読める。
    """
    files: dict[str, dict] = {"hourly": {}, "extremes": {}}
    dir_fd = os.open(_RUNTIME_BASE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        st, names = os.fstat(dir_fd), sorted(os.listdir(dir_fd))
        for name in names:
            if m := _ANNUAL_RE.match(name):
                files[m[1]][m[2]] = open(os.open(name, os.O_RDONLY, dir_fd=dir_fd), encoding="utf-8")
        if "generation.json" in names:
            with open(os.open("generation.json", os.O_RDONLY, dir_fd=dir_fd), encoding="utf-8") as f:
                recorded = {n: v["bytes"] for n, v in json.load(f)["files"].items() if _ANNUAL_RE.match(n)}
            actual = {f"tide_{kind}_{y}.jsonl": os.fstat(f.fileno()).st_size for kind in files for y, f in files[kind].items()}
            if recorded != actual:
                raise TideLoadError("generation.json の記録と file の構成が一致しない")
        if files["hourly"].keys() != files["extremes"].keys():
            raise TideLoadError(f"hourly と extremes の年度が揃っていない: { {k: list(v) for k, v in files.items()} }")
        return (st.st_dev, st.st_ino), files
    except BaseException:
        _close(files)
        raise
    finally:
        os.close(dir_fd)


def _open_live_generation() -> tuple[tuple, dict[str, dict]]:
    """全 file を開き終えた時点でまだ公開中だった世代を返す。

    途中で切り替わった世代は、退避先で削除されている最中かもしれないので使わず、今の世代で最初からやり直す。
    """
    for _ in range(_OPEN_ATTEMPTS):
        before, files = _live_id(), None
        try:
            directory, files = _open_generation()
        except (OSError, ValueError, KeyError, TideLoadError):
            if _live_id() == before:
                raise
        if files is not None:
            if _live_id() == directory:
                return directory, files
            _close(files)
    raise TideLoadError("世代の切り替えが続いているため読み込みを中止")


def _live_id() -> Optional[tuple]:
    try:
        st = os.stat(_RUNTIME_BASE)
    except FileNotFoundError:
        return None
    return st.st_dev, st.st_ino


def _close(files: dict[str, dict]) -> None:
    for by_year in files.values():
        for f in by_year.values():
            f.close()


def _read_index(files: dict, sort_key: str) -> dict[str, list[dict]]:
    """JSONL を地点別に読む。壊れた行・1 件も無い年度は例外にする（欠けたまま正常な cache にしない）。"""
    index: dict[str, list[dict]] = {}
    for year, f in files.items():
        empty = True
        for line in f:
            line = line.strip()
            if line:
                rec = json.loads(line)
                index.setdefault(rec["station"], []).append(rec)
                empty = False
        if empty:
            raise TideLoadError(f"{year} 年の JSONL が空")
    return {k: sorted(v, key=lambda r: r[sort_key]) for k, v in index.items()}


def _load_runtime() -> None:
    """公開中の 1 世代を読み、全て成功した場合だけ cache を差し替える。失敗時は例外（cache は元のまま）。"""
    global _stations, _hourly_index, _extremes_index, _loaded_year, _failed

    stations = _load_stations()
    if not stations:
        raise TideLoadError("station_master を読めない")
    directory, files = _open_live_generation()
    try:
        if _failed and _failed[0] == directory and time.monotonic() - _failed[1] < _RETRY_AFTER_S:
            raise TideLoadError("直前に読めなかった世代のため、再試行まで待機中")
        if not files["hourly"]:
            raise TideLoadError(f"no hourly JSONL found in {_RUNTIME_BASE}")
        year = min(files["hourly"])
        try:
            hourly = _read_index(files["hourly"], "datetime")
            extremes = _read_index(files["extremes"], "date")
        except Exception:
            _failed = (directory, time.monotonic())
            raise
    finally:
        _close(files)

    with _cache_lock:
        _stations, _hourly_index, _extremes_index, _loaded_year = stations, hourly, extremes, year
    _failed = None
    logger.info("tide runtime loaded year=%s stations=%d", year, len(hourly))


def _view() -> _View:
    """応答の組み立てに使う cache 一式を返す（必要なら読み込む）。"""
    if (pinned := _pinned.get()) is not None:
        return pinned
    if not _hourly_index:
        with _load_lock:
            if not _hourly_index:  # 待っている間に他の要求が読み終えていれば、それを使う
                try:
                    _load_runtime()
                except Exception as exc:
                    logger.warning("tide runtime load failed: %s: %s", type(exc).__name__, exc)
                    return _View(_stations or _stations_or_empty(), {}, {}, None)  # 「データなし」で応答し、cache には残さない
    with _cache_lock:
        return _View(_stations, _hourly_index, _extremes_index, _loaded_year)


@contextmanager
def consistent_read():
    """この中で呼ぶ関数は、途中で再読込が入っても同じ cache 一式を参照する（1 応答 = 1 世代）。"""
    token = _pinned.set(_view())
    try:
        yield
    finally:
        _pinned.reset(token)


# ── 地理計算 ─────────────────────────────────────────────────────────────────

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _nearest_station(lat: float, lon: float) -> Optional[dict]:
    """station_master から最寄地点を返す（データが存在する地点のみ）。"""
    view = _view()
    candidates = [s for s in view.stations if s["station_code"] in view.hourly]
    if not candidates:
        return None
    return min(candidates, key=lambda s: _haversine_km(lat, lon, s["lat"], s["lon"]))


# ── 潮位取得 ─────────────────────────────────────────────────────────────────

def _get_current_tide_cm(code: str, now: datetime) -> Optional[int]:
    hourly = _view().hourly.get(code, [])
    now_str = now.isoformat()[:16]  # "YYYY-MM-DDTHH:MM"
    for rec in hourly:
        if rec["datetime"][:16] == now_str:
            return rec.get("tide_cm")
    # 直前時刻にフォールバック
    now_hour = now.replace(minute=0, second=0, microsecond=0).isoformat()[:16]
    for rec in hourly:
        if rec["datetime"][:16] == now_hour:
            return rec.get("tide_cm")
    return None


def _get_next_extreme(
    code: str,
    now: datetime,
    extreme_type: str,
) -> Optional[dict]:
    """now 以降の次の満潮 ('high') または干潮 ('low') を返す。"""
    extremes = _view().extremes.get(code, [])
    now_iso = now.isoformat()

    for day_rec in extremes:
        day_str = day_rec.get("date", "")
        if day_str < now_iso[:10]:
            continue
        tides = day_rec.get("high_tides" if extreme_type == "high" else "low_tides", [])
        for t in tides:
            if t.get("time", "") > now_iso:
                remaining = int(
                    (datetime.fromisoformat(t["time"]) - now).total_seconds() / 60
                )
                return {
                    "time": t["time"],
                    "tide_cm": t.get("tide_cm"),
                    "remaining_minutes": max(0, remaining),
                }
    return None


# ── 公開 API ─────────────────────────────────────────────────────────────────

def get_tide_info(lat: float, lon: float) -> Optional[dict]:
    """
    現在地から最寄り地点の潮汐情報を返す。

    runtime JSONL が存在しない場合は available=False。
    """
    with consistent_read():
        return _tide_info(lat, lon)


def _tide_info(lat: float, lon: float) -> dict:
    view = _view()
    if not view.stations:
        logger.warning("tide: no stations loaded")
        return {"available": False, "source": "jma"}

    station = _nearest_station(lat, lon)
    if station is None:
        logger.warning("missing tide station lat=%s lon=%s", lat, lon)
        return {"available": False, "source": "jma"}

    now = datetime.now(JST)
    code = station["station_code"]
    dist_km = round(_haversine_km(lat, lon, station["lat"], station["lon"]), 1)

    current_tide_cm = _get_current_tide_cm(code, now)
    next_high = _get_next_extreme(code, now, "high")
    next_low = _get_next_extreme(code, now, "low")

    if current_tide_cm is None and next_high is None and next_low is None:
        return {"available": False, "source": "jma"}

    logger.info(
        "nearest tide station resolved station=%s name=%s dist_km=%s",
        code, station.get("station_name") or station.get("name"), dist_km,
    )

    return {
        "available": True,
        "station": {
            "id":          code,
            "name":        station.get("station_name") or station.get("name", code),
            "distance_km": dist_km,
            "lat":         station["lat"],
            "lon":         station["lon"],
        },
        "current_tide_cm": current_tide_cm,
        "next_high_tide":  next_high,
        "next_low_tide":   next_low,
        "source": "jma",
        "year":   view.year,
    }


def get_stations() -> list[dict]:
    """全観測地点一覧を返す（データあり地点のみ has_data=True）。"""
    view = _view()
    return [
        {
            "id": s["station_code"],
            "name": s.get("station_name") or s.get("name", s["station_code"]),
            "lat": s["lat"],
            "lon": s["lon"],
            "prefecture": s.get("prefecture", ""),
            "has_data": s["station_code"] in view.hourly,
        }
        for s in view.stations
    ]


def get_station_meta(station_code: str) -> Optional[dict]:
    """指定コードの観測点メタデータを返す（なければ None）。"""
    for s in _view().stations:
        if s.get("station_code") == station_code:
            return s
    return None


def has_station_data(station_code: str) -> bool:
    """指定コードの時系列データが存在するか返す。"""
    return station_code in _view().hourly


def get_hourly_data(station_code: str, date_str: str) -> list[dict]:
    """指定地点・日付の時間毎潮位データを返す。date_str: "YYYY-MM-DD"。"""
    records = _view().hourly.get(station_code, [])
    return [r for r in records if r.get("datetime", "").startswith(date_str)]


def get_extremes_for_date(station_code: str, date_str: str) -> Optional[dict]:
    """指定地点・日付の満干潮データを返す。date_str: "YYYY-MM-DD"。"""
    for rec in _view().extremes.get(station_code, []):
        if rec.get("date") == date_str:
            return rec
    return None


def reload() -> None:
    """runtime キャッシュを再ロードする（deploy 後ホットリロード用）。

    読み終えるまで今の cache で応答を続け、失敗時は今の cache を残して例外を返す。
    その代わり、読み込み中は新旧 2 つ分のメモリを使う。
    """
    global _failed
    with _load_lock:
        _failed = None
        _load_runtime()
