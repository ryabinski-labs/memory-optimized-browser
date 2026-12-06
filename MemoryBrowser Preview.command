#!/bin/bash
# Double-click to launch the MemoryBrowser developer preview (stock Chromium).
# The preview works from a snapshot of your Chrome profile; the original is
# never modified. Quit Google Chrome first (or pass --quit-chrome).
set -euo pipefail
cd "$(dirname "$0")"
exec python3 scripts/memory_browser_preview.py "$@"
