"""Chrome profile fixtures, bookmarks, backup/restore, retention (S2, A-003).

The fixture generator writes a synthetic profile in the format the contract
tests pin (never real user data). Backup/restore operate on the profile
directory; backups are atomic and mode 0700, and restore is gated on the
typed confirmation RESTORE.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import crypto

FIXTURE_SAFE_STORAGE_PASSWORD = "fixture-safe-storage-password"
FIXTURE_PASSWORD = "fixture-Passw0rd!"
FIXTURE_COOKIE_NAME = "fixture_session"
FIXTURE_COOKIE_VALUE = "fixture-cookie-secret"
FIXTURE_COOKIE_HOST = ".fixture-session.test"
FIXTURE_LOGIN_URL = "https://login.fixture.test/"
FIXTURE_USERNAME = "fixture-user"

_BOOKMARKS = {
    "checksum": "",
    "roots": {
        "bookmark_bar": {
            "children": [
                {"type": "url", "name": "Fixture News", "url": "https://news.fixture.test/"},
                {
                    "type": "folder",
                    "name": "Work",
                    "children": [
                        {"type": "url", "name": "Fixture Docs", "url": "https://docs.fixture.test/"}
                    ],
                },
            ],
            "type": "folder",
            "name": "Bookmarks bar",
        },
        "other": {
            "children": [
                {
                    "type": "url",
                    "name": "Fixture Read Later",
                    "url": "https://later.fixture.test/",
                }
            ],
            "type": "folder",
            "name": "Other bookmarks",
        },
        "synced": {"children": [], "type": "folder", "name": "Mobile bookmarks"},
    },
    "version": 1,
}


def generate_fixture_profile(dest: Path, key: bytes) -> None:
    """Write a synthetic Chrome-compatible profile (never real user data).

    Format contract pinned by tests/tdd/helpers.py::make_fixture_profile:
    Bookmarks JSON, Cookies/Login Data/History SQLite with v10-encrypted
    fixture values, Preferences JSON, and a 'Last Version' file.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "Bookmarks").write_text(json.dumps(_BOOKMARKS), encoding="utf-8")
    (dest / "Preferences").write_text("{}", encoding="utf-8")
    (dest / "Last Version").write_text("140.0.0.0", encoding="utf-8")

    cookies = sqlite3.connect(dest / "Cookies")
    try:
        cookies.execute(
            "CREATE TABLE IF NOT EXISTS cookies (host_key TEXT NOT NULL, name TEXT NOT NULL, "
            "encrypted_value BLOB, path TEXT, expires_utc INTEGER, "
            "is_secure INTEGER, is_httponly INTEGER)"
        )
        cookies.execute(
            "INSERT INTO cookies VALUES (?,?,?,?,?,?,?)",
            (
                FIXTURE_COOKIE_HOST,
                FIXTURE_COOKIE_NAME,
                crypto.encrypt_v10(FIXTURE_COOKIE_VALUE, key),
                "/",
                0,
                1,
                1,
            ),
        )
        cookies.commit()
    finally:
        cookies.close()

    logins = sqlite3.connect(dest / "Login Data")
    try:
        logins.execute(
            "CREATE TABLE IF NOT EXISTS logins (origin_url TEXT, username_value TEXT, "
            "password_value BLOB)"
        )
        logins.execute(
            "INSERT INTO logins VALUES (?,?,?)",
            (
                FIXTURE_LOGIN_URL,
                FIXTURE_USERNAME,
                crypto.encrypt_v10(FIXTURE_PASSWORD, key),
            ),
        )
        logins.commit()
    finally:
        logins.close()

    history = sqlite3.connect(dest / "History")
    try:
        history.execute(
            "CREATE TABLE IF NOT EXISTS urls (url TEXT, title TEXT, visit_count INTEGER, "
            "last_visit_time INTEGER)"
        )
        history.execute(
            "INSERT INTO urls VALUES (?,?,?,?)",
            ("https://existing.fixture.test/", "Existing", 1, 0),
        )
        history.commit()
    finally:
        history.close()


def parse_bookmarks(doc: dict) -> list[tuple[str, str, str]]:
    """(name, url, folder-path) triples from a Chrome Bookmarks document."""
    out: list[tuple[str, str, str]] = []

    def walk(node: dict, parent_path: str) -> None:
        for child in node.get("children", []) or []:
            if child.get("type") == "url":
                out.append((child.get("name", ""), child.get("url", ""), parent_path))
            elif child.get("type") == "folder":
                name = child.get("name", "")
                child_path = f"{parent_path}/{name}" if parent_path else name
                walk(child, child_path)

    roots = (doc or {}).get("roots") or {}
    for root_key in ("bookmark_bar", "other", "synced"):
        root = roots.get(root_key)
        if isinstance(root, dict):
            walk(root, root.get("name", ""))
    return out


@dataclass
class BackupResult:
    ok: bool
    path: Path | None
    reason: str


def _backup_label(first_use: bool) -> str:
    return "first-use" if first_use else "rolling"


def has_first_use_backup(backup_root: Path) -> bool:
    root = Path(backup_root)
    if not root.is_dir():
        return False
    return any(path.is_dir() and path.name.endswith("-first-use") for path in root.iterdir())


def parse_backup_name(name: str) -> tuple[float, bool] | None:
    """(timestamp, first_use) from a backup directory name, else None."""
    for suffix, first_use in (("-first-use", True), ("-rolling", False)):
        if name.endswith(suffix):
            stamp = name[: -len(suffix)]
            try:
                return float(stamp), first_use
            except ValueError:
                return None
    return None


def clone_tree(source: Path, destination: Path) -> None:
    """Clone a directory tree with APFS copy-on-write when available."""
    source = Path(source)
    destination = Path(destination)
    if destination.exists():
        shutil.rmtree(destination)
    try:
        subprocess.run(
            ["cp", "-cR", str(source), str(destination)],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError):
        shutil.copytree(source, destination, symlinks=True)


def create_backup(profile_dir: Path, backup_root: Path, *, first_use: bool = False) -> BackupResult:
    """Atomic APFS clonefile-style backup (temp name + rename), directory mode 0700."""
    profile_dir = Path(profile_dir)
    backup_root = Path(backup_root)
    if not profile_dir.is_dir():
        return BackupResult(False, None, f"profile directory not found: {profile_dir}")
    timestamp = time.time()
    name = f"{timestamp:.6f}-{_backup_label(first_use)}"
    final = backup_root / name
    tmp = backup_root / f".{name}.tmp-{os.getpid()}"
    try:
        backup_root.mkdir(parents=True, exist_ok=True)
        if tmp.exists():
            shutil.rmtree(tmp)
        clone_tree(profile_dir, tmp)
        os.chmod(tmp, 0o700)
        os.replace(tmp, final)
    except OSError as exc:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        return BackupResult(False, None, str(exc))
    return BackupResult(True, final, "")


@dataclass
class RestoreResult:
    ok: bool
    refused: bool
    reason: str


def restore_backup(profile_dir: Path, backup_dir: Path, confirmation: str) -> RestoreResult:
    """Restore only with the exact typed confirmation RESTORE; else refuse, zero writes."""
    profile_dir = Path(profile_dir)
    backup_dir = Path(backup_dir)
    if confirmation != "RESTORE":
        return RestoreResult(False, True, "typed confirmation RESTORE required")
    if not backup_dir.is_dir():
        return RestoreResult(False, True, "backup directory not found")
    tmp = profile_dir.with_name(profile_dir.name + ".restore-tmp")
    try:
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(backup_dir, tmp, symlinks=True)
        if profile_dir.exists():
            shutil.rmtree(profile_dir)
        os.replace(tmp, profile_dir)
    except OSError as exc:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        return RestoreResult(False, False, str(exc))
    return RestoreResult(True, False, "")


@dataclass
class BackupMeta:
    id: str
    timestamp: float
    first_use: bool


def select_retained(backups: list[BackupMeta]) -> list[BackupMeta]:
    """Keep the first-use backup plus the 3 most recent rolling backups."""
    fixed = [entry for entry in backups if entry.first_use]
    rolling = sorted(
        (entry for entry in backups if not entry.first_use),
        key=lambda entry: entry.timestamp,
    )
    retained = fixed + rolling[-3:]
    return sorted(retained, key=lambda entry: entry.timestamp)


def incognito_persistence() -> dict[str, bool]:
    """Upstream incognito semantics inherited by the fork (A-016)."""
    return {
        "history": False,
        "cookies": False,
        "password_save": False,
        "bookmarks": True,
        "downloads": True,
        "autofill": True,
    }
