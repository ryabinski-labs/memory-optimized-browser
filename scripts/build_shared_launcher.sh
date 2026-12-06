#!/bin/bash
# Build and sign the MemoryBrowser Shared launcher app.
#
#   MB_SIGN_IDENTITY="Developer ID Application: ..." scripts/build_shared_launcher.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
IDENTITY="${MB_SIGN_IDENTITY:?set MB_SIGN_IDENTITY}"
APP="$REPO/dist/MemoryBrowser Shared.app"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -framework Cocoa \
  -o "$APP/Contents/MacOS/MemoryBrowserShared" \
  "$REPO/launcher/MemoryBrowserShared.swift"
cp "$REPO/launcher/Info.plist" "$APP/Contents/Info.plist"

codesign --force --timestamp --options runtime --sign "$IDENTITY" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
echo "built: $APP"
