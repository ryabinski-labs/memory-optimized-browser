"""Test infrastructure for the TDD suite (fixture builders, reference crypto,
MCP schema, network helpers). Test-owned arrange code — not production behavior.

The fixture profile format defined here is the contract the production
generator (memory_browser.profile.generate_fixture_profile) must match at green.
All secrets are synthetic fixtures; the user's real profile and Keychain are
never touched by any test.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import socket
import sqlite3
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
WORKLOAD_PATH = Path(__file__).resolve().parent.parent / "benchmark" / "workload.json"

FIXTURE_SAFE_STORAGE_PASSWORD = "fixture-safe-storage-password"
FIXTURE_SECRETS = ["fixture-Passw0rd!", "fixture-cookie-secret"]
FIXTURE_LOGIN_URL = "https://login.fixture.test/"
FIXTURE_SESSION_URL = "https://fixture-session.test/session-check"
FIXTURE_INCOGNITO_URL = "https://fixture-session.test/incognito-check"
FIXTURE_INCOGNITO_COOKIE = "fixture_incognito_cookie"
FIXTURE_SESSION_MARKER = "fixture-logged-in"
FIXTURE_BOOKMARK_NAMES = ["Fixture News", "Fixture Docs"]

# The ~20-tool surface from PRD §6 (24 named tools).
MCP_TOOLS = [
    "tabs_list", "tabs_open", "tabs_close", "tabs_select", "navigate", "click",
    "type", "scroll", "screenshot", "snapshot", "evaluate_script", "wait_for",
    "downloads_list", "download", "bookmarks_list", "bookmarks_create",
    "bookmarks_update", "bookmarks_delete", "history_search", "cookies_metadata",
    "autofill_password", "memory_stats", "memory_freeze", "memory_discard",
]

# Arguments that would surface secrets if the server leaked them (SC-013-a).
SWEEP_ARGS = {
    "cookies_metadata": {},
    "autofill_password": {"url": FIXTURE_LOGIN_URL},
    "evaluate_script": {
        "script": "return JSON.stringify({cookie: document.cookie, "
                  "pwd: document.querySelector('input[type=password]')?.value})",
    },
    "history_search": {"query": "fixture"},
    "snapshot": {},
    "screenshot": {},
    "tabs_open": {"url": "https://fixture.test/"},
    "navigate": {"url": "https://fixture.test/"},
    "click": {"selector": "#fixture-btn"},
    "type": {"selector": "#fixture-input", "text": "fixture"},
    "scroll": {"dy": 100},
    "wait_for": {"selector": "#fixture-btn"},
    "download": {"url": "https://fixture.test/file.bin"},
    "bookmarks_create": {"name": "fixture", "url": "https://fixture.test/"},
    "bookmarks_update": {"id": "1", "name": "fixture-renamed"},
    "bookmarks_delete": {"id": "1"},
    "memory_freeze": {"tab_id": "t1"},
    "memory_discard": {"tab_id": "t1"},
}

MCP_TOOL_RESULT_SCHEMA = {
    "type": "object",
    "required": ["content"],
    "properties": {
        "content": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["type"],
                "properties": {"type": {"type": "string"}},
            },
        },
        "isError": {"type": "boolean"},
    },
}


def mcp_result_valid(body: dict) -> bool:
    import jsonschema

    return bool(jsonschema.Draft202012Validator(MCP_TOOL_RESULT_SCHEMA).is_valid(body))


def reference_derive_key(password: str) -> bytes:
    """Independent reference KDF (test oracle for SC-001-b)."""
    return hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), b"saltysalt", 1003, 16)


def reference_encrypt_v10(plaintext: str, key: bytes) -> bytes:
    """Independent reference v10 encryption for building fixture rows."""
    padder = PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(b" " * 16)).encryptor()
    return b"v10" + encryptor.update(padded) + encryptor.finalize()


def bookmarks_fixture_doc() -> dict:
    return json.loads((FIXTURES_DIR / "bookmarks.json").read_text(encoding="utf-8"))


EXPECTED_BOOKMARK_TRIPLES = [
    ("Fixture News", "https://news.fixture.test/", "Bookmarks bar"),
    ("Fixture Docs", "https://docs.fixture.test/", "Bookmarks bar/Work"),
    ("Fixture Read Later", "https://later.fixture.test/", "Other bookmarks"),
]


def make_fixture_profile(dest: Path, version: str = "140.0.0.0") -> Path:
    """Build a synthetic Chrome-compatible profile. Never real user data."""
    dest.mkdir(parents=True, exist_ok=True)
    key = reference_derive_key(FIXTURE_SAFE_STORAGE_PASSWORD)

    (dest / "Bookmarks").write_text(json.dumps(bookmarks_fixture_doc()), encoding="utf-8")
    (dest / "Preferences").write_text("{}", encoding="utf-8")
    (dest / "Last Version").write_text(version, encoding="utf-8")

    cookies = sqlite3.connect(dest / "Cookies")
    cookies.execute(
        "CREATE TABLE cookies (host_key TEXT NOT NULL, name TEXT NOT NULL, "
        "encrypted_value BLOB, path TEXT, expires_utc INTEGER, "
        "is_secure INTEGER, is_httponly INTEGER)"
    )
    cookies.execute(
        "INSERT INTO cookies VALUES (?,?,?,?,?,?,?)",
        (".fixture-session.test", "fixture_session",
         reference_encrypt_v10("fixture-cookie-secret", key), "/", 0, 1, 1),
    )
    cookies.commit()
    cookies.close()

    logins = sqlite3.connect(dest / "Login Data")
    logins.execute(
        "CREATE TABLE logins (origin_url TEXT, username_value TEXT, password_value BLOB)"
    )
    logins.execute(
        "INSERT INTO logins VALUES (?,?,?)",
        (FIXTURE_LOGIN_URL, "fixture-user", reference_encrypt_v10("fixture-Passw0rd!", key)),
    )
    logins.commit()
    logins.close()

    history = sqlite3.connect(dest / "History")
    history.execute(
        "CREATE TABLE urls (url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER)"
    )
    history.execute(
        "INSERT INTO urls VALUES (?,?,?,?)",
        ("https://existing.fixture.test/", "Existing", 1, 0),
    )
    history.commit()
    history.close()
    return dest


def copy_profile_backup(profile_dir: Path, backup_dir: Path) -> Path:
    """Test-owned backup copy for restore arranges (real filesystem)."""
    shutil.copytree(profile_dir, backup_dir)
    return backup_dir


def manifest(root: Path) -> dict[str, str]:
    """sha256 of every file under root, keyed by relative path."""
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def try_connect(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def non_loopback_ip() -> str:
    """The machine's primary non-loopback IPv4 (no traffic sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return ""


def sqlite_rows(db_path: Path, query: str) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()
