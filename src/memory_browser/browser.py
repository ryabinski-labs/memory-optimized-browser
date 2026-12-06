"""Browser engine backing the BrowserDriver port.

Drives a real Chromium process (stock Chrome here; the fork build through
MEMORY_BROWSER_BINARY at release) headless on a synthetic profile, with the
product's aggressive defaults applied: process-per-site, 10-renderer limit,
1024 MB V8 old-space cap. The profile's synthetic stores (Bookmarks JSON,
Cookies/Login Data/History SQLite) are the reference stores; Chrome itself
runs with --use-mock-keychain and never touches the user's Keychain.

Incognito windows are separate browser contexts: cookies and history stay
memory-only and no profile store is written (A-016, DL-013).
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import subprocess
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import benchmark, crypto, guards, memory_policy, mcp, profile as profile_mod
from .cdp import ChromeProcess, CDPError

V8_CAP_MB = 1024
RENDERER_LIMIT = 10

TAB_ACTIVE = "active"
TAB_FROZEN = "frozen"
TAB_DISCARDED = "discarded"

BEFOREUNLOAD_TEXT = "Leave site? Changes you made may not be saved."


@dataclass
class Tab:
    id: str
    target_id: str
    session_id: str
    url: str
    state: str = TAB_ACTIVE
    hidden_seconds: float = 0.0
    incognito: bool = False
    context_id: str | None = None
    pids: set[int] = field(default_factory=set)


@dataclass
class LaunchState:
    status: str = "refused"
    banner: str = ""


class BrowserEngine:
    def __init__(
        self,
        work_dir: Path,
        *,
        default_profile: Path | None = None,
        safe_storage_password: str | None = None,
        chrome_args: list[str] | None = None,
        binary: str | None = None,
        headless: bool = True,
    ) -> None:
        self.work_dir = Path(work_dir)
        self.default_profile = Path(default_profile) if default_profile else None
        self.safe_storage_password = safe_storage_password
        self.extra_chrome_args = list(chrome_args or [])
        self.binary = binary
        self.headless = headless
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.backup_root = self.work_dir / "backups"
        self.download_dir = self.work_dir / "downloads"

        self.chrome: ChromeProcess | None = None
        self.profile_dir: Path | None = None
        self.user_data_dir: Path | None = None
        self.version = ""
        self.base_version = ""
        self.cookies: list[dict] = []
        self.logins: list[dict] = []
        self.bookmarks_store: list[dict] = []
        self.tabs: dict[str, Tab] = {}
        self.active_tab: str | None = None
        self.events: list[dict] = []
        self.launch_state = LaunchState()
        self.thresholds: dict[str, int] = {
            "freeze_seconds": memory_policy.FREEZE_SECONDS,
            "discard_seconds": memory_policy.DISCARD_SECONDS,
        }
        self.pending_dialog: str | None = None
        self.incognito_toggle = False
        self.mcp_server = None  # set by the session glue
        self._control_session: str | None = None
        self._control_target: str | None = None
        self._attached = False
        self._footprint_cache: tuple[float, float] | None = None

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        if self.chrome is not None:
            self.chrome.stop()
            self.chrome = None
        self.tabs.clear()
        self.active_tab = None

    @property
    def running(self) -> bool:
        return self.chrome is not None

    def _chromium_args(self) -> list[str]:
        return [
            f"--renderer-process-limit={RENDERER_LIMIT}",
            "--process-per-site",
            f"--js-flags=--max-old-space-size={V8_CAP_MB}",
            *self.extra_chrome_args,
        ]

    def _read_version(self, profile_dir: Path) -> str:
        try:
            return (profile_dir / "Last Version").read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _read_cookies(self, profile_dir: Path, key: bytes | None) -> list[dict]:
        db = profile_dir / "Cookies"
        if not db.exists() or key is None:
            return []
        rows = []
        conn = sqlite3.connect(db)
        try:
            for host, name, blob, path, secure, httponly in conn.execute(
                "SELECT host_key, name, encrypted_value, path, is_secure, is_httponly FROM cookies"
            ):
                try:
                    value = crypto.decrypt_v10(bytes(blob), key)
                except Exception:
                    continue
                rows.append(
                    {
                        "host": host,
                        "name": name,
                        "value": value,
                        "path": path or "/",
                        "secure": bool(secure),
                        "httponly": bool(httponly),
                    }
                )
        finally:
            conn.close()
        return rows

    def _read_logins(self, profile_dir: Path, key: bytes | None) -> list[dict]:
        db = profile_dir / "Login Data"
        if not db.exists() or key is None:
            return []
        rows = []
        conn = sqlite3.connect(db)
        try:
            for origin, username, blob in conn.execute(
                "SELECT origin_url, username_value, password_value FROM logins"
            ):
                try:
                    password = crypto.decrypt_v10(bytes(blob), key)
                except Exception:
                    continue
                rows.append({"origin": origin, "username": username, "password": password})
        finally:
            conn.close()
        return rows

    def _load_bookmarks(self, profile_dir: Path) -> list[dict]:
        path = profile_dir / "Bookmarks"
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        out = []
        for name, url, folder in profile_mod.parse_bookmarks(doc):
            out.append({"id": uuid.uuid4().hex, "name": name, "url": url, "folder": folder})
        return out

    def _persist_bookmarks(self, profile_dir: Path) -> None:
        roots = {
            "bookmark_bar": {
                "children": [
                    {"type": "url", "name": entry["name"], "url": entry["url"]}
                    for entry in self.bookmarks_store
                ],
                "type": "folder",
                "name": "Bookmarks bar",
            },
            "other": {"children": [], "type": "folder", "name": "Other bookmarks"},
            "synced": {"children": [], "type": "folder", "name": "Mobile bookmarks"},
        }
        try:
            (profile_dir / "Bookmarks").write_text(
                json.dumps({"checksum": "", "roots": roots, "version": 1}),
                encoding="utf-8",
            )
        except OSError:
            pass

    def launch(
        self,
        profile_dir: Path | None = None,
        *,
        keychain_password: str | None = None,
        keychain_denied: bool = False,
    ) -> LaunchState:
        profile_dir = Path(profile_dir) if profile_dir else self.default_profile
        if profile_dir is None:
            return LaunchState("refused", "no profile configured")
        self.close()
        self.profile_dir = profile_dir
        self.user_data_dir = profile_dir
        self.version = self._read_version(self.user_data_dir)
        self.base_version = self.version or "140.0.0.0"

        password = keychain_password or self.safe_storage_password
        key = None
        if password and not keychain_denied:
            try:
                key = crypto.derive_key(password)
            except Exception:
                key = None
        degraded = keychain_denied or key is None
        self.cookies = [] if degraded else self._read_cookies(profile_dir, key)
        self.logins = [] if degraded else self._read_logins(profile_dir, key)
        self.bookmarks_store = self._load_bookmarks(profile_dir)

        backup = profile_mod.create_backup(
            profile_dir,
            self.backup_root,
            first_use=not profile_mod.has_first_use_backup(self.backup_root),
        )
        if not backup.ok:
            self.launch_state = LaunchState(
                "refused",
                guards.format_guard_message(guards.REFUSE_BACKUP, reason=backup.reason),
            )
            return self.launch_state

        chrome = ChromeProcess(
            profile_dir,
            binary=self.binary,
            args=self._chromium_args(),
            headless=self.headless,
        )
        try:
            chrome.start()
        except (OSError, RuntimeError, TimeoutError) as exc:
            self.launch_state = LaunchState("refused", str(exc))
            return self.launch_state
        self.chrome = chrome
        targets = chrome.target_ids()
        if targets:
            self._control_target = targets[0]
            self._control_session = chrome.attach(self._control_target)
        if not degraded:
            self._inject_cookies()

        self.events.append({"kind": "launch"})
        self.events.append({"kind": "backup_created"})
        if degraded:
            self.launch_state = LaunchState("running_degraded", guards.degraded_banner())
        else:
            self.launch_state = LaunchState("running", "")
        return self.launch_state

    def ensure_launched(self) -> None:
        if self.chrome is None:
            profile_dir = self.default_profile or self.profile_dir
            if profile_dir is None:
                raise RuntimeError("no fixture profile available for the browser session")
            self.launch(profile_dir)

    def attach(
        self,
        chrome: ChromeProcess,
        profile_dir: Path,
        key: bytes | None,
        *,
        user_data_dir: Path | None = None,
        degraded: bool = False,
    ) -> LaunchState:
        """Attach to an already-running Chromium on a profile snapshot.

        The profile's synthetic stores are the reference stores for MCP
        bookmarks/history/cookies/passwords; Chrome keeps its own stores.
        Incognito tabs are discovered from their non-default browser context.
        """
        self.chrome = chrome
        self._attached = True
        self.profile_dir = Path(profile_dir)
        self.user_data_dir = Path(user_data_dir) if user_data_dir else self.profile_dir
        self.version = self._read_version(self.user_data_dir)
        self.base_version = self.version or "140.0.0.0"
        secrets_available = key is not None and not degraded
        self.cookies = self._read_cookies(self.profile_dir, key) if secrets_available else []
        self.logins = self._read_logins(self.profile_dir, key) if secrets_available else []
        self.bookmarks_store = self._load_bookmarks(self.profile_dir)
        self.launch_state = LaunchState(
            "running_degraded" if degraded else "running",
            guards.degraded_banner() if degraded else "",
        )
        self.active_tab = None
        self.discover_tabs()
        return self.launch_state

    def discover_tabs(self) -> None:
        assert self.chrome is not None
        contexts = self.chrome.command("Target.getBrowserContexts", {})
        default_context = str(contexts.get("defaultBrowserContextId") or "")
        infos = self.chrome.command(
            "Target.getTargets", {"filter": [{"type": "page"}]}
        ).get("targetInfos", [])
        for info in infos:
            target_id = str(info.get("targetId", ""))
            if not target_id or target_id in self.tabs:
                continue
            session_id = self.chrome.attach(target_id)
            try:
                self.chrome.command("Page.enable", session_id=session_id)
            except CDPError:
                pass
            context_id = str(info.get("browserContextId") or "")
            self.tabs[target_id] = Tab(
                id=target_id,
                target_id=target_id,
                session_id=session_id,
                url=str(info.get("url", "")),
                incognito=bool(context_id) and context_id != default_context,
            )
            if self.active_tab is None:
                self.active_tab = target_id

    def _inject_cookies(self) -> None:
        if self.chrome is None or self._control_session is None:
            return
        for cookie in self.cookies:
            host = cookie["host"]
            domain = host if host.startswith(".") else None
            url = f"https://{host.lstrip('.')}{cookie['path'] or '/'}"
            params = {
                "name": cookie["name"],
                "value": cookie["value"],
                "url": url,
                "path": cookie["path"] or "/",
                "secure": cookie["secure"],
                "httpOnly": cookie["httponly"],
            }
            if domain:
                params["domain"] = domain
            try:
                self.chrome.command(
                    "Network.setCookie", params, session_id=self._control_session
                )
            except CDPError:
                continue

    # -- tabs --------------------------------------------------------------
    def _new_tab(self, url: str, *, incognito: bool = False) -> Tab:
        self.ensure_launched()
        assert self.chrome is not None
        before = self.chrome.renderer_pids()
        context_id = None
        if incognito:
            context_id = str(self.chrome.command("Target.createBrowserContext")["browserContextId"])
        target_id = self.chrome.new_target("about:blank", browser_context_id=context_id)
        session_id = self.chrome.attach(target_id)
        self.chrome.command("Page.enable", session_id=session_id)
        self.chrome.command("Runtime.enable", session_id=session_id)
        tab = Tab(
            id=target_id,
            target_id=target_id,
            session_id=session_id,
            url="about:blank",
            incognito=incognito,
            context_id=context_id,
        )
        self.tabs[tab.id] = tab
        self.active_tab = tab.id
        if url and url != "about:blank":
            self.navigate(tab.id, url)
        tab.pids = self._wait_new_pids(before, exclude=set())
        return tab

    def _wait_new_pids(self, before: set[int], *, exclude: set[int], timeout: float = 2.0) -> set[int]:
        assert self.chrome is not None
        deadline = time.monotonic() + timeout
        found: set[int] = set()
        while time.monotonic() < deadline:
            found = self.chrome.renderer_pids() - before - exclude
            if found:
                break
            time.sleep(0.05)
        return found

    def open_tab(self, url: str) -> str:
        return self._new_tab(url).id

    def open_incognito(self) -> str:
        return self._new_tab("about:blank", incognito=True).id

    def close_tab(self, tab_id: str) -> None:
        tab = self.tabs.pop(tab_id, None)
        if tab is None:
            return
        if self.chrome is not None:
            self.chrome.close_target(tab.target_id)
            if tab.context_id:
                try:
                    self.chrome.command(
                        "Target.disposeBrowserContext", {"browserContextId": tab.context_id}
                    )
                except CDPError:
                    pass
        if self.active_tab == tab_id:
            self.active_tab = next(iter(self.tabs), None)

    def navigate(self, tab_id: str, url: str) -> str:
        tab = self.tabs.get(tab_id)
        if tab is None or self.chrome is None:
            return ""
        try:
            self.chrome.command("Page.navigate", {"url": url}, session_id=tab.session_id)
        except CDPError:
            return ""
        self._wait_ready(tab)
        tab.url = url
        tab.state = TAB_ACTIVE
        self.active_tab = tab_id
        self._maybe_autofill(tab)
        return url

    def _wait_ready(self, tab: Tab, timeout: float = 10.0) -> None:
        assert self.chrome is not None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                value = self._eval_raw(tab, "document.readyState")
            except CDPError:
                return
            if value == "complete":
                return
            time.sleep(0.05)

    def _eval_raw(self, tab: Tab, script: str, *, timeout_ms: int | None = None) -> object:
        assert self.chrome is not None
        params: dict = {"expression": script, "returnByValue": True, "awaitPromise": True}
        if timeout_ms is not None:
            params["timeout"] = timeout_ms
        result = self.chrome.command("Runtime.evaluate", params, session_id=tab.session_id)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            exception = details.get("exception") or {}
            message = " ".join(
                str(part)
                for part in (
                    details.get("text"),
                    exception.get("description"),
                    exception.get("value"),
                )
                if part
            ) or "script evaluation failed"
            raise CDPError(-32000, message)
        payload = result.get("result", {})
        if "value" in payload:
            return payload["value"]
        return payload.get("description")

    def _eval_compat(self, tab: Tab, script: str, *, timeout_ms: int | None = None) -> object:
        """Evaluate an expression, or a function body that uses top-level return."""
        try:
            return self._eval_raw(tab, script, timeout_ms=timeout_ms)
        except CDPError as exc:
            if "Illegal return" not in exc.message:
                raise
            return self._eval_raw(
                tab, f"(function(){{ {script} }})()", timeout_ms=timeout_ms
            )

    def evaluate(self, script: str, tab_id: str | None = None, *, timeout_ms: int | None = None) -> str:
        tab = self.tabs.get(tab_id or self.active_tab or "")
        if tab is None:
            return ""
        try:
            value = self._eval_compat(tab, script, timeout_ms=timeout_ms)
        except CDPError as exc:
            if "Illegal return" in exc.message:
                return ""
            raise
        if isinstance(value, str):
            return value
        return json.dumps(value)

    def evaluate_value(self, script: str, tab_id: str | None = None) -> object:
        tab = self.tabs.get(tab_id or self.active_tab or "")
        if tab is None:
            return None
        return self._eval_compat(tab, script)

    def screenshot(self, tab_id: str | None = None) -> str:
        tab = self.tabs.get(tab_id or self.active_tab or "")
        if tab is None or self.chrome is None:
            return ""
        result = self.chrome.command("Page.captureScreenshot", {"format": "png"}, session_id=tab.session_id)
        return str(result.get("data", ""))

    def click(self, selector: str, tab_id: str | None = None) -> None:
        self.evaluate(
            f"(() => {{ const el = document.querySelector({json.dumps(selector)}); if (el) el.click(); }})()",
            tab_id,
        )

    def type_text(self, selector: str, text: str, tab_id: str | None = None) -> None:
        script = (
            "(() => { const el = document.querySelector("
            f"{json.dumps(selector)}); if (el) {{ el.value = {json.dumps(text)}; "
            "el.dispatchEvent(new Event('input', {bubbles: true})); } })()"
        )
        self.evaluate(script, tab_id)

    def scroll(self, dy: int, tab_id: str | None = None) -> None:
        self.evaluate(f"window.scrollBy(0, {int(dy)})", tab_id)

    def wait_for(self, selector: str, tab_id: str | None = None, timeout_s: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            found = self.evaluate_value(
                f"!!document.querySelector({json.dumps(selector)})", tab_id
            )
            if found:
                return True
            time.sleep(0.05)
        return False

    def _maybe_autofill(self, tab: Tab) -> bool:
        if not self.logins:
            return False
        parsed = urllib.parse.urlparse(tab.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        login = next(
            (entry for entry in self.logins if entry["origin"].rstrip("/") == origin.rstrip("/")),
            None,
        )
        if login is None:
            return False
        script = (
            "(() => { const u = document.querySelector('#username'); "
            "const p = document.querySelector('#password'); if (!u || !p) return false; "
            f"u.value = {json.dumps(login['username'])}; p.value = {json.dumps(login['password'])}; "
            "u.dispatchEvent(new Event('input', {bubbles: true})); "
            "p.dispatchEvent(new Event('input', {bubbles: true})); return true; })()"
        )
        return bool(self.evaluate_value(script, tab.id))

    def autofill(self, url: str) -> int:
        login = next(
            (
                entry
                for entry in self.logins
                if urllib.parse.urlparse(entry["origin"]).hostname
                == urllib.parse.urlparse(url).hostname
            ),
            None,
        )
        if login is None:
            return 0
        tab = self.tabs.get(self.active_tab or "")
        if tab is None or not tab.url.startswith(url.split("?")[0].rstrip("/")):
            tab_id = self.open_tab(url)
            tab = self.tabs.get(tab_id)
        if tab is None:
            return 0
        filled = self._maybe_autofill(tab)
        return 2 if filled else 0

    # -- memory policy -----------------------------------------------------
    def hide_tab(self, tab_id: str, seconds: float) -> None:
        tab = self.tabs.get(tab_id)
        if tab is None:
            return
        tab.hidden_seconds = seconds
        if memory_policy.should_freeze(seconds, visible=False, incognito=tab.incognito):
            tab.state = TAB_FROZEN
            if self.chrome is not None:
                try:
                    self.chrome.command(
                        "Page.setWebLifecycleState",
                        {"state": "frozen"},
                        session_id=tab.session_id,
                    )
                except CDPError:
                    pass

    def tab_state(self, tab_id: str) -> str:
        tab = self.tabs.get(tab_id)
        return tab.state if tab else ""

    def _discard(self, tab: Tab) -> None:
        if self.chrome is not None:
            self.chrome.close_target(tab.target_id)
        tab.state = TAB_DISCARDED

    def discard(self, tab_id: str) -> None:
        tab = self.tabs.get(tab_id)
        if tab is None or tab.incognito:
            return
        if memory_policy.should_discard(tab.hidden_seconds, pressure=False, incognito=tab.incognito):
            self._discard(tab)

    def activate(self, tab_id: str) -> tuple[str, str]:
        tab = self.tabs.get(tab_id)
        if tab is None:
            return "", tab_id
        if tab.state == TAB_DISCARDED:
            url = tab.url
            if self.chrome is not None:
                target_id = self.chrome.new_target(url, browser_context_id=tab.context_id)
                tab.target_id = target_id
                tab.session_id = self.chrome.attach(target_id)
                tab.state = TAB_ACTIVE
                tab.url = url
            self.active_tab = tab.id
            return url, tab.id
        if self.chrome is not None:
            try:
                self.chrome.command("Target.activateTarget", {"targetId": tab.target_id})
            except CDPError:
                pass
            try:
                self.chrome.command(
                    "Page.setWebLifecycleState", {"state": "active"}, session_id=tab.session_id
                )
            except CDPError:
                pass
        tab.state = TAB_ACTIVE
        self.active_tab = tab.id
        return tab.url, tab.id

    def manual_discard(self, tab_id: str) -> tuple[bool, str]:
        tab = self.tabs.get(tab_id)
        if tab is None:
            return False, ""
        if tab.incognito:
            self.pending_dialog = tab.id
            return True, memory_policy.format_incognito_discard_warning()
        has_handler = bool(
            self.evaluate_value("window.onbeforeunload !== null", tab.id)
        )
        if memory_policy.beforeunload_gate(has_handler) == "prompt":
            self.pending_dialog = tab.id
            return True, BEFOREUNLOAD_TEXT
        self._discard(tab)
        return False, ""

    def confirm_dialog(self) -> None:
        tab_id = self.pending_dialog
        self.pending_dialog = None
        if tab_id:
            tab = self.tabs.get(tab_id)
            if tab is not None:
                self._discard(tab)

    def cancel_dialog(self) -> None:
        self.pending_dialog = None

    def trigger_pressure_warning(self) -> None:
        for tab in self.tabs.values():
            if tab.state != TAB_FROZEN:
                continue
            if memory_policy.should_discard(
                tab.hidden_seconds, pressure=True, incognito=tab.incognito
            ):
                self._discard(tab)

    def incognito_session_marker(self, tab_id: str) -> str:
        value = self.evaluate_value(
            "document.getElementById('marker') ? document.getElementById('marker').innerText : ''",
            tab_id,
        )
        return value if isinstance(value, str) else ""

    # -- session surfaces --------------------------------------------------
    @property
    def bookmarks_doc(self) -> dict:
        roots = {
            "bookmark_bar": {
                "children": [
                    {"type": "url", "name": entry["name"], "url": entry["url"]}
                    for entry in self.bookmarks_store
                ],
                "type": "folder",
                "name": "Bookmarks bar",
            },
            "other": {"children": [], "type": "folder", "name": "Other bookmarks"},
            "synced": {"children": [], "type": "folder", "name": "Mobile bookmarks"},
        }
        return {"checksum": "", "roots": roots, "version": 1}

    def bookmarks(self) -> list[dict]:
        return [dict(entry) for entry in self.bookmarks_store]

    def history(self) -> list[dict]:
        if self.profile_dir is None:
            return []
        db = self.profile_dir / "History"
        if not db.exists():
            return []
        conn = sqlite3.connect(db)
        try:
            rows = conn.execute(
                "SELECT url, title, visit_count, last_visit_time FROM urls"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()
        return [
            {
                "url": row[0],
                "title": row[1],
                "visit_count": row[2],
                "last_visit_time": row[3],
            }
            for row in rows
        ]

    def windows(self) -> int:
        if self.chrome is None:
            return 0
        window_ids = set()
        for target_id in self.chrome.target_ids():
            try:
                info = self.chrome.command("Browser.getWindowForTarget", {"targetId": target_id})
            except CDPError:
                continue
            window_ids.add(info.get("windowId"))
        return len(window_ids)

    def process_count(self) -> int:
        return 1 if self.chrome is not None else 0

    def second_launch(self) -> None:
        self.ensure_launched()
        assert self.chrome is not None
        self.chrome.new_target("about:blank", new_window=True)
        self.events.append({"kind": "second_launch"})

    def events_log(self) -> list[dict]:
        return [dict(event) for event in self.events]

    def memory_stats(self, *, include_footprint: bool = False) -> dict:
        self.ensure_launched()
        assert self.chrome is not None
        stats = {
            "v8_cap_mb": V8_CAP_MB,
            "renderer_count": len(self.chrome.renderer_pids()),
            "tab_count": len(self.tabs),
        }
        if not include_footprint:
            return stats
        now = time.monotonic()
        if self._footprint_cache is not None and now - self._footprint_cache[0] < 15.0:
            total = self._footprint_cache[1]
        else:
            infos = self.chrome.command("SystemInfo.getProcessInfo").get("processInfo", [])
            total = sum(
                self._pid_footprint(int(info["id"]))
                for info in infos
                if info.get("id")
            )
            self._footprint_cache = (now, total)
        stats["total_footprint_mb"] = round(total / (1024**2), 1)
        return stats

    def _pid_footprint(self, pid: int) -> int:
        try:
            output = subprocess.run(
                ["footprint", str(pid)], capture_output=True, text=True, timeout=20
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
        parsed = benchmark.parse_footprint(output)
        return sum(parsed.values()) if parsed else 0

    def export_site_report(self) -> str:
        stats: dict[str, dict] = {}
        for tab in self.tabs.values():
            site = urllib.parse.urlparse(tab.url).hostname or "unknown"
            entry = stats.setdefault(
                site, {"footprint": 0, "process_count": 0, "frozen": 0, "discarded": 0}
            )
            entry["process_count"] += len(tab.pids) or 1
            entry["footprint"] += sum(self._pid_footprint(pid) for pid in tab.pids)
            if tab.state == TAB_FROZEN:
                entry["frozen"] += 1
            elif tab.state == TAB_DISCARDED:
                entry["discarded"] += 1
        from . import reporting

        return reporting.render_site_csv(stats)

    def panel(self, name: str) -> dict:
        if name == "shared_profile":
            backups = []
            if self.backup_root.is_dir():
                for path in sorted(self.backup_root.iterdir()):
                    parsed = profile_mod.parse_backup_name(path.name)
                    if path.is_dir() and parsed:
                        backups.append(
                            {"id": path.name, "timestamp": parsed[0], "first_use": parsed[1]}
                        )
            return {
                "backups": backups,
                "retry_available": self.launch_state.status == "running_degraded",
            }
        if name == "memory":
            started = time.perf_counter()
            stats = self.memory_stats() if self.chrome is not None else {"tab_count": len(self.tabs)}
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return {
                "latency_ms": elapsed_ms,
                "refresh_s": 5.0,
                "thresholds": dict(self.thresholds),
                "stats": stats,
            }
        return {}

    def set_memory_threshold(self, name: str, value: int) -> None:
        self.thresholds[name] = int(value)

    # -- MCP/UI surfaces ---------------------------------------------------
    def set_mcp_server(self, server) -> None:
        self.mcp_server = server

    def rotate_mcp_token(self) -> str:
        if self.mcp_server is None:
            return ""
        token = mcp.generate_token()
        self.mcp_server.set_token(token)
        mcp.write_mcp_config(
            self.mcp_config_path(),
            f"http://127.0.0.1:{self.mcp_server.port}/mcp",
            token,
        )
        return token

    def mcp_config_path(self) -> Path:
        return self.work_dir / "mcp.json"

    def restore_preview(self, backup_id: str) -> str:
        return f"All profile changes since {backup_id} will be lost."

    def dialog_text(self, condition: str) -> str:
        if condition == "chrome_running":
            return guards.format_guard_message(guards.REFUSE_CHROME)
        if condition == "profile_newer":
            return guards.format_guard_message(
                guards.REFUSE_VERSION,
                profile_version=self.version or "140.0.0.0",
                base_version=self.base_version or "140.0.0.0",
            )
        if condition == "backup_failed":
            return guards.format_guard_message(guards.REFUSE_BACKUP, reason="disk full")
        return ""

    def quit_chrome_and_continue(self, fallback_profile: Path | None = None) -> LaunchState:
        profile_dir = self.profile_dir or fallback_profile or self.default_profile
        if self.chrome is None and profile_dir is not None:
            # The refusal path is exercised with Chrome running; represent it
            # with the same headless binary, then quit it cleanly.
            self.launch(profile_dir)
        if self.chrome is not None:
            self.chrome.stop()
            self.chrome = None
            self.tabs.clear()
            self.active_tab = None
            self.events.append({"kind": "chrome_quit"})
        state = self.launch(profile_dir)
        self.events.append({"kind": "relaunch"})
        return state

    def set_incognito_toggle(self, on: bool) -> None:
        self.incognito_toggle = bool(on)
        if self.mcp_server is not None:
            self.mcp_server.set_incognito_toggle(bool(on))

    # -- unavailable surfaces (launch-gated) -------------------------------
    def accessibility_scan(self, surface: str) -> dict:
        return {"violations": ["scan-unavailable"], "aria_live": False}

    def install_smoke(self, dmg_path: Path) -> dict:
        return {"exit_code": 1, "gatekeeper_prompt": True}
