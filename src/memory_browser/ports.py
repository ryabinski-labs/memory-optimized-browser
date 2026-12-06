"""Ports for acceptance/contract scenarios and their data containers.

The TDD artifact's acceptance and contract scenarios target these ports.
At red, tests/tdd/doubles.py provides minimal wrong-default stubs so every
test reaches its assertion. At green, real adapters replace the stubs:
McpClient -> MCP Streamable HTTP to the built fork; BrowserDriver -> the
fork's UI/CDP surface on a fixture profile; BenchmarkHarness -> real Chrome
and fork builds measured with footprint(1). No behavior lives here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class LaunchResult:
    status: str = "refused"
    banner: str = ""


@dataclass
class McpResponse:
    status: int = 200
    body: dict = field(default_factory=dict)
    elapsed_ms: float = 0.0


@dataclass
class ActivateResult:
    url: str = ""


@dataclass
class PanelData:
    backups: list = field(default_factory=list)
    latency_ms: float = 9999.0
    refresh_s: float = 0.0
    retry_available: bool = False
    thresholds: dict = field(default_factory=dict)


@dataclass
class DialogResult:
    appeared: bool = False
    text: str = ""


@dataclass
class SmokeResult:
    exit_code: int = 1
    gatekeeper_prompt: bool = True


@dataclass
class A11yResult:
    violations: list = field(default_factory=list)
    aria_live: bool = False


@dataclass
class HarnessReport:
    ratio: float = 1.0
    p95_fork: float = 9999.0
    p95_chrome: float = 1000.0
    mcp_idle_mb: float = 999.0
    cold_start_fork_s: float = 99.0
    cold_start_chrome_s: float = 2.0
    method: str = ""
    fixture_hash: str = ""
    macos_version: str = ""
    date: str = ""

    def as_dict(self) -> dict:
        return {
            "ratio": self.ratio,
            "method": self.method,
            "fixture_hash": self.fixture_hash,
            "macos_version": self.macos_version,
            "date": self.date,
        }


@dataclass
class CaptureResult:
    completed: bool = False
    hosts: list = field(default_factory=list)


class KeychainClient(Protocol):
    """Read-only by contract (REQ-016); write methods exist only so a
    recording double can detect forbidden calls."""

    def read_safe_storage(self) -> str: ...


class McpClient(Protocol):
    def call(self, tool: str, args: dict | None = None, token: str | None = None) -> McpResponse: ...

    def audit_counters(self) -> dict: ...

    def endpoint(self) -> tuple[str, int]: ...


class BrowserDriver(Protocol):
    def launch(self, profile_dir: Path | None = None, **kwargs: Any) -> LaunchResult: ...

    def bookmarks(self) -> list: ...

    def evaluate(self, script: str, tab_id: str | None = None) -> str: ...

    def history(self) -> list: ...

    def open_tab(self, url: str) -> str: ...

    def close_tab(self, tab_id: str) -> None: ...

    def navigate(self, tab_id: str, url: str) -> str: ...

    def tab_state(self, tab_id: str) -> str: ...

    def activate(self, tab_id: str) -> ActivateResult: ...

    def hide_tab(self, tab_id: str, seconds: float) -> None: ...

    def discard(self, tab_id: str) -> None: ...

    def manual_discard(self, tab_id: str) -> DialogResult: ...

    def confirm_dialog(self) -> None: ...

    def cancel_dialog(self) -> None: ...

    def trigger_pressure_warning(self) -> None: ...

    def panel(self, name: str) -> PanelData: ...

    def dialog_text(self, condition: str) -> str: ...

    def quit_chrome_and_continue(self) -> LaunchResult: ...

    def memory_stats(self) -> dict: ...

    def set_memory_threshold(self, name: str, value: int) -> None: ...

    def export_site_report(self) -> str: ...

    def rotate_mcp_token(self) -> str: ...

    def mcp_config_path(self) -> Path: ...

    def set_incognito_toggle(self, on: bool) -> None: ...

    def open_incognito(self) -> str: ...

    def incognito_session_marker(self, tab_id: str) -> str: ...

    def restore_preview(self, backup_id: str) -> str: ...

    def accessibility_scan(self, surface: str) -> A11yResult: ...

    def install_smoke(self, dmg_path: Path) -> SmokeResult: ...

    def windows(self) -> int: ...

    def process_count(self) -> int: ...

    def second_launch(self) -> None: ...

    def events(self) -> list: ...


class BenchmarkHarness(Protocol):
    def run(self, workload_path: Path) -> HarnessReport: ...

    def capture_network(self, minutes: float = 10.0) -> CaptureResult: ...
