#!/bin/bash
# Verify the built Chromium binary with the preview self-test.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
CHROMIUM_DIR="${MEMORY_BROWSER_CHROMIUM_DIR:-$HOME/chromium-memorybrowser}"
BINARY="${1:-${MEMORY_BROWSER_BINARY:-$CHROMIUM_DIR/src/out/Release/Chromium.app/Contents/MacOS/Chromium}}"

if [ ! -x "$BINARY" ]; then
  echo "not built yet: $BINARY" >&2
  exit 1
fi

"$BINARY" --version
cd "$REPO"
python3 scripts/memory_browser_preview.py --demo --self-test --binary "$BINARY"

cat <<EOF

Built binary verified. To test it on a snapshot of your Chrome profile:
  1. Quit Google Chrome.
  2. $REPO/scripts/memory_browser_preview.py --snapshot --binary "$BINARY"
  3. Type CONSENT, allow the Keychain prompt, and use the panel in the window.
EOF
