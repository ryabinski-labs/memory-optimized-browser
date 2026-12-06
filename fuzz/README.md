# Fuzzing

This directory contains the Atheris target for the untrusted-string boundaries
in the reference MCP and benchmark policy code.

The target is deliberately browser-free: it fuzzes scheme and host
classification, secret scanning, download-name and URL validation, audit
redaction, footprint parsing, and version/confirmation parsing.

## Run

```bash
uv sync --frozen --group fuzz
mkdir -p fuzz-artifacts
uv run --frozen python fuzz/fuzz_mcp_policy.py \
  -max_total_time=60 -rss_limit_mb=2048 -artifact_prefix=fuzz-artifacts/
```

Atheris publishes Linux x86_64 wheels. The scheduled `Fuzzing` workflow runs the
target on `ubuntu-latest`; on macOS use a Linux container if you want to fuzz
locally. A crash writes a reproducer into `fuzz-artifacts/` and fails the job.

## What is covered

- `classify_scheme`, `classify_host`
- `scan_secrets`
- `check_download_path`, `is_public_download_url`
- `redact_audit_entry`
- `benchmark.parse_footprint`
- `guards.compare_versions`, `guards.validate_confirmation`
