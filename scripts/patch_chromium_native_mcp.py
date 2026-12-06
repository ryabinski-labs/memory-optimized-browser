#!/usr/bin/env python3
"""Install the native MCP scaffold into a Chromium checkout.

Idempotent. Copies patches/mcp/* into chrome/browser/mcp/ and patches the two
upstream integration points:

  * chrome/browser/BUILD.gn: adds //chrome/browser/mcp to the browser deps
  * chrome/browser/chrome_browser_main.cc: includes the extra-parts header and
    registers ChromeBrowserMainExtraPartsMcp next to the performance manager

The script preflights every anchor before changing anything and exits non-zero
if an upstream snippet is missing or ambiguous.

Usage: patch_chromium_native_mcp.py <chromium/src>
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = REPO_ROOT / "patches" / "mcp"
DEST_RELATIVE = Path("chrome/browser/mcp")

SOURCE_FILES = (
    "BUILD.gn",
    "chrome_browser_main_extra_parts_mcp.cc",
    "chrome_browser_main_extra_parts_mcp.h",
    "mcp_http_server.cc",
    "mcp_http_server.h",
    "mcp_prefs.cc",
    "mcp_prefs.h",
    "mcp_server.cc",
    "mcp_server.h",
    "mcp_tools.cc",
    "mcp_tools.h",
)


@dataclass(frozen=True)
class Patch:
    relative: Path
    label: str
    old: str
    new: str


PATCHES = (
    Patch(
        relative=Path("chrome/browser/BUILD.gn"),
        label="browser deps",
        old='''    "//chrome/browser/device_reauth:impl",
    "//chrome/browser/devtools",
    "//chrome/browser/diagnostics",
''',
        new='''    "//chrome/browser/device_reauth:impl",
    "//chrome/browser/devtools",
    "//chrome/browser/mcp",
    "//chrome/browser/diagnostics",
''',
    ),
    Patch(
        relative=Path("chrome/browser/chrome_browser_main.cc"),
        label="extra-parts include",
        old='''#include "chrome/browser/media/webrtc/webrtc_log_util.h"
#include "chrome/browser/memory/chrome_browser_main_extra_parts_memory.h"
''',
        new='''#include "chrome/browser/media/webrtc/webrtc_log_util.h"
#if !BUILDFLAG(IS_ANDROID)
#include "chrome/browser/mcp/chrome_browser_main_extra_parts_mcp.h"
#endif
#include "chrome/browser/memory/chrome_browser_main_extra_parts_memory.h"
''',
    ),
    Patch(
        relative=Path("chrome/browser/chrome_browser_main.cc"),
        label="extra-parts registration",
        old='''  main_parts->AddParts(
      std::make_unique<ChromeBrowserMainExtraPartsPerformanceManager>());

  main_parts->AddParts(std::make_unique<ChromeBrowserMainExtraPartsMemory>());
''',
        new='''  main_parts->AddParts(
      std::make_unique<ChromeBrowserMainExtraPartsPerformanceManager>());

#if !BUILDFLAG(IS_ANDROID)
  main_parts->AddParts(
      std::make_unique<ChromeBrowserMainExtraPartsMcp>());
#endif

  main_parts->AddParts(std::make_unique<ChromeBrowserMainExtraPartsMemory>());
''',
    ),
    Patch(
        relative=Path("chrome/browser/prefs/browser_prefs.cc"),
        label="MCP prefs include",
        old='''#include "chrome/browser/media/webrtc/media_capture_devices_dispatcher.h"
#include "chrome/browser/memory/enterprise_memory_limit_pref_observer.h"
''',
        new='''#include "chrome/browser/media/webrtc/media_capture_devices_dispatcher.h"
#if !BUILDFLAG(IS_ANDROID)
#include "chrome/browser/mcp/mcp_prefs.h"
#endif
#include "chrome/browser/memory/enterprise_memory_limit_pref_observer.h"
''',
    ),
    Patch(
        relative=Path("chrome/browser/prefs/browser_prefs.cc"),
        label="MCP prefs registration",
        old='''  gcm::RegisterPrefs(registry);
  headless::RegisterPrefs(registry);
  media_router::RegisterLocalStatePrefs(registry);
''',
        new='''  gcm::RegisterPrefs(registry);
  headless::RegisterPrefs(registry);
  mcp::prefs::RegisterLocalStatePrefs(registry);
  media_router::RegisterLocalStatePrefs(registry);
''',
    ),
    Patch(
        relative=Path(
            "chrome/browser/extensions/api/settings_private/prefs_util.cc"
        ),
        label="MCP prefs allowlist include",
        old='''#include "chrome/browser/glic/glic_pref_names.h"
#include "chrome/browser/metrics/profile_pref_names.h"
''',
        new='''#include "chrome/browser/glic/glic_pref_names.h"
#if !BUILDFLAG(IS_ANDROID)
#include "chrome/browser/mcp/mcp_prefs.h"
#endif
#include "chrome/browser/metrics/profile_pref_names.h"
''',
    ),
    Patch(
        relative=Path(
            "chrome/browser/extensions/api/settings_private/prefs_util.cc"
        ),
        label="MCP prefs allowlist entry",
        old='''  // Performance settings.
  (*s_allowlist)
      [performance_manager::user_tuning::prefs::kMemorySaverModeState] =
          settings_api::PrefType::kNumber;
''',
        new='''  // Performance settings.
#if !BUILDFLAG(IS_ANDROID)
  (*s_allowlist)[mcp::prefs::kIncognitoAccess] =
      settings_api::PrefType::kBoolean;
#endif
  (*s_allowlist)
      [performance_manager::user_tuning::prefs::kMemorySaverModeState] =
          settings_api::PrefType::kNumber;
''',
    ),
    Patch(
        relative=Path(
            "chrome/browser/extensions/api/settings_private/BUILD.gn"
        ),
        label="settings_private MCP prefs dep",
        old='''      "//chrome/browser/glic",
      "//chrome/browser/new_tab_page/prefs",
''',
        new='''      "//chrome/browser/glic",
      "//chrome/browser/mcp:mcp_prefs",
      "//chrome/browser/new_tab_page/prefs",
''',
    ),
    Patch(
        relative=Path("chrome/browser/prefs/BUILD.gn"),
        label="browser prefs MCP prefs dep",
        old='''    "//chrome/browser/media/webrtc",
    "//chrome/browser/memory",
''',
        new='''    "//chrome/browser/media/webrtc",
    "//chrome/browser/mcp:mcp_prefs",
    "//chrome/browser/memory",
''',
    ),
    Patch(
        relative=Path(
            "chrome/browser/ui/webui/settings/settings_localized_strings_provider.cc"
        ),
        label="incognito access strings",
        old='''      {"memoryPageTitle", IDS_SETTINGS_PERFORMANCE_MEMORY_PAGE_TITLE},
      {"speedPageTitle", IDS_SETTINGS_PERFORMANCE_SPEED_PAGE_TITLE},
''',
        new='''      {"memoryPageTitle", IDS_SETTINGS_PERFORMANCE_MEMORY_PAGE_TITLE},
      {"mcpIncognitoAccessLabel",
       IDS_SETTINGS_PERFORMANCE_MCP_INCOGNITO_ACCESS},
      {"mcpIncognitoAccessDescription",
       IDS_SETTINGS_PERFORMANCE_MCP_INCOGNITO_ACCESS_DESCRIPTION},
      {"speedPageTitle", IDS_SETTINGS_PERFORMANCE_SPEED_PAGE_TITLE},
''',
    ),
    Patch(
        relative=Path("chrome/app/settings_strings.grdp"),
        label="incognito access string resources",
        old='''    <message name="IDS_SETTINGS_PERFORMANCE_MEMORY_PAGE_TITLE" desc="Title of the memory section in the performance settings page.">
      Memory
    </message>
    <message name="IDS_SETTINGS_PERFORMANCE_SPEED_PAGE_TITLE" desc="Title of the speed section in the performance settings page.">
      Speed
    </message>
''',
        new='''    <message name="IDS_SETTINGS_PERFORMANCE_MEMORY_PAGE_TITLE" desc="Title of the memory section in the performance settings page.">
      Memory
    </message>
    <message name="IDS_SETTINGS_PERFORMANCE_MCP_INCOGNITO_ACCESS" desc="Label for the toggle that lets the local MCP agent see and use incognito tabs that are already open.">
      Allow agent access to incognito (MCP)
    </message>
    <message name="IDS_SETTINGS_PERFORMANCE_MCP_INCOGNITO_ACCESS_DESCRIPTION" desc="Description for the toggle that lets the local MCP agent see and use incognito tabs that are already open. Agents can never open new incognito tabs.">
      Lets local MCP agents see and use incognito tabs that are already open. Agents can never open new incognito tabs.
    </message>
    <message name="IDS_SETTINGS_PERFORMANCE_SPEED_PAGE_TITLE" desc="Title of the speed section in the performance settings page.">
      Speed
    </message>
''',
    ),
    Patch(
        relative=Path(
            "chrome/browser/resources/settings/performance_page/memory_page.html.ts"
        ),
        label="incognito access toggle",
        old='''    </cr-collapse>
  </div>
</settings-section><!--_html_template_end_-->`;
''',
        new='''    </cr-collapse>
    <settings-toggle-button id="mcpIncognitoToggle"
        pref-key="memory_browser.mcp.incognito_access"
        label="$i18n{mcpIncognitoAccessLabel}"
        sub-label="$i18n{mcpIncognitoAccessDescription}">
    </settings-toggle-button>
  </div>
</settings-section><!--_html_template_end_-->`;
''',
    ),
)


def _read(root: Path, relative: Path) -> str:
    path = root / relative
    if not path.is_file():
        raise SystemExit(f"missing upstream file: {path}")
    return path.read_text(encoding="utf-8")


def _describe_version(root: Path) -> None:
    version_file = root / "chrome" / "VERSION"
    if not version_file.is_file():
        return
    values = {}
    for line in version_file.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    major = values.get("MAJOR", "unknown")
    build = values.get("BUILD", "unknown")
    print(f"chromium version: {major}.0.{build} (scaffold validated on 161)")


def _preflight(root: Path) -> list[Patch]:
    """Verify every anchor before writing anything. Returns pending patches."""
    pending: list[Patch] = []
    for patch in PATCHES:
        text = _read(root, patch.relative)
        has_new = patch.new in text
        count_old = text.count(patch.old)
        if has_new:
            if count_old:
                raise SystemExit(
                    f"ambiguous patch in {patch.relative} ({patch.label}): "
                    "both the old and new snippets are present; review manually"
                )
            print(f"already patched: {patch.relative} ({patch.label})")
            continue
        if count_old != 1:
            raise SystemExit(
                f"expected exactly one {patch.label!r} anchor in "
                f"{patch.relative}, found {count_old}. The upstream file "
                "changed and the patch needs review."
            )
        pending.append(patch)
    return pending


def _install_sources(root: Path) -> None:
    if not SOURCE_DIR.is_dir():
        raise SystemExit(f"patch sources not found: {SOURCE_DIR}")

    dest_dir = root / DEST_RELATIVE
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name in SOURCE_FILES:
        source = SOURCE_DIR / name
        if not source.is_file():
            raise SystemExit(f"patch source file missing: {source}")
        data = source.read_bytes()
        destination = dest_dir / name
        if destination.is_file() and destination.read_bytes() == data:
            print(f"unchanged: {destination.relative_to(root)}")
            continue
        destination.write_bytes(data)
        print(f"installed: {destination.relative_to(root)}")


def _apply_patches(root: Path, pending: list[Patch]) -> None:
    for patch in pending:
        path = root / patch.relative
        text = path.read_text(encoding="utf-8")
        if text.count(patch.old) != 1:
            raise SystemExit(
                f"anchor changed while applying {patch.label!r} in "
                f"{patch.relative}; aborting"
            )
        path.write_text(text.replace(patch.old, patch.new, 1), encoding="utf-8")
        print(f"patched: {patch.relative} ({patch.label})")


def main() -> int:
    if len(sys.argv) != 2:
        print(
            "usage: patch_chromium_native_mcp.py <chromium/src>",
            file=sys.stderr,
        )
        return 2

    root = Path(sys.argv[1]).resolve()
    if not (root / "chrome" / "browser" / "chrome_browser_main.cc").is_file():
        raise SystemExit(f"not a Chromium src checkout: {root}")

    _describe_version(root)
    pending = _preflight(root)
    _install_sources(root)
    _apply_patches(root, pending)
    print("native MCP scaffold installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
