"""Benchmark harness math: footprint(1) parsing, KPI ratio, report schema,
guardrail comparisons (§3, §13, DL-008)."""

from __future__ import annotations

import math
import re

_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
_HEADER_RE = re.compile(
    r"^(?P<name>.+?) \[\d+\]:.*?Footprint:\s+(?P<value>\d+(?:\.\d+)?)\s+(?P<unit>[KMGT]?B)\b"
)
_PHYS_RE = re.compile(r"^\s+phys_footprint:\s+(?P<value>\d+(?:\.\d+)?)\s+(?P<unit>[KMGT]?B)\b")


def _bytes(value: str, unit: str) -> int:
    return int(float(value) * _UNITS[unit])


def compute_ratio(fork_footprints: list[int], chrome_footprints: list[int]) -> float:
    """Sum(fork phys_footprint) / sum(chrome phys_footprint), same units."""
    chrome_total = sum(chrome_footprints)
    if chrome_total <= 0:
        return 0.0
    return sum(fork_footprints) / chrome_total


def parse_footprint(text: str) -> dict[str, int]:
    """Per-process phys_footprint (bytes) from captured footprint(1) output.

    Format fixture: tests/fixtures/footprint_sample.txt (real captured format):
    a `Name [pid]: ... Footprint: N MB` header followed by an `Auxiliary data:`
    block carrying `phys_footprint: N MB`. Duplicate process names are keyed
    with their pid so no process is lost.
    """
    result: dict[str, int] = {}
    names_seen: dict[str, int] = {}
    current: str | None = None
    header_value: dict[str, int] = {}
    for line in text.splitlines():
        header = _HEADER_RE.match(line)
        if header:
            base = header.group("name").strip()
            names_seen[base] = names_seen.get(base, 0) + 1
            key = base if names_seen[base] == 1 else f"{base} [{names_seen[base]}]"
            current = key
            header_value[key] = _bytes(header.group("value"), header.group("unit"))
            continue
        phys = _PHYS_RE.match(line)
        if phys and current is not None:
            result[current] = _bytes(phys.group("value"), phys.group("unit"))
    for key, value in header_value.items():
        result.setdefault(key, value)
    return result


def validate_report(report: dict) -> bool:
    """Required fields: ratio, method, fixture_hash, macos_version, date (§9)."""
    if not isinstance(report, dict):
        return False
    required = ("ratio", "method", "fixture_hash", "macos_version", "date")
    for field in required:
        if field not in report:
            return False
    ratio = report.get("ratio")
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or not math.isfinite(ratio):
        return False
    if ratio < 0:
        return False
    for field in ("method", "fixture_hash", "macos_version", "date"):
        value = report.get(field)
        if not isinstance(value, str) or not value.strip():
            return False
    return True


def compute_p95(samples: list[float]) -> float:
    """Nearest-rank 95th percentile."""
    values = sorted(float(sample) for sample in samples)
    if not values:
        return 0.0
    rank = max(1, math.ceil(0.95 * len(values)))
    return values[rank - 1]


def load_p95_ok(fork_ms: float, chrome_ms: float) -> bool:
    """Guardrail: fork p95 <= chrome p95 * 1.10 (§3)."""
    return fork_ms <= chrome_ms * 1.10


def cold_start_ok(fork_s: float, chrome_s: float) -> bool:
    """Guardrail: fork cold start <= chrome * 1.20, backup excluded (§13)."""
    return fork_s <= chrome_s * 1.20
