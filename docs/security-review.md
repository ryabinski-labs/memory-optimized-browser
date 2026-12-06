# Security review — repo-level tooling and reference MCP server

Scope: this repository at the green-phase commit — the Python guard/backup/
benchmark/MCP policy modules, the reference MCP server and client, the test
adapters, and the Chromium patch set. The signed binary is built and verified
by the protected release workflow; the release gate re-checks the signature,
notarization, and clean install.

Method: manual code review against the PRD threat model (§7, §9, §12), plus
the TDD suite's security scenarios (401/403/429/504 matrix, secret sweep,
scheme denial, incognito denial, zero Keychain writes, zero profile writes on
refusal, restore confirmation, log rotation).

## Findings

| # | Severity | Finding | Disposition |
|---|----------|---------|-------------|
| 1 | Low | MCP bearer token compared with `!=` (timing side channel) | Fixed: `hmac.compare_digest` |
| 2 | Low | Rate limiter counters were not locked under the threaded HTTP server | Fixed: `threading.Lock` around the window |
| 3 | Low | Download write could follow a symlink placed between validation and write | Fixed: write to a temp file in the download dir and `os.replace` onto the destination |
| 4 | Informational | `evaluate_script` can read a filled password from the page DOM | Accepted in the PRD as R-001; store-level exfiltration (DL-006) is blocked — responses/audit never carry stored values |
| 5 | Informational | Keychain decrypt failures on future macOS versions | Accepted as R-003; launches degrade with the A-011 banner |

## Verified properties

- MCP binds `127.0.0.1` only; the non-loopback interface refuses the port.
- Missing/invalid token → 401 with no tool data; auth failures counted/audited.
- Every response is scanned for the fixture secrets in plain, nested JSON, and
  base64 shapes; `cookies_metadata` returns only the seven metadata fields.
- `navigate`, `evaluate_script`, `tabs_open`, and `download` accept http/https
  only; `chrome://`, `devtools://`, `file://`, `about:`, `data:`, and
  `javascript:` return 403 and are audited.
- Incognito is hidden from `tabs_list` by default; targeting returns 403 and is
  audited. The human-only toggle is not exposed as an MCP tool (attempt → 404).
- Downloads reject traversal and symlink escapes and cap at 500 MB.
- Audit entries are redacted (tool, status, duration_ms, client_id only) and
  rotate at 10 MB keeping 3 files.
- Launch guards refuse with zero profile writes; backups are mode 0700; restore
  requires the exact typed confirmation `RESTORE` and names the loss window.
- The fork reads the Safe Storage value only through a read-only client; the
  Keychain item hash is unchanged across launch, autofill, and browsing.
- Tests use synthetic profiles and `--use-mock-keychain`; no real user profile,
  Keychain item, or browser session is involved.

## Residual risks

- The reference download tool intentionally fetches public http(s) URLs supplied
  by the agent. Loopback, private, link-local, multicast, reserved, and
  unspecified IP literals are rejected; filenames are restricted to a plain
  basename and resolved under the configured download directory. The native
  in-browser MCP server applies the same scheme and secret rules. CodeQL's
  generic SSRF/path-injection queries are dismissed for these two call sites
  with that rationale.

- The fork's sandbox and update-channel configuration are inherited from
  Chromium and reviewed at the patch level; a full browser-engine audit is out
  of scope for this repository.
- `evaluate_script` DOM-level secret reads (R-001) are an accepted product risk.

Status: no open blockers.
