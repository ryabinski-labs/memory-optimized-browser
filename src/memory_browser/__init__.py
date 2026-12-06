"""Repo-level tooling for the memory-optimized Chromium fork.

RED PHASE: every function below is a minimal interface returning a wrong
default so the TDD suite reaches its assertions (see tdd/memory-optimized-browser.tdd.yaml).
No behavior is implemented yet. The Chromium C++ patches are a separate
artifact (patches/, added with the source checkout); this package holds the
guard/backup/benchmark/MCP-contract logic the tests pin.
"""
