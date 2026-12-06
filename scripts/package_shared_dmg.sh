#!/bin/bash
# Package MemoryBrowser.app and the MemoryBrowser Shared launcher into a signed,
# notarized, stapled DMG.
#
#   APPLE_KEY_ID=... ASC_ISSUER_ID=... MB_SIGN_IDENTITY=... \
#     scripts/package_shared_dmg.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
IDENTITY="${MB_SIGN_IDENTITY:?set MB_SIGN_IDENTITY}"
KEY_ID="${APPLE_KEY_ID:?set APPLE_KEY_ID}"
ISSUER="${ASC_ISSUER_ID:?set ASC_ISSUER_ID}"
KEY="${MB_NOTARY_KEY:-$HOME/.ssh/AuthKey_${KEY_ID}.p8}"
DMG="${MB_DMG:-$REPO/dist/MemoryBrowser-Shared-$(date +%Y%m%d).dmg}"

if [ ! -f "$KEY" ]; then
  echo "notary key not found: $KEY" >&2
  exit 1
fi

MB_SIGN_IDENTITY="$IDENTITY" "$REPO/scripts/build_shared_launcher.sh"

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/mb-shared-dmg.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
ditto "$REPO/dist/MemoryBrowser.app" "$STAGE/MemoryBrowser.app"
ditto "$REPO/dist/MemoryBrowser Shared.app" "$STAGE/MemoryBrowser Shared.app"

cat > "$STAGE/READ ME.txt" <<'TEXT'
MemoryBrowser Shared

1. Copy both MemoryBrowser.app and MemoryBrowser Shared.app to Applications.
2. Open MemoryBrowser Shared.app, not the plain MemoryBrowser.app.
3. On first launch it asks to copy your Chrome profile. Chrome will be closed
   during the copy. The original profile is not modified.
4. When macOS asks for Chrome Safe Storage, choose Always Allow once so copied
   cookies and saved logins can decrypt.
5. Later launches offer "Use Existing" or "Refresh from Chrome".

The copy includes bookmarks, history, extensions, passwords, cookies, and the
last session. It is a snapshot: changes made in MemoryBrowser do not flow back
to Chrome, and Chrome changes do not appear until you choose Refresh.

Do not point either app at the live Chrome profile while Chrome is running.
TEXT

rm -f "$DMG"
hdiutil create -volname "MemoryBrowser Shared" -srcfolder "$STAGE" \
  -ov -format UDZO "$DMG"
codesign --force --timestamp --sign "$IDENTITY" "$DMG"

echo "submitting for notarization (this can take several minutes)…"
xcrun notarytool submit "$DMG" \
  --key "$KEY" --key-id "$KEY_ID" --issuer "$ISSUER" --wait

xcrun stapler staple "$DMG"
codesign --verify --deep --strict --verbose=2 "$STAGE/MemoryBrowser.app"
codesign --verify --deep --strict --verbose=2 "$STAGE/MemoryBrowser Shared.app"
spctl --assess --type open --context context:primary-signature -v "$DMG"
echo "signed, notarized, stapled: $DMG"
