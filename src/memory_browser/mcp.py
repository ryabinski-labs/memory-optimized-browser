"""MCP server-side policy and contract helpers (DL-006/DL-007, A-006/A-013/A-015, DL-014)."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import secrets
import threading
import urllib.parse
from pathlib import Path

AUDIT_LIMIT_BYTES = 10 * 1024 * 1024
AUDIT_KEEP_FILES = 3
DOWNLOAD_LIMIT_BYTES = 500 * 1024 * 1024
ALLOWED_SCHEMES = {"http", "https"}

# Usage/variations endpoints are blocked; component-update endpoints are
# part of the security posture and stay enabled (A-007). Grounded entries only:
# clientservices.googleapis.com = variations seed; google-analytics.com =
# analytics. Anything not named here (including the component updaters
# update.googleapis.com and clients2.google.com) is allowed.
BLOCKED_HOSTS = {
    "clientservices.googleapis.com",
    "www.google-analytics.com",
    "ssl.google-analytics.com",
}


def classify_scheme(url: str) -> str:
    """'allow' for http/https only; 'deny' for everything else (A-015)."""
    match = re.match(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*):", str(url).strip())
    if not match:
        return "deny"
    return "allow" if match.group("scheme").lower() in ALLOWED_SCHEMES else "deny"


def _secret_forms(secret: str) -> list[str]:
    raw = secret.encode("utf-8")
    return [
        secret,
        base64.b64encode(raw).decode("ascii"),
        base64.urlsafe_b64encode(raw).decode("ascii"),
    ]


def scan_secrets(payload: str, secrets: list[str]) -> list[str]:
    """Return every fixture secret found in a serialized payload (plain, nested JSON, base64)."""
    text = payload or ""
    found = []
    for secret in secrets:
        if any(form in text for form in _secret_forms(secret)):
            found.append(secret)
    return found


def generate_token() -> str:
    """256-bit random token as 64 lowercase hex chars."""
    return secrets.token_hex(32)


def write_mcp_config(path: Path, endpoint: str, token: str) -> None:
    """Write mcp.json {url, token} at mode 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"url": endpoint, "token": token}, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class RateLimiter:
    """60 requests/s per client, fixed window (A-006). Thread-safe."""

    def __init__(self, limit: int = 60, window_s: float = 1.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._window_start: float | None = None
        self._count = 0
        self._lock = threading.Lock()

    def allow(self, now: float) -> bool:
        with self._lock:
            if self._window_start is None or now - self._window_start >= self.window_s:
                self._window_start = now
                self._count = 0
            if self._count >= self.limit:
                return False
            self._count += 1
            return True


_DOWNLOAD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


def check_download_path(filename: str, default_dir: Path) -> bool:
    """True only for a plain basename that resolves inside default_dir."""
    if not filename or "\x00" in filename:
        return False
    if filename in {".", ".."} or not _DOWNLOAD_NAME.fullmatch(filename):
        return False
    default = Path(default_dir).resolve()
    try:
        resolved = (default / filename).resolve()
    except OSError:
        return False
    return resolved.parent == default


def is_public_download_url(url: str) -> bool:
    """Allow only http(s) hosts that are not loopback, private, or link-local."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip("[]")
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def check_download_size(size_bytes: int) -> bool:
    """True for sizes <= 500 MB (A-006)."""
    return 0 <= size_bytes <= DOWNLOAD_LIMIT_BYTES


def redact_audit_entry(entry: dict) -> dict:
    """Strip secrets and page payloads; keep tool, status, duration_ms, client_id (§9)."""
    return {
        key: entry[key]
        for key in ("tool", "status", "duration_ms", "client_id")
        if key in entry
    }


def _rotate(log: Path) -> None:
    for index in range(2, 0, -1):
        source = log.with_name(f"{log.name}.{index}")
        target = log.with_name(f"{log.name}.{index + 1}")
        if index + 1 >= AUDIT_KEEP_FILES:
            source.unlink(missing_ok=True)
            continue
        if source.exists():
            os.replace(source, target)
    if log.exists():
        os.replace(log, log.with_name(f"{log.name}.1"))


def append_audit(log_dir: Path, entry: dict) -> None:
    """Append one redacted audit entry; rotate at 10 MB keeping 3 files (A-013)."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / "audit.log"
    line = json.dumps(redact_audit_entry(entry), sort_keys=True) + "\n"
    encoded = line.encode("utf-8")
    if log.exists() and log.stat().st_size + len(encoded) > AUDIT_LIMIT_BYTES:
        _rotate(log)
    with open(log, "ab") as handle:
        handle.write(encoded)


def classify_host(host: str) -> str:
    """'block' for usage/variations endpoints, 'allow' for component updates (A-007)."""
    normalized = str(host or "").strip().lower().rstrip(".")
    if normalized in BLOCKED_HOSTS:
        return "block"
    return "allow"


def mcp_incognito_access(toggle: bool, target_incognito: bool) -> str:
    """'deny' for incognito targets while the human-only toggle is off (DL-014)."""
    return "allow" if toggle or not target_incognito else "deny"
