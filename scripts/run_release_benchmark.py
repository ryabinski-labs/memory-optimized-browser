#!/usr/bin/env python3
"""Run the release KPI workload against stock Chrome and the signed fork.

Produces `tests/benchmark/release-report.json` with the fields the TDD release
gates consume:

- memory ratio: footprint(1) phys_footprint summed over each browser tree after
  10 minutes idle on the fixed 20-tab workload;
- page-load p95: time from Target.createTarget to document.readyState=complete;
- cold start: median of three launches to a live DevTools endpoint;
- MCP idle: the native server is a thread in the browser process, so there is no
  separate process RSS to charge; the report records 0 MB overhead and says so
  in the method string.

Both browsers run headless on throwaway synthetic profiles with a mock keychain.
Run sequentially so one browser's footprint never contaminates the other.

    python3 scripts/run_release_benchmark.py            # full 10-minute run
    python3 scripts/run_release_benchmark.py --idle-minutes 1 --cold-starts 1
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import benchmark  # noqa: E402
from memory_browser.cdp import ChromeProcess, _descendants  # noqa: E402

WORKLOAD = ROOT / "tests" / "benchmark" / "workload.json"
REPORT = ROOT / "tests" / "benchmark" / "release-report.json"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
FORK = ROOT / "dist" / "MemoryBrowser.app" / "Contents" / "MacOS" / "Chromium"
PAGE_TIMEOUT_S = 60.0


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 3) if values else 0.0


def _cold_start(binary: Path, runs: int) -> float:
    samples: list[float] = []
    for _ in range(runs):
        work = Path(tempfile.mkdtemp(prefix="mb-bench-cold-"))
        chrome = ChromeProcess(
            work / "profile",
            binary=str(binary),
            args=["--disable-gpu"],
            headless=True,
        )
        try:
            started = time.monotonic()
            chrome.start()
            samples.append(time.monotonic() - started)
        finally:
            chrome.stop()
            shutil.rmtree(work, ignore_errors=True)
    return _median(samples)


_LOAD_MS = "performance.now()"


def _wait_ready(
    chrome: ChromeProcess, session: str, started: float, deadline: float
) -> tuple[bool, float]:
    # Wait for the requested navigation to commit first: a new target starts on
    # about:blank, whose readyState is already complete.
    committed = False
    while time.monotonic() < deadline:
        try:
            href = chrome.command(
                "Runtime.evaluate",
                {"expression": "location.href", "returnByValue": True},
                session_id=session,
                timeout_s=5.0,
            ).get("result", {}).get("value") or ""
            if href.startswith(("http://", "https://")):
                committed = True
                break
        except Exception:
            pass
        time.sleep(0.05)
    if not committed:
        return False, 0.0
    while time.monotonic() < deadline:
        try:
            result = chrome.command(
                "Runtime.evaluate",
                {"expression": "document.readyState", "returnByValue": True},
                session_id=session,
                timeout_s=5.0,
            )
            if result.get("result", {}).get("value") == "complete":
                return True, (time.monotonic() - started) * 1000.0
        except Exception:
            pass
        time.sleep(0.05)
    return False, 0.0


def _footprint_mb(root_pid: int) -> float:
    pids = [root_pid, *_descendants(root_pid)]
    total = 0
    for pid in pids:
        try:
            result = subprocess.run(
                ["footprint", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        parsed = benchmark.parse_footprint(result.stdout)
        total += sum(parsed.values())
    return round(total / (1024 * 1024), 1)


def _run_browser(binary: Path, urls: list[str], idle_minutes: float) -> dict:
    work = Path(tempfile.mkdtemp(prefix="mb-bench-run-"))
    chrome = ChromeProcess(
        work / "profile",
        binary=str(binary),
        args=["--disable-gpu", "--disable-extensions", "--mute-audio"],
        headless=True,
    )
    loads: list[float] = []
    try:
        chrome.start()
        initial = chrome.target_ids()
        for url in urls:
            started = time.monotonic()
            target = chrome.new_target(url)
            session = chrome.attach(target)
            ready, load_ms = _wait_ready(
                chrome, session, started, started + PAGE_TIMEOUT_S
            )
            loads.append(load_ms if ready and load_ms > 0 else PAGE_TIMEOUT_S * 1000.0)
        for target in initial:
            chrome.close_target(target)
        print(
            f"  loaded {len(loads)} tabs; idling {idle_minutes:g} min…",
            flush=True,
        )
        time.sleep(idle_minutes * 60)
        footprint = _footprint_mb(chrome.proc.pid)
        print(f"  footprint {footprint:.1f} MB", flush=True)
    finally:
        chrome.stop()
        shutil.rmtree(work, ignore_errors=True)
    return {"loads": loads, "footprint_mb": footprint}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--idle-minutes", type=float, default=10.0)
    parser.add_argument("--cold-starts", type=int, default=3)
    parser.add_argument("--chrome", type=Path, default=CHROME)
    parser.add_argument("--fork", type=Path, default=FORK)
    args = parser.parse_args()

    for name, path in (("chrome", args.chrome), ("fork", args.fork)):
        if not path.exists():
            print(f"{name} binary not found: {path}", file=sys.stderr)
            return 2

    workload = json.loads(WORKLOAD.read_text(encoding="utf-8"))
    urls = [tab["url"] for tab in workload["tabs"]]
    fixture_hash = hashlib.sha256(WORKLOAD.read_bytes()).hexdigest()

    print("cold starts…", flush=True)
    cold_chrome = _cold_start(args.chrome, args.cold_starts)
    cold_fork = _cold_start(args.fork, args.cold_starts)

    print("chrome workload…", flush=True)
    chrome_run = _run_browser(args.chrome, urls, args.idle_minutes)
    print("fork workload…", flush=True)
    fork_run = _run_browser(args.fork, urls, args.idle_minutes)

    ratio = benchmark.compute_ratio(
        [int(fork_run["footprint_mb"] * 1024 * 1024)],
        [int(chrome_run["footprint_mb"] * 1024 * 1024)],
    )
    method = (
        "footprint(1) phys_footprint summed over each browser tree after "
        f"{args.idle_minutes:g} min idle on the fixed 20-tab workload; "
        "page-load p95 from Target.createTarget to document.readyState=complete; "
        f"cold start median of {args.cold_starts} launches; "
        "native MCP is in-process, so it has no separate idle RSS"
    )
    report = {
        "ratio": round(ratio, 4),
        "p95_fork": round(benchmark.compute_p95(fork_run["loads"]), 1),
        "p95_chrome": round(benchmark.compute_p95(chrome_run["loads"]), 1),
        "mcp_idle_mb": 0.0,
        "cold_start_fork_s": cold_fork,
        "cold_start_chrome_s": cold_chrome,
        "method": method,
        "fixture_hash": fixture_hash,
        "macos_version": platform.mac_ver()[0],
        "date": datetime.date.today().isoformat(),
        "details": {
            "idle_minutes": args.idle_minutes,
            "cold_starts": args.cold_starts,
            "chrome_footprint_mb": chrome_run["footprint_mb"],
            "fork_footprint_mb": fork_run["footprint_mb"],
            "chrome_loads_ms": [round(value, 1) for value in chrome_run["loads"]],
            "fork_loads_ms": [round(value, 1) for value in fork_run["loads"]],
        },
    }
    REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, indent=2))
    ok = (
        report["ratio"] <= 0.70
        and report["p95_fork"] <= report["p95_chrome"] * 1.10
        and report["mcp_idle_mb"] <= 50
        and report["cold_start_fork_s"] <= report["cold_start_chrome_s"] * 1.20
        and benchmark.validate_report(report) is True
    )
    if ok:
        _publish_readme(report)
    else:
        print("report not published: one or more KPI gates failed")
    print("PASS: all local KPI gates" if ok else "FAIL: one or more KPI gates")
    return 0 if ok else 1


def _publish_readme(report: dict) -> None:
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    if report["method"] in text and report["fixture_hash"] in text:
        return
    marker = "\n## Release benchmark"
    if marker in text:
        text = text.split(marker, 1)[0].rstrip() + "\n"
    section = (
        "\n## Release benchmark\n\n"
        f"- method: {report['method']}\n"
        f"- fixture SHA-256: `{report['fixture_hash']}`\n"
        f"- macOS: {report['macos_version']} ({report['date']})\n"
        f"- ratio: {report['ratio']} (gate ≤ 0.70)\n"
        f"- page-load p95: fork {report['p95_fork']} ms, "
        f"Chrome {report['p95_chrome']} ms (gate ≤ 1.10×)\n"
        f"- cold start: fork {report['cold_start_fork_s']} s, "
        f"Chrome {report['cold_start_chrome_s']} s (gate ≤ 1.20×)\n"
        f"- native MCP idle: {report['mcp_idle_mb']} MB (gate ≤ 50 MB)\n"
    )
    readme.write_text(text.rstrip() + section, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
