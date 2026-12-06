#!/bin/bash
# Simulate a clean install from the signed DMG on this Mac.
#
# Mounts read-only, copies the app to a fresh temp dir, verifies the Developer
# ID signature and Gatekeeper assessment, launches headless with a throwaway
# profile, and checks the DMG is notarized/stapled. No user profile or Keychain
# item is touched.
set -euo pipefail

DMG="${1:-$(ls -t "$(dirname "$0")/../dist"/*.dmg | head -1)}"
MOUNT="$(mktemp -d /tmp/mb-dmg.XXXXXX)"
INSTALL="$(mktemp -d /tmp/mb-install.XXXXXX)"

cleanup() {
  hdiutil detach "$MOUNT" -quiet 2>/dev/null || true
  rm -rf "$MOUNT" "$INSTALL"
}
trap cleanup EXIT

echo "dmg: $DMG"
xcrun stapler validate "$DMG"
spctl --assess --type open --context context:primary-signature -v "$DMG"

hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" "$DMG" >/dev/null
APP="$(find "$MOUNT" -maxdepth 1 -name '*.app' -print -quit)"
if [ -z "$APP" ]; then
  echo "no .app found in the DMG" >&2
  exit 1
fi
ditto "$APP" "$INSTALL/MemoryBrowser.app"
APP="$INSTALL/MemoryBrowser.app"
BIN="$APP/Contents/MacOS/Chromium"

codesign --verify --deep --strict --verbose=2 "$APP"
spctl --assess --type execute --verbose=2 "$APP"
"$BIN" --version

python3 - "$BIN" "$INSTALL/profile" "$INSTALL/run.out" <<'PY'
import subprocess
import sys

try:
    subprocess.run(
        [
            sys.argv[1],
            "--headless=new",
            "--disable-gpu",
            "--use-mock-keychain",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={sys.argv[2]}",
            "about:blank",
        ],
        stdout=open(sys.argv[3], "wb"),
        stderr=subprocess.STDOUT,
        timeout=10,
    )
except subprocess.TimeoutExpired:
    print("clean-install smoke: PASS (browser stayed running)")
    raise SystemExit(0)
print("clean-install smoke: FAIL (browser exited early)")
raise SystemExit(1)
PY
