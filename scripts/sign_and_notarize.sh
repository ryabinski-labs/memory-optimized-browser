#!/bin/bash
# Sign, notarize, staple, and package the built Chromium fork.
#
# Requires a Developer ID Application identity in the login keychain plus an
# App Store Connect API key with notarization permission. No secrets are read
# from or written to this repository.
#
#   APPLE_KEY_ID=... ASC_ISSUER_ID=... MB_SIGN_IDENTITY=... \
#     scripts/sign_and_notarize.sh [Chromium.app]
#
# Required:
#   MB_SIGN_IDENTITY   full Developer ID Application identity
#
# Optional:
#   MEMORY_BROWSER_CHROMIUM_DIR  Chromium checkout (default: ~/chromium-memorybrowser)
#   MB_ENTITLEMENTS_DIR          chrome/app directory with the helper plists
#   MB_NOTARY_KEY                AuthKey_<id>.p8 path (default: ~/.ssh/AuthKey_<id>.p8)
#   MB_DMG                       output DMG path (default: dist/MemoryBrowser-<date>.dmg)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
CHROMIUM_DIR="${MEMORY_BROWSER_CHROMIUM_DIR:-$HOME/chromium-memorybrowser}"
APP="${1:-$CHROMIUM_DIR/src/out/Release/Chromium.app}"
IDENTITY="${MB_SIGN_IDENTITY:-}"
if [ -z "$IDENTITY" ]; then
  echo "set MB_SIGN_IDENTITY to a Developer ID Application identity" >&2
  exit 1
fi
ENT_DIR="${MB_ENTITLEMENTS_DIR:-$CHROMIUM_DIR/src/chrome/app}"
DMG="${MB_DMG:-$REPO/dist/MemoryBrowser-$(date +%Y%m%d).dmg}"
KEY_ID="${APPLE_KEY_ID:?set APPLE_KEY_ID}"
ISSUER="${ASC_ISSUER_ID:?set ASC_ISSUER_ID}"
KEY="${MB_NOTARY_KEY:-$HOME/.ssh/AuthKey_${KEY_ID}.p8}"
FRAMEWORK="$APP/Contents/Frameworks/Chromium Framework.framework"

if [ ! -d "$APP" ]; then
  echo "not found: $APP" >&2
  exit 1
fi
if [ ! -f "$KEY" ]; then
  echo "notary key not found: $KEY" >&2
  exit 1
fi
if ! security find-identity -v -p codesigning | grep -Fq "$IDENTITY"; then
  echo "signing identity not found: $IDENTITY" >&2
  exit 1
fi

sign() {
  local path="$1"
  shift
  codesign --force --timestamp --options runtime --sign "$IDENTITY" "$@" "$path"
}

echo "signing every nested Mach-O file…"
find "$APP/Contents" -type f -perm -111 -print0 |
  while IFS= read -r -d '' binary; do
    if file -b "$binary" | grep -q 'Mach-O'; then
      sign "$binary"
    fi
  done

echo "signing helper apps…"
find "$APP" -name '*.app' -type d ! -path "$APP" -print0 |
  while IFS= read -r -d '' helper; do
    case "$helper" in
      *Renderer*) ent="$ENT_DIR/helper-renderer-entitlements.plist" ;;
      *GPU*) ent="$ENT_DIR/helper-gpu-entitlements.plist" ;;
      *) ent="$ENT_DIR/app-entitlements.plist" ;;
    esac
    sign "$helper" --entitlements "$ent"
  done

echo "signing the framework and app…"
sign "$FRAMEWORK"
sign "$APP" --entitlements "$ENT_DIR/app-entitlements.plist"

codesign --verify --deep --strict --verbose=2 "$APP"

echo "building DMG…"
mkdir -p "$(dirname "$DMG")"
rm -f "$DMG"
hdiutil create -volname "MemoryBrowser" -srcfolder "$APP" -ov -format UDZO "$DMG"
codesign --force --timestamp --sign "$IDENTITY" "$DMG"

echo "submitting for notarization (this can take several minutes)…"
xcrun notarytool submit "$DMG" \
  --key "$KEY" --key-id "$KEY_ID" --issuer "$ISSUER" --wait

echo "stapling…"
xcrun stapler staple "$APP"
xcrun stapler staple "$DMG"

codesign --verify --deep --strict --verbose=2 "$APP"
spctl --assess --type open --context context:primary-signature -v "$DMG"
echo "signed, notarized, stapled: $DMG"
