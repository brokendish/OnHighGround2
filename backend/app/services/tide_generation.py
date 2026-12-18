"""
tide_generation.py — 潮位表（年別 JSONL）の複数年度世代を、欠落時間なしで切り替える。

tide_service は data_runtime/backend/tide/jma/ 直下の tide_{hourly,extremes}_{year}.jsonl を
全年度まとめて読む。年度ごとの dataset が同じ directory を共有するため、1 年分の反映で directory ごと
置き換えると他の年度が消える。ここでは「公開する年度一式」を 1 つの世代として扱う。

  data_runtime/backend/tide/
    jma/                      公開中の世代（tide_service が読む。layout は従来どおり）
    .jma_generations/<id>/    退避済みの世代（切り戻し先）
    .jma.publish.lock         公開・切り戻しの排他

- 公開中の directory は変更せず、隣に候補を作り、全年度を検証してから renameat2(RENAME_EXCHANGE) で
  directory 同士を 1 syscall で入れ替える。途中で止まっても公開中は旧世代か新世代のどちらか一式になる。
- 公開済みの年度は公開中の file をそのまま引き継ぐ（--replace-year で明示した年度だけ差し替える）。
  指定年度に含まれない公開済み年度があれば拒否する（--retire-year で明示した場合だけ外す）。
- 世代の同一性は directory 名ではなく中の generation.json（全 file の sha256）で判定する。

hazard の versions / current（runtime_publish.py）は対象外の data なので使わず、lock・syscall・fsync の
低レベル処理（runtime_atomic.py）だけを共用する。Linux 専用（macOS には RENAME_EXCHANGE が無い）。
"""
from __future__ import annotations

import calendar
import ctypes
import json
import logging
import os
import re
import shutil
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from app.services import runtime_atomic as ra
from app.services.file_hash import sha256_file

logger = logging.getLogger(__name__)

RUNTIME_REL = Path("data_runtime/backend/tide/jma")
GENERATION_FILE = "generation.json"
_SCHEMA = "ohg2-tide-generation-1"
_ANNUAL_RE = re.compile(r"^tide_(hourly|extremes)_(\d{4})\.jsonl$")
_RENAME_EXCHANGE = 0x2
_DIR_MODE, _FILE_MODE = 0o755, 0o644  # 公開 open data。backend-public（別 uid）が読む
_MIN_FREE_BYTES = 512 * 1024 * 1024
_TIDE_SCRIPTS = {"download_tide_jma", "normalize_tide_jma", "validate_tide_jma"}

BLOCK_CODE = "TIDE_GENERATION_MANAGED"
BLOCK_USER_MESSAGE = "潮位表は複数年度を一括で公開するため、単年度の反映・戻しはここからできません。公開中のデータは変更していません。"
BLOCK_ACTION_MESSAGE = ("取得・検証までを管理画面で行い、operator が scripts/publish/publish_tide_generation.py で"
                        "全年度をまとめて公開してください（docs/operations/tide-annual-update.md）。")


class TideGenerationError(Exception):
    """公開・切り戻しの拒否または失敗。"""


# ── 管理画面 pipeline の guard ───────────────────────────────────────────────

def blocks_flat_publish(defn, project_root: Path) -> bool:
    """単年 dataset の反映・rollback が共有 directory を置き換える経路か（registry の設定値には依存しない）。

    潮位表の pipeline を使う dataset と、年度 file が公開されている directory に重なる runtime_path を対象にする。
    """
    if {defn.downloader_name, defn.transformer_name, defn.validator_name} & _TIDE_SCRIPTS:
        return True
    live = (project_root / RUNTIME_REL).resolve()
    target = (project_root / defn.runtime_path).resolve()
    overlaps = target == live or target in live.parents or live in target.parents
    return overlaps and bool(annual_years(live))


# ── 内容の検証 ───────────────────────────────────────────────────────────────

def annual_years(directory: Path) -> List[str]:
    """directory 直下にある年度（hourly / extremes のどちらかでもあれば含む）。"""
    if not directory.is_dir():
        return []
    return sorted({m.group(2) for p in directory.iterdir() if (m := _ANNUAL_RE.match(p.name))})


def _dates(year: str) -> List[str]:
    n = 366 if calendar.isleap(int(year)) else 365
    return [(date(int(year), 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]


def _records(path: Path):
    if not path.is_file():
        raise TideGenerationError(f"{path.name} がありません: {path.parent}")
    with path.open(encoding="utf-8") as f:
        for no, line in enumerate(f, 1):
            try:
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    raise ValueError("object ではない")
            except ValueError as exc:
                raise TideGenerationError(f"{path.name} line={no}: JSONL が壊れています: {exc}") from None
            yield no, rec


def verify_year(directory: Path, year: str) -> Dict[str, object]:
    """1 年度の 2 file が全地点・全日・全時刻で過不足なく揃っていることを確認する（逐次読み）。"""
    dates = _dates(year)
    slot = {f"{d}T{h:02d}:00:00+09:00": i * 24 + h for i, d in enumerate(dates) for h in range(24)}
    hours: Dict[str, bytearray] = {}
    hourly = f"tide_hourly_{year}.jsonl"
    for no, rec in _records(directory / hourly):
        station, when = rec.get("station"), rec.get("datetime")
        index = slot.get(when) if isinstance(when, str) else None
        if not isinstance(station, str) or not station or index is None or type(rec.get("tide_cm")) is not int:
            raise TideGenerationError(f"{hourly} line={no}: 不正な record: {rec}")
        seen = hours.setdefault(station, bytearray(len(slot)))
        if seen[index]:
            raise TideGenerationError(f"{hourly} line={no}: 重複 {station} {when}")
        seen[index] = 1
    if not hours:
        raise TideGenerationError(f"{hourly} が空です")
    for station, seen in sorted(hours.items()):
        if sum(seen) != len(slot):
            raise TideGenerationError(f"{hourly}: {station} の毎時潮位が {sum(seen)} 件（期待 {len(slot)} 件）")

    extremes = f"tide_extremes_{year}.jsonl"
    date_set, days, highs, lows = set(dates), set(), 0, 0
    for no, rec in _records(directory / extremes):
        try:
            station, day, high, low = rec["station"], rec["date"], rec["high_tides"], rec["low_tides"]
            ok = station in hours and day in date_set and (station, day) not in days and all(
                datetime.fromisoformat(t["time"]).utcoffset() == timedelta(hours=9)
                and t["time"][:10] == day and type(t["tide_cm"]) is int for t in high + low)
        except (KeyError, TypeError, ValueError):
            ok = False
        if not ok:
            raise TideGenerationError(f"{extremes} line={no}: 不正または重複した record: {str(rec)[:200]}")
        days.add((station, day))
        highs += len(high)
        lows += len(low)
    if len(days) != len(hours) * len(dates):
        raise TideGenerationError(f"{extremes}: {len(days)} 地点日（期待 {len(hours) * len(dates)}）")
    return {"stations": sorted(hours), "hourly_records": len(hours) * len(slot),
            "extremes_days": len(days), "high_tides": highs, "low_tides": lows}


def _hash_files(directory: Path) -> Dict[str, Dict[str, object]]:
    out = {}
    for p in sorted(directory.iterdir()):
        if p.name in (GENERATION_FILE, ".gitkeep"):
            continue
        if p.is_symlink() or not p.is_file():
            raise TideGenerationError(f"想定外の entry があります: {p}")
        out[p.name] = {"sha256": sha256_file(p), "bytes": p.stat().st_size}
    return out


def read_generation(directory: Path) -> Optional[dict]:
    path = directory / GENERATION_FILE
    if not path.is_file():
        return None
    try:
        gen = json.loads(path.read_text(encoding="utf-8"))
        ra.validate_version_id(gen["generation_id"])
        if gen["schema"] != _SCHEMA or not isinstance(gen["files"], dict):
            raise ValueError("schema 不一致")
    except (OSError, ValueError, KeyError, TypeError, ra.RuntimeAtomicError) as exc:
        raise TideGenerationError(f"{path} を読めません: {exc}") from None
    return gen


def verify_generation(directory: Path) -> dict:
    """generation.json に記録した file 一式と実体が完全に一致することを確認する。"""
    gen = read_generation(directory)
    if gen is None:
        raise TideGenerationError(f"{GENERATION_FILE} がありません: {directory}")
    actual = _hash_files(directory)
    if actual != gen["files"]:
        bad = sorted(n for n in set(actual) | set(gen["files"]) if actual.get(n) != gen["files"].get(n))
        raise TideGenerationError(f"世代 {gen['generation_id']} の内容が記録と一致しません: {', '.join(bad)}")
    return gen


# ── 低レベル操作 ─────────────────────────────────────────────────────────────

def _exchange(a: Path, b: Path) -> None:
    """2 つの directory を 1 syscall で入れ替える。非対応なら失敗する（代替手段は持たない）。"""
    ra._ensure_libc()
    if ra._libc.renameat2(ra.AT_FDCWD, os.fsencode(a), ra.AT_FDCWD, os.fsencode(b), _RENAME_EXCHANGE) != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"renameat2(RENAME_EXCHANGE) 失敗: {os.strerror(err)}", str(a))


def _write_file(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, _FILE_MODE)
    ra.fsync_path(tmp)
    os.replace(tmp, path)
    ra.fsync_path(path.parent)


def _copy_verified(src: Path, dest: Path, expected_sha: str) -> None:
    shutil.copyfile(src, dest)
    os.chmod(dest, _FILE_MODE)
    ra.fsync_path(dest)
    if sha256_file(dest) != expected_sha:
        raise TideGenerationError(f"copy 後の sha256 が一致しません: {src} -> {dest.name}")


class TideGenerations:
    def __init__(self, project_root: Path, lock_timeout_s: float = 5.0):
        self.live = project_root / RUNTIME_REL
        self.base = self.live.parent
        self.store = self.base / f".{self.live.name}_generations"
        self.lock_path = self.base / f".{self.live.name}.publish.lock"
        self.validated = project_root / "data_lake/validated/japan/tide/jma"
        registry = project_root / "data_lake/registry"
        self.station_master = next((p for p in (registry / "station_master.json",
                                                registry / "tide_station_master.json") if p.is_file()),
                                   registry / "station_master.json")
        self.lock_timeout_s = lock_timeout_s

    @contextmanager
    def _locked(self):
        if not self.base.is_dir():
            raise TideGenerationError(f"{self.base} がありません")
        st = self.base.stat()
        if os.geteuid() != st.st_uid:
            raise TideGenerationError(
                f"実行 uid={os.geteuid()} が {self.base} の所有者 uid={st.st_uid} と違います。"
                "所有者の違う file を混ぜないため中止しました")
        try:
            os.close(os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        try:
            lock = ra.WriterLock(self.lock_path, os.geteuid(), self.lock_path.stat().st_gid, self.lock_timeout_s)
            with lock:
                self.store.mkdir(exist_ok=True)
                os.chmod(self.store, _DIR_MODE)
                self._tidy_store()
                yield
        except ra.RuntimeAtomicError as exc:
            raise TideGenerationError(str(exc)) from exc

    def _tidy_store(self) -> None:
        """中断で残った directory を整理する。generation.json（候補の最後に書く）が無いものは公開された
        ことがない作りかけなので消し、あるものは世代 ID の名前に直す。"""
        for p in sorted(self.store.iterdir()):
            if not p.is_dir() or p.is_symlink():
                continue
            gen = read_generation(p)
            if gen is None and p.name.startswith(".candidate-"):
                shutil.rmtree(p)
                logger.warning("作りかけの候補を削除: %s", p)
            elif gen is not None and p.name != gen["generation_id"]:
                self._file_away(p, gen["generation_id"])

    def _file_away(self, path: Path, generation_id: str) -> None:
        dest = self.store / generation_id
        if dest.exists():
            logger.warning("世代 %s の directory 名を直せない（既存）: %s", generation_id, path)
            return
        os.rename(path, dest)
        ra.fsync_path(self.store)

    def generations(self) -> List[dict]:
        out = []
        if self.store.is_dir():
            for p in sorted(self.store.iterdir()):
                if p.is_dir() and (gen := read_generation(p)) is not None:
                    out.append({**gen, "path": str(p)})
        return out

    def status(self) -> dict:
        live = read_generation(self.live)
        return {"live_path": str(self.live), "live_years": annual_years(self.live),
                "live_generation": live["generation_id"] if live else None,
                "live_files": _hash_files(self.live) if self.live.is_dir() else {},
                "retained": [{k: g[k] for k in ("generation_id", "years", "created_at", "path")}
                             for g in self.generations()]}

    # ── 公開中の世代の確認 ────────────────────────────────────────────────────

    def _verified_live(self, expected: Dict[str, str]) -> Optional[dict]:
        """公開中の世代を検証する。generation.json が無い従来の配置は、呼び出し側が渡した sha256 と全年度 file が
        一致した場合だけ世代として扱う（登録は _activate の直前）。年度 file が無ければ None。"""
        years = annual_years(self.live)
        if not years:
            return None
        files = _hash_files(self.live)
        for name, sha in expected.items():
            if files.get(name, {}).get("sha256") != sha:
                raise TideGenerationError(
                    f"公開中の {name} の sha256 が期待値と一致しません: "
                    f"expected={sha} actual={files.get(name, {}).get('sha256')}")
        if read_generation(self.live) is not None:
            return verify_generation(self.live)
        unpinned = sorted(n for n in files if _ANNUAL_RE.match(n) and n not in expected)
        if unpinned:
            raise TideGenerationError(
                "公開中の世代に generation.json がありません。初回は基準の sha256 を --expect-sha256 で"
                f"全て指定してください: {', '.join(unpinned)}")
        stats = {y: verify_year(self.live, y) for y in years}
        return self._generation(files, stats, {y: "legacy" for y in years}, previous=None)

    @staticmethod
    def _generation(files, stats, source, previous) -> dict:
        return {"schema": _SCHEMA, "generation_id": ra.generate_version_id(),
                "created_at": datetime.now(timezone.utc).isoformat(), "previous_generation": previous,
                "years": sorted(stats), "year_source": source, "stats": stats, "files": files}

    # ── 公開 ─────────────────────────────────────────────────────────────────

    def _validated_files(self, year: str) -> Dict[str, Path]:
        """検証済み directory から公開する 1 年度分（公開名 → 元 file）。検証に合格した内容だけを使う。"""
        src = self.validated / year
        try:
            report = json.loads((src / "validation_report.json").read_text(encoding="utf-8"))
            manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
            passed = report["passed"] is True and report["year"] == year and manifest["year"] == year
            recorded = manifest["sha256"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TideGenerationError(f"{year} 年の検証結果を確認できません: {src}: {exc!r}") from None
        if not passed:
            raise TideGenerationError(f"{year} 年は検証に合格していません: {src}")
        out = {}
        for name in (f"tide_hourly_{year}.jsonl", f"tide_extremes_{year}.jsonl"):
            path = src / name
            if not path.is_file() or sha256_file(path) != recorded.get(name):
                raise TideGenerationError(f"{path} が検証時の sha256 と一致しません")
            out[name] = path
        out[f"manifest_{year}.json"] = src / "manifest.json"
        out[f"validation_report_{year}.json"] = src / "validation_report.json"
        return out

    def _carried_files(self, year: str) -> Dict[str, Path]:
        """公開中の年度をそのまま引き継ぐ。従来の配置の manifest.json / validation_report.json も年度名を付けて残す。"""
        out = {n: self.live / n for n in (f"tide_hourly_{year}.jsonl", f"tide_extremes_{year}.jsonl")}
        for stem in ("manifest", "validation_report"):
            named, old = self.live / f"{stem}_{year}.json", self.live / f"{stem}.json"
            if named.is_file():
                out[named.name] = named
            elif old.is_file():
                try:
                    same_year = json.loads(old.read_text(encoding="utf-8")).get("year") == year
                except (ValueError, AttributeError):
                    same_year = False
                if same_year:
                    out[named.name] = old
        return out

    def publish(self, years: Iterable[str], *, expected: Optional[Dict[str, str]] = None,
                replace_years: Iterable[str] = (), retire_years: Iterable[str] = (),
                allow_missing_stations: Iterable[str] = (), dry_run: bool = False) -> dict:
        years, replace, retire = sorted(set(years)), set(replace_years), set(retire_years)
        for y in [*years, *replace, *retire]:
            if not re.fullmatch(r"20\d{2}", y):
                raise TideGenerationError(f"不正な年度: {y!r}")
        if not years or replace - set(years) or retire & set(years):
            raise TideGenerationError("年度の指定が矛盾しています")

        with self._locked():
            live = self._verified_live(expected or {})
            live_years = set(annual_years(self.live))
            lost = live_years - set(years) - retire
            if lost:
                raise TideGenerationError(
                    f"公開中の {', '.join(sorted(lost))} 年が消えるため拒否しました（全年度を --years に指定してください）")
            carried = live_years & set(years) - replace

            plan: Dict[str, Path] = {}
            for y in years:
                plan.update(self._carried_files(y) if y in carried else self._validated_files(y))
            shas = {name: sha256_file(src) for name, src in plan.items()}
            if live is not None and shas == {n: f["sha256"] for n, f in live["files"].items()}:
                return {"result": "NOOP", "generation_id": live["generation_id"], "years": years}

            size = sum(p.stat().st_size for p in plan.values())
            ra.check_capacity_or_raise(self.base, size + _MIN_FREE_BYTES, None)
            candidate = self.store / f".candidate-{ra.generate_version_id()}"
            candidate.mkdir(mode=_DIR_MODE)
            swapped = False
            try:
                for name, src in plan.items():
                    _copy_verified(src, candidate / name, shas[name])
                stats = {y: verify_year(candidate, y) for y in years}
                self._check_stations(stats, set(allow_missing_stations))
                gen = self._generation(_hash_files(candidate), stats,
                                       {y: "carried" if y in carried else "validated" for y in years},
                                       live["generation_id"] if live else None)
                if dry_run:
                    return {"result": "DRY_RUN_OK", "years": years, "stats": _summary(stats), "files": gen["files"]}
                _write_file(candidate / GENERATION_FILE, json.dumps(gen, ensure_ascii=False, indent=2) + "\n")
                os.chmod(candidate, _DIR_MODE)
                verify_generation(candidate)
                if live is not None:
                    if read_generation(self.live) is None:  # 従来の配置: 記録だけを追加する（既存 file は変更しない）
                        _write_file(self.live / GENERATION_FILE, json.dumps(live, ensure_ascii=False, indent=2) + "\n")
                    verify_generation(self.live)  # 候補の作成中に公開中の file が変わっていないこと
                self._activate(candidate, gen["generation_id"])
                swapped = True
            finally:
                if not swapped and candidate.exists():
                    self._discard(candidate, live)
            return {"result": "PUBLISHED", "generation_id": gen["generation_id"], "years": years,
                    "previous_generation": gen["previous_generation"], "stats": _summary(stats),
                    "files": gen["files"]}

    def _discard(self, candidate: Path, live: Optional[dict]) -> None:
        """失敗した候補を消す。万一ここに直前の公開世代が入っている場合は消さない。"""
        try:
            gen = read_generation(candidate)
            if gen is None or live is None or gen["generation_id"] != live["generation_id"]:
                shutil.rmtree(candidate)
        except (OSError, TideGenerationError) as exc:
            logger.warning("候補を削除できません: %s: %s", candidate, exc)

    def _check_stations(self, stats: Dict[str, dict], allowed: set) -> None:
        try:
            expected = {s["station_code"] for s in json.loads(self.station_master.read_text(encoding="utf-8"))}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise TideGenerationError(f"地点マスターを読めません: {self.station_master}: {exc!r}") from None
        for s in stats.values():
            expected |= set(s["stations"])
        for y, s in stats.items():
            missing = expected - set(s["stations"]) - allowed
            if missing:
                raise TideGenerationError(
                    f"{y} 年に地点の欠落があります: {', '.join(sorted(missing))}"
                    "（廃止などの理由を確認できた地点だけ --allow-missing-station で指定できます）")

    def _activate(self, slot: Path, generation_id: str) -> None:
        """slot（検証済みの世代）を公開位置へ入れ、直前の世代を退避する。"""
        if not self.live.exists():
            os.rename(slot, self.live)
            ra.fsync_path(self.base)
            ra.fsync_path(self.store)
            return
        if not ra.same_device(slot, self.live):
            raise TideGenerationError("候補と公開位置の filesystem が違います")
        _exchange(slot, self.live)
        for d in (self.base, self.store):
            ra.fsync_path(d)
        now = read_generation(self.live)
        if now is None or now["generation_id"] != generation_id:
            raise TideGenerationError(f"切替後の世代が想定と違います（要確認）: {now and now['generation_id']}")
        old = read_generation(slot)
        if old is not None:
            try:
                self._file_away(slot, old["generation_id"])
            except OSError as exc:  # 切替は完了済み。名前は次回の _tidy_store が直す
                logger.warning("退避した世代の directory 名を直せません: %s: %s", slot, exc)

    # ── 切り戻し ─────────────────────────────────────────────────────────────

    def rollback(self, generation_id: str) -> dict:
        """退避済みの世代を公開位置へ戻す。現在の世代は退避され、再び戻せる。"""
        ra.validate_version_id(generation_id)
        with self._locked():
            slot = next((Path(g["path"]) for g in self.generations() if g["generation_id"] == generation_id), None)
            if slot is None:
                raise TideGenerationError(f"退避済みの世代がありません: {generation_id}")
            target = verify_generation(slot)
            for y in target["years"]:
                verify_year(slot, y)
            # 公開中の世代が壊れていても切り戻しは許す（壊れた世代は退避先に残る）
            try:
                previous = read_generation(self.live)
            except TideGenerationError:
                previous = None
            self._activate(slot, generation_id)
            return {"result": "ROLLED_BACK", "generation_id": generation_id, "years": target["years"],
                    "previous_generation": previous["generation_id"] if previous else None}


def _summary(stats: Dict[str, dict]) -> Dict[str, dict]:
    return {y: {**s, "stations": len(s["stations"])} for y, s in stats.items()}
