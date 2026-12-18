#!/usr/bin/env python3
"""
publish_tide_generation.py — 潮位表の複数年度世代の公開・切り戻し（operator 専用、Linux container 内で実行）。

手順・成功条件・中止条件は docs/operations/tide-annual-update.md。実装は backend/app/services/tide_generation.py。

    publish_tide_generation.py status
    publish_tide_generation.py publish --years 2026,2027 [--dry-run]
        [--expect-sha256 tide_hourly_2026.jsonl=<sha256> ...]   初回（generation.json が無い配置）は必須
        [--replace-year 2027] [--retire-year 2026] [--allow-missing-station XX]
    publish_tide_generation.py rollback --generation <id>

公開後は backend-public を再起動するまで API は旧世代を返す（process 内 cache）。
終了コード: 0 = 成功（変更なしを含む） / 1 = 拒否・失敗
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]  # container では /scripts の親 = /
for _p in (_ROOT / "backend", Path("/app")):
    if (_p / "app/services/tide_generation.py").is_file():
        sys.path.insert(0, str(_p))
        break

from app.services.tide_generation import TideGenerationError, TideGenerations  # noqa: E402


def _pins(values) -> dict:
    out = {}
    for v in values or []:
        name, sep, sha = v.partition("=")
        if not sep or len(sha) != 64 or set(sha) - set("0123456789abcdef"):
            raise TideGenerationError(f"--expect-sha256 は <file>=<sha256 64 桁> で指定してください: {v}")
        out[name] = sha
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="潮位表の複数年度世代の公開・切り戻し")
    ap.add_argument("--project-root", type=Path, default=_ROOT, help="data_runtime / data_lake の親")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("publish")
    p.add_argument("--years", required=True, help="公開する全年度（例 2026,2027）")
    p.add_argument("--expect-sha256", action="append", metavar="FILE=SHA256")
    p.add_argument("--replace-year", action="append", default=[], help="公開済みの年度を検証済みデータで差し替える")
    p.add_argument("--retire-year", action="append", default=[], help="公開済みの年度を外す")
    p.add_argument("--allow-missing-station", action="append", default=[], metavar="CODE")
    p.add_argument("--dry-run", action="store_true", help="候補の作成と検証だけを行い、切り替えない")
    r = sub.add_parser("rollback")
    r.add_argument("--generation", required=True)
    args = ap.parse_args()

    tg = TideGenerations(args.project_root)
    try:
        if args.cmd == "status":
            result = tg.status()
        elif args.cmd == "publish":
            result = tg.publish([y.strip() for y in args.years.split(",")], expected=_pins(args.expect_sha256),
                                replace_years=args.replace_year, retire_years=args.retire_year,
                                allow_missing_stations=args.allow_missing_station, dry_run=args.dry_run)
        else:
            result = tg.rollback(args.generation)
    except Exception as exc:  # noqa: BLE001 — 想定外も含め、失敗は必ず非 0 で返す
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
