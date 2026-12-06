#!/usr/bin/env python3
"""Patch Chromium's macOS OSCrypt to use Chrome's shared Safe Storage item.

Chromium builds use "Chromium Safe Storage" / "Chromium"; Google Chrome uses
"Chrome Safe Storage" / "Chrome". The shared-profile fork must read Chrome's
item, and must never create or replace it (read-only guarantee).

Idempotent. Works on the current layout (components/os_crypt/common) and the
older sync/ layout.
"""

from __future__ import annotations

import sys
from pathlib import Path

MARKER = "MemoryBrowser: read the shared Google Chrome profile"
CANDIDATES = (
    "components/os_crypt/common/keychain_password_mac.mm",
    "components/os_crypt/sync/keychain_password_mac.mm",
)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch_chromium_safe_storage.py <chromium/src>", file=sys.stderr)
        return 2
    src = Path(sys.argv[1])
    path = next((src / rel for rel in CANDIDATES if (src / rel).exists()), None)
    if path is None:
        print("keychain_password_mac.mm not found; Chromium layout changed", file=sys.stderr)
        return 1

    text = path.read_text(encoding="utf-8")
    if MARKER in text:
        print(f"already patched: {path}")
        return 0

    service = 'const char kDefaultServiceName[] = "Chromium Safe Storage";'
    account = 'const char kDefaultAccountName[] = "Chromium";'
    if service not in text or account not in text:
        print(
            "expected Chromium Safe Storage constants not found; "
            "the upstream file changed and the patch needs review",
            file=sys.stderr,
        )
        return 1

    text = text.replace(
        service, 'const char kDefaultServiceName[] = "Chrome Safe Storage";'
    )
    text = text.replace(account, 'const char kDefaultAccountName[] = "Chrome";')
    text = text.replace(
        '#else\nconst char kDefaultServiceName[] = "Chrome Safe Storage";',
        "#else\n"
        f"// {MARKER}'s keychain item (read-only).\n"
        'const char kDefaultServiceName[] = "Chrome Safe Storage";',
    )

    add_call = (
        "    return AddRandomPasswordToKeychain(*keychain_, GetServiceName(),\n"
        "                                       GetAccountName());"
    )
    if add_call in text:
        text = text.replace(
            add_call,
            "    // MemoryBrowser: never create or replace the shared Keychain item.\n"
            "    return std::string();",
        )
        text = text.replace(
            "std::string AddRandomPasswordToKeychain(KeychainV2& keychain,",
            "[[maybe_unused]] std::string AddRandomPasswordToKeychain(KeychainV2& keychain,",
        )
    else:
        print(
            "warning: AddRandomPasswordToKeychain call not found; "
            "the read-only guarantee needs review",
            file=sys.stderr,
        )

    path.write_text(text, encoding="utf-8")
    print(f"patched: {path}")
    print("  service/account -> Chrome Safe Storage / Chrome")
    print("  missing item -> no Keychain write (read-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
