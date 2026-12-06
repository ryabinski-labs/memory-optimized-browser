#!/usr/bin/env python3
"""End-to-end check of the native in-Chromium MCP server.

Launches the fork with a throwaway profile, then drives the loopback JSON-RPC
endpoint: the thirteen navigation/DOM tools plus downloads, bookmarks, history
search, cookie metadata, password autofill, and tab freeze/discard, including
the policy rejections (file://, chrome://, incognito, unknown tabs, download
path traversal). It also creates a throwaway incognito tab through CDP and
checks that the human-only settings toggle controls whether existing incognito
tabs are visible and targetable, while no MCP tool can change the preference.

    python3 scripts/native_mcp_smoke.py
    python3 scripts/native_mcp_smoke.py --headless --binary /path/to/Chromium

Exits 0 only if every check passes. Uses a synthetic profile under a temp
directory; no real Chrome profile or Keychain item is touched. The synthetic
profile points downloads at the temp directory so no user file is written.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

try:
    import websocket
except ImportError:  # pragma: no cover - environment guard
    raise SystemExit(
        "native_mcp_smoke.py needs websocket-client; "
        "install it with: python3 -m pip install websocket-client"
    )

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BINARY = os.environ.get("MEMORY_BROWSER_BINARY") or str(
    Path(os.environ.get("MEMORY_BROWSER_CHROMIUM_DIR", Path.home() / "chromium-memorybrowser"))
    / "src/out/Release/Chromium.app/Contents/MacOS/Chromium"
)

def _url_host(value: str) -> str:
    return (urlsplit(value).hostname or "").lower()


EXPECTED_TOOL_NAMES = [
    "autofill_password",
    "bookmarks_create",
    "bookmarks_delete",
    "bookmarks_list",
    "bookmarks_update",
    "click",
    "cookies_metadata",
    "download",
    "downloads_list",
    "evaluate_script",
    "history_search",
    "memory_discard",
    "memory_freeze",
    "memory_stats",
    "navigate",
    "screenshot",
    "scroll",
    "snapshot",
    "tabs_close",
    "tabs_list",
    "tabs_open",
    "tabs_select",
    "type",
    "wait_for",
]


class Client:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token
        self.next_id = 0

    def rpc(self, method: str, params: dict | None = None) -> tuple[int, dict]:
        self.next_id += 1
        payload: dict = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            payload["params"] = params
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read().decode() or "{}")

    def call(self, name: str, arguments: dict | None = None) -> tuple[int, dict]:
        return self.rpc("tools/call", {"name": name, "arguments": arguments or {}})

    def structured(self, name: str, arguments: dict | None = None) -> dict:
        status, body = self.call(name, arguments)
        result = body.get("result") or {}
        payload = result.get("structuredContent")
        if status != 200 or payload is None:
            raise AssertionError(f"{name} failed: HTTP {status} {json.dumps(body)}")
        return payload


class CdpClient:
    """Small browser-level CDP client used only to set up incognito tests.

    The MCP server is still exercised exclusively through its JSON-RPC endpoint.
    CDP creates a throwaway off-the-record browser context/tab and clicks the
    real chrome://settings toggle, acting as the human in this test.
    """

    def __init__(
        self, profile: Path, process: subprocess.Popen, timeout: float = 60.0
    ) -> None:
        self.next_id = 0
        self.ws: websocket.WebSocket | None = None
        active = profile / "DevToolsActivePort"
        deadline = time.time() + timeout
        port = ""
        path = ""
        while time.time() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"browser exited before CDP was ready ({process.returncode})"
                )
            if active.exists():
                try:
                    lines = active.read_text(encoding="utf-8").splitlines()
                except OSError:
                    lines = []
                if len(lines) >= 2 and lines[0].strip() and lines[1].strip():
                    port, path = lines[0].strip(), lines[1].strip()
                    break
            time.sleep(0.05)
        if not port or not path:
            raise RuntimeError("browser did not publish DevToolsActivePort")
        self.ws = websocket.create_connection(
            f"ws://127.0.0.1:{port}{path}",
            timeout=timeout,
            suppress_origin=True,
        )
        self.command("Browser.getVersion")

    def close(self) -> None:
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None

    def command(
        self,
        method: str,
        params: dict | None = None,
        session_id: str | None = None,
    ) -> dict:
        if self.ws is None:
            raise RuntimeError("CDP is not connected")
        self.next_id += 1
        message: dict = {
            "id": self.next_id,
            "method": method,
            "params": params or {},
        }
        if session_id:
            message["sessionId"] = session_id
        self.ws.send(json.dumps(message))
        while True:
            reply = json.loads(self.ws.recv())
            if reply.get("id") != message["id"]:
                continue  # an event or a reply to another request
            if "error" in reply:
                raise RuntimeError(f"CDP {method} failed: {reply['error']}")
            return reply.get("result", {})

    def attach(self, target_id: str) -> str:
        return str(
            self.command(
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
            )["sessionId"]
        )

    def evaluate(self, session_id: str, expression: str):
        result = self.command(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
            session_id,
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"CDP evaluation failed: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")

    def create_incognito_tab(self, url: str) -> tuple[str, str]:
        context_id = str(
            self.command("Target.createBrowserContext", {})["browserContextId"]
        )
        target_id = str(
            self.command(
                "Target.createTarget",
                {
                    "url": url,
                    "browserContextId": context_id,
                    "newWindow": True,
                },
            )["targetId"]
        )
        return context_id, target_id

    def open_settings(self) -> tuple[str, str]:
        target_id = str(
            self.command(
                "Target.createTarget", {"url": "chrome://settings/performance"}
            )["targetId"]
        )
        session_id = self.attach(target_id)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                href = self.evaluate(session_id, "location.href")
            except RuntimeError:
                href = ""
            if href and str(href).startswith("chrome://settings/performance"):
                return target_id, session_id
            time.sleep(0.1)
        raise RuntimeError("chrome://settings/performance did not load")

    def _toggle_script(self, enabled: bool) -> str:
        wanted = "true" if enabled else "false"
        return r"""
(async () => {
  const wanted = __WANTED__;
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const deadline = Date.now() + 20000;
  let main = null;
  while (Date.now() < deadline) {
    const ui = document.querySelector('settings-ui');
    main = ui && ui.shadowRoot && ui.shadowRoot.querySelector('#main');
    if (main && main.shadowRoot) break;
    await wait(100);
  }
  if (!main || !main.shadowRoot) {
    return {ok: false, error: 'settings-main is missing'};
  }
  let toggle = null;
  while (Date.now() < deadline) {
    const page = main.shadowRoot.querySelector(
        'settings-performance-page-index');
    const memory = page && page.shadowRoot &&
        page.shadowRoot.querySelector('settings-memory-page');
    toggle = memory && memory.shadowRoot &&
        memory.shadowRoot.querySelector('#mcpIncognitoToggle');
    if (toggle) break;
    await wait(100);
  }
  if (!toggle) {
    return {ok: false, error: 'MCP incognito toggle is missing'};
  }
  const label = toggle.label || '';
  let before = null;
  for (let i = 0; i < 100; i++) {
    try {
      const pref = await chrome.settingsPrivate.getPref(
          'memory_browser.mcp.incognito_access');
      if (pref) {
        before = pref.value;
        break;
      }
    } catch (e) {
      // The settings page can still be initializing its private API.
    }
    await wait(100);
  }
  if (before === null) {
    return {ok: false, error: 'incognito pref is missing', label: label};
  }
  for (let i = 0; i < 100; i++) {
    if (toggle.pref !== undefined && toggle.checked === (before === true)) {
      break;
    }
    await wait(50);
  }
  if (before !== wanted) {
    toggle.click();
    let after = before;
    for (let i = 0; i < 100; i++) {
      await wait(100);
      try {
        const pref = await chrome.settingsPrivate.getPref(
            'memory_browser.mcp.incognito_access');
        after = pref ? pref.value : after;
      } catch (e) {
        // Keep waiting for the pref write to land.
      }
      if (after === wanted) break;
    }
    return {ok: after === wanted, label: label, before: before, after: after};
  }
  return {ok: true, label: label, before: before, after: before, noop: true};
})()
""".replace("__WANTED__", wanted)

    def click_settings_toggle(self, session_id: str, enabled: bool) -> dict:
        value = self.evaluate(session_id, self._toggle_script(enabled))
        return value if isinstance(value, dict) else {"ok": False, "value": value}

    def read_incognito_access(self, session_id: str) -> bool | None:
        return self.evaluate(
            session_id,
            "chrome.settingsPrivate.getPref("
            "'memory_browser.mcp.incognito_access')"
            ".then((pref) => pref ? pref.value : null)",
        )


def wait_for_config(profile: Path, process: subprocess.Popen, timeout: float) -> dict:
    config = profile / "mcp.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"browser exited early with code {process.returncode}")
        if config.exists():
            try:
                data = json.loads(config.read_text())
            except ValueError:
                time.sleep(0.1)
                continue
            if data.get("url") and data.get("token"):
                return data
        time.sleep(0.1)
    raise SystemExit("timed out waiting for mcp.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default=DEFAULT_BINARY)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if not Path(args.binary).is_file():
        print(f"browser binary not found: {args.binary}", file=sys.stderr)
        return 2

    work = Path(tempfile.mkdtemp(prefix="mb-native-mcp-"))
    profile = work / "profile"
    profile.mkdir()
    download_dir = work / "downloads"
    download_dir.mkdir()
    # Keep the download tool inside the throwaway tree instead of ~/Downloads.
    default_profile = profile / "Default"
    default_profile.mkdir()
    (default_profile / "Preferences").write_text(
        json.dumps(
            {
                "download": {
                    "default_directory": str(download_dir),
                    "prompt_for_download": False,
                }
            }
        ),
        encoding="utf-8",
    )
    command = [
        args.binary,
        f"--user-data-dir={profile}",
        "--use-mock-keychain",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-debugging-port=0",
    ]
    if args.headless:
        command.append("--headless=new")

    log_path = work / "browser.log"
    log = open(log_path, "w")
    process = subprocess.Popen(
        command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    )

    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        print(f"{'PASS' if condition else 'FAIL'}  {label}")
        if detail:
            print(f"      {detail}")
        if not condition:
            failures.append(label)

    try:
        config = wait_for_config(profile, process, timeout=60)
        client = Client(config["url"], config["token"])

        status, body = client.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "native-mcp-smoke", "version": "0"},
            },
        )
        check(
            "initialize",
            status == 200 and body.get("result", {}).get("serverInfo", {}).get("name")
            == "memory-browser",
            json.dumps(body.get("result", {}).get("serverInfo", {})),
        )

        status, body = client.rpc("tools/list", {})
        names = sorted(tool["name"] for tool in body.get("result", {}).get("tools", []))
        check(
            "tools/list has the twenty-four native tools",
            names == EXPECTED_TOOL_NAMES,
            ", ".join(names),
        )

        tabs = client.structured("tabs_list")["tabs"]
        check("tabs_list starts with one normal tab", len(tabs) == 1, json.dumps(tabs))

        opened = client.structured("tabs_open", {"url": "https://example.com/"})
        check(
            "tabs_open commits https://example.com/",
            opened.get("committed") is True
            and opened.get("url") == "https://example.com/"
            and opened.get("title") == "Example Domain",
            json.dumps(opened),
        )
        tab_id = opened.get("tab_id")
        check("tabs_open returns a tab handle", isinstance(tab_id, int) and tab_id > 0,
              f"tab_id={tab_id}")

        tabs = client.structured("tabs_list")["tabs"]
        opened_tab = next((tab for tab in tabs if tab["id"] == tab_id), None)
        check(
            "tabs_list shows the committed URL and title",
            opened_tab is not None
            and opened_tab["url"] == "https://example.com/"
            and opened_tab["title"] == "Example Domain"
            and opened_tab["active"] is True,
            json.dumps(opened_tab),
        )

        navigated = client.structured(
            "navigate", {"tab_id": tab_id, "url": "https://example.org/"}
        )
        check(
            "navigate commits a new URL in that tab",
            navigated.get("committed") is True
            and navigated.get("tab_id") == tab_id
            and navigated.get("url") == "https://example.org/",
            json.dumps(navigated),
        )
        tabs = client.structured("tabs_list")["tabs"]
        opened_tab = next((tab for tab in tabs if tab["id"] == tab_id), None)
        check(
            "tabs_list reflects the navigation",
            opened_tab is not None and opened_tab["url"] == "https://example.org/",
            json.dumps(opened_tab),
        )

        fragment = client.structured(
            "navigate", {"tab_id": tab_id, "url": "https://example.org/#anchor"}
        )
        check(
            "navigate commits a same-document fragment change",
            fragment.get("committed") is True
            and fragment.get("url") == "https://example.org/#anchor",
            json.dumps(fragment),
        )

        script = client.structured(
            "evaluate_script",
            {"tab_id": tab_id, "script": "document.title + ' | ' + location.origin"},
        )
        value = script.get("value")
        check(
            "evaluate_script runs on the committed page",
            isinstance(value, str)
            and "Example Domain" in value
            and _url_host(value.partition(" | ")[2].strip()) == "example.org",
            repr(value),
        )

        status, body = client.call("tabs_open", {"url": "file:///etc/hosts"})
        check("tabs_open rejects file://", status == 403, json.dumps(body)[:200])
        status, body = client.call("tabs_open", {"url": "https://example.com/",
                                                 "incognito": True})
        check("tabs_open rejects incognito", status == 403, json.dumps(body)[:200])
        status, body = client.call("navigate", {"url": "chrome://settings/"})
        check("navigate rejects chrome://", status == 403, json.dumps(body)[:200])

        status, body = client.call(
            "navigate", {"tab_id": tab_id, "url": "https://nonexistent-host.invalid/"}
        )
        check(
            "navigate reports a network error page as a failure",
            status == 502,
            json.dumps(body)[:200],
        )

        dom_tab = client.structured("tabs_open", {"url": "https://example.org/"})
        dom_tab_id = dom_tab.get("tab_id")
        check(
            "tabs_open provides a fresh tab for the DOM tools",
            dom_tab.get("committed") is True
            and isinstance(dom_tab_id, int)
            and dom_tab_id > 0,
            json.dumps(dom_tab),
        )

        selected = client.structured("tabs_select", {"tab_id": tab_id})
        check(
            "tabs_select activates the requested tab",
            selected.get("selected") is True and selected.get("tab_id") == tab_id,
            json.dumps(selected),
        )
        tabs = client.structured("tabs_list")["tabs"]
        selected_tab = next((tab for tab in tabs if tab["id"] == tab_id), {})
        dom_tab_entry = next((tab for tab in tabs if tab["id"] == dom_tab_id), {})
        check(
            "tabs_list reflects the selection",
            selected_tab.get("active") is True and dom_tab_entry.get("active") is False,
            json.dumps(tabs),
        )
        client.structured("tabs_select", {"tab_id": dom_tab_id})

        snapshot = client.structured("snapshot", {"tab_id": dom_tab_id})
        snapshot_text = snapshot.get("text", "")
        check(
            "snapshot returns title, URL, and bounded visible text",
            snapshot.get("title") == "Example Domain"
            and snapshot.get("url") == "https://example.org/"
            and len(snapshot_text) > 0
            and len(snapshot_text) <= 16384
            and isinstance(snapshot.get("headings"), list)
            and snapshot.get("truncated") is False,
            json.dumps(
                {
                    key: snapshot.get(key)
                    for key in ("title", "url", "text_length", "truncated")
                }
            ),
        )

        injected = client.structured(
            "evaluate_script",
            {
                "tab_id": dom_tab_id,
                "script": (
                    "var b=document.createElement('button');"
                    "b.id='mcp-smoke-btn';b.textContent='Smoke';"
                    "b.onclick=()=>{document.title='mcp-clicked';};"
                    "document.body.appendChild(b);"
                    "var i=document.createElement('input');"
                    "i.id='mcp-smoke-input';i.type='text';"
                    "document.body.appendChild(i);"
                    "var h=document.createElement('h1');"
                    "h.id='mcp-smoke-heading';h.textContent='Smoke Heading';"
                    "document.body.appendChild(h);"
                    "var d=document.createElement('div');"
                    "d.id='mcp-smoke-tall';d.style.height='4000px';"
                    "document.body.appendChild(d);"
                    "'ok'"
                ),
            },
        )
        check(
            "evaluate_script injects the DOM fixtures",
            injected.get("value") == "ok",
            json.dumps(injected),
        )

        outlined = client.structured("snapshot", {"tab_id": dom_tab_id})
        check(
            "snapshot outlines headings and includes injected text",
            "Smoke Heading" in (outlined.get("text") or "")
            and "h1: Smoke Heading" in (outlined.get("headings") or []),
            json.dumps({"headings": outlined.get("headings")}),
        )

        clicked = client.structured(
            "click", {"tab_id": dom_tab_id, "selector": "#mcp-smoke-btn"}
        )
        check(
            "click invokes the element's handler",
            clicked.get("clicked") is True
            and clicked.get("tag") == "button"
            and clicked.get("text") == "Smoke",
            json.dumps(clicked),
        )
        clicked_title = client.structured(
            "evaluate_script", {"tab_id": dom_tab_id, "script": "document.title"}
        )
        check(
            "click ran page script",
            clicked_title.get("value") == "mcp-clicked",
            json.dumps(clicked_title),
        )
        status, body = client.call(
            "click", {"tab_id": dom_tab_id, "selector": "#mcp-smoke-missing"}
        )
        check(
            "click reports a missing selector",
            status == 404,
            json.dumps(body)[:200],
        )

        typed = client.structured(
            "type",
            {
                "tab_id": dom_tab_id,
                "selector": "#mcp-smoke-input",
                "text": 'hello "mcp"',
            },
        )
        check(
            "type fills the field without echoing the text",
            typed.get("typed") is True
            and typed.get("length") == 11
            and 'hello "mcp"' not in json.dumps(typed),
            json.dumps(typed),
        )
        typed_value = client.structured(
            "evaluate_script",
            {
                "tab_id": dom_tab_id,
                "script": "document.getElementById('mcp-smoke-input').value",
            },
        )
        check(
            "type dispatches a value the page can read",
            typed_value.get("value") == 'hello "mcp"',
            json.dumps(typed_value),
        )
        status, body = client.call(
            "type", {"tab_id": dom_tab_id, "selector": "body", "text": "x"}
        )
        check(
            "type rejects a non-editable element",
            status == 409,
            json.dumps(body)[:200],
        )

        scrolled = client.structured("scroll", {"tab_id": dom_tab_id, "dy": 600})
        check(
            "scroll moves the page and reports the offset",
            scrolled.get("scroll_y", 0) >= 600
            and scrolled.get("scroll_height", 0) >= 4000,
            json.dumps(scrolled),
        )
        client.structured("scroll", {"tab_id": dom_tab_id, "dy": -100000})

        waited = client.structured(
            "wait_for",
            {"tab_id": dom_tab_id, "selector": "#mcp-smoke-btn", "timeout_ms": 2000},
        )
        check(
            "wait_for finds an existing element",
            waited.get("found") is True and waited.get("waited_ms", 10**9) < 2000,
            json.dumps(waited),
        )
        scheduled = client.structured(
            "evaluate_script",
            {
                "tab_id": dom_tab_id,
                "script": (
                    "setTimeout(()=>{var x=document.createElement('div');"
                    "x.id='mcp-smoke-later';document.body.appendChild(x);},400);"
                    "'scheduled'"
                ),
            },
        )
        check(
            "evaluate_script schedules a delayed element",
            scheduled.get("value") == "scheduled",
            json.dumps(scheduled),
        )
        waited_later = client.structured(
            "wait_for",
            {
                "tab_id": dom_tab_id,
                "selector": "#mcp-smoke-later",
                "timeout_ms": 3000,
            },
        )
        check(
            "wait_for polls until a delayed element appears",
            waited_later.get("found") is True
            and 200 <= waited_later.get("waited_ms", 0) < 3000,
            json.dumps(waited_later),
        )
        status, body = client.call(
            "wait_for",
            {"tab_id": dom_tab_id, "selector": "#mcp-smoke-missing", "timeout_ms": 700},
        )
        check(
            "wait_for times out within its bound",
            status == 504,
            json.dumps(body)[:200],
        )
        status, body = client.call(
            "wait_for", {"tab_id": dom_tab_id, "selector": "!!!", "timeout_ms": 2000}
        )
        check(
            "wait_for rejects an invalid selector",
            status == 400,
            json.dumps(body)[:200],
        )

        shot = client.structured("screenshot", {"tab_id": dom_tab_id})
        try:
            png = base64.b64decode(shot.get("data_base64") or "", validate=True)
        except ValueError:
            png = b""
        check(
            "screenshot returns a bounded PNG",
            shot.get("format") == "png"
            and 0 < shot.get("width", 0) <= 1024
            and len(png) == shot.get("bytes")
            and png.startswith(b"\x89PNG\r\n\x1a\n"),
            json.dumps(
                {
                    key: shot.get(key)
                    for key in ("format", "width", "height", "bytes")
                }
            ),
        )

        closed = client.structured("tabs_close", {"tab_id": dom_tab_id})
        check(
            "tabs_close closes the tab",
            closed.get("closed") is True and closed.get("tab_id") == dom_tab_id,
            json.dumps(closed),
        )
        deadline = time.time() + 5
        while time.time() < deadline:
            tabs = client.structured("tabs_list")["tabs"]
            if all(tab["id"] != dom_tab_id for tab in tabs):
                break
            time.sleep(0.1)
        check(
            "tabs_list no longer shows the closed tab",
            all(tab["id"] != dom_tab_id for tab in tabs),
            json.dumps(tabs),
        )
        status, body = client.call("tabs_close", {"tab_id": dom_tab_id})
        check(
            "tabs_close reports an unknown tab",
            status == 404,
            json.dumps(body)[:200],
        )
        status, body = client.call("tabs_select", {"tab_id": 999999})
        check(
            "tabs_select reports an unknown tab",
            status == 404,
            json.dumps(body)[:200],
        )

        stats = client.structured("memory_stats")
        check(
            "memory_stats reports renderers and tabs",
            stats.get("tab_count") == 2 and stats.get("renderer_count", 0) >= 1,
            json.dumps(stats),
        )

        # --- downloads -------------------------------------------------
        downloaded = client.structured(
            "download",
            {"url": "https://example.com/", "filename": "mcp-smoke-download.txt"},
        )
        download_path = Path(downloaded.get("path", ""))
        check(
            "download writes inside the default download directory",
            download_path.parent == download_dir
            and download_path.is_file()
            and download_path.read_bytes()[:15].lower().startswith(b"<!doctype html>"),
            json.dumps(
                {"path": str(download_path), "exists": download_path.is_file()}
            ),
        )
        check(
            "download reports the written size",
            downloaded.get("size", 0) > 0
            and downloaded.get("size") == download_path.stat().st_size,
            json.dumps(downloaded),
        )
        files: list[str] = []
        deadline = time.time() + 5
        while time.time() < deadline:
            files = client.structured("downloads_list")["files"]
            if "mcp-smoke-download.txt" in files:
                break
            time.sleep(0.1)
        check(
            "downloads_list lists the downloaded file",
            "mcp-smoke-download.txt" in files,
            json.dumps(files),
        )
        status, body = client.call(
            "download",
            {"url": "https://example.com/", "filename": "../escape.txt"},
        )
        check(
            "download rejects parent traversal",
            status == 400,
            json.dumps(body)[:200],
        )
        status, body = client.call(
            "download",
            {
                "url": "https://example.com/",
                "filename": str(download_dir / "absolute.txt"),
            },
        )
        check(
            "download rejects an absolute path",
            status == 400,
            json.dumps(body)[:200],
        )
        status, body = client.call("download", {"url": "file:///etc/hosts"})
        check(
            "download rejects a non-http URL",
            status == 403,
            json.dumps(body)[:200],
        )

        # --- bookmarks -------------------------------------------------
        bookmarks = client.structured("bookmarks_list")["bookmarks"]
        check(
            "bookmarks_list returns a list",
            isinstance(bookmarks, list),
            json.dumps(bookmarks)[:200],
        )
        created = client.structured(
            "bookmarks_create",
            {"name": "MCP Smoke Bookmark", "url": "https://example.com/mcp-smoke"},
        )
        bookmark_id = created.get("id")
        check(
            "bookmarks_create returns a bookmark id",
            isinstance(bookmark_id, str) and bookmark_id,
            json.dumps(created),
        )
        bookmarks = client.structured("bookmarks_list")["bookmarks"]
        bookmark = next(
            (entry for entry in bookmarks if entry.get("id") == bookmark_id), None
        )
        check(
            "bookmarks_list shows the created bookmark",
            bookmark is not None
            and bookmark.get("name") == "MCP Smoke Bookmark"
            and bookmark.get("url") == "https://example.com/mcp-smoke",
            json.dumps(bookmark),
        )
        updated = client.structured(
            "bookmarks_update",
            {"id": bookmark_id, "name": "MCP Smoke Bookmark Updated"},
        )
        check(
            "bookmarks_update returns the id",
            updated.get("updated") == bookmark_id,
            json.dumps(updated),
        )
        bookmarks = client.structured("bookmarks_list")["bookmarks"]
        bookmark = next(
            (entry for entry in bookmarks if entry.get("id") == bookmark_id), {}
        )
        check(
            "bookmarks_update changes the title",
            bookmark.get("name") == "MCP Smoke Bookmark Updated",
            json.dumps(bookmark),
        )
        deleted = client.structured("bookmarks_delete", {"id": bookmark_id})
        check(
            "bookmarks_delete returns the id",
            deleted.get("deleted") == bookmark_id,
            json.dumps(deleted),
        )
        bookmarks = client.structured("bookmarks_list")["bookmarks"]
        check(
            "bookmarks_list no longer shows the deleted bookmark",
            all(entry.get("id") != bookmark_id for entry in bookmarks),
            json.dumps(bookmarks)[:200],
        )
        status, body = client.call("bookmarks_delete", {"id": bookmark_id})
        check(
            "bookmarks_delete reports an unknown bookmark",
            status == 404,
            json.dumps(body)[:200],
        )
        status, body = client.call(
            "bookmarks_create", {"name": "Bad", "url": "file:///etc/passwd"}
        )
        check(
            "bookmarks_create rejects a non-http URL",
            status == 403,
            json.dumps(body)[:200],
        )

        # --- history ---------------------------------------------------
        rows: list[dict] = []
        deadline = time.time() + 8
        while time.time() < deadline:
            rows = client.structured("history_search", {"query": "example"})["rows"]
            if any(
                _url_host(str(row.get("url", ""))) in {"example.com", "example.org"}
                for row in rows
            ):
                break
            time.sleep(0.2)
        check(
            "history_search finds visited pages",
            any(
                _url_host(str(row.get("url", ""))) in {"example.com", "example.org"}
                for row in rows
            )
            and all(
                {"url", "title", "visit_count", "last_visit_time"} <= set(row)
                for row in rows
            ),
            json.dumps(rows)[:400],
        )
        status, body = client.call("history_search", {})
        check(
            "history_search requires a query",
            status == 400,
            json.dumps(body)[:200],
        )

        # --- cookie metadata ------------------------------------------
        cookies = client.structured("cookies_metadata")["cookies"]
        cookie_keys = {
            "name",
            "domain",
            "path",
            "expiry",
            "size",
            "secure",
            "httpOnly",
        }
        check(
            "cookies_metadata returns only the seven metadata fields",
            isinstance(cookies, list)
            and all(set(entry) == cookie_keys for entry in cookies),
            json.dumps(cookies)[:400],
        )

        # --- password autofill ----------------------------------------
        filled = client.structured(
            "autofill_password", {"url": "https://example.net/no-open-tab"}
        )
        check(
            "autofill_password returns empty fields when no login is stored",
            filled == {"filled": False, "fields": 0},
            json.dumps(filled),
        )
        status, body = client.call(
            "autofill_password", {"url": "file:///etc/passwd"}
        )
        check(
            "autofill_password rejects a non-http URL",
            status == 403,
            json.dumps(body)[:200],
        )

        # --- freeze / discard -----------------------------------------
        freeze_tab = client.structured(
            "tabs_open", {"url": "https://example.com/"}
        )
        freeze_id = freeze_tab.get("tab_id")
        client.structured("tabs_select", {"tab_id": tab_id})
        frozen = client.structured("memory_freeze", {"tab_id": freeze_id})
        check(
            "memory_freeze freezes a background normal tab",
            frozen == {"frozen": freeze_id},
            json.dumps(frozen),
        )
        current_tabs = client.structured("tabs_list")["tabs"]
        check(
            "the frozen tab remains listed",
            any(entry["id"] == freeze_id for entry in current_tabs),
            json.dumps(current_tabs)[:400],
        )
        status, body = client.call(
            "memory_freeze", {"tab_id": tab_id, "incognito": True}
        )
        check(
            "memory_freeze rejects incognito",
            status == 403,
            json.dumps(body)[:200],
        )
        client.structured("tabs_select", {"tab_id": freeze_id})
        client.structured("tabs_select", {"tab_id": tab_id})

        discard_tab = client.structured(
            "tabs_open", {"url": "https://example.org/"}
        )
        discard_id = discard_tab.get("tab_id")
        client.structured("tabs_select", {"tab_id": tab_id})
        discarded = client.structured("memory_discard", {"tab_id": discard_id})
        check(
            "memory_discard discards a background normal tab",
            discarded == {"discarded": discard_id},
            json.dumps(discarded),
        )
        current_tabs = client.structured("tabs_list")["tabs"]
        discarded_entry = next(
            (entry for entry in current_tabs if entry["id"] == discard_id), {}
        )
        check(
            "the discarded tab keeps its URL and stays open",
            discarded_entry.get("url") == "https://example.org/",
            json.dumps(discarded_entry),
        )
        discarded_again = client.structured(
            "memory_discard", {"tab_id": discard_id}
        )
        check(
            "memory_discard is idempotent for an already-discarded tab",
            discarded_again == {"discarded": discard_id},
            json.dumps(discarded_again),
        )
        status, body = client.call(
            "memory_discard", {"tab_id": discard_id, "incognito": True}
        )
        check(
            "memory_discard rejects incognito",
            status == 403,
            json.dumps(body)[:200],
        )
        status, body = client.call("memory_freeze", {})
        check(
            "memory_freeze requires a tab_id",
            status == 400,
            json.dumps(body)[:200],
        )
        status, body = client.call("memory_discard", {"tab_id": 999999})
        check(
            "memory_discard reports an unknown tab",
            status == 404,
            json.dumps(body)[:200],
        )
        stats = client.structured("memory_stats")
        check(
            "memory_stats still reports the browser after lifecycle changes",
            stats.get("tab_count", 0) >= 2 and stats.get("renderer_count", 0) >= 1,
            json.dumps(stats),
        )

        # --- human-only incognito access toggle ----------------------
        normal_before = {
            tab["id"] for tab in client.structured("tabs_list")["tabs"]
        }
        status, body = client.call(
            "settings_set",
            {"name": "memory_browser.mcp.incognito_access", "value": True},
        )
        check(
            "MCP has no settings_set tool",
            status == 404,
            json.dumps(body)[:200],
        )
        status, body = client.call("incognito_access", {"enabled": True})
        check(
            "MCP has no incognito access tool",
            status == 404,
            json.dumps(body)[:200],
        )

        cdp = CdpClient(profile, process)
        try:
            _, otr_target = cdp.create_incognito_tab("about:blank")
            # The off-the-record window is created synchronously, but give
            # GlobalBrowserCollection a moment to publish it before trusting
            # the hidden-tab check.
            time.sleep(0.8)
            tabs = client.structured("tabs_list")["tabs"]
            check(
                "an existing incognito tab is hidden while access is off",
                {tab["id"] for tab in tabs} == normal_before
                and all(tab["url"] != "about:blank" for tab in tabs),
                json.dumps(tabs)[:400],
            )
            status, body = client.call(
                "tabs_open",
                {"url": "https://example.com/", "incognito": True},
            )
            check(
                "tabs_open refuses incognito while an incognito tab exists",
                status == 403,
                json.dumps(body)[:200],
            )

            _, settings_session = cdp.open_settings()
            toggle_on = cdp.click_settings_toggle(settings_session, True)
            check(
                "the Memory settings page exposes the MCP incognito toggle",
                toggle_on.get("ok") is True
                and toggle_on.get("label")
                == "Allow agent access to incognito (MCP)",
                json.dumps(toggle_on),
            )
            check(
                "the human toggle writes memory_browser.mcp.incognito_access",
                toggle_on.get("after") is True,
                json.dumps(toggle_on),
            )

            otr_entry = None
            tabs = []
            deadline = time.time() + 5
            while time.time() < deadline:
                tabs = client.structured("tabs_list")["tabs"]
                candidates = [
                    tab
                    for tab in tabs
                    if tab["id"] not in normal_before
                    and not tab["url"].startswith("chrome://")
                ]
                if candidates:
                    otr_entry = candidates[0]
                    break
                time.sleep(0.1)
            check(
                "an existing incognito tab becomes visible after the toggle",
                otr_entry is not None,
                json.dumps(tabs)[:400],
            )

            if otr_entry is not None:
                otr_id = otr_entry["id"]
                navigated_otr = client.structured(
                    "navigate",
                    {"tab_id": otr_id, "url": "https://example.org/incognito"},
                )
                check(
                    "navigate commits on an existing incognito tab",
                    navigated_otr.get("committed") is True
                    and navigated_otr.get("tab_id") == otr_id
                    and navigated_otr.get("url")
                    == "https://example.org/incognito",
                    json.dumps(navigated_otr),
                )

                otr_script = client.structured(
                    "evaluate_script",
                    {
                        "tab_id": otr_id,
                        "script": "document.title + ' | ' + location.origin",
                    },
                )
                check(
                    "evaluate_script runs on an incognito tab",
                    isinstance(otr_script.get("value"), str)
                    and "Example Domain" in otr_script["value"]
                    and _url_host(
                        otr_script["value"].partition(" | ")[2].strip()
                    ) == "example.org",
                    json.dumps(otr_script),
                )

                selected_otr = client.structured(
                    "tabs_select", {"tab_id": otr_id}
                )
                check(
                    "tabs_select activates an incognito tab",
                    selected_otr.get("selected") is True
                    and selected_otr.get("tab_id") == otr_id,
                    json.dumps(selected_otr),
                )

                injected_otr = client.structured(
                    "evaluate_script",
                    {
                        "tab_id": otr_id,
                        "script": (
                            "var b=document.createElement('button');"
                            "b.id='mcp-otr-btn';b.textContent='OTR Smoke';"
                            "b.onclick=()=>{document.title='otr-clicked';};"
                            "document.body.appendChild(b);"
                            "var i=document.createElement('input');"
                            "i.id='mcp-otr-input';i.type='text';"
                            "document.body.appendChild(i);"
                            "var d=document.createElement('div');"
                            "d.id='mcp-otr-tall';d.style.height='3000px';"
                            "document.body.appendChild(d);"
                            "'ok'"
                        ),
                    },
                )
                check(
                    "evaluate_script injects DOM fixtures in incognito",
                    injected_otr.get("value") == "ok",
                    json.dumps(injected_otr),
                )

                clicked_otr = client.structured(
                    "click", {"tab_id": otr_id, "selector": "#mcp-otr-btn"}
                )
                check(
                    "click works on an incognito tab",
                    clicked_otr.get("clicked") is True
                    and clicked_otr.get("text") == "OTR Smoke",
                    json.dumps(clicked_otr),
                )

                typed_otr = client.structured(
                    "type",
                    {
                        "tab_id": otr_id,
                        "selector": "#mcp-otr-input",
                        "text": "otr smoke",
                    },
                )
                check(
                    "type works on an incognito tab without echoing text",
                    typed_otr.get("typed") is True
                    and typed_otr.get("length") == 9
                    and "otr smoke" not in json.dumps(typed_otr),
                    json.dumps(typed_otr),
                )

                scrolled_otr = client.structured(
                    "scroll", {"tab_id": otr_id, "dy": 600}
                )
                check(
                    "scroll works on an incognito tab",
                    scrolled_otr.get("scroll_y", 0) >= 600
                    and scrolled_otr.get("scroll_height", 0) >= 3000,
                    json.dumps(scrolled_otr),
                )
                client.structured("scroll", {"tab_id": otr_id, "dy": -100000})

                waited_otr = client.structured(
                    "wait_for",
                    {
                        "tab_id": otr_id,
                        "selector": "#mcp-otr-btn",
                        "timeout_ms": 2000,
                    },
                )
                check(
                    "wait_for works on an incognito tab",
                    waited_otr.get("found") is True,
                    json.dumps(waited_otr),
                )

                snapshot_otr = client.structured(
                    "snapshot", {"tab_id": otr_id}
                )
                check(
                    "snapshot works on an incognito tab",
                    snapshot_otr.get("url")
                    == "https://example.org/incognito"
                    and "OTR Smoke" in (snapshot_otr.get("text") or ""),
                    json.dumps(
                        {
                            key: snapshot_otr.get(key)
                            for key in ("title", "url", "text_length")
                        }
                    ),
                )

                # Bring the incognito window to the front so CopyFromSurface
                # sees a composited surface, then retry briefly.
                cdp.command("Target.activateTarget", {"targetId": otr_target})
                shot_otr = None
                deadline = time.time() + 5
                while time.time() < deadline:
                    status, body = client.call(
                        "screenshot", {"tab_id": otr_id}
                    )
                    if status == 200:
                        shot_otr = (body.get("result") or {}).get(
                            "structuredContent"
                        )
                        if shot_otr:
                            break
                    time.sleep(0.2)
                try:
                    png_otr = base64.b64decode(
                        (shot_otr or {}).get("data_base64") or "",
                        validate=True,
                    )
                except ValueError:
                    png_otr = b""
                check(
                    "screenshot works on an incognito tab",
                    (shot_otr or {}).get("format") == "png"
                    and 0 < (shot_otr or {}).get("width", 0) <= 1024
                    and len(png_otr) == (shot_otr or {}).get("bytes")
                    and png_otr.startswith(b"\x89PNG\r\n\x1a\n"),
                    json.dumps(
                        {
                            key: (shot_otr or {}).get(key)
                            for key in ("format", "width", "height", "bytes")
                        }
                    ),
                )

                status, body = client.call(
                    "tabs_open",
                    {"url": "https://example.com/", "incognito": True},
                )
                check(
                    "tabs_open still refuses incognito while access is on",
                    status == 403,
                    json.dumps(body)[:200],
                )
                status, body = client.call(
                    "settings_set",
                    {
                        "name": "memory_browser.mcp.incognito_access",
                        "value": False,
                    },
                )
                check(
                    "settings_set stays unknown after the toggle is on",
                    status == 404,
                    json.dumps(body)[:200],
                )

                client.structured("tabs_select", {"tab_id": tab_id})
                status, body = client.call(
                    "memory_freeze", {"tab_id": otr_id}
                )
                frozen_otr = (body.get("result") or {}).get("structuredContent")
                check(
                    "memory_freeze accepts an incognito tab while access is on",
                    status == 200 and frozen_otr == {"frozen": otr_id},
                    json.dumps(body)[:200],
                )
                status, body = client.call(
                    "memory_discard", {"tab_id": otr_id}
                )
                discarded_otr = (body.get("result") or {}).get(
                    "structuredContent"
                )
                check(
                    "memory_discard accepts an incognito tab while access is on",
                    status == 200 and discarded_otr == {"discarded": otr_id},
                    json.dumps(body)[:200],
                )
                tabs = client.structured("tabs_list")["tabs"]
                otr_entry_after = next(
                    (tab for tab in tabs if tab["id"] == otr_id), {}
                )
                check(
                    "the discarded incognito tab stays open with its URL",
                    otr_entry_after.get("url")
                    == "https://example.org/incognito",
                    json.dumps(otr_entry_after),
                )

                toggle_off = cdp.click_settings_toggle(settings_session, False)
                check(
                    "the human toggle turns incognito access off again",
                    toggle_off.get("ok") is True
                    and toggle_off.get("after") is False,
                    json.dumps(toggle_off),
                )
                deadline = time.time() + 5
                tabs = []
                while time.time() < deadline:
                    tabs = client.structured("tabs_list")["tabs"]
                    if all(tab["id"] != otr_id for tab in tabs):
                        break
                    time.sleep(0.1)
                check(
                    "the incognito tab is hidden again when access is off",
                    all(tab["id"] != otr_id for tab in tabs),
                    json.dumps(tabs)[:400],
                )

                hidden_tools = [
                    ("evaluate_script", {"tab_id": otr_id, "script": "1"}),
                    ("click", {"tab_id": otr_id, "selector": "#mcp-otr-btn"}),
                    (
                        "type",
                        {
                            "tab_id": otr_id,
                            "selector": "#mcp-otr-input",
                            "text": "x",
                        },
                    ),
                    ("scroll", {"tab_id": otr_id, "dy": 1}),
                    (
                        "wait_for",
                        {
                            "tab_id": otr_id,
                            "selector": "#mcp-otr-btn",
                            "timeout_ms": 100,
                        },
                    ),
                    ("snapshot", {"tab_id": otr_id}),
                    ("screenshot", {"tab_id": otr_id}),
                    (
                        "navigate",
                        {"tab_id": otr_id, "url": "https://example.com/"},
                    ),
                    ("tabs_select", {"tab_id": otr_id}),
                    ("tabs_close", {"tab_id": otr_id}),
                    ("memory_freeze", {"tab_id": otr_id}),
                    ("memory_discard", {"tab_id": otr_id}),
                ]
                for name, arguments in hidden_tools:
                    status, body = client.call(name, arguments)
                    check(
                        f"{name} refuses a hidden incognito tab",
                        status == 403,
                        json.dumps(body)[:200],
                    )

                final_pref = cdp.read_incognito_access(settings_session)
                check(
                    "no MCP tool changed the human incognito preference",
                    final_pref is False,
                    repr(final_pref),
                )
        finally:
            cdp.close()
    finally:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        log.close()

    if args.verbose and failures:
        print("\n--- browser log tail ---")
        print("\n".join(log_path.read_text(errors="replace").splitlines()[-40:]))
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    else:
        print(f"\nkept {work}")
    print(f"\n{'FAILED' if failures else 'PASS'}: {len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
