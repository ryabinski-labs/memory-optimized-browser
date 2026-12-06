#!/bin/bash
# Build the Chromium binary used by the MemoryBrowser preview.
#
# This is a real Chromium build with the fork's Safe Storage patch applied, so
# it reads Chrome's "Chrome Safe Storage" Keychain item (read-only) and can use
# the shared profile's cookies and saved logins.
#
# One-time source checkout. A location outside a directory that contains
# ~/node_modules is safest for Chromium's TypeScript dependency check; set
# MEMORY_BROWSER_CHROMIUM_DIR if you keep the checkout elsewhere.
#   export MEMORY_BROWSER_CHROMIUM_DIR="$HOME/chromium-memorybrowser"
#   mkdir -p "$MEMORY_BROWSER_CHROMIUM_DIR" && cd "$MEMORY_BROWSER_CHROMIUM_DIR"
#   git clone --depth 1 https://chromium.googlesource.com/chromium/tools/depot_tools.git
#   export PATH="$PWD/depot_tools:$PATH"
#   fetch --no-history chromium
#
# Then: scripts/build_chromium.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BUILD_DIR="${MEMORY_BROWSER_CHROMIUM_DIR:-$HOME/chromium-memorybrowser}"
SRC="$BUILD_DIR/src"

if [ ! -d "$SRC" ]; then
  echo "Chromium source not found at $SRC" >&2
  echo "Run the one-time checkout described in the header first." >&2
  exit 1
fi

export PATH="$BUILD_DIR/depot_tools:$PATH"

# Apply the fork patches (idempotent): shared Safe Storage, compiled memory and
# incognito defaults, zero telemetry, and the native MCP server.
python3 "$REPO/scripts/patch_chromium_safe_storage.py" "$SRC"
python3 "$REPO/scripts/patch_chromium_memory_defaults.py" "$SRC"
python3 "$REPO/scripts/patch_chromium_zero_telemetry.py" "$SRC"
python3 "$REPO/scripts/patch_chromium_native_mcp.py" "$SRC"

cd "$SRC"
if [ ! -f out/Release/args.gn ]; then
  gn gen out/Release --args='is_debug=false is_component_build=false symbol_level=0 is_official_build=false'
fi

echo "building Chromium (this takes a while)…"
autoninja -C out/Release chrome

BINARY="$SRC/out/Release/Chromium.app/Contents/MacOS/Chromium"
if [ ! -x "$BINARY" ]; then
  echo "build finished but $BINARY is missing" >&2
  exit 1
fi
echo "built: $BINARY"
"$BINARY" --version
