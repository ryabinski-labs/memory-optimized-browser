"""Developer preview: stock Chromium + the MemoryBrowser MCP and memory layer.

This is NOT the compiled fork. It launches the installed Chromium on a
*snapshot* of the Chrome profile, applies the product's memory flags, attaches
the reference MCP server, and serves a local control panel. The original
profile is never modified; all writes go to the snapshot.

Modes:
  demo      synthetic profile, safe to run while Chrome is open (headless test)
  snapshot  clone of the real user data dir after guards + backup (default)
  live      the real user data dir (advanced; Chrome may refuse CDP there)

No user Keychain item is written. Reading it is an explicit, optional consent
step; denying it launches the MCP layer in degraded mode.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import crypto, guards, memory_policy, mcp, profile
from .browser import TAB_ACTIVE, TAB_FROZEN, BrowserEngine
from .cdp import DEFAULT_BINARY, ChromeProcess
from .mcp_client import McpClientAdapter
from .mcp_server import McpServer

APP_SUPPORT = Path.home() / "Library/Application Support/MemoryBrowser"
DEFAULT_USER_DATA = Path.home() / "Library/Application Support/Google/Chrome"
CHROMIUM_DIR = Path(
    os.environ.get("MEMORY_BROWSER_CHROMIUM_DIR", Path.home() / "chromium-memorybrowser")
)
BUILT_CHROMIUM = (
    CHROMIUM_DIR / "src/out/Release/Chromium.app/Contents/MacOS/Chromium"
)
V8_CAP_MB = 1024
RENDERER_LIMIT = 10
POLICY_TICK_SECONDS = 20


def chrome_running() -> bool:
    result = subprocess.run(
        ["pgrep", "-f", f"^{DEFAULT_BINARY}$"], capture_output=True, text=True
    )
    return result.returncode == 0


def resolve_binary(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("MEMORY_BROWSER_BINARY")
    if env:
        return env
    if BUILT_CHROMIUM.exists():
        return str(BUILT_CHROMIUM)
    return DEFAULT_BINARY


def binary_version(binary: str | None = None) -> str:
    result = subprocess.run(
        [resolve_binary(binary), "--version"], capture_output=True, text=True
    )
    text = (result.stdout or "").strip()
    return text.split()[-1] if text else ""


def installed_chrome_version(binary: str | None = None) -> str:
    return binary_version(binary)


def read_version(user_data_dir: Path) -> str:
    try:
        return (Path(user_data_dir) / "Last Version").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def keychain_safe_storage(timeout: float = 30.0) -> str | None:
    """Read Chrome's Safe Storage secret read-only, with the system consent prompt."""
    try:
        result = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-s",
                "Chrome Safe Storage",
                "-a",
                "Chrome",
                "-w",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = (result.stdout or "").strip()
    return value if result.returncode == 0 and value else None


def quit_chrome(timeout: float = 10.0) -> bool:
    """Clean AppleScript quit (Chrome saves its session); never force-kills."""
    subprocess.run(
        ["osascript", "-e", 'tell application "Google Chrome" to quit'],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not chrome_running():
            return True
        time.sleep(0.25)
    return not chrome_running()


def prepare_demo(work_dir: Path, binary: str | None = None) -> tuple[Path, Path, bytes]:
    """Empty Chrome user-data dir + a separate synthetic reference store."""
    user_data = Path(work_dir) / "user-data"
    user_data.mkdir(parents=True, exist_ok=True)
    reference = Path(work_dir) / "reference-profile"
    key = crypto.derive_key(profile.FIXTURE_SAFE_STORAGE_PASSWORD)
    profile.generate_fixture_profile(reference, key)
    (user_data / "Last Version").write_text(
        binary_version(binary) or "140.0.0.0", encoding="utf-8"
    )
    return user_data, reference, key


def snapshot_user_data(source: Path, work_dir: Path) -> Path:
    destination = Path(work_dir) / "user-data"
    profile.clone_tree(Path(source), destination)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort"):
        (destination / name).unlink(missing_ok=True)
    return destination


def preview_chrome_args() -> list[str]:
    return [
        f"--renderer-process-limit={RENDERER_LIMIT}",
        "--process-per-site",
        f"--js-flags=--max-old-space-size={V8_CAP_MB}",
        "--profile-directory=Default",
    ]


class PolicyLoop(threading.Thread):
    """Freeze hidden tabs after 300 s; unfreeze on visibility.

    Auto-discard is deliberately disabled in the preview: the reference
    adapter can only discard by closing the target, while the fork keeps a
    suspended tab that reloads. The panel exposes manual discard with a warning.
    """

    def __init__(self, engine: BrowserEngine) -> None:
        super().__init__(daemon=True)
        self.engine = engine
        self.stop_event = threading.Event()
        self.hidden_since: dict[str, float] = {}

    def run(self) -> None:
        while not self.stop_event.wait(POLICY_TICK_SECONDS):
            try:
                self.tick()
            except Exception:
                continue

    def tick(self) -> None:
        if not self.engine.running:
            return
        try:
            self.engine.discover_tabs()
        except Exception:
            pass
        for tab in list(self.engine.tabs.values()):
            try:
                visibility = self.engine.evaluate_value("document.visibilityState", tab.id)
            except Exception:
                continue
            if visibility == "visible":
                self.hidden_since.pop(tab.id, None)
                if tab.state == TAB_FROZEN:
                    self.engine.activate(tab.id)
            else:
                since = self.hidden_since.setdefault(tab.id, time.monotonic())
                age = time.monotonic() - since
                if tab.state == TAB_ACTIVE and age >= memory_policy.FREEZE_SECONDS:
                    self.engine.hide_tab(tab.id, age)

    def stop(self) -> None:
        self.stop_event.set()


PANEL_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MemoryBrowser Preview</title>
<style>
:root { color-scheme: dark; --bg:#0d1117; --panel:#161b22; --line:#30363d; --text:#e6edf3;
        --muted:#8b949e; --accent:#58a6ff; --good:#3fb950; --warn:#d29922; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--text); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
header { padding:24px 28px 8px; }
h1 { margin:0; font-size:22px; letter-spacing:-.02em; }
h1 span { color:var(--accent); font-weight:600; }
header p { margin:6px 0 0; color:var(--muted); }
main { padding:16px 28px 40px; max-width:1100px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin:16px 0 24px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }
.card .label { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }
.card .value { font-size:22px; font-weight:600; margin-top:4px; }
.card .sub { color:var(--muted); font-size:12px; margin-top:2px; }
h2 { font-size:15px; margin:24px 0 10px; }
table { width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
th,td { text-align:left; padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:middle; }
th { color:var(--muted); font-weight:500; font-size:12px; text-transform:uppercase; letter-spacing:.05em; }
tr:last-child td { border-bottom:none; }
td.url { max-width:420px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; border:1px solid var(--line); }
.badge.active { color:var(--good); border-color:#238636; }
.badge.frozen { color:var(--accent); border-color:#1f6feb; }
.badge.discarded { color:var(--warn); border-color:#9e6a03; }
button { background:#21262d; color:var(--text); border:1px solid var(--line); border-radius:6px; padding:5px 10px; cursor:pointer; font-size:12px; }
button:hover { border-color:var(--accent); }
button.primary { background:#1f6feb; border-color:#1f6feb; }
input[type=url] { width:min(420px,60vw); background:#0d1117; color:var(--text); border:1px solid var(--line); border-radius:6px; padding:7px 10px; }
.row { display:flex; gap:14px; align-items:center; flex-wrap:wrap; margin-top:14px; }
.muted { color:var(--muted); }
code { background:#0d1117; border:1px solid var(--line); border-radius:5px; padding:2px 6px; font-size:12px; }
ul { margin:8px 0; padding-left:18px; }
li { margin:4px 0; }
.note { margin-top:18px; padding:12px 14px; border:1px solid var(--line); border-left:3px solid var(--warn); border-radius:6px; color:var(--muted); background:#161b22; }
</style></head>
<body>
<header>
  <h1>MemoryBrowser <span>Preview</span></h1>
  <p>Chromium · profile snapshot · the original Chrome profile is not modified</p>
</header>
<main>
  <section class="cards" id="cards"></section>

  <h2>Tabs</h2>
  <table><thead><tr><th>State</th><th>URL</th><th>Incognito</th><th>Actions</th></tr></thead>
  <tbody id="tabs"></tbody></table>
  <div class="row">
    <input id="url" type="url" placeholder="https://example.com">
    <button class="primary" id="open">Open tab</button>
  </div>
  <div class="row">
    <label><input type="checkbox" id="incognito"> Allow agent access to incognito (MCP)</label>
    <button id="pressure">Simulate memory pressure</button>
  </div>

  <h2>Backups</h2>
  <ul id="backups"></ul>
  <p class="muted">MCP config: <code id="mcp"></code></p>

  <div class="note" id="note"></div>
</main>
<script>
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const badge = (state) => `<span class="badge ${esc(state)}">${esc(state)}</span>`;
function card(label, value, sub) {
  return `<div class="card"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div>` +
         (sub ? `<div class="sub">${esc(sub)}</div>` : '') + '</div>';
}
async function act(action, tab_id, value) {
  await fetch('/api/action', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({action, tab_id, value})});
  refresh();
}
async function refresh() {
  let s;
  try { s = await (await fetch('/api/status')).json(); } catch (e) { return; }
  const mem = s.memory || {};
  document.getElementById('cards').innerHTML =
    card('Launch', s.launch || 'starting', s.mode) +
    card('Tabs', (s.tabs || []).length, 'renderers ' + (mem.renderer_count ?? '—')) +
    card('Footprint', (mem.total_footprint_mb ?? '—') + ' MB', 'V8 cap ' + (mem.v8_cap_mb ?? '—') + ' MB') +
    card('Secrets', s.secrets, s.banner ? 'degraded' : 'Keychain consent');
  document.getElementById('tabs').innerHTML = (s.tabs || []).map(t => `
    <tr><td>${badge(t.state)}</td>
      <td class="url" title="${esc(t.url)}">${esc(t.url)}</td>
      <td>${t.incognito ? 'yes' : 'no'}</td>
      <td>
        ${t.state === 'active' ? `<button data-action="freeze" data-tab="${esc(t.id)}">Freeze</button>` : ''}
        ${t.state === 'frozen' ? `<button data-action="unfreeze" data-tab="${esc(t.id)}">Activate</button>` : ''}
        <button data-action="select" data-tab="${esc(t.id)}">Focus</button>
        <button data-action="close" data-tab="${esc(t.id)}">Close</button>
      </td></tr>`).join('') || '<tr><td colspan="4" class="muted">no tabs</td></tr>';
  document.getElementById('backups').innerHTML =
    (s.backups || []).map(b => `<li><code>${esc(b.id)}</code> — ${esc(b.when)}${b.first_use ? ' (first use)' : ''}</li>`).join('') ||
    '<li class="muted">no backups yet</li>';
  document.getElementById('mcp').textContent = s.mcp_config || '';
  document.getElementById('incognito').checked = !!s.incognito_access;
  document.getElementById('note').textContent = s.note || '';
}
document.getElementById('open').onclick = () => {
  const url = document.getElementById('url').value.trim();
  if (url) act('open', null, url);
};
document.getElementById('incognito').onchange = (e) => act('incognito_toggle', null, e.target.checked);
document.getElementById('pressure').onclick = () => act('pressure', null, null);
document.addEventListener('click', (e) => {
  const b = e.target.closest('button[data-action]');
  if (b) act(b.dataset.action, b.dataset.tab, null);
});
refresh();
setInterval(refresh, 2000);
</script>
</body></html>
"""


class PreviewPanel:
    def __init__(self, session: "PreviewSession") -> None:
        self.session = session
        self.token = mcp.generate_token()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler_class())
        self.port = int(self.httpd.server_address[1])
        self.thread: threading.Thread | None = None

    def _handler_class(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:  # noqa: N802
                owner._get(self)

            def do_POST(self) -> None:  # noqa: N802
                owner._post(self)

            def log_message(self, *args) -> None:
                pass

        return Handler

    def start(self) -> "PreviewPanel":
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def status_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/status"

    def _authorized(self, handler: BaseHTTPRequestHandler) -> bool:
        header = handler.headers.get("X-Preview-Token", "")
        if header and header == self.token:
            return True
        cookie = handler.headers.get("Cookie", "")
        return f"mb_preview={self.token}" in cookie

    def _send(self, handler: BaseHTTPRequestHandler, status: int, body: bytes,
              content_type: str = "application/json") -> None:
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)

    def _get(self, handler: BaseHTTPRequestHandler) -> None:
        parsed = urllib.parse.urlsplit(handler.path)
        if parsed.path == "/":
            token = urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
            if token != self.token:
                self._send(handler, 401, b'{"error":"panel token required"}')
                return
            body = PANEL_HTML.encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Set-Cookie", f"mb_preview={self.token}; HttpOnly; SameSite=Lax; Path=/")
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            handler.wfile.write(body)
            return
        if parsed.path == "/api/status":
            if not self._authorized(handler):
                self._send(handler, 401, b'{"error":"unauthorized"}')
                return
            self._send(handler, 200, json.dumps(self.session.status()).encode())
            return
        self._send(handler, 404, b'{"error":"not found"}')

    def _post(self, handler: BaseHTTPRequestHandler) -> None:
        if handler.path != "/api/action":
            self._send(handler, 404, b'{"error":"not found"}')
            return
        if not self._authorized(handler):
            self._send(handler, 401, b'{"error":"unauthorized"}')
            return
        length = int(handler.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(handler.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(handler, 400, b'{"error":"invalid JSON"}')
            return
        try:
            self.session.action(payload)
        except ValueError as exc:
            self._send(handler, 400, json.dumps({"error": str(exc)}).encode())
            return
        self._send(handler, 200, b'{"ok":true}')


class PreviewSession:
    def __init__(
        self,
        work_dir: Path,
        user_data_dir: Path,
        profile_dir: Path,
        key: bytes | None,
        *,
        mode: str,
        source: str,
        headless: bool,
        mock_keychain: bool,
        degraded: bool = False,
        backups_dir: Path | None = None,
        binary: str | None = None,
    ) -> None:
        self.work_dir = Path(work_dir)
        self.user_data_dir = Path(user_data_dir)
        self.profile_dir = Path(profile_dir)
        self.key = key
        self.mode = mode
        self.source = source
        self.headless = headless
        self.mock_keychain = mock_keychain
        self.degraded = degraded
        self.binary = resolve_binary(binary)
        self.backups_dir = Path(backups_dir) if backups_dir else self.work_dir / "backups"
        self.engine = BrowserEngine(self.work_dir, default_profile=None)
        self.panel = PreviewPanel(self)
        self.mcp_server: McpServer | None = None
        self.policy: PolicyLoop | None = None
        self._stop = threading.Event()

    def start(self) -> "PreviewSession":
        self.panel.start()
        chrome = ChromeProcess(
            self.user_data_dir,
            binary=self.binary,
            headless=self.headless,
            mock_keychain=self.mock_keychain,
            args=preview_chrome_args(),
            start_url=self.panel.url(),
        )
        chrome.start()
        self.engine.attach(
            chrome,
            self.profile_dir,
            self.key,
            user_data_dir=self.user_data_dir,
            degraded=self.degraded,
        )
        self.mcp_server = McpServer(self.engine).start()
        self.engine.set_mcp_server(self.mcp_server)
        mcp.write_mcp_config(
            self.mcp_config_path(), self.mcp_server.endpoint_url(), self.mcp_server.token
        )
        self.policy = PolicyLoop(self.engine)
        self.policy.start()
        return self

    def mcp_config_path(self) -> Path:
        return self.work_dir / "mcp.json"

    def request_stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        if self.policy is not None:
            self.policy.stop()
        if self.mcp_server is not None:
            self.mcp_server.close()
        self.panel.close()
        self.engine.close()

    def backups(self) -> list[dict]:
        out = []
        if self.backups_dir.is_dir():
            for path in sorted(self.backups_dir.iterdir()):
                parsed = profile.parse_backup_name(path.name)
                if path.is_dir() and parsed:
                    out.append(
                        {
                            "id": path.name,
                            "timestamp": parsed[0],
                            "first_use": parsed[1],
                            "when": time.strftime(
                                "%Y-%m-%d %H:%M", time.localtime(parsed[0])
                            ),
                        }
                    )
        return out

    def status(self) -> dict:
        engine = self.engine
        memory: dict = {}
        tabs: list[dict] = []
        if engine.running:
            try:
                memory = engine.memory_stats(include_footprint=True)
            except Exception:
                memory = {}
            tabs = [
                {
                    "id": tab.id,
                    "url": tab.url,
                    "state": tab.state,
                    "incognito": tab.incognito,
                }
                for tab in engine.tabs.values()
            ]
        return {
            "preview": True,
            "mode": self.mode,
            "source": self.source,
            "binary": self.binary,
            "launch": engine.launch_state.status,
            "banner": engine.launch_state.banner,
            "version": engine.version,
            "profile_dir": str(engine.profile_dir or self.profile_dir),
            "user_data_dir": str(self.user_data_dir),
            "secrets": "degraded" if self.degraded else "available",
            "memory": memory,
            "tabs": tabs,
            "backups": self.backups(),
            "mcp_config": str(self.mcp_config_path()),
            "incognito_access": engine.incognito_toggle,
            "policy": {
                "freeze_seconds": memory_policy.FREEZE_SECONDS,
                "discard_seconds": memory_policy.DISCARD_SECONDS,
                "auto_discard": False,
            },
            "note": (
                "Developer preview on Chromium. Tabs are frozen after "
                f"{memory_policy.FREEZE_SECONDS} s hidden. Auto-discard is off in the preview: "
                "the reference adapter can only discard by closing the tab, while the fork keeps "
                "a suspended tab that reloads."
            ),
        }

    def action(self, payload: dict) -> None:
        engine = self.engine
        action = str(payload.get("action") or "")
        tab_id = str(payload.get("tab_id") or "")
        if action == "open":
            url = str(payload.get("value") or "")
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in ("http", "https"):
                raise ValueError("only http and https URLs can be opened from the panel")
            engine.open_tab(url)
        elif action == "freeze":
            engine.hide_tab(tab_id, memory_policy.FREEZE_SECONDS)
        elif action == "unfreeze":
            engine.activate(tab_id)
        elif action == "select":
            engine.activate(tab_id)
        elif action == "close":
            engine.close_tab(tab_id)
        elif action == "discard":
            engine.discard(tab_id)
        elif action == "incognito_toggle":
            engine.set_incognito_toggle(bool(payload.get("value")))
        elif action == "pressure":
            engine.trigger_pressure_warning()
        elif action == "quit":
            self.request_stop()
        else:
            raise ValueError(f"unknown action: {action}")


def run_self_test(session: PreviewSession) -> bool:
    """Headless smoke of the preview path: panel auth/API, MCP tools, screenshot."""
    import urllib.error
    import urllib.request

    engine = session.engine
    deadline = time.monotonic() + 15
    panel_tab = None
    while time.monotonic() < deadline:
        engine.discover_tabs()
        panel_tab = next(
            (tab for tab in engine.tabs.values() if str(session.panel.port) in tab.url),
            None,
        )
        if panel_tab is not None:
            break
        time.sleep(0.2)
    checks: list[tuple[str, bool]] = []
    checks.append(("panel tab discovered", panel_tab is not None))
    try:
        request = urllib.request.Request(
            session.panel.status_url(), headers={"X-Preview-Token": session.panel.token}
        )
        status = json.loads(urllib.request.urlopen(request, timeout=10).read())
        checks.append(
            (
                "panel status",
                status.get("launch") in {"running", "running_degraded"}
                and len(status.get("tabs", [])) >= 1,
            )
        )
    except Exception:
        checks.append(("panel status", False))
    try:
        urllib.request.urlopen(session.panel.status_url(), timeout=5)
        checks.append(("panel rejects missing token", False))
    except urllib.error.HTTPError as exc:
        checks.append(("panel rejects missing token", exc.code == 401))
    except Exception:
        checks.append(("panel rejects missing token", False))

    assert session.mcp_server is not None
    client = McpClientAdapter(session.mcp_server.endpoint_url(), session.mcp_server.token)
    tabs = client.call("tabs_list", {})
    tab_list = tabs.body.get("structuredContent", {}).get("tabs", []) if tabs.status == 200 else []
    checks.append(("mcp tabs_list", tabs.status == 200 and len(tab_list) >= 1))
    tab_id = (panel_tab.id if panel_tab else (tab_list[0]["id"] if tab_list else ""))
    if tab_id:
        for _ in range(50):
            title = client.call(
                "evaluate_script", {"tab_id": tab_id, "script": "return document.title"}
            )
            value = title.body.get("structuredContent", {}).get("value", "")
            if value:
                break
            time.sleep(0.2)
        checks.append(("page title", value == "MemoryBrowser Preview" if value else False))
        shot = client.call("screenshot", {"tab_id": tab_id})
        image = shot.body.get("structuredContent", {}).get("image_base64", "")
        checks.append(("screenshot", len(image) > 1000))
    else:
        checks.append(("page title", False))
        checks.append(("screenshot", False))
    denied = client.call("navigate", {"url": "file:///etc/passwd"})
    checks.append(("file:// denied", denied.status == 403))
    stats = client.call("memory_stats", {})
    checks.append(
        (
            "v8 cap 1024",
            stats.body.get("structuredContent", {}).get("v8_cap_mb") == 1024,
        )
    )
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return all(ok for _name, ok in checks)
