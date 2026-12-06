# MemoryBrowser

[![CI](https://github.com/ryabinski-labs/memory-optimized-browser/actions/workflows/ci.yml/badge.svg)](https://github.com/ryabinski-labs/memory-optimized-browser/actions/workflows/ci.yml)
[![License: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-blue.svg)](LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ryabinski-labs/memory-optimized-browser/badge)](https://scorecard.dev/viewer/?uri=github.com/ryabinski-labs/memory-optimized-browser)

MemoryBrowser is a memory-optimized Chromium fork for macOS with a native 24-tool MCP server.
It runs on a copy of your real Chrome profile, keeps agent access secret-blind,
and freezes or discards background tabs instead of letting them grow without
bound.

It is built for macOS users who run Chrome and want a lower-memory browser that
an AI agent can drive safely, and for developers building MCP browser
automation. The problem it solves: Chrome tabs and agent browser bridges grow
without bound, and most bridges expose the whole profile to the agent. The
outcome is a browser that stays within a predictable memory budget while an
agent works, without handing over stored secrets.

Status: **pre-1.0 source release.** The native MCP surface, memory policy,
profile guards, telemetry defaults, and TDD suite are implemented. Tagged
releases publish a source archive with SLSA provenance on GitHub-hosted runners.
A signed DMG is a separate large-disk maintainer build (see
[`docs/release.md`](docs/release.md)); `dist/` is gitignored.

## At a glance

| | |
| --- | --- |
| **Who it is for** | macOS users who run Chrome and want a lower-memory browser that an AI agent can drive safely; developers building MCP browser automation. |
| **Problem it solves** | Chrome tabs and agent browser bridges grow without bound, and most bridges expose the whole profile to the agent. MemoryBrowser caps renderers, freezes idle tabs, blocks usage telemetry, and puts secrets and incognito behind explicit boundaries. |
| **Outcome** | A Chromium fork with a 10-renderer cap, 1024 MB V8 cap, 300 s freeze, 35-minute discard policy, zero usage telemetry, and a token-authenticated MCP server whose responses never include stored passwords or cookie values. |
| **Platform** | macOS 14+ on Apple silicon. The full build needs Xcode and a Chromium checkout; the tooling needs Python 3.12+. |
| **License** | BSD 3-Clause. |

## Why this exists

Chrome is excellent and expensive. A normal working set of tabs can hold several
gigabytes of renderer memory, and agent integrations usually solve that by
opening a second browser with its own profile. That loses the user's real
cookies, bookmarks, and logins, or it hands all of them to the agent.

MemoryBrowser takes the opposite approach:

- it works on a guarded copy of the existing Chrome profile, or on the real
  profile only after explicit consent and a backup;
- it enforces memory limits inside Chromium rather than asking the user to
  close tabs;
- it exposes a narrow MCP contract over loopback with a per-install token, and
  never returns stored secret values;
- it keeps incognito invisible to MCP until a human flips a settings toggle.

## Quickstart

The fastest proof path uses the installed Google Chrome and a synthetic
profile. It does not touch your real profile, Keychain, or browser session.
Install [uv](https://docs.astral.sh/uv/) first (`brew install uv`), then:

```bash
git clone https://github.com/ryabinski-labs/memory-optimized-browser.git
cd memory-optimized-browser
uv sync
uv run python scripts/local_smoke.py
```

Expected result: the script launches headless Chrome, opens
`https://example.com`, prints the page title, saves a screenshot, lists fixture
bookmarks, prints memory stats, and shows a `403` for a `file://` navigation.

To try the developer preview with a disposable snapshot of your Chrome data:

```bash
uv run python scripts/memory_browser_preview.py --snapshot
```

Quit Chrome first. The preview creates a mode-0700 backup, clones the profile,
and launches stock Chromium with the product's memory flags. The original data
is untouched.

## Open with your Chrome profile

The plain `MemoryBrowser.app` starts with a fresh Chromium profile. To open with
your Chrome data, install both apps from the shared DMG and launch
**MemoryBrowser Shared.app**:

1. Quit Chrome while keeping the tabs you want to restore open.
2. Install `MemoryBrowser.app` and `MemoryBrowser Shared.app` in the same
   Applications folder.
3. Open **MemoryBrowser Shared.app**.
4. Approve the profile copy and choose **Always Allow** once for Chrome Safe
   Storage when macOS asks.

The launcher copies Chrome's profile once, backs it up, and launches the signed
browser with `--restore-last-session`. The copy includes bookmarks, history,
extensions, passwords, and the last session. It intentionally excludes live
cookies, session storage, and local storage: using the same session cookies in
two browsers can make sites rotate or revoke the Chrome session. Sign in once
in MemoryBrowser, then the two browsers keep independent sessions.

Later launches offer **Use Existing** or **Refresh from Chrome**. This is a
snapshot, not live two-way sync: Chrome changes appear only after Refresh, and
MemoryBrowser changes do not flow back to Chrome. Chrome and the MemoryBrowser
copy can run at the same time after the copy finishes.

The `127.0.0.1` panel is the developer preview, not the shared-profile launcher.
It is useful for inspecting tabs and memory, but it intentionally opens its own
control panel instead of restoring Chrome's window.

## What works

- **Memory policy:** 10-renderer process-per-site cap, 1024 MB V8 old-space cap,
  per-site 3-OOM/10-minute exemption, 300 s hidden-tab freeze, 35-minute
  discard timer, LRU-first discard, and incognito discard protection.
- **Native MCP:** 24 tools over loopback HTTP, including tabs, navigation,
  click/type/scroll/wait, snapshot, screenshot, downloads, bookmarks, history,
  cookie metadata, password autofill, freeze, and discard.
- **Human-only incognito:** incognito tabs are absent from `tabs_list` and
  every targeting tool returns `403` until a human enables
  **Settings → Performance → Memory → Allow agent access to incognito (MCP)**.
  No MCP tool can change that preference, and `tabs_open` never creates an
  incognito tab.
- **Secret boundaries:** MCP responses never carry stored passwords or cookie
  values, audit entries carry no arguments or payloads, and the reference
  Keychain path is read-only with consent.
- **Zero usage telemetry:** metrics, UKM, crash upload, and variations are
  disabled; usage and variations endpoints are blocked while security component
  updates remain enabled.
- **Profile safety:** Chrome-running refusal, version guard, backup before
  launch, typed `RESTORE` confirmation, retention, and degraded mode when
  Keychain consent is denied.

## When to use it

- You are on macOS, use Chrome, and want an agent to drive your real browser
  context without receiving your secrets.
- You want a browser that stays within a predictable renderer and memory budget.
- You want to inspect or extend the Chromium patches and the MCP contract.

## When not to use it

- You need Windows or Linux. The fork and signing scripts are macOS-only.
- You need a production multi-tenant agent sandbox. This is a single-user
  browser with a local trust boundary, not an isolation service.
- You need Google Chrome's auto-update channel, sync, or DRM guarantees.
- You are not prepared to build Chromium locally. A full build needs roughly
  100 GB of free disk, which a GitHub-hosted macOS runner does not have. There
  is no public binary download in this repository.

Adjacent tools worth comparing: stock Chrome, Chromium, Playwright, and
browser-use. MemoryBrowser differs by patching the browser process itself and
by keeping the agent contract inside the browser.

## Build the compiled fork

The fork is built from a Chromium source checkout. This is a large download and
a long build; the guarded builder stops if the machine runs out of memory.

```bash
export MEMORY_BROWSER_CHROMIUM_DIR="$HOME/chromium-memorybrowser"
mkdir -p "$MEMORY_BROWSER_CHROMIUM_DIR"
cd "$MEMORY_BROWSER_CHROMIUM_DIR"
git clone --depth 1 https://chromium.googlesource.com/chromium/tools/depot_tools.git
export PATH="$PWD/depot_tools:$PATH"
fetch --no-history chromium
cd /path/to/memory-optimized-browser
scripts/build_chromium.sh
```

The build applies the Safe Storage, memory/incognito, zero-telemetry, and native
MCP patches idempotently. Verify the result:

```bash
scripts/verify_built_binary.sh \
  "$MEMORY_BROWSER_CHROMIUM_DIR/src/out/Release/Chromium.app/Contents/MacOS/Chromium"
```

To build a signed DMG locally, you need a Developer ID Application identity and
an App Store Connect notary key:

```bash
APPLE_KEY_ID=... ASC_ISSUER_ID=... \
MB_SIGN_IDENTITY="Developer ID Application: ..." \
scripts/sign_and_notarize.sh
```

Tagged releases run on GitHub-hosted runners and publish the source archive with
SLSA provenance. The signed DMG is a separate large-disk build; see
[`docs/release.md`](docs/release.md) for the exact constraints and checklist.

## Native MCP

The native server starts with the browser, binds `127.0.0.1:0`, and writes a
mode-0600 `mcp.json` under the browser's user-data directory:

```json
{"url": "http://127.0.0.1:<port>/mcp", "token": "<64 lowercase hex chars>"}
```

Every request needs `Authorization: Bearer <token>`. The token is never logged
and never appears in a response. The tool contract and limits are documented in
[`patches/mcp/README.md`](patches/mcp/README.md).

There are two ways to drive the browser:

1. **Native server** — compiled into the fork; 24 tools; verified by
   `scripts/native_mcp_smoke.py` (105 checks headed and headless).
2. **CDP bridge** — `scripts/run_fork_mcp.py` serves the same 24-tool contract
   through CDP on a synthetic fixture profile. Useful for comparing behavior
   without rebuilding Chromium.

```bash
export MEMORY_BROWSER_BINARY="$MEMORY_BROWSER_CHROMIUM_DIR/src/out/Release/Chromium.app/Contents/MacOS/Chromium"
uv run python scripts/native_mcp_smoke.py
uv run python scripts/run_fork_mcp.py --binary "$MEMORY_BROWSER_BINARY"
```

## Testing and release gates

```bash
uv run python scripts/run_tests.py              # 84 passed, 8 expected-red gates
TDD_RED_CHECK=1 uv run python scripts/run_tests.py
```

The suite drives headless Chromium on synthetic profiles with
`--use-mock-keychain`. It never touches a real profile, Keychain item, or
personal browser session. `scripts/run_tests.py` caps the whole pytest tree at
3 GB and 30 minutes so a hung page cannot exhaust the machine.

Additional gates:

```bash
uv run python scripts/verify_network_capture.py --seconds 600
uv run python scripts/verify_freeze.py --seconds 340
uv run python scripts/run_release_benchmark.py
```

- The 10-minute capture passes locally with zero blocked usage/variations hosts.
- The production 300-second freeze gate passes on the signed app; a hidden tab
  reports `frozen` in `chrome://discards` at +300.1 s.
- The KPI benchmark is implemented but not claimed here: the local fork is built
  with `is_official_build=false`, so its page-load and cold-start numbers are
  not comparable to official Chrome. Run it on the release machine or rebuild
  with official optimizations.
- Fuzzing: `fuzz/` contains an Atheris harness for the MCP policy parsers; the
  scheduled `Fuzzing` workflow runs it on GitHub-hosted Linux. See
  [`fuzz/README.md`](fuzz/README.md).

Current gate status: [`docs/quality-gates.md`](docs/quality-gates.md).
Release process: [`docs/release.md`](docs/release.md). OpenSSF submission
evidence: [`docs/openssf-best-practices.md`](docs/openssf-best-practices.md).

## Architecture

```mermaid
flowchart LR
  Agent[AI agent] -->|MCP over loopback + bearer token| MCP[Native MCP server]
  MCP --> Browser[Chromium fork]
  Browser --> Profile[Guarded Chrome profile copy]
  Browser --> Policy[Memory + freeze + discard policy]
  Browser --> Telemetry[Zero usage telemetry]
  MCP --> Tools[24 tools: tabs, DOM, capture, memory]
```

- `patches/` — the Chromium C++ patch set, including the native MCP server.
- `src/memory_browser/` — reference guards, crypto, memory policy, MCP policy,
  benchmark math, reporting, and release audit.
- `scripts/` — build, sign, test, smoke, freeze, telemetry, and benchmark
  runners.
- `tests/` — the TDD suite, synthetic fixtures, and the fixed 20-tab workload.

## Security

Read [`SECURITY.md`](SECURITY.md) before reporting a vulnerability. The MCP
server is loopback-only; audit entries contain tool, status, duration, and
client id, never arguments, page payloads, or secret values. The threat model
and fixed findings are in [`docs/security-review.md`](docs/security-review.md).

## Support

- Questions, bugs, and feature requests: GitHub Issues.
- Security reports: email cigan1@gmail.com, not a public issue.
- Maintainer roster and release access: [`MAINTAINERS.md`](MAINTAINERS.md).
- Contribution rules: [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

BSD 3-Clause. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). Chromium and
third-party components retain their own licenses. No Google, Chrome, or
Chromium trademark rights are granted.
