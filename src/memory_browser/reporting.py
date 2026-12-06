"""Per-site memory report export (S10)."""

from __future__ import annotations

import csv
import io


def render_site_csv(stats: dict[str, dict]) -> str:
    """CSV header 'site,process_count,footprint', rows sorted by footprint descending."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["site", "process_count", "footprint"])
    rows = sorted(
        stats.items(),
        key=lambda item: (-int(item[1].get("footprint", 0)), item[0]),
    )
    for site, entry in rows:
        writer.writerow([site, int(entry.get("process_count", 0)), int(entry.get("footprint", 0))])
    return buffer.getvalue()
