"""Launch guards for the shared Chrome profile (Flow L, DL-002).

Guard order is fixed: CHECK_CHROME -> CHECK_VERSION -> BACKUP -> KEYCHAIN.
Refusals are terminal and write nothing to the profile. Keychain access is
read-only by contract (REQ-016); a denial degrades the launch (A-011)
instead of refusing it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import profile as profile_mod

REFUSE_CHROME = "REFUSE_CHROME"
REFUSE_VERSION = "REFUSE_VERSION"
REFUSE_BACKUP = "REFUSE_BACKUP"
RUNNING = "RUNNING"
RUNNING_DEGRADED = "RUNNING_DEGRADED"
HANDOFF = "HANDOFF"
CHROME_DID_NOT_QUIT = "CHROME_DID_NOT_QUIT"

CHECKS = ["CHECK_CHROME", "CHECK_VERSION", "BACKUP", "KEYCHAIN"]

GRANTED = "GRANTED"
DENIED = "DENIED"
DECRYPT_FAILED = "DECRYPT_FAILED"


def compare_versions(a: str, b: str) -> int:
    """Numeric component-wise comparison: <0, 0, >0.

    Chrome version strings are dot-separated integers; missing components
    count as 0, so 140.0 == 140.0.0.
    """

    def parts(value: str) -> list[int]:
        out = []
        for component in str(value).strip().split("."):
            digits = "".join(ch for ch in component if ch in "0123456789")
            out.append(int(digits) if digits else 0)
        return out

    left, right = parts(a), parts(b)
    width = max(len(left), len(right))
    left += [0] * (width - len(left))
    right += [0] * (width - len(right))
    for lv, rv in zip(left, right):
        if lv != rv:
            return 1 if lv > rv else -1
    return 0


def evaluate_guard_state(
    chrome_running: bool,
    profile_version: str,
    base_version: str,
    backup_result: str,
    keychain_state: str,
) -> str:
    """Guard decision table. Order: CHECK_CHROME -> CHECK_VERSION -> BACKUP -> KEYCHAIN."""
    if chrome_running:
        return REFUSE_CHROME
    if compare_versions(profile_version, base_version) > 0:
        return REFUSE_VERSION
    if str(backup_result).upper() != "OK":
        return REFUSE_BACKUP
    if str(keychain_state).upper() in {DENIED, DECRYPT_FAILED}:
        return RUNNING_DEGRADED
    return RUNNING


def guard_trace(
    chrome_running: bool,
    profile_version: str,
    base_version: str,
    backup_result: str,
    keychain_state: str,
) -> list[str]:
    """Ordered list of checks visited, ending at the terminal check."""
    trace = ["CHECK_CHROME"]
    if chrome_running:
        return trace
    trace.append("CHECK_VERSION")
    if compare_versions(profile_version, base_version) > 0:
        return trace
    trace.append("BACKUP")
    if str(backup_result).upper() != "OK":
        return trace
    trace.append("KEYCHAIN")
    return trace


def format_guard_message(
    decision: str,
    *,
    profile_version: str = "",
    base_version: str = "",
    reason: str = "",
) -> str:
    """Spec-verbatim dialog text for each refusal (PRD §5 Flow L)."""
    if decision == REFUSE_CHROME:
        return "Google Chrome is using this profile. Quit Chrome to continue."
    if decision == REFUSE_VERSION:
        return (
            f"This profile was last used by Chrome {profile_version}, newer than this "
            f"browser's Chromium base {base_version}. Update the browser before using this profile."
        )
    if decision == REFUSE_BACKUP:
        detail = reason or "unknown error"
        return (
            f"Backup failed: {detail}. The browser will not open your Chrome profile without a backup."
        )
    if decision == CHROME_DID_NOT_QUIT:
        return "Chrome did not quit. Quit it manually and relaunch."
    return ""


def degraded_banner() -> str:
    """Spec-verbatim RUNNING_DEGRADED banner (PRD §5, A-011)."""
    return (
        "Chrome passwords and cookies are unavailable (Keychain access denied). "
        "Retry in Settings → Shared Profile."
    )


def validate_confirmation(text: str) -> bool:
    """True only for the exact string RESTORE (Flow R)."""
    return text == "RESTORE"


def evaluate_launch(fork_running: bool) -> str:
    """HANDOFF when the fork already runs; otherwise run guards."""
    return HANDOFF if fork_running else "GUARDS"


def degraded_capabilities() -> dict[str, bool]:
    """Capability table in RUNNING_DEGRADED (A-011)."""
    return {"bookmarks": True, "history": True, "passwords": False, "cookies": False}


@dataclass
class GuardResult:
    decision: str
    message: str


def _profile_version(profile_dir: Path, base_version: str) -> str:
    version_file = profile_dir / "Last Version"
    try:
        version = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return base_version
    return version or base_version


def run_guard_checks(
    profile_dir: Path,
    backup_root: Path,
    *,
    chrome_running: bool,
    base_version: str,
    keychain: Any,
) -> GuardResult:
    """Execute the guard state machine against a real profile directory.

    Refusals are terminal with zero writes to the profile. The keychain
    client is read-only by contract (REQ-016).
    """
    version = _profile_version(profile_dir, base_version)
    if chrome_running:
        return GuardResult(REFUSE_CHROME, format_guard_message(REFUSE_CHROME))
    if compare_versions(version, base_version) > 0:
        return GuardResult(
            REFUSE_VERSION,
            format_guard_message(
                REFUSE_VERSION, profile_version=version, base_version=base_version
            ),
        )

    existing_first_use = profile_mod.has_first_use_backup(backup_root)
    backup = profile_mod.create_backup(profile_dir, backup_root, first_use=not existing_first_use)
    if not backup.ok:
        return GuardResult(
            REFUSE_BACKUP,
            format_guard_message(REFUSE_BACKUP, reason=backup.reason),
        )

    try:
        keychain.read_safe_storage()
    except Exception:
        return GuardResult(RUNNING_DEGRADED, degraded_banner())
    return GuardResult(RUNNING, "")
