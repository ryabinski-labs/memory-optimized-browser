"""Memory management policy (Flow M, DL-009, A-004/A-005/A-012, DL-013).

Freeze at 300 s hidden; discard at 1800 s frozen or on memory pressure,
LRU first. Incognito tabs freeze on the same timer but are never
auto-discarded (DL-013); their manual discard is gated on a confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass

FREEZE_SECONDS = 300
DISCARD_SECONDS = 1800
OOM_WINDOW_SECONDS = 600
OOM_THRESHOLD = 3


def should_freeze(hidden_seconds: float, visible: bool, incognito: bool = False) -> bool:
    """Freeze a background tab hidden >= 300 s; visible tabs never freeze."""
    if visible:
        return False
    return hidden_seconds >= FREEZE_SECONDS


def compute_hidden_duration(events: list[tuple[float, bool]], now: float) -> float:
    """Continuous hidden span ending at now; resets on any visible event."""
    hidden_start: float | None = None
    for timestamp, visible in events:
        if visible:
            hidden_start = None
        elif hidden_start is None:
            hidden_start = timestamp
    if hidden_start is None:
        return 0.0
    return max(0.0, now - hidden_start)


def should_discard(frozen_seconds: float, pressure: bool, incognito: bool = False) -> bool:
    """Discard frozen tabs at >= 1800 s or on pressure warning; incognito never auto-discards."""
    if incognito:
        return False
    return bool(pressure) or frozen_seconds >= DISCARD_SECONDS


@dataclass
class TabMeta:
    id: str
    last_use: float
    site: str = ""


def select_discard_order(tabs: list[TabMeta]) -> list[TabMeta]:
    """LRU-first ordering among frozen tabs (A-012)."""
    return sorted(tabs, key=lambda tab: tab.last_use)


def manual_discard_gate(incognito: bool) -> str:
    """'confirm' for incognito (session-loss warning), 'allow' otherwise (DL-013)."""
    return "confirm" if incognito else "allow"


def format_incognito_discard_warning() -> str:
    """Spec-verbatim session-loss warning (PRD §5 Flow M incognito)."""
    return (
        "Discarding this incognito tab ends its private session. "
        "Cookies and sign-in state will be lost."
    )


def oom_exempt(event_times: list[float], now: float) -> bool:
    """3 OOMs on the same site within 10 minutes exempts it from the V8 cap (A-004)."""
    recent = [timestamp for timestamp in event_times if now - OOM_WINDOW_SECONDS <= timestamp <= now]
    return len(recent) >= OOM_THRESHOLD


def assign_processes(tabs: list[TabMeta], limit: int) -> dict[str, int]:
    """Process-per-site assignment consolidated to at most `limit` renderers (A-005)."""
    if limit <= 0:
        raise ValueError("renderer limit must be positive")
    sites: list[str] = []
    for tab in tabs:
        if tab.site not in sites:
            sites.append(tab.site)
    site_process = {site: index for index, site in enumerate(sites[:limit])}
    for index, site in enumerate(sites[limit:]):
        site_process[site] = index % limit
    return {tab.id: site_process[tab.site] for tab in tabs}


def beforeunload_gate(has_handler: bool) -> str:
    """'prompt' when a beforeunload handler exists, else 'allow' (Flow M errors)."""
    return "prompt" if has_handler else "allow"


def next_cycle_threshold(current: int, updated: int) -> int:
    """A threshold change takes effect on the next timer cycle (S6)."""
    return updated


def aggregate_site_stats(samples: list[dict]) -> dict[str, dict]:
    """Per-site footprint sums, process counts, frozen/discarded counts (S6)."""
    stats: dict[str, dict] = {}
    for sample in samples:
        site = str(sample.get("site", ""))
        entry = stats.setdefault(
            site, {"footprint": 0, "process_count": 0, "frozen": 0, "discarded": 0}
        )
        entry["footprint"] += int(sample.get("footprint", 0))
        pid = sample.get("pid")
        if pid is not None:
            entry.setdefault("_pids", set()).add(pid)
        state = sample.get("state")
        if state == "frozen":
            entry["frozen"] += 1
        elif state == "discarded":
            entry["discarded"] += 1
    for entry in stats.values():
        entry["process_count"] = len(entry.pop("_pids", ()))
    return stats
