#!/usr/bin/env python3
"""Capture browser network requests and assert no blocked telemetry hosts.

Runs the signed/compiled fork headless on a synthetic profile with Chrome's
netlog, opens a fixed tab set, waits, then classifies every requested host
against the reference telemetry policy. Component-update hosts are allowed;
usage/variations hosts are not.

    python3 scripts/verify_network_capture.py --seconds 600
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import crypto, mcp, profile  # noqa: E402
from memory_browser.cdp import ChromeProcess  # noqa: E402

DEFAULT_BINARY = os.environ.get("MEMORY_BROWSER_BINARY") or str(
    Path(os.environ.get("MEMORY_BROWSER_CHROMIUM_DIR", Path.home() / "chromium-memorybrowser"))
    / "src/out/Release/Chromium.app/Contents/MacOS/Chromium"
)
DEFAULT_URLS = [
    "https://example.com/",
    "https://en.wikipedia.org/wiki/Chromium_(web_browser)",
    "https://github.com/chromium/chromium",
    "https://www.bbc.com/news",
    "https://www.reuters.com/",
    "https://developer.mozilla.org/en-US/docs/Web/JavaScript",
]
URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=DEFAULT_BINARY)
    parser.add_argument("--seconds", type=float, default=600)
    parser.add_argument("--netlog", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()

    if not Path(args.binary).exists():
        print(f"binary not found: {args.binary}", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="mb-netlog-"))
    netlog = args.netlog or (work / "netlog.json")
    profile_dir = work / "profile"
    key = crypto.derive_key(profile.FIXTURE_SAFE_STORAGE_PASSWORD)
    profile.generate_fixture_profile(profile_dir, key)
    chrome = ChromeProcess(
        profile_dir,
        binary=args.binary,
        args=[f"--log-net-log={netlog}", "--disable-gpu"],
        headless=True,
        start_url=DEFAULT_URLS[0],
    )
    try:
        chrome.start()
        for url in DEFAULT_URLS[1:]:
            chrome.new_target(url)
        print(f"capturing {args.seconds:.0f}s from {len(DEFAULT_URLS)} tabs…", flush=True)
        time.sleep(args.seconds)
    finally:
        chrome.stop()

    text = netlog.read_text(encoding="utf-8", errors="replace")
    hosts: dict[str, int] = {}
    for match in URL_RE.findall(text):
        host = (urlparse(match).hostname or "").lower().strip(".,;:")
        if host:
            hosts[host] = hosts.get(host, 0) + 1

    blocked = {
        host: count
        for host, count in hosts.items()
        if mcp.classify_host(host) == "block"
    }
    report = {
        "seconds": args.seconds,
        "urls": DEFAULT_URLS,
        "hosts": dict(sorted(hosts.items(), key=lambda item: (-item[1], item[0]))),
        "blocked_hosts": blocked,
        "netlog": str(netlog),
    }
    if args.report:
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("requested hosts:")
    for host, count in sorted(hosts.items(), key=lambda item: (-item[1], item[0])):
        print(f"  {count:5d}  {host}")
    if blocked:
        print(f"FAIL: blocked telemetry hosts seen: {blocked}", file=sys.stderr)
        return 1
    print("PASS: no blocked telemetry hosts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
