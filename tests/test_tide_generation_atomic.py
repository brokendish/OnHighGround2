"""
潮位世代の切替が本番の syscall（renameat2 RENAME_EXCHANGE）で原子的であること。Linux 専用。
macOS からは scripts/test/run_linux_contract.sh で Linux container 内に委譲して実行する。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import linux_contract  # noqa: E402
from test_tide_annual_update import (  # noqa: E402,F401
    live_files, pins, prepared, publish_both, root, tg,
)


def test_reader_never_sees_missing_directory(root, tmp_path):
    if not linux_contract.run_natively_or_in_linux(__file__, "test_reader_never_sees_missing_directory", tmp_path):
        return
    first = publish_both(root)
    live, stop, seen, problems = root / tg.RUNTIME_REL, threading.Event(), set(), []

    def reader():
        while not stop.is_set():
            try:
                names = frozenset(n for n in os.listdir(live) if n.startswith("tide_"))
                seen.add(names)
                (live / "tide_hourly_2026.jsonl").stat()
            except OSError as exc:
                problems.append(repr(exc))

    th = threading.Thread(target=reader)
    th.start()
    t = tg.TideGenerations(root)
    try:
        for i in range(10):
            t.rollback(first["previous_generation"] if i % 2 == 0 else first["generation_id"])
    finally:
        stop.set()
        th.join()
    assert problems == []
    assert {len(s) for s in seen} == {2, 4}  # 旧世代一式か新世代一式のどちらかだけ


def test_sigkill_during_publish_keeps_a_complete_generation(root, tmp_path):
    if not linux_contract.run_natively_or_in_linux(
            __file__, "test_sigkill_during_publish_keeps_a_complete_generation", tmp_path):
        return
    before = live_files(root)
    code = f"""
import os, signal, sys
from pathlib import Path
sys.path.insert(0, {str(Path(tg.__file__).resolve().parents[2])!r})
from app.services import tide_generation as tg
step = sys.argv[1]
real = getattr(tg, step)
def die(*a, **k):
    if step == "_exchange":
        real(*a, **k)
    os.kill(os.getpid(), signal.SIGKILL)
setattr(tg, step, die)
tg.TideGenerations(Path({str(root)!r})).publish(["2026", "2027"], expected={pins(root)!r})
"""
    for step in ("_copy_verified", "verify_generation"):  # 切替前に落ちる
        r = subprocess.run([sys.executable, "-c", code, step])
        assert r.returncode == -signal.SIGKILL
        assert live_files(root) == before
    r = subprocess.run([sys.executable, "-c", code, "_exchange"])  # 切替直後に落ちる
    assert r.returncode == -signal.SIGKILL
    t = tg.TideGenerations(root)
    live = tg.verify_generation(t.live)
    assert live["years"] == ["2026", "2027"]
    assert t.rollback(live["previous_generation"])["years"] == ["2026"]  # lock も残らず、直前世代へ戻せる
    assert live_files(root) == before
