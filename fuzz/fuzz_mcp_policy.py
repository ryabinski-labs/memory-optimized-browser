#!/usr/bin/env python3
"""Run the Atheris fuzzer against the MCP/benchmark policy parsers.

    python fuzz/fuzz_mcp_policy.py -max_total_time=60

Atheris is installed from the `fuzz` dependency group. The CI job runs this on
Linux x86_64, where the wheel is published.
"""

from __future__ import annotations

import sys
from pathlib import Path

import atheris

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "fuzz"))

with atheris.instrument_imports():
    import mcp_policy_target

atheris.Setup(sys.argv, mcp_policy_target.fuzz_one_input)
atheris.Fuzz()
