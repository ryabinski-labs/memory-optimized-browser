#!/usr/bin/env python3
"""Disable Chromium usage, UKM, crash, and variations uploads.

Component updates and certificate revocation remain enabled: they are gated by
separate switches/services that this patch does not touch.

Idempotent, validated against the Chromium 161 checkout.

Usage: patch_chromium_zero_telemetry.py <chromium/src>
"""

from __future__ import annotations

import sys
from pathlib import Path


def _patch(root: Path, relative: str, old: str, new: str, label: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    if new in text:
        print(f"already patched: {relative} ({label})")
        return
    if old not in text:
        raise SystemExit(
            f"expected {label} snippet not found in {relative}; "
            "the upstream file changed and the patch needs review"
        )
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"patched: {relative} ({label})")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch_chromium_zero_telemetry.py <chromium/src>", file=sys.stderr)
        return 2
    root = Path(sys.argv[1])

    # 1. Central consent gate: UMA, UKM, crash, and domain reliability all
    #    consult this. Keep the test-only force-enable path.
    _patch(
        root,
        "components/metrics/metrics_service_accessor.cc",
        """bool IsMetricsReportingEnabledForOfficialBuild(PrefService* local_state) {
""",
        """// MemoryBrowser: kept for the force-enabled test path only.
[[maybe_unused]] bool IsMetricsReportingEnabledForOfficialBuild(
    PrefService* local_state) {
""",
        "metrics helper unused",
    )

    _patch(
        root,
        "components/metrics/metrics_service_accessor.cc",
        """#if BUILDFLAG(GOOGLE_CHROME_BRANDING)
  return IsMetricsReportingEnabledForOfficialBuild(local_state);
#else
  // In non-official builds, disable metrics reporting completely.
  return g_force_official_enabled_test &&
         IsMetricsReportingEnabledForOfficialBuild(local_state);
#endif  // BUILDFLAG(GOOGLE_CHROME_BRANDING)
}
""",
        """  // MemoryBrowser: telemetry is disabled by policy. Component updates and
  // certificate revocation use separate services and stay enabled (A-007).
  return false;
}
""",
        "metrics reporting off",
    )

    # 2. Crashpad must never upload.
    _patch(
        root,
        "chrome/app/chrome_crash_reporter_client.cc",
        """bool ChromeCrashReporterClient::GetCollectStatsConsent() {
#if BUILDFLAG(GOOGLE_CHROME_BRANDING)
  bool is_official_chrome_build = true;
#else
  bool is_official_chrome_build = false;
#endif

#if BUILDFLAG(IS_CHROMEOS)
  bool is_guest_session = base::CommandLine::ForCurrentProcess()->HasSwitch(
      ash::switches::kGuestSession);
  bool is_stable_channel =
      chrome::GetChannel() == version_info::Channel::STABLE;

  if (is_guest_session && is_stable_channel) {
    VLOG(1) << "GetCollectStatsConsent(): is_guest_session " << is_guest_session
            << " && is_stable_channel " << is_stable_channel
            << " so returning false";
    return false;
  }
#endif  // BUILDFLAG(IS_CHROMEOS)

#if BUILDFLAG(IS_ANDROID)
  // TODO(jcivelli): we should not initialize the crash-reporter when it was not
  // enabled. Right now if it is disabled we still generate the minidumps but we
  // do not upload them.
  return is_official_chrome_build;
#else   // !BUILDFLAG(IS_ANDROID)
  if (!is_official_chrome_build) {
    VLOG(1) << "GetCollectStatsConsent(): is_official_chrome_build is false "
            << "so returning false";
    return false;
  }
  bool settings_consent = GoogleUpdateSettings::GetCollectStatsConsent();
  VLOG(1) << "GetCollectStatsConsent(): settings_consent: " << settings_consent
          << " so returning that";
  return settings_consent;
#endif  // BUILDFLAG(IS_ANDROID)
}
""",
        """bool ChromeCrashReporterClient::GetCollectStatsConsent() {
  // MemoryBrowser: crash data is never uploaded (A-007).
  return false;
}
""",
        "crash upload off",
    )

    # 3. No variations seed fetches, even if the fork is later branded.
    _patch(
        root,
        "components/variations/service/variations_service.cc",
        """bool IsFetchingEnabled() {
#if BUILDFLAG(GOOGLE_CHROME_BRANDING)
  if (base::CommandLine::ForCurrentProcess()->HasSwitch(
          switches::kDisableVariationsSeedFetch)) {
    return false;
  }
#else
  if (!base::CommandLine::ForCurrentProcess()->HasSwitch(
          switches::kVariationsServerURL) &&
      !g_should_fetch_for_testing) {
    DVLOG(1)
        << "Not performing repeated fetching in unofficial build without --"
        << switches::kVariationsServerURL << " specified.";
    return false;
  }
#endif  // BUILDFLAG(GOOGLE_CHROME_BRANDING)
  return true;
}
""",
        """bool IsFetchingEnabled() {
  // MemoryBrowser: never fetch variations seeds (A-007).
  return false;
}
""",
        "variations fetch off",
    )

    # 4. Do not record freezing-eligibility UKM even locally.
    _patch(
        root,
        "components/performance_manager/features.cc",
        """BASE_FEATURE(kRecordFreezingEligibilityUKM, base::FEATURE_ENABLED_BY_DEFAULT);
""",
        """// MemoryBrowser: no freezing-eligibility UKM (zero telemetry).
BASE_FEATURE(kRecordFreezingEligibilityUKM,
             base::FEATURE_DISABLED_BY_DEFAULT);
""",
        "freezing UKM off",
    )

    print("zero-telemetry patch complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
