#!/usr/bin/env python3
"""Run pytest under a hard memory and wall-clock ceiling.

The TDD suite drives a real headless Chromium. A hung page, a leaked renderer
tree, or several mutation workers can balloon into gigabytes and take the host
down. This wrapper puts pytest in its own process group and polls the whole
tree; at the cap it kills the group (pytest plus every Chromium child) and
exits 137. At the wall-clock limit it exits 124.

    python3 scripts/run_tests.py                      # tests/tdd, quiet
    python3 scripts/run_tests.py -q -k sc_001         # extra pytest args
    MB_TEST_MEMORY_CAP_MB=1024 python3 scripts/run_tests.py

Environment:
    MB_TEST_MEMORY_CAP_MB  total RSS ceiling for the test tree (default 3072;
                           0 disables the ceiling)
    MB_TEST_TIMEOUT_S      wall-clock ceiling (default 1800; 0 disables)

Simultaneous invocations serialize on a lock file: a second run waits instead
of stacking a second browser suite on a loaded machine.
"""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CAP_MB = float(os.environ.get("MB_TEST_MEMORY_CAP_MB", "3072"))
TIMEOUT_S = float(os.environ.get("MB_TEST_TIMEOUT_S", "1800"))
POLL_S = 1.0
LOCK_PATH = Path(tempfile.gettempdir()) / "memory-browser-tests.lock"


def _process_table() -> dict[int, tuple[int, int]]:
    """pid -> (ppid, rss_kb) for every process; empty if ps fails."""
    try:
        result = subprocess.run(
            ["ps", "-Ao", "pid=,ppid=,rss="],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    table: dict[int, tuple[int, int]] = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            try:
                table[int(parts[0])] = (int(parts[1]), int(parts[2]))
            except ValueError:
                continue
    return table


def _tree_pids(root_pid: int, table: dict[int, tuple[int, int]]) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, (ppid, _rss) in table.items():
        children.setdefault(ppid, []).append(pid)
    found: list[int] = []
    stack = list(children.get(root_pid, []))
    while stack:
        pid = stack.pop()
        found.append(pid)
        stack.extend(children.get(pid, []))
    return found


def _tree_rss_mb(root_pid: int, table: dict[int, tuple[int, int]]) -> float:
    rss_kb = table.get(root_pid, (0, 0))[1]
    for pid in _tree_pids(root_pid, table):
        rss_kb += table.get(pid, (0, 0))[1]
    return rss_kb / 1024.0


def _acquire_run_lock():
    """Serialize whole runs: two suites each launching Chromium add up fast."""
    handle = open(LOCK_PATH, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(
            "run_tests: another capped run is active; waiting for it to finish...",
            flush=True,
        )
        fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def _kill_group(child: subprocess.Popen) -> None:
    pids = [] if child.poll() is not None else _tree_pids(child.pid, _process_table())
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=8.0)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def main() -> int:
    args = sys.argv[1:] or ["tests/tdd", "-q"]
    _lock = _acquire_run_lock()  # held until this process exits
    print(
        f"run_tests: memory ceiling {CAP_MB:.0f} MB, "
        f"wall-clock ceiling {TIMEOUT_S:.0f} s",
        flush=True,
    )
    child = subprocess.Popen(
        [sys.executable, "-m", "pytest", *args],
        start_new_session=True,  # own process group: kill it and all Chromium children
    )
    started = time.monotonic()
    peak_mb = 0.0
    try:
        while child.poll() is None:
            elapsed = time.monotonic() - started
            if TIMEOUT_S > 0 and elapsed > TIMEOUT_S:
                _kill_group(child)
                print(
                    f"run_tests: TIMEOUT after {elapsed:.0f} s; killed the test tree",
                    file=sys.stderr,
                    flush=True,
                )
                return 124
            if CAP_MB > 0:
                rss_mb = _tree_rss_mb(child.pid, _process_table())
                peak_mb = max(peak_mb, rss_mb)
                if rss_mb > CAP_MB:
                    _kill_group(child)
                    print(
                        f"run_tests: MEMORY CAP hit at {rss_mb:.0f} MB "
                        f"(ceiling {CAP_MB:.0f} MB); killed the test tree",
                        file=sys.stderr,
                        flush=True,
                    )
                    return 137
            time.sleep(POLL_S)
        if CAP_MB > 0:
            print(f"run_tests: peak test-tree RSS {peak_mb:.0f} MB", flush=True)
        return child.returncode
    except KeyboardInterrupt:
        _kill_group(child)
        raise
    finally:
        _lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
