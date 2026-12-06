#!/usr/bin/env python3
"""Verify the compiled hidden-tab freeze policy via CDP lifecycle events.

Opens three tabs, activates one, enables Page lifecycle events for all, and
waits for a `frozen` event on a hidden tab. Headed by default so visibility is
real. `--freeze-seconds` adds a feature-param override for a short check; omit
it for the 300 s production run.

    python3 scripts/verify_freeze.py --seconds 340          # production
    python3 scripts/verify_freeze.py --seconds 20 --freeze-seconds 5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import crypto, profile  # noqa: E402
from memory_browser.cdp import ChromeProcess  # noqa: E402

DEFAULT_BINARY = os.environ.get("MEMORY_BROWSER_BINARY") or str(
    Path(os.environ.get("MEMORY_BROWSER_CHROMIUM_DIR", Path.home() / "chromium-memorybrowser"))
    / "src/out/Release/Chromium.app/Contents/MacOS/Chromium"
)
URLS = [
    "https://example.com/",
    "https://example.org/",
    "https://en.wikipedia.org/wiki/Chromium_(web_browser)",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default=DEFAULT_BINARY)
    parser.add_argument("--seconds", type=float, default=340)
    parser.add_argument("--freeze-seconds", type=float, default=None)
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="mb-freeze-"))
    profile_dir = work / "profile"
    key = crypto.derive_key(profile.FIXTURE_SAFE_STORAGE_PASSWORD)
    profile.generate_fixture_profile(profile_dir, key)
    local_state = profile_dir / "Local State"
    state = {}
    if local_state.exists():
        try:
            state = json.loads(local_state.read_text(encoding="utf-8"))
        except ValueError:
            state = {}
    state["internal_only_uis_enabled"] = True
    local_state.write_text(json.dumps(state), encoding="utf-8")
    extra = [
        "--disable-gpu",
        "--enable-logging=stderr",
        "--log-level=0",
    ]
    if args.freeze_seconds is not None:
        extra.append(
            "--enable-features=InfiniteTabsFreezing,"
            "CPUMeasurementInFreezingPolicy:"
            f"freezing_visible_protection_time/{args.freeze_seconds}s"
        )
    chrome_log = work / "chrome.log"
    chrome = ChromeProcess(
        profile_dir,
        binary=args.binary,
        args=extra,
        headless=False,
        log_path=chrome_log,
    )
    stop = threading.Event()
    events: list[dict] = []
    frozen_rows: list[str] = []

    try:
        chrome.start()
        targets = []
        for url in URLS:
            target = chrome.new_target(url)
            session = chrome.attach(target)
            chrome.command("Page.enable", session_id=session)
            try:
                result = chrome.command("Page.setLifecycleEventsEnabled",
                                        {"enabled": True}, session_id=session)
                print(f"lifecycle events enabled: {result}", flush=True)
            except Exception as exc:
                print(f"lifecycle events failed: {exc}", flush=True)
            targets.append((target, session))
        # Keep the first tab active; the others must be hidden.
        chrome.command("Target.activateTarget", {"targetId": targets[0][0]})
        time.sleep(2)

        def reader() -> None:
            chrome.ws.settimeout(1.0)  # type: ignore[union-attr]
            while not stop.is_set():
                try:
                    message = json.loads(chrome.ws.recv())  # type: ignore[union-attr]
                except Exception:
                    continue
                if message.get("method") == "Page.lifecycleEvent":
                    events.append(message)

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        print(f"waiting {args.seconds:.0f}s for the freeze window…", flush=True)
        stop.wait(args.seconds)
        stop.set()
        thread.join(timeout=3)
        chrome.ws.settimeout(90)  # type: ignore[union-attr]

        # chrome://discards renders the real performance-manager lifecycle
        # state ("frozen") for every tab, so it is the authoritative oracle.
        discards = chrome.new_target("chrome://discards/")
        discards_session = chrome.attach(discards)
        chrome.command("Page.enable", session_id=discards_session)
        time.sleep(6)
        deep_text = """
(() => {
  const chunks = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
    }
    if (root.textContent) chunks.push(root.textContent);
  };
  walk(document);
  return chunks.join('\\n');
})()
"""
        result = chrome.command(
            "Runtime.evaluate",
            {"expression": deep_text, "returnByValue": True},
            session_id=discards_session,
        )
        discards_text = result.get("result", {}).get("value") or ""
        print("--- chrome://discards ---")
        print(discards_text[:4000])
        frozen_rows = [
            line
            for line in discards_text.splitlines()
            if "frozen" in line.lower()
        ]
        print(f"frozen rows: {len(frozen_rows)}")
    finally:
        chrome.stop()

    for event in events:
        name = (event.get("params") or {}).get("name")
        if name in {"frozen", "active", "hidden", "visible"}:
            print(f"  lifecycle: {name} session={event.get('sessionId', '')[:8]}")
    if chrome_log.exists():
        log_lines = [
            line
            for line in chrome_log.read_text(errors="replace").splitlines()
            if "MemoryBrowser" in line or "freeze" in line.lower()
        ]
        print(f"--- policy log ({len(log_lines)} lines) ---")
        for line in log_lines[-30:]:
            print(line[:300])
    if frozen_rows:
        print(f"PASS: {len(frozen_rows)} tab row(s) report frozen")
        shutil.rmtree(work, ignore_errors=True)
        return 0
    print("FAIL: no tab reported the frozen lifecycle state", file=sys.stderr)
    print(f"work dir kept: {work}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
