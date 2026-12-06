"""Pure-Python fuzz target for the MCP and benchmark policy parsers.

The harness stays browser-free so it can run on a Linux fuzzing runner. It
exercises the untrusted-string boundaries: scheme/host classification, secret
scanning, download name/URL validation, audit redaction, footprint parsing, and
version/confirmation parsing.
"""

from __future__ import annotations

from pathlib import Path

from memory_browser import benchmark, guards, mcp

_DOWNLOAD_DIR = Path("/tmp/memory-browser-fuzz-downloads")
_FIXTURE_SECRETS = ["fixture-secret", "fixture-token"]


def fuzz_one_input(data: bytes) -> None:
    text = data.decode("utf-8", "replace")
    mcp.classify_scheme(text)
    mcp.classify_host(text)
    mcp.scan_secrets(text, _FIXTURE_SECRETS)
    mcp.check_download_path(text, _DOWNLOAD_DIR)
    mcp.is_public_download_url(text)
    mcp.redact_audit_entry({"tool": text, "status": text, "duration_ms": 0})
    benchmark.parse_footprint(text)
    guards.compare_versions(text, "140.0.0.0")
    guards.validate_confirmation(text)
