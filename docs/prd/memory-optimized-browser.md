---
spec: spec-clarifier/v1
feature: memory-optimized-browser
title: Memory-optimized Chromium browser on a shared Chrome profile with native MCP server
status: complete
prompt: inline
prompt_sha256: f143db6f02d541e05e402cdefa58edb0b29bc9fe80a523acb0524b590f82a051
created: 2026-12-05
---

# PRD: Memory-optimized Chromium browser on a shared Chrome profile with native MCP server

## 0. Source prompt

> I want to build a chrome like browser based on chromium it has to be able to use google passwords, google cookies, google chrome bookmarks etc. It has to be super memory optimized it should be its highest priority. @performance-engineer it will be @open-source-release it needs to be secure @sentinel have a native MCP server for an agent to be able to drive full functionality of the browser confirm your understanding using @spec-clarifier

## 1. Problem

The user runs Google Chrome on macOS and wants a Chromium-based browser that (a) uses their real Chrome data — saved passwords, cookies/sessions, bookmarks — without manual export/import friction, (b) treats memory reduction as its highest-priority feature, (c) exposes a native MCP server so an AI agent can drive the browser's full functionality, (d) is secure, and (e) ships as an open-source project. Evidence: the prompt in §0. Verified constraint: Google blocked third-party Chromium builds from Chrome Sync server-side on 2021-03-15 (Chromium Blog announcement), so "use Google data" must mean local access to the Chrome profile on this Mac, not Google account sync. The user chose live access to the real Chrome profile over a one-time import (DL-001), specifically the literal shared-profile mechanism with guards (DL-002): the fork runs read-write inside Chrome's actual profile directory, requiring Chrome fully quit, a full profile backup before first use, a profile-version guard, and explicit user acceptance of the named corruption risk (Chrome passwords, cookies, history, bookmarks). User addendum (2026-12-05): "we are not going to track or trace anything, and we will also support incognito mode" — recorded as DL-012–DL-015: an explicit zero-tracking privacy promise proven at a P0 release gate, and incognito support as a P0 story with fork-specific memory and MCP policies.

## 2. Target user

- **Primary:** macOS users whose daily browser is Google Chrome and who want lower memory use without abandoning their saved passwords, sessions, and bookmarks. First user: the repo owner on this Mac.
- **Secondary:** AI agents driving the browser through the native MCP server; open-source contributors who build and run the fork.
- **Explicitly not for:** users who keep Chrome running concurrently (the fork refuses to launch until Chrome quits, DL-002); Windows/Linux users (v1 is macOS-only, DL-003); users who need Widevine DRM or Google account sync (§4 non-goals).
- **Job-to-be-done:** When Chrome's memory use squeezes my Mac, I want a browser that runs on my real Chrome profile and cuts memory hardest, so I keep my sessions and passwords while running more tabs with less RAM.

## 3. Outcome and success metric

- **Outcome this moves:** more open tabs with less RAM on the same Mac, without losing Chrome passwords, sessions, or bookmarks.
- **Primary KPI:** browser memory ratio = (sum of `phys_footprint` across all fork processes) ÷ (sum of `phys_footprint` across all Google Chrome processes), with an identical fixed 20-tab workload (fixture URL set committed at `tests/benchmark/workload.json`: mixed news, SPA, docs, and video sites), measured after 10 minutes idle, on the same Mac, using macOS `footprint(1)` / `task_stats` for both browsers (DL-008).
- **Baseline:** Chrome's footprint on this Mac under the fixture workload, measured when the benchmark harness first runs; not instrumented today. Building the harness is a v1 task (§10).
- **Target:** ratio ≤ 0.70 at the v1.0 tag (DL-008).
- **Guardrail metrics:** page-load p95 across the workload ≤ Chrome's + 10%; zero loss or corruption of passwords, cookies, and bookmarks through launch guards, backup, and restore; discarded tabs reload to the same URL; MCP server idle overhead ≤ 50 MB; zero incognito-attributable history/cookie writes to the shared Chrome profile; zero tracking traffic (P0 privacy gate, DL-012).

## 4. Goals and non-goals

**Goals**
1. Daily-driver Chromium browser on macOS that uses the user's real Chrome profile (passwords, cookies/sessions, bookmarks, history) with no import step, under the DL-002 guards.
2. Memory footprint measurably below Google Chrome's at an identical tab workload; memory reduction is the highest-priority feature (target in §3).
3. Native MCP server through which an AI agent can drive the browser's functionality (scope in §5/§6).
4. Public open-source release that passes a security review (sentinel) and the open-source-release readiness audit.
5. Privacy: the browser tracks or traces nothing — zero telemetry, usage stats, crash uploads, or variations traffic; all diagnostics local-only; proven by network capture at a P0 release gate (DL-012).
6. Incognito mode on the shared profile: upstream incognito semantics with zero persistent writes to Chrome's real data, an incognito-safe memory policy, and MCP visibility off by default (DL-013, DL-014, S11).

**Non-goals**
1. Google account sync — server-side blocked for all third-party Chromium builds since 2021-03-15; no legitimate workaround (DL-001 research).
2. Widevine DRM playback (Netflix/Spotify web apps) — the proprietary CDM cannot be shipped in an open-source fork; upstream licensing constraint, not a choice.
3. Own cross-device sync service — large separate build; the shared Chrome profile covers this machine's data (DL-005).
4. Built-in ad/tracker blocking — not requested; filter lists cost memory and CPU against the top-priority memory goal (DL-005).
5. Telemetry and crash reporting to any server — no usage metrics or crash uploads; keeps the security review simple (DL-005).
6. Built-in VPN/proxy service — separate product with its own infrastructure and cost (DL-005).
7. Windows and Linux ports — v1 is macOS-only (DL-003); Windows app-bound encryption (v20) and Linux keyring variance make shared-profile access a separate project.
8. Custom UI redesign — stock Chromium UI is kept (DL-004).

## 5. User stories and acceptance criteria

**Permission model (DL-006, DL-007).** Roles: the human user at the browser UI; an MCP agent presenting the per-install token; any other local process (no token).

| Operation | Human user (UI) | MCP agent (valid token) | No/invalid token |
|---|---|---|---|
| Tabs, navigation, click/type/scroll, screenshots, accessibility snapshot | yes | yes | HTTP 401 |
| JavaScript evaluation | yes (DevTools) | yes — page context only, http/https pages only; `chrome://`, `devtools://`, `file://` denied (A-015); no browser-internal bindings | HTTP 401 |
| Read plaintext saved passwords | yes, after OS re-auth (upstream password manager behavior) | never | HTTP 401 |
| Read cookie values | yes (upstream DevTools) | never — metadata only: name, domain, path, expiry, size, secure/httpOnly flags | HTTP 401 |
| Password autofill | yes | yes — fills the matched form in-browser; field values are never returned in MCP responses | HTTP 401 |
| Bookmarks | read/write | read/write | HTTP 401 |
| History | read/write | read-only (search/list) | HTTP 401 |
| Downloads | yes | yes — default download directory only; path traversal rejected | HTTP 401 |
| Memory stats, freeze/discard tabs | yes | yes — incognito tabs never auto-discarded (DL-013) | HTTP 401 |
| Incognito windows | yes | hidden by default: `tabs_list` excludes them, `tabs_open` with the incognito flag and any tool targeting an incognito tab return 403; full access only after the human enables the MCP panel toggle (DL-014) | HTTP 401 |
| Profile backup/restore, guard settings, MCP token reveal, MCP on/off, incognito-access toggle | yes | never | HTTP 401 |

An unauthorized MCP attempt returns HTTP 401 with an MCP error envelope and no data; auth failures are counted in the local audit log (no secret values ever logged). Residual risk of page-context eval plus autofill is recorded as R-001 in §8.

**Core flows (triggers, inputs, outputs, states, errors)**

**Flow L — launch on the shared Chrome profile (DL-002).**
- Trigger: user opens the app (Dock, Finder, or CLI). A second launch while the fork is running hands off to the fork's own process singleton and opens a new window; guards do not re-run.
- Inputs: Chrome profile directory (default `~/Library/Application Support/Google/Chrome`, overridable in Shared Profile settings); Chrome process state; profile version vs the fork's Chromium base; Keychain consent state; free disk space for the backup.
- Guard state machine: `CHECK_CHROME → CHECK_VERSION → BACKUP → KEYCHAIN → RUNNING`. Every refusal is terminal with no writes to the profile:
  - Chrome running: dialog "Google Chrome is using this profile. Quit Chrome to continue." with [Quit Chrome and Continue] (clean AppleScript quit — Chrome saves its session and shows its own beforeunload prompts; wait ≤ 10 s, re-check) and [Cancel] (A-002). If Chrome is still running after 10 s: "Chrome did not quit. Quit it manually and relaunch."
  - Profile newer than the fork's base: "This profile was last used by Chrome VERSION, newer than this browser's Chromium base VERSION. Update the browser before using this profile."
  - Backup failure (disk full, clone error): "Backup failed: REASON. The browser will not open your Chrome profile without a backup."
- Keychain denied or decrypt failure: launch continues in `RUNNING_DEGRADED` with the banner "Chrome passwords and cookies are unavailable (Keychain access denied). Retry in Settings → Shared Profile." Bookmarks and history work; per-item decrypt failures are skipped and counted (A-011).
- Outputs: browser window with upstream session-restore behavior; backup record (first-use + 3 most recent, A-003); guard status in the Shared Profile panel; local audit entries.
- Interruption: backups are atomic (clone to a temp name, rename on success); a crash mid-run can leave the profile mid-write — recovery is Flow R; the next launch re-runs all guards.

**Flow M — memory management (DL-009).**
- Triggers: 300 s hidden timer → freeze; 1800 s frozen timer or macOS memory-pressure warning → discard (LRU first, A-012); manual freeze/discard from the Memory panel or MCP; tab activation → reload a discarded tab.
- Inputs: tab visibility timestamps, pressure events, per-process footprint sampled every 5 s.
- Outputs: frozen/discarded indicators in the tab strip; `memory_stats`; local events (§9).
- Errors: renderer OOM → sad tab with a reload button; 3 OOMs on the same site within 10 minutes → that site is exempted from the V8 cap and logged (A-004). Upstream beforeunload dialogs are honored before discarding, so form state is lost only after the user confirms or no handler exists.
- Incognito (DL-013): incognito tabs freeze on the same 300 s hidden timer but are never auto-discarded (timer or pressure) because their cookies/session state is memory-only and discard would destroy it. Manual discard from the Memory panel or MCP requires a confirmation dialog: "Discarding this incognito tab ends its private session. Cookies and sign-in state will be lost." Discard proceeds only after confirmation.

**Flow A — MCP agent session (DL-006, DL-007).**
- Trigger: agent connects to `http://127.0.0.1:PORT/mcp` with the bearer token; server on by default.
- Inputs: MCP JSON-RPC requests validated per tool schema; limits (A-006): 60 requests/s per client, `evaluate_script` 30 s timeout, downloads ≤ 500 MB to the default download directory, screenshots ≤ 10 MB.
- Outputs: results shaped per tool schema; one audit entry per call (tool, redacted args, status, duration, client id — never secret values or page payloads).
- Errors: 401 missing/invalid token; 400 schema violation; 403 denied URL scheme (A-015) or incognito target while the incognito-access toggle is off (DL-014); 404 unknown tool; 429 rate limit; 504 eval timeout; 500 internal error. All return an MCP error envelope with no data.
- States: server ON/OFF (human-only setting); concurrent agents allowed; operations on the same tab are serialized (A-006).

**Flow R — profile restore.**
- Trigger: human user in the Shared Profile panel → Restore. Never exposed via MCP (§5 matrix).
- Inputs: chosen backup (first-use or 3 most recent); typed confirmation RESTORE; Chrome quit (same guard as Flow L).
- Behavior: the fork closes the profile, restores the backup over it, and relaunches. The confirmation dialog names what will be lost: "All profile changes since TIMESTAMP will be lost."
- Errors: missing or corrupt backup → "Backup ID is unavailable or corrupt. No changes were made." No writes occur.

**Stories and acceptance criteria**

- **[P0]** As a macOS Chrome user, I want to open the fork on my real Chrome profile, so that I browse with my bookmarks, sessions, and saved passwords without an import step.
  - [ ] Given Chrome is quit, the profile version is ≤ the fork's base, the backup succeeds, and Keychain consent is granted, when I launch the fork, then my bookmarks are present, a site with a saved session loads logged-in, and a saved login autofills.
  - [ ] Error: given Chrome is running, when I launch the fork, then I see the quit-Chrome dialog and a hash/mtime snapshot proves zero writes to the profile.
  - [ ] Error: given Keychain consent is denied, when I launch, then the degraded banner appears, bookmarks and history work, and Settings → Shared Profile offers retry.
- **[P0]** As a user, I want the version guard, per-launch backups, and a restore utility, so that the corruption risk I accepted in DL-002 is recoverable.
  - [ ] Given a first launch, when guards run, then a first-use backup exists at mode 0700 and is listed in the Shared Profile panel.
  - [ ] Given a profile newer than the fork's base, when I launch, then the refusal message names both versions and zero writes occur.
  - [ ] Given an existing backup, when I restore and type RESTORE, then the profile matches the backup's hash and the dialog named what would be lost.
- **[P0]** As a user, I want the fork's memory footprint ≤ 70% of Chrome's at an identical 20-tab workload, so that more tabs fit in RAM.
  - [ ] Given the fixture workload loaded in both browsers and 10 minutes idle, when the benchmark harness measures with `footprint(1)`, then the ratio is ≤ 0.70 and the report is published with method and fixture hash.
  - [ ] Given a tab hidden for 300 s, when the timer fires, then the tab shows frozen state.
  - [ ] Given a frozen tab at 1800 s or a memory-pressure warning, when discard runs, then the tab shows discarded state and activates by reloading the same URL.
- **[P0]** As an AI agent, I want token-authenticated MCP tools, so that I can drive the browser's functionality.
  - [ ] Given the server is on and my token is valid, when I call `tabs_open`, `navigate`, `click`, and `screenshot`, then the page loads, the click executes, and the screenshot returns within 2 s.
  - [ ] Error: given no or an invalid token, when I call any tool, then I receive HTTP 401 with no data and the auth failure is counted in the audit log.
- **[P0]** As a user, I want MCP blind to stored secrets, so that a compromised agent cannot exfiltrate my Chrome password store or cookie jar.
  - [ ] Given saved passwords and cookies exist, when an agent calls every tool including `cookies_metadata`, `autofill_password`, and `evaluate_script`, then no MCP response contains a plaintext stored password or cookie value, and autofill fills the form without returning the value.
  - [ ] Error: given an agent calls `evaluate_script` or `navigate` on a `chrome://`, `devtools://`, or `file://` URL, then it receives 403 and the attempt is audited.
- **[P0]** As a privacy-conscious user, I want the browser to track or trace nothing, so that my browsing stays mine (DL-012).
  - [ ] Given the fork running behind a capturing proxy on the fixture workload, when captured hosts are classified, then there are zero telemetry, usage-stats, crash-upload, or variations requests; security component updates remain permitted; all diagnostics (audit log, memory ring buffer) stay local.
- **[P0]** As a user, I want incognito mode on the shared profile, so that private browsing leaves no trace in Chrome's real data (S11; DL-013, DL-014).
  - [ ] Given an incognito window, when I browse a fixture site that sets cookies and then close the window, then the shared Chrome profile's History and Cookies stores contain no rows for that browsing, and a new incognito window shows the logged-out state.
  - [ ] Given an incognito tab hidden for 300 s, when the timer fires, then it shows frozen state; given 1800 s frozen or a memory-pressure warning, when auto-discard evaluates, then the incognito tab is not discarded.
  - [ ] Given a manual discard of an incognito tab, when it is triggered, then the confirmation dialog names the session loss and discard proceeds only after confirmation.
  - [ ] Given the incognito-access toggle is off (default), when an agent calls `tabs_list` or targets an incognito tab, then incognito tabs are excluded and targeting returns 403 audited; given the human enables the toggle in the MCP panel, then the agent has full access; the toggle is never exposed as an MCP tool.
- **[P1]** As a user, I want a Memory panel with live footprint stats and relaxable thresholds, so that I can tune aggression per site.
  - [ ] Given tabs are open, when I open the Memory panel, then per-process footprint and frozen/discarded counts appear within 200 ms and refresh every 5 s; changing a threshold takes effect on the next timer cycle.
- **[P1]** As a user, I want an MCP panel with on/off, token reveal/rotate, connected clients, and the audit log, so that I control agent access.
  - [ ] Given the server is on, when I rotate the token, then existing clients receive 401 on their next call and the new token appears in `mcp.json` (0600) and the panel.
- **[P1]** As a stranger, I want a signed, notarized DMG from the public repo's release page, so that I can install without Gatekeeper warnings.
  - [ ] Given a v1.0 tag, when the release workflow runs, then the DMG is signed, notarized, and carries SLSA provenance (`*.intoto.jsonl`), and installing it on a clean Mac launches the browser.
- **[P1]** As a contributor, I want the open-source-release and sentinel audits to pass, so that the project is safe to fork and trust.
  - [ ] Given the public repo, when the readiness audits run, then license/NOTICE, governance files, SHA-pinned workflows, branch protection, secret scanning, and the security review all pass with zero blockers.
- **[P2]** As a user, I want a per-site memory report export, so that I can see which sites cost the most RAM.
  - [ ] Given tabs are open, when I export the report, then a CSV lists site, process count, and footprint, sorted descending.

Priorities: **P0** release fails without it · **P1** ship-blocking unless waived · **P2** follow-up.

## 6. Experience notes

**Surfaces:** (1) stock Chromium browser UI on macOS (DL-004); (2) three new settings panels — Memory, MCP, Shared Profile; (3) the native MCP HTTP API.

**MCP server (DL-007):** MCP Streamable HTTP bound to 127.0.0.1 only, on by default. OS-assigned port; endpoint URL and random per-install token are written to `mcp.json` (mode 0600) in the fork's application-support directory and shown in the MCP settings panel with a copy button for client config. Tool surface (~20 tools): `tabs_list`, `tabs_open`, `tabs_close`, `tabs_select`, `navigate`, `click`, `type`, `scroll`, `screenshot`, `snapshot` (accessibility tree), `evaluate_script` (page context), `wait_for`, `downloads_list`, `download`, `bookmarks_list`, `bookmarks_create`, `bookmarks_update`, `bookmarks_delete`, `history_search`, `cookies_metadata`, `autofill_password`, `memory_stats`, `memory_freeze`, `memory_discard`. Secret-bearing operations are excluded per the §5 matrix (DL-006).

**Settings panels:** Memory shows live per-process footprint and the aggressiveness mode; MCP shows on/off, endpoint, token reveal/copy, connected clients, the local audit log, and the human-only "Allow agent access to incognito" toggle (off by default, DL-014); Shared Profile shows guard status (Chrome quit check, backup state, profile version), backup location, and the restore utility. Empty states: Memory with no tabs shows "No tabs open"; MCP with no clients shows "No agent connected"; audit log empty shows "No MCP activity yet". Loading states: panels render within 200 ms from local state; memory stats refresh every 5 s. Error states: each guard failure renders the exact message defined in §5 error criteria.

- **Accessibility bar:** WCAG 2.2 AA for all new UI (settings panels, guard dialogs); stock Chromium UI inherits upstream accessibility. Dynamic changes (guard failures, memory-pressure events) are announced via VoiceOver live regions.

## 7. Scope

**In scope:** macOS Chromium source fork (maintained patch set on Chromium stable, stock UI — DL-004) with: shared-Chrome-profile launch guards (DL-002), memory optimization as the highest-priority feature, native MCP server for agent control, open-source release prep. Extension support and the PDFium PDF viewer stay in — they come with Chromium at no extra build cost.

**Out of scope:** see §4 non-goals (Google sync, Widevine, own sync, ad blocking, telemetry, VPN, Windows/Linux, custom UI).

**Dependencies:** Chromium source tree and build toolchain (depot_tools, Xcode); macOS Keychain access to the `Chrome Safe Storage` item (legacy login keychain, per Chromium OSCrypt); a locally installed Google Chrome profile at `~/Library/Application Support/Google/Chrome`.

**Constraints:**
- Platform: macOS only in v1 (DL-003). Build: maintained source patch set on Chromium stable, stock UI (DL-004); no binary-wrapper shortcut because the native MCP server, OSCrypt patch, and profile guards need source access.
- No Google private APIs (Sync, Click-to-Call, proprietary Safe Browsing keys, Widevine): unavailable to third-party builds since 2021-03-15.
- Shared-profile guards (DL-002): refuse launch while Chrome is running (process singleton would hand off to Chrome); full profile backup before first use; refuse profiles whose version is newer than the fork's Chromium base; the fork's OSCrypt must read the `Chrome Safe Storage` Keychain item (service `Chrome Safe Storage`, account `Chrome`, legacy login keychain — not the data-protection keychain) with explicit user consent, so existing v10 cookies/passwords decrypt and new writes stay Chrome-compatible.
- The fork must never write to or overwrite Chrome's Keychain item (read-only access; cf. TALOS-2026-2444 keychain-overwrite attack).
- Incognito browsing must never persist history, cookies, or saved passwords to the shared Chrome profile (S11, A-016); the MCP incognito-access toggle is human-only and off by default (DL-014).
- Fork bundle ID and branding must differ from Google Chrome's (`com.google.Chrome`); no Google trademarks in the product name.
- Upstream Chromium is BSD-3-Clause; fork license must be compatible and preserve upstream notices.

## 8. Risks and open questions

| ID | Risk or question | Type | Owner | Resolve by |
|---|---|---|---|---|
| R-001 | An agent with `evaluate_script` + `autofill_password` can read a filled password from the page DOM — inherent to browser automation; DL-006 blocks store-level exfiltration only. Documented in SECURITY.md; mitigated by token secrecy and the audit log. | Risk (accepted via DL-006) | Maintainer | v1.0 SECURITY.md |
| R-002 | Fork writes migrate or corrupt the Chrome profile (risk explicitly accepted in DL-002). Mitigations: version guard, per-launch backups, restore utility, restore drill as a release gate. | Risk (accepted) | Maintainer | Restore drill before v1.0 |
| R-003 | Keychain-backed decryption failures reported on macOS 26.4+ (HackBrowserData FAQ). Mitigation: degraded mode, retry, per-item skip counts (A-011); verify on the target macOS version during development. | Risk | Maintainer | First dogfood build |
| R-004 | Chrome auto-update bumps the profile version past the fork's base; the fork refuses to launch until rebased. Mitigation: rebase on Chromium stable within 14 days of a Chrome major stable update. | Risk | Maintainer | Ongoing |
| R-005 | MCP token theft from `mcp.json` lets a local process drive the browser. Mitigations: mode 0600, 127.0.0.1 bind, token rotation, audit log. | Risk | Maintainer | v1.0 |
| R-006 | V8 cap / renderer limit breaks heavy sites. Mitigation: 3-OOM exemption (A-004), relaxable thresholds (DL-009). | Risk | Maintainer | Dogfood period |
| R-007 | Trademark exposure if the product name contains Chrome/Google marks. Mitigation: working name only (A-001), trademark check before public launch. | Risk | Maintainer | Before public tag |
| R-008 | Chromium build complexity (100 GB+ checkout, hours-long builds) and the macOS CI runner for signed DMGs (DL-010) delay v1. Mitigation: patch-set repo with depot_tools hooks; self-hosted Mac runner or paid large runner. | Risk | Maintainer | Before v1.0 tag |

## 9. Instrumentation

All events are local-only (DL-005: no telemetry). The KPI is read from the external benchmark harness report, not from in-browser analytics.

| Event | Trigger | Properties | Purpose |
|---|---|---|---|
| memory_sample | every 5 s while running | per-process footprint, tab count, frozen/discarded counts | local ring buffer, 24 h retention (A-013); Memory panel |
| tab_frozen / tab_discarded | on state transition | tab id, site, trigger (timer/pressure/manual), age | memory-behavior debugging |
| mcp_request | every MCP call | tool, redacted args, status, duration ms, client id | audit log, 10 MB × 3 rotation; never secrets or payloads |
| guard_refusal | a launch guard fails | guard name, reason code | support and debugging |
| backup_created / restore_performed | on backup or restore | backup id, size, duration | rollback readiness |
| benchmark_report | external harness run | ratio, per-process sums, workload fixture hash, macOS version, date | §3 KPI; published in README at the release gate |

## 10. Rollout and rollback

- **Strategy:** owner daily-driver dogfood first (14 days with zero guard/restore incidents), then public repo and v1.0 tag. Release is tag-triggered: build, sign, notarize, attach SLSA provenance (`*.intoto.jsonl`) while draft, then publish immutable releases (DL-010). Repo launch config per the open-source-release skill: BSD-3 LICENSE + NOTICE, SHA-pinned actions with `persist-credentials: false`, branch protection/rulesets with maintainer-only merge and required CI (tests, compliance audits, CodeQL), MAINTAINERS.md listing cigan1@gmail.com, SECURITY.md with private vulnerability reporting, secret scanning + push protection, Dependabot, issue/PR templates. The benchmark harness is built before feature-complete so the Chrome baseline exists early.
- **Rollback trigger:** any profile-corruption event, a KPI ratio > 0.70 at the release gate, or a guard bypass found in the sentinel review blocks the tag. User-level rollback: Flow R restore, or quit the fork and reopen Chrome; if the fork migrated the profile, restore the pre-fork backup first. Rollback is tested via the restore drill on a fixture profile.
- **Migration or backfill:** none — the Chrome profile is used as-is; the version guard replaces migration. Reversible via the backup set (first-use + 3 most recent).

## 11. Compliance gates

- [ ] open-source-release readiness audit passes: license/NOTICE, README first-screen positioning, CONTRIBUTING/SECURITY/SUPPORT/CODE_OF_CONDUCT/MAINTAINERS, SHA-pinned workflows, zizmor + actionlint + Scorecard review.
- [ ] sentinel security review passes: MCP authorization matrix enforced, Keychain access read-only, no secrets in logs or MCP responses, backup permissions 0700, guard-bypass tests, URL-scheme restrictions (A-015).
- [ ] Apple Developer Program enrolled ($99/year, user action); signing + notarization credentials stored as CI secrets; never exposed to PR checks.
- [ ] Trademark check on the final product name (A-001); no Google marks; bundle ID distinct from `com.google.Chrome`.
- [ ] Build audit confirms zero Google private API usage (Sync, Widevine, proprietary keys).
- [ ] Memory KPI ≤ 0.70 measured and published with method, fixture hash, and macOS version.
- [ ] Privacy gate (P0, DL-012): network capture on the fixture workload proves zero telemetry, usage-stats, crash-upload, and variations traffic; only security component updates and user-initiated navigation leave the machine.
- [ ] Incognito zero-write proof (S11): incognito browsing on a fixture profile leaves no history/cookie rows in the shared profile stores.
- [ ] Restore drill passed on a synthetic fixture profile (never on the user's real profile without explicit consent).

## 12. Data and integrations

- **Stored:** the Chrome profile itself (user-owned; the fork writes to it per DL-002); backups (first-use + 3 most recent, mode 0700, in the fork's application-support directory); `mcp.json` (endpoint + 256-bit token, mode 0600); MCP audit log (10 MB × 3 rotation); memory ring buffer (24 h). Personal data — passwords, cookies, history, bookmarks — is highly sensitive: never logged, never uploaded (DL-005), never returned in MCP responses (DL-006).
- **Migration:** none; the profile is used as-is and the version guard refuses newer profiles. Reversible via backups.
- **Integrations:**
  - macOS Keychain — read-only access to `Chrome Safe Storage` (service `Chrome Safe Storage`, account `Chrome`, legacy login keychain) with explicit user consent; the fork never writes the item. Tests: `--use-mock-keychain` plus a fixture key.
  - Chrome profile files (SQLite `Cookies`, `Login Data`, `History`; JSON `Bookmarks`, `Preferences`) — local reads/writes under the DL-002 guards. Tests: a synthetic fixture profile generated by script; no real user data in CI.
  - MCP clients — inbound HTTP on 127.0.0.1, bearer-token auth. Tests: an in-process MCP client against a fixture-profile browser.
  - Apple notarization service — CI-only at release time, credentials in GitHub secrets; not exercised in PR checks.
  - No other external services: telemetry, variations/usage endpoints disabled at build time (A-007); security component updates (CRLSet, certificate revocation) kept enabled.

## 13. Non-functional requirements

- Memory ratio ≤ 0.70 vs Chrome (§3 KPI), measured with `footprint(1)` after 10 minutes idle on the 20-tab fixture workload, at the v1.0 release gate (DL-008).
- Memory defaults (DL-009): process-per-site consolidation; background tabs frozen after 300 s hidden; frozen tabs discarded after 1800 s or when macOS memory pressure reaches the warning level; per-renderer V8 old-space cap 1024 MB (A-004); renderer process limit 10 (A-005); each threshold relaxable in the Memory settings panel.
- MCP server: idle overhead ≤ 50 MB RSS; local tool call p95 ≤ 500 ms; screenshot ≤ 2 s; `evaluate_script` timeout 30 s; rate limit 60 requests/s per client (A-006); binds 127.0.0.1 only; token is 256-bit random; `mcp.json` mode 0600; audit log rotates at 10 MB × 3 files and never contains secret values or page payloads.
- Cold start to first window ≤ Chrome's cold start + 20% on the same Mac, excluding the first-launch backup time.
- Backups: APFS `clonefile` of the Chrome profile at every launch; retain the first-use backup plus the 3 most recent; backup directory mode 0700; restore requires typing RESTORE and names what will be lost (changes since that backup).
- Network posture: zero telemetry, usage stats, or crash uploads (DL-005); Google variations/usage endpoints disabled at build time (A-007); security component updates (CRLSet, certificate revocation) kept enabled.
- Privacy (DL-012, P0 gate): the browser tracks or traces nothing — no telemetry, analytics, usage stats, crash uploads, or variations traffic; all diagnostics (MCP audit log, memory ring buffer) are local-only and never leave the machine; proven by network capture before the v1.0 tag.
- Incognito (S11; DL-013, DL-014): upstream incognito semantics on the shared profile — no persistent history, cookie, or saved-password writes to the Chrome profile; incognito tabs freeze at 300 s hidden but are never auto-discarded; manual discard only after a session-loss confirmation; MCP visibility off by default behind a human-only toggle.
- Cost: $0/month infrastructure (no services); optional Apple Developer Program $99/year only if signed binary distribution is chosen (DL-010).
- Accessibility: WCAG 2.2 AA for all new UI; VoiceOver announcements for guard failures and memory-pressure events.
- Release gates: sentinel security review and open-source-release readiness audit pass before the public v1.0 tag; memory KPI measured and published in the README with method and fixture.

## 14. Assumptions

| ID | Dimension | Assumption | Why this default | Overturn if |
|---|---|---|---|---|
| A-001 | interface | Working product name "MemoryBrowser"; final brand chosen before public launch, no Google trademarks, bundle ID distinct from com.google.Chrome. | Repo name is memory_optimized_browser; branding is a separate decision (branding-manager). | The user picks a brand. |
| A-002 | states | The Chrome-running dialog offers [Quit Chrome and Continue] (clean AppleScript quit, wait ≤ 10 s, re-check) and [Cancel]; no force-kill ever. | Chrome saves its session on a clean quit and shows its own beforeunload prompts; the dialog is explicit consent. | The user wants refuse-only or a different quit flow. |
| A-003 | data | Backups: APFS clonefile at every launch; retain first-use + 3 most recent; directory mode 0700. | clonefile is near-instant and shares disk blocks; 3 rolling + first-use covers recent mistakes and the pre-fork state. | Disk constraints or a different retention preference. |
| A-004 | non_functional | Per-renderer V8 old-space cap 1024 MB; a site OOMing 3 times within 10 minutes is exempted from the cap and logged. | 1 GB fits typical sites; the exemption prevents repeated breakage of heavy SPAs. | Heavy sites still break, or the user wants a different cap. |
| A-005 | non_functional | Renderer process limit 10. | With process-per-site, 20 fixture tabs span ~12 sites; a limit of 10 forces consolidation without starving active tabs. | Consolidation causes crashes or the fixture changes. |
| A-006 | non_functional | MCP limits: 60 requests/s per client; downloads ≤ 500 MB to the default directory; screenshots ≤ 10 MB; concurrent agents allowed with per-tab operation serialization. | Local automation traffic is bursty but small; caps prevent runaway agents. | Agent workloads need higher limits. |
| A-007 | integrations | Google variations/usage-stats endpoints disabled at build time; security component updates (CRLSet, certificate revocation) kept enabled. | Matches the no-telemetry non-goal (DL-005) while keeping security freshness. | The user wants full upstream defaults or a deeper ungoogled treatment. |
| A-008 | permissions | Agent history access is read-only; bookmarks are CRUD. | An agent erasing history could cover its tracks; bookmark management is a stated agent use. | The user wants agents to manage history. |
| A-009 | rollout | License BSD-3-Clause (matches Chromium upstream), copyright the user; MAINTAINERS.md lists cigan1@gmail.com. | Upstream license compatibility; the open-source-release skill requires this maintainer entry. | The user picks another license or copyright owner. |
| A-010 | interface | New UI ships English-only in v1; upstream Chromium locale support is inherited unchanged. | Single-user macOS launch; localization was not requested. | A non-English launch audience appears. |
| A-011 | errors | Keychain denial or decrypt failure → degraded launch with banner, retry in Settings → Shared Profile, per-item skip counts shown; bookmarks/history unaffected. | A browser that refuses to start without Keychain consent is worse than one that starts degraded; macOS 26.4+ failures are documented (R-003). | The user wants a hard fail instead of degraded mode. |
| A-012 | triggers | Memory-pressure discard fires at the macOS warning level, LRU-first among frozen tabs. | Uses the OS pressure signal rather than a fabricated RAM percentage; LRU protects recent work. | A different pressure policy is wanted. |
| A-013 | data | Memory ring buffer retains 24 h locally; audit log rotates 10 MB × 3; neither leaves the machine. | Debugging window without unbounded growth; no telemetry (DL-005). | Different retention is wanted. |
| A-014 | rollout | No hard v1.0 deadline; the release gate is the KPI plus the audits, after 14 days of dogfood. | The prompt sets no date; quality gates matter more for a daily driver. | The user sets a deadline. |
| A-015 | permissions | MCP `navigate` and `evaluate_script` accept http/https only; chrome://, devtools://, file:// return 403. Human UI is unaffected. | Blocks agent reads of WebUI password settings and local files — exfiltration paths beyond DL-006's store-level guarantee. | The user needs file:// automation for agents. |
| A-016 | data | Incognito inherits upstream Chromium semantics: memory-only cookies/history, no password saving, bookmarks and downloads persist, saved-password autofill available; the fork guarantees zero incognito-attributable writes to the shared Chrome profile's History/Cookies stores. | "Support incognito mode" means standard incognito; upstream semantics are the reference behavior. | The user wants different incognito persistence semantics. |

## 15. Decision log

| ID | Dimension | Question | Options offered | Answer | Applied in |
|---|---|---|---|---|---|
| DL-001 | purpose | What does "use google passwords, google cookies, google chrome bookmarks" mean for a Chromium fork? | A. Local Chrome import into the fork's own profile (recommended) B. Live Google account sync (blocked server-side since 2021-03-15) C. Share Chrome's live profile directory | C | §1 |
| DL-002 | purpose | Which reading of "share Chrome's live profile", given the singleton hand-off and profile-corruption risk? | A. Live read-only bridge into the fork's own profile (recommended) B. Literal shared profile with guards: Chrome fully quit, backup before first use, version guard, explicit acceptance of the named data-loss risk C. Launch-time APFS clone | B — refines DL-001; user explicitly accepted the named risk to Chrome passwords, cookies, history, bookmarks | §1, §4, §7 |
| DL-003 | constraints | Which platforms does v1 target? | A. macOS only (recommended) B. macOS + Linux C. macOS + Windows + Linux | A | §2, §4, §7 |
| DL-004 | constraints | How is the browser built? | A. Source fork: maintained patch set on Chromium stable, stock UI (recommended) B. Binary wrapper + bundled MCP helper process C. Source fork + custom UI | A | §4, §7 |
| DL-005 | non_goals | Which adjacent features are explicitly out of v1 (multi-select)? | A. Own cross-device sync (recommended out) B. Built-in ad/tracker blocking (recommended out) C. Telemetry/crash reporting (recommended out) D. Built-in VPN/proxy (recommended out) | A, B, C, D — all out | §4 |
| DL-006 | permissions | Does agent "full functionality" include reading saved passwords and cookie values through MCP? | A. Secrets never leave the browser: full control + autofill, no plaintext secrets in MCP responses (recommended) B. Full access including password/cookie values C. Secrets behind per-use Touch ID approval | A | §5, §6, §8 |
| DL-007 | interface | How does an agent connect to the native MCP server? | A. MCP Streamable HTTP on 127.0.0.1, random per-install token, on by default (recommended) B. stdio, agent-spawned browser subprocess C. Local HTTP + token, off by default | A | §6, §7, §13 |
| DL-008 | non_functional | What is the v1 memory target vs Chrome on this Mac with an identical tab workload? | A. ≤50% of Chrome at 20 tabs (recommended) B. ≤70% of Chrome at 20 tabs C. Absolute cap ≤2GB at 20 tabs | B | §3, §13 |
| DL-009 | non_functional | How aggressive is default memory management? | A. Aggressive auto defaults: process-per-site, freeze 5 min hidden, discard 30 min frozen or under pressure, V8 heap cap, renderer limit, settings toggle (recommended) B. Freeze-only, manual discard C. Selectable Eco/Balanced/Max profiles | A | §5, §6, §13 |
| DL-010 | rollout | How does the public v1.0 ship? | A. Source + build docs first, binaries at v1.1 (recommended) B. Source + tag-triggered signed/notarized DMG with SLSA provenance C. Unsigned binary releases | B | §10, §11, §13 |
| DL-011 | acceptance | Which stories are P0 (release fails without them)? | A. S1 shared-profile launch B. S2 guards + backup/restore C. S3 memory KPI + mechanisms D. S4 MCP agent control E. S5 secrets never leave (all recommended P0) F. S6–S9 stay P1 and S10 stays P2 | A, B, C, D, E — S1–S5 P0; S6–S9 P1; S10 P2 | §5 |
| DL-012 | non_functional | User addendum "we are not going to track or trace anything": how is the zero-tracking promise enforced at release? | A. P0 release gate — network capture proves zero telemetry/usage/crash/variations traffic (recommended) B. Keep the existing P1 constraint | A — zero-tracking elevated to a P0 gate; local-only diagnostics remain | §3, §4, §11, §13 |
| DL-013 | triggers | How do the aggressive memory defaults treat incognito tabs, whose state is memory-only? | A. Freeze at 300 s hidden, never auto-discard; manual discard with a session-loss confirmation (recommended) B. Same policy as regular tabs C. Never freeze or discard | A | §5, §13, A-016 |
| DL-014 | permissions | Should the MCP agent see and drive incognito windows, given the agent may be a cloud LLM? | A. Hidden by default; human-only MCP panel toggle enables full access (recommended) B. Full access like any tab C. Always blocked | A — `tabs_list` excludes incognito; targeting returns 403 audited; toggle never exposed via MCP | §5, §6, A-016 |
| DL-015 | acceptance | What priority does the incognito story (S11) get? | A. P1 (recommended — Chromium provides the base) B. P0 | B — user chose P0; incognito joins the core release promises | §5 |

## Coverage

| Dimension | Status | Ref |
|---|---|---|
| purpose | specified | §1, §3 |
| actors | specified | §2 |
| permissions | specified | §5, §6, A-008, A-015 |
| triggers | specified | §5, A-012 |
| inputs | specified | §5 |
| outputs | specified | §5 |
| states | specified | §5, A-002 |
| errors | specified | §5, A-011 |
| interface | specified | §6, A-001, A-010 |
| data | specified | §12, A-003, A-013, A-016 |
| integrations | specified | §12, A-007 |
| non_functional | specified | §13, §3, A-004, A-005, A-006 |
| constraints | specified | §7 |
| non_goals | specified | §4, §7 |
| acceptance | specified | §5 |
| rollout | specified | §10, A-009, A-014 |
