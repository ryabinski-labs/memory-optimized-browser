# Fork patches

The Chromium checkout lives outside this repository (default
`$HOME/chromium-memorybrowser/src`); `scripts/patch_chromium_safe_storage.py`
applies the patch, and `scripts/build_chromium.sh` runs the patch and the
build.

## 0001 — read Chrome's Safe Storage item

Chromium builds look for a `Chromium Safe Storage` Keychain item, while Google
Chrome stores the shared-profile key as `Chrome Safe Storage` / account
`Chrome`. Without this patch a stock Chromium build cannot decrypt the shared
profile's cookies or saved logins.

The patch makes the macOS OSCrypt keychain lookup use Chrome's service and
account names, read-only. The fork never writes to or overwrites the item.

## 0002 — compiled memory and incognito defaults

`scripts/patch_chromium_memory_defaults.py` (validated against Chromium 161):

- process-per-site and at most 10 renderer processes at browser startup;
- `--max-old-space-size=1024` appended to every renderer's V8 flags, with a
  per-site exemption after three OOM terminations in ten minutes (logged);
- Infinite Tabs freezing enabled, with MRU protection removed so hidden tabs
  freeze after the 300 s recently-visible window and stay frozen until visible;
- Memory Saver enabled by default, discarding after 35 min hidden (5 min to
  freeze + 30 min frozen), ignoring the revisit cap;
- incognito pages are never auto-discarded (`kIncognito` reason); manual
  `EXTERNAL` discard remains available after the human confirmation;
- a 5 s renderer-cap watchdog discards the least-important eligible background
  tab whenever live renderers exceed 10. This enforces A-005 without disabling
  site isolation; active, visible, pinned, audible, and incognito tabs are
  protected, and a discarded tab reloads on activation.

## 0003 — zero telemetry

`scripts/patch_chromium_zero_telemetry.py` (validated against Chromium 161):

- metrics/UKM consent always false (test-only force-enable preserved);
- crashpad upload consent always false;
- variations seed fetching always false;
- freezing-eligibility UKM disabled.

Component updates and certificate revocation are deliberately untouched:
`--disable-component-update` is never passed.

## 0004 — native MCP scaffold

`scripts/patch_chromium_native_mcp.py` copies `patches/mcp/` into
`chrome/browser/mcp/`, adds the target to `//chrome/browser`, starts it from
`ChromeBrowserMainExtraParts`, and adds the human-only incognito access toggle
to the Memory settings page. It provides a loopback-only HTTP JSON-RPC server,
a mode-0600 `mcp.json` token file, and the full 24-tool contract (`tabs_*`,
`navigate`, `evaluate_script`, the DOM tools, downloads, bookmarks, history,
cookies, password autofill, `memory_stats`, and tab freeze/discard). Incognito
tabs stay invisible and return `403` until a human enables "Allow agent access
to incognito (MCP)" in `chrome://settings/performance`; `tabs_open` never opens
an incognito tab, and no MCP tool can change the preference. Captures and DOM
work remain limited to http/https tabs. See `patches/mcp/README.md` for the
scope and follow-ups.

Signed/notarized release packaging remains the last fork milestone.
