"""Minimal synchronous Chrome DevTools Protocol client over a WebSocket.

The browser engine drives a Chromium binary (stock Chrome in this repo's
tests; the fork build via MEMORY_BROWSER_BINARY at release) on a throwaway
profile. No user profile, Keychain item, or browser session is touched:
Chrome runs headless with --use-mock-keychain on a synthetic profile.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

import websocket

DEFAULT_BINARY = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEVTOOLS_TIMEOUT_S = 20.0
COMMAND_TIMEOUT_S = 90.0
RSS_POLL_S = 2.0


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


def _descendants(root_pid: int, table: dict[int, tuple[int, int]] | None = None) -> list[int]:
    """Every live descendant of root_pid (depth-first), parents before children."""
    table = table if table is not None else _process_table()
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


def tree_rss_mb(root_pid: int, table: dict[int, tuple[int, int]] | None = None) -> float:
    """Resident memory of root_pid plus all descendants, in MB."""
    table = table if table is not None else _process_table()
    rss_kb = table.get(root_pid, (0, 0))[1]
    for pid in _descendants(root_pid, table):
        rss_kb += table.get(pid, (0, 0))[1]
    return rss_kb / 1024.0


class CDPError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"CDP {code}: {message}")
        self.code = code
        self.message = message


class ChromeProcess:
    """A headless Chromium process plus a synchronous CDP connection."""

    def __init__(
        self,
        profile_dir: Path,
        *,
        binary: str | None = None,
        args: list[str] | None = None,
        headless: bool = True,
        mock_keychain: bool = True,
        start_url: str = "about:blank",
        max_rss_mb: float | None = None,
        log_path: Path | None = None,
    ) -> None:
        self.profile_dir = Path(profile_dir)
        self.binary = binary or os.environ.get("MEMORY_BROWSER_BINARY") or DEFAULT_BINARY
        self.args = list(args or [])
        self.headless = headless
        self.mock_keychain = mock_keychain
        self.start_url = start_url
        if max_rss_mb is None:
            max_rss_mb = float(os.environ.get("MB_CHROME_MAX_RSS_MB", "0"))
        # 0 disables the ceiling. Tests set MB_CHROME_MAX_RSS_MB so one runaway
        # browser fails its own test instead of taking the host down.
        self.max_rss_mb = max_rss_mb
        self.log_path = Path(log_path) if log_path else None
        self.proc: subprocess.Popen | None = None
        self.ws: websocket.WebSocket | None = None
        self._next_id = 0
        self._lock = threading.Lock()
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None
        self._limit_breach = ""

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self.proc is not None:
            raise RuntimeError("browser already started")
        if not Path(self.binary).exists():
            raise FileNotFoundError(f"Chromium binary not found: {self.binary}")
        active = self.profile_dir / "DevToolsActivePort"
        active.unlink(missing_ok=True)
        command = [self.binary]
        if self.headless:
            command.append("--headless=new")
        command += [
            "--remote-debugging-port=0",
            f"--user-data-dir={self.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1280,800",
        ]
        if self.mock_keychain:
            command.append("--use-mock-keychain")
        command += [*self.args, self.start_url]
        log_file = None
        if self.log_path is not None:
            log_file = open(self.log_path, "ab")
        self.proc = subprocess.Popen(
            command,
            stdout=log_file or subprocess.DEVNULL,
            stderr=log_file or subprocess.DEVNULL,
        )
        self._log_file = log_file
        deadline = time.monotonic() + DEVTOOLS_TIMEOUT_S
        while time.monotonic() < deadline:
            if active.exists() and active.stat().st_size > 0:
                break
            if self.proc.poll() is not None:
                raise RuntimeError(f"browser exited during startup ({self.proc.returncode})")
            time.sleep(0.05)
        else:
            raise TimeoutError("browser did not publish DevToolsActivePort")
        lines = active.read_text(encoding="utf-8").splitlines()
        port, path = lines[0].strip(), lines[1].strip()
        self.ws = websocket.create_connection(
            f"ws://127.0.0.1:{port}{path}",
            timeout=COMMAND_TIMEOUT_S,
            suppress_origin=True,
        )
        self.command("Browser.getVersion")
        self._limit_breach = ""
        self._watch_stop.clear()
        if self.max_rss_mb > 0:
            self._watch_thread = threading.Thread(
                target=self._watch_rss, name="chromium-rss-watch", daemon=True
            )
            self._watch_thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Clean shutdown (Browser.close); force-kill the whole tree if it hangs."""
        proc = self.proc
        if proc is None:
            return
        self._watch_stop.set()
        root = proc.pid
        snapshot = _descendants(root)  # capture helpers before the parent exits
        try:
            self.command("Browser.close", timeout_s=2.0)
        except Exception:
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._signal_tree(root, snapshot, signal.SIGTERM)
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._signal_tree(root, snapshot, signal.SIGKILL)
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            # Renderers and helpers can outlive the browser process; never
            # leave them behind (a leaked tree per test is how a suite balloons).
            self._signal_tree(root, snapshot, signal.SIGKILL)
            if self.ws is not None:
                try:
                    self.ws.close()
                except Exception:
                    pass
            self.ws = None
            self.proc = None

    def _signal_tree(self, root: int, snapshot: list[int], sig: int) -> None:
        table = _process_table()
        for pid in [root, *snapshot]:
            ppid = table.get(pid, (None, 0))[0]
            # Skip PIDs that vanished or were recycled by an unrelated process.
            if ppid is None or (pid != root and ppid not in (root, 1)):
                continue
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

    def _kill_tree(self) -> None:
        proc = self.proc
        if proc is None:
            return
        root = proc.pid
        snapshot = _descendants(root)
        self._signal_tree(root, snapshot, signal.SIGKILL)

    def _watch_rss(self) -> None:
        proc = self.proc
        if proc is None:
            return
        root = proc.pid
        while not self._watch_stop.wait(RSS_POLL_S):
            rss = tree_rss_mb(root)
            if rss > self.max_rss_mb:
                self._limit_breach = (
                    f"Chromium process tree exceeded {self.max_rss_mb:.0f} MB "
                    f"(observed {rss:.0f} MB); killed to protect the host"
                )
                self._kill_tree()
                return

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc is not None else None

    # -- CDP ---------------------------------------------------------------
    def command(
        self,
        method: str,
        params: dict | None = None,
        *,
        session_id: str | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        if self.ws is None:
            raise RuntimeError("browser is not running")
        if self._limit_breach:
            raise RuntimeError(self._limit_breach)
        with self._lock:
            self._next_id += 1
            message: dict = {"id": self._next_id, "method": method, "params": params or {}}
            if session_id:
                message["sessionId"] = session_id
            try:
                self.ws.send(json.dumps(message))
                while True:
                    reply = json.loads(self.ws.recv())
                    if reply.get("id") != message["id"]:
                        continue  # event or another reply; this client is synchronous
                    if "error" in reply:
                        error = reply["error"]
                        raise CDPError(int(error.get("code", -1)), str(error.get("message", "")))
                    return reply.get("result", {})
            except websocket.WebSocketTimeoutException:
                if self._limit_breach:
                    raise RuntimeError(self._limit_breach) from None
                raise TimeoutError(f"CDP command timed out: {method}") from None
            except websocket.WebSocketConnectionClosedException:
                if self._limit_breach:
                    raise RuntimeError(self._limit_breach) from None
                raise CDPError(-1, "browser connection closed") from None

    # -- helpers -----------------------------------------------------------
    def new_target(self, url: str = "about:blank", *, browser_context_id: str | None = None,
                   new_window: bool = False) -> str:
        params: dict = {"url": url}
        if browser_context_id:
            params["browserContextId"] = browser_context_id
        if new_window:
            params["newWindow"] = True
        return str(self.command("Target.createTarget", params)["targetId"])

    def attach(self, target_id: str) -> str:
        return str(
            self.command("Target.attachToTarget", {"targetId": target_id, "flatten": True})[
                "sessionId"
            ]
        )

    def close_target(self, target_id: str) -> None:
        try:
            self.command("Target.closeTarget", {"targetId": target_id})
        except CDPError:
            pass

    def target_ids(self, *, type_filter: str = "page") -> list[str]:
        result = self.command("Target.getTargets", {"filter": [{"type": type_filter}]})
        return [str(info["targetId"]) for info in result.get("targetInfos", [])]

    def renderer_pids(self) -> set[int]:
        result = self.command("SystemInfo.getProcessInfo")
        return {
            int(info["id"])
            for info in result.get("processInfo", [])
            if info.get("type") == "renderer"
        }
