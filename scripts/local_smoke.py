#!/usr/bin/env python3
"""Local smoke: boot the reference MCP server on headless Chromium and run a tour.

This exercises the MCP contract and the browser adapter (tabs, evaluate,
screenshot, bookmarks, memory stats). It is NOT the memory-optimized fork —
the Chromium patch set is not built yet — and it uses a synthetic profile with
--use-mock-keychain, never your real Chrome profile, cookies, or Keychain.

    python3 scripts/local_smoke.py                  # example.com, screenshot in temp
    python3 scripts/local_smoke.py --url https://developer.mozilla.org/
    python3 scripts/local_smoke.py --screenshot ~/Desktop/mb-screenshot.png
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import crypto, mcp, profile  # noqa: E402
from memory_browser.browser import BrowserEngine  # noqa: E402
from memory_browser.mcp_client import McpClientAdapter  # noqa: E402
from memory_browser.mcp_server import McpServer  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Local MCP/browser smoke")
    parser.add_argument("--url", default="https://example.com/")
    parser.add_argument("--screenshot", type=Path, default=None)
    parser.add_argument("--keep", action="store_true", help="keep the temp work dir")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="mb-smoke-"))
    profile_dir = work / "profile"
    key = crypto.derive_key(profile.FIXTURE_SAFE_STORAGE_PASSWORD)
    profile.generate_fixture_profile(profile_dir, key)

    engine = BrowserEngine(
        work,
        default_profile=profile_dir,
        safe_storage_password=profile.FIXTURE_SAFE_STORAGE_PASSWORD,
    )
    server = McpServer(engine).start()
    engine.set_mcp_server(server)
    mcp.write_mcp_config(work / "mcp.json", server.endpoint_url(), server.token)
    client = McpClientAdapter(server.endpoint_url(), server.token)

    try:
        state = engine.launch(profile_dir)
        print(f"launch: {state.status}" + (f" — {state.banner}" if state.banner else ""))

        opened = client.call("tabs_open", {"url": args.url})
        tab_id = opened.body.get("structuredContent", {}).get("tab_id", "")
        print(f"tabs_open: status={opened.status} tab={tab_id}")

        title = client.call(
            "evaluate_script", {"tab_id": tab_id, "script": "return document.title"}
        )
        print(f"title: {title.body.get('structuredContent', {}).get('value', '')!r}")

        shot = client.call("screenshot", {"tab_id": tab_id})
        image = shot.body.get("structuredContent", {}).get("image_base64", "")
        destination = args.screenshot or (work / "screenshot.png")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(base64.b64decode(image))
        print(f"screenshot: {destination} ({len(image)} b64 chars, {shot.elapsed_ms:.0f} ms)")

        bookmarks = client.call("bookmarks_list", {})
        entries = bookmarks.body.get("structuredContent", {}).get("bookmarks", [])
        print(f"bookmarks: {len(entries)} — " + ", ".join(entry["name"] for entry in entries))

        stats = client.call("memory_stats", {})
        content = stats.body.get("structuredContent", {})
        print(
            "memory_stats: "
            + json.dumps(
                {key: content.get(key) for key in ("v8_cap_mb", "renderer_count", "tab_count")}
            )
        )

        denied = client.call("navigate", {"url": "file:///etc/passwd"})
        print(f"scheme denial: status={denied.status} (expected 403)")

        counters = server.counters_snapshot()
        print(f"audit counters: {json.dumps(counters)}")
        print(f"mcp.json: {work / 'mcp.json'} (mode 0600, endpoint + token)")
        print(f"work dir: {work}")
    finally:
        engine.close()
        server.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
            print("work dir removed (--keep to retain)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
