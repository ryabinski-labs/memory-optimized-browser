# Changelog

All notable changes to this project are documented here. The format follows
Keep a Changelog, and the project uses semantic versioning once it reaches 1.0.

## [Unreleased]

### Added

- `MemoryBrowser Shared` launcher: copies Chrome's profile, restores the last
  session, includes bookmarks/history/extensions/passwords, strips live cookies
  and storage to avoid invalidating Chrome sessions, backs up the copy, and
  offers Refresh from Chrome on later launches. The launcher also disables the
  Web Speech API to avoid a DCHECK crash in this non-official build.

- Public source release of the MemoryBrowser Chromium patch set, Python
  tooling, and the 92-scenario TDD contract.
- Native 24-tool MCP server in the browser: tabs, navigation, DOM interaction,
  screenshots, downloads, bookmarks, history, cookie metadata, autofill,
  snapshot, freeze, and discard.
- Human-only incognito access toggle in
  `chrome://settings/performance`; incognito stays hidden from MCP by default.
- Compiled memory policy: 10-renderer process-per-site cap, 1024 MB V8
  old-space cap with a per-site 3-OOM/10-minute exemption, 300 s hidden-tab
  freeze, 35-minute discard timer, and incognito discard protection.
- Zero-telemetry defaults for metrics, UKM, crash upload, and variations.
- Launch guards, profile backup/restore, and the reference MCP/browser stack.

### Security

- Secret-blind MCP responses, loopback-only binding, per-install 256-bit token,
  rate limiting, scheme denial, and redacted audit logs.
- Crash guards for `chrome://discards` when an internal context has no
  `UserPrefs` or `SiteEngagementService`.

### Known gaps

- Tagged source releases use GitHub-hosted runners and SLSA provenance. The
  signed DMG remains a large-disk maintainer build because hosted macOS runners
  have only 14 GB of disk; see `docs/release.md`.
- The local KPI comparison uses a non-official Chromium build; the release
  machine must run the memory, page-load, and cold-start gates against an
  official/PGO build.
- The WCAG 2.2 AA scan of the settings surfaces is not implemented yet.
