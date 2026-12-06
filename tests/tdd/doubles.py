"""Test adapters for the ports in memory_browser.ports.

GREEN PHASE: the red-phase stubs are replaced by real adapters.
BrowserDriver -> BrowserEngine driving headless Chromium on a synthetic
profile (the fork build via MEMORY_BROWSER_BINARY at release); McpClient ->
the loopback JSON-RPC server in memory_browser.mcp_server. The Benchmark
harness stays a deliberate gate sentinel: the memory KPI and load-time /
cold-start / network-capture gates require the built fork and the release
machine, so they report "not run" and fail, rather than inventing numbers.

No real browser profile, Keychain item, or user session is touched: every
session uses a synthetic fixture profile and --use-mock-keychain.
"""

from __future__ import annotations

import atexit
import datetime
import hashlib
import os
import platform
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fixture_site
import helpers
from memory_browser import mcp
from memory_browser.browser import BrowserEngine
from memory_browser.cdp import DEFAULT_BINARY
from memory_browser.mcp_client import McpClientAdapter
from memory_browser.mcp_server import McpServer
from memory_browser.ports import (
    A11yResult,
    ActivateResult,
    CaptureResult,
    DialogResult,
    HarnessReport,
    LaunchResult,
    McpResponse,
    PanelData,
    SmokeResult,
)

_UNSET = object()
_current: "_Session | None" = None

# The suite drives a real headless Chromium. Keep the test instance deliberately
# small: the 10-renderer / 1024 MB defaults are product contract values, not
# something a fixture-page test needs, and four mutation workers each holding
# them is enough to exhaust the host.
TEST_RENDERER_LIMIT = os.environ.get("MB_TEST_RENDERER_LIMIT", "2")
TEST_V8_CAP_MB = os.environ.get("MB_TEST_V8_CAP_MB", "256")


def _test_chrome_args(site: fixture_site.FixtureSite) -> list[str]:
    return [
        *site.chrome_args(),
        f"--renderer-process-limit={TEST_RENDERER_LIMIT}",
        f"--js-flags=--max-old-space-size={TEST_V8_CAP_MB}",
        "--disable-gpu",
        "--disable-extensions",
    ]


class _Session:
    def __init__(self) -> None:
        self.site = fixture_site.start()
        self.work_dir = Path(tempfile.mkdtemp(prefix="mb-session-"))
        self.default_profile = helpers.make_fixture_profile(self.work_dir / "profile")
        self.engine = BrowserEngine(
            self.work_dir,
            default_profile=self.default_profile,
            safe_storage_password=helpers.FIXTURE_SAFE_STORAGE_PASSWORD,
            chrome_args=_test_chrome_args(self.site),
        )
        self.server = McpServer(
            self.engine,
            url_mapper=self.site.map_url,
            insecure_tls=True,
        ).start()
        self.engine.set_mcp_server(self.server)

    def close(self) -> None:
        try:
            self.server.close()
        finally:
            try:
                self.engine.close()
            finally:
                shutil.rmtree(self.work_dir, ignore_errors=True)


def _session() -> _Session:
    global _current
    if _current is None:
        _current = _Session()
    return _current


def close_session() -> None:
    global _current
    if _current is not None:
        _current.close()
        _current = None


atexit.register(close_session)


class StubBrowserDriver:
    def __init__(self) -> None:
        global _current
        if _current is not None:
            _current.close()
        _current = _Session()
        self.session = _current
        self.engine = _current.engine

    # -- launch -----------------------------------------------------------
    def launch(self, profile_dir: Path | None = None, **kwargs: Any) -> LaunchResult:
        keychain = kwargs.get("keychain")
        password = keychain.read_safe_storage() if keychain is not None else None
        state = self.engine.launch(
            profile_dir,
            keychain_password=password,
            keychain_denied=bool(kwargs.get("keychain_denied")),
        )
        return LaunchResult(state.status, state.banner)

    # -- profile surfaces -------------------------------------------------
    def bookmarks(self) -> list:
        return self.engine.bookmarks()

    def history(self) -> list:
        return self.engine.history()

    def evaluate(self, script: str, tab_id: str | None = None) -> str:
        return self.engine.evaluate(script, tab_id)

    # -- tabs -------------------------------------------------------------
    def open_tab(self, url: str) -> str:
        return self.engine.open_tab(url)

    def open_incognito(self) -> str:
        return self.engine.open_incognito()

    def close_tab(self, tab_id: str) -> None:
        self.engine.close_tab(tab_id)

    def navigate(self, tab_id: str, url: str) -> str:
        return self.engine.navigate(tab_id, url)

    def tab_state(self, tab_id: str) -> str:
        return self.engine.tab_state(tab_id)

    def activate(self, tab_id: str) -> ActivateResult:
        url, _ = self.engine.activate(tab_id)
        return ActivateResult(url=url)

    def hide_tab(self, tab_id: str, seconds: float) -> None:
        self.engine.hide_tab(tab_id, seconds)

    def discard(self, tab_id: str) -> None:
        self.engine.discard(tab_id)

    # -- dialogs ----------------------------------------------------------
    def manual_discard(self, tab_id: str) -> DialogResult:
        appeared, text = self.engine.manual_discard(tab_id)
        return DialogResult(appeared=appeared, text=text)

    def confirm_dialog(self) -> None:
        self.engine.confirm_dialog()

    def cancel_dialog(self) -> None:
        self.engine.cancel_dialog()

    def trigger_pressure_warning(self) -> None:
        self.engine.trigger_pressure_warning()

    def dialog_text(self, condition: str) -> str:
        return self.engine.dialog_text(condition)

    def quit_chrome_and_continue(self) -> LaunchResult:
        state = self.engine.quit_chrome_and_continue()
        return LaunchResult(state.status, state.banner)

    # -- panels and stats -------------------------------------------------
    def panel(self, name: str) -> PanelData:
        data = self.engine.panel(name)
        return PanelData(
            backups=data.get("backups", []),
            latency_ms=float(data.get("latency_ms", 9999.0)),
            refresh_s=float(data.get("refresh_s", 0.0)),
            retry_available=bool(data.get("retry_available", False)),
            thresholds=data.get("thresholds", {}),
        )

    def memory_stats(self) -> dict:
        return self.engine.memory_stats()

    def set_memory_threshold(self, name: str, value: int) -> None:
        self.engine.set_memory_threshold(name, value)

    def export_site_report(self) -> str:
        return self.engine.export_site_report()

    # -- MCP surfaces -----------------------------------------------------
    def rotate_mcp_token(self) -> str:
        return self.engine.rotate_mcp_token()

    def mcp_config_path(self) -> Path:
        return self.engine.mcp_config_path()

    def set_incognito_toggle(self, on: bool) -> None:
        self.engine.set_incognito_toggle(on)

    def incognito_session_marker(self, tab_id: str) -> str:
        return self.engine.incognito_session_marker(tab_id)

    def restore_preview(self, backup_id: str) -> str:
        return self.engine.restore_preview(backup_id)

    # -- launch-gated surfaces (deliberately unavailable here) -----------
    def accessibility_scan(self, surface: str) -> A11yResult:
        data = self.engine.accessibility_scan(surface)
        return A11yResult(violations=data["violations"], aria_live=data["aria_live"])

    def install_smoke(self, dmg_path: Path) -> SmokeResult:
        data = self.engine.install_smoke(dmg_path)
        return SmokeResult(
            exit_code=int(data["exit_code"]),
            gatekeeper_prompt=bool(data["gatekeeper_prompt"]),
        )

    # -- singleton surfaces ----------------------------------------------
    def windows(self) -> int:
        return self.engine.windows()

    def process_count(self) -> int:
        return self.engine.process_count()

    def second_launch(self) -> None:
        self.engine.second_launch()

    def events(self) -> list:
        return self.engine.events_log()


class StubMcpClient:
    def __init__(self, token: str | None = None, download_dir: Path | None = None) -> None:
        session = _session()
        self.session = session
        if download_dir is not None:
            session.server.set_download_dir(download_dir)
        session.engine.ensure_launched()
        self.token = token if token is not None else session.server.token
        self._client = McpClientAdapter(session.server.endpoint_url(), self.token)

    def call(self, tool: str, args: dict | None = None, token: object = _UNSET) -> McpResponse:
        if token is _UNSET:
            return self._client.call(tool, args)
        return self._client.call(tool, args, token=token)

    def audit_counters(self) -> dict:
        return self.session.server.counters_snapshot()

    def endpoint(self) -> tuple[str, int]:
        return ("127.0.0.1", self.session.server.port)


class StubHarness:
    """Harness adapter for the KPI/guardrail gates.

    If `tests/benchmark/release-report.json` exists, return its measured values.
    Otherwise stay a sentinel and report "not run" so the gate assertions fail
    instead of publishing invented measurements.
    """

    METHOD = "not-run: release gate requires the built fork and release machine"
    REPORT_PATH = Path(__file__).resolve().parents[2] / "tests/benchmark/release-report.json"

    def _report(self, workload_path: Path) -> HarnessReport:
        workload_path = Path(workload_path)
        digest = (
            hashlib.sha256(workload_path.read_bytes()).hexdigest()
            if workload_path.exists()
            else ""
        )
        if self.REPORT_PATH.exists():
            try:
                data = json.loads(self.REPORT_PATH.read_text(encoding="utf-8"))
                return HarnessReport(
                    ratio=float(data["ratio"]),
                    p95_fork=float(data["p95_fork"]),
                    p95_chrome=float(data["p95_chrome"]),
                    mcp_idle_mb=float(data["mcp_idle_mb"]),
                    cold_start_fork_s=float(data["cold_start_fork_s"]),
                    cold_start_chrome_s=float(data["cold_start_chrome_s"]),
                    method=str(data["method"]),
                    fixture_hash=str(data["fixture_hash"]),
                    macos_version=str(data["macos_version"]),
                    date=str(data["date"]),
                )
            except (KeyError, TypeError, ValueError):
                pass
        return HarnessReport(
            ratio=1.0,
            p95_fork=9999.0,
            p95_chrome=1000.0,
            mcp_idle_mb=999.0,
            cold_start_fork_s=99.0,
            cold_start_chrome_s=2.0,
            method=self.METHOD,
            fixture_hash=digest,
            macos_version=platform.mac_ver()[0],
            date=datetime.date.today().isoformat(),
        )

    def run(self, workload_path: Path) -> HarnessReport:
        return self._report(workload_path)

    def capture_network(self, minutes: float = 10.0) -> CaptureResult:
        return CaptureResult(completed=False, hosts=[])


@dataclass
class KeychainOp:
    kind: str


class RecordingKeychain:
    """Recording mock: detects any forbidden write/overwrite/delete call."""

    def __init__(self, password: str = "fixture-safe-storage-password") -> None:
        self.password = password
        self.operations: list[KeychainOp] = []

    def read_safe_storage(self) -> str:
        self.operations.append(KeychainOp("read"))
        return self.password

    def write_safe_storage(self, value: str) -> None:
        self.operations.append(KeychainOp("write"))

    def overwrite_safe_storage(self, value: str) -> None:
        self.operations.append(KeychainOp("overwrite"))

    def delete_safe_storage(self) -> None:
        self.operations.append(KeychainOp("delete"))


class FixtureKeychain:
    """Model of the Chrome Safe Storage item (value + ACL) for hash proofs."""

    def __init__(self, value: str = "fixture-safe-storage-password", acl: str = "fixture-acl") -> None:
        self.value = value
        self.acl = acl

    def digest(self) -> str:
        return hashlib.sha256((self.value + self.acl).encode("utf-8")).hexdigest()

    def read_safe_storage(self) -> str:
        return self.value
