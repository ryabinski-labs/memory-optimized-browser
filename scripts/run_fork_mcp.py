#!/usr/bin/env python3
"""Run the full 24-tool MCP server against the built fork.

This is the working bridge while the in-Chromium native server is still being
finished: the browser is the compiled fork, driven through CDP by the reference
MCP implementation. The browser opens a visible window by default; pass
--headless for automation. It uses a synthetic fixture profile, so no real
Chrome profile, Keychain item, or session is touched.

    python3 scripts/run_fork_mcp.py
    python3 scripts/run_fork_mcp.py --headless
    python3 scripts/run_fork_mcp.py --binary /path/to/Chromium \
        --json /tmp/memory-browser/mcp.json

The endpoint and bearer token are written to --json (mode 0600); the process
stays in the foreground until Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import crypto, mcp, profile  # noqa: E402
from memory_browser.browser import BrowserEngine  # noqa: E402
from memory_browser.mcp_server import McpServer  # noqa: E402

DEFAULT_BINARY = os.environ.get("MEMORY_BROWSER_BINARY") or str(
    Path(os.environ.get("MEMORY_BROWSER_CHROMIUM_DIR", Path.home() / "chromium-memorybrowser"))
    / "src/out/Release/Chromium.app/Contents/MacOS/Chromium"
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run MCP against the built fork")
    parser.add_argument("--binary", default=DEFAULT_BINARY)
    parser.add_argument(
        "--json",
        type=Path,
        default=Path(tempfile.gettempdir()) / "memory-browser-mcp.json",
    )
    parser.add_argument("--keep", action="store_true", help="keep the work dir")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="run without a browser window (default: visible)",
    )
    args = parser.parse_args()

    if not Path(args.binary).exists():
        print(f"browser binary not found: {args.binary}", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="mb-mcp-bridge-"))
    profile_dir = work / "profile"
    key = crypto.derive_key(profile.FIXTURE_SAFE_STORAGE_PASSWORD)
    profile.generate_fixture_profile(profile_dir, key)

    engine = BrowserEngine(
        work,
        default_profile=profile_dir,
        safe_storage_password=profile.FIXTURE_SAFE_STORAGE_PASSWORD,
        binary=args.binary,
        headless=args.headless,
    )
    server = McpServer(engine).start()
    engine.set_mcp_server(server)
    mcp.write_mcp_config(args.json, server.endpoint_url(), server.token)

    stop = False

    def _stop(signum, frame) -> None:  # noqa: ARG001
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    try:
        state = engine.launch(profile_dir)
        print(f"launch: {state.status}" + (f" — {state.banner}" if state.banner else ""))
        print(f"binary: {args.binary}")
        print(f"mcp:    {args.json} (0600)")
        print(f"url:    {server.endpoint_url()}")
        print("24-tool reference MCP is running; Ctrl+C to stop.")
        while not stop:
            time.sleep(0.5)
    finally:
        try:
            server.close()
        finally:
            engine.close()
            if not args.keep:
                shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
