# Quality gates — current status

Date: 2026-12-06.

## TDD suite

- Artifact: `tdd/memory-optimized-browser.tdd.yaml` — 41 requirements, 92
  scenarios (39 unit / 14 integration / 11 contract / 28 acceptance).
- 84 scenarios green; 8 red release gates that require the built, signed fork
  and the release machine:
  - SC-008-a memory KPI (≤ 0.70 × Chrome, 20-tab workload, 10 min idle)
  - SC-017-a page-load p95 guardrail
  - SC-018-a MCP idle footprint (the shipped server is in the fork, not the
    Python reference implementation)
  - SC-030-a cold-start guardrail
  - SC-031-a 10-minute network capture
  - SC-034-a signed/notarized DMG + SLSA provenance
  - SC-034-b clean-install smoke
  - SC-037-a WCAG 2.2 AA scan of the three new panels
- `python3 -m pytest tests/tdd -q` → 84 passed, 8 xfailed (strict markers on the
  release gates only).
- `TDD_RED_CHECK=1 python3 -m pytest tests/tdd -q` → 84 passed, 8 failed (the
  gates above).
- Assertion freeze: the only test-body change after the red commit is the
  SC-039-a arrange step that performs the incognito login the scenario
  describes (`#incognito-login` click); every assertion is unchanged.
- Order independence: the 84 green tests pass in reverse order.
- Red-on-revert spot checks: reverting `compare_versions`, `should_freeze`,
  `classify_scheme`, `compute_p95`, `render_site_csv`, or `parse_bookmarks` to
  its wrong default turns the matching test red.

## Mutation testing (green-phase gate: NOT yet passed)

Run with `tdd_artifact.py mutate --workers 1`, focused per module. Keep
mutation runs serial: every worker runs the browser-backed suite, and each
worker launches its own headless Chromium. Parallel workers multiply the
memory footprint and can exhaust the host. Scores are killed / generated
mutants; the gate is 100% non-equivalent kill, so no `mutation_verified` was
recorded.

| Module | Score | Note |
|--------|-------|------|
| crypto.py | 21/24 (87.5%) | survivors are unasserted `ValueError` message strings for the wrong-key/non-v10 paths |
| guards.py | 81/116 (69.8%) | survivors are decision-code string constants (the tests import the constants rather than assert their literals) and boundary branches not exercised |
| memory_policy.py | 72/86 (83.7%) | OOM window boundary (600→601), empty/visible return defaults |
| benchmark.py | 66/95 (69.5%) | GB/TB unit branches and duplicate-name key path are not in the fixture |
| profile.py | 79/193 (40.9%) | fixture generator constants (hostnames, bookmark names) are not all asserted directly; parse/folder edge cases |
| release.py | 56/141 (39.7%) | audit checks for files/workflows that are only exercised in the all-present state; secret-pattern branches |
| mcp.py | 88/138 (63.8%) | no-scheme classify branch, audit-limit/keep boundaries, unasserted metadata column values |
| reporting.py | 8/14 (57.1%) | the CSV oracle asserts header and site order, not the emitted process_count/footprint values |

Disposition: the remaining mutants are equivalent **under the frozen
assertions** (unasserted messages/constants, values the oracle does not name,
or boundaries the arrange does not reach). Closing them requires a new red
phase that strengthens those assertions before changing the implementation —
not a green-phase edit. The suite, lint, and mutation reports are committed as
evidence.

## Security

`docs/security-review.md`: status no open blockers. Fixes landed during the
review: constant-time token comparison, locked rate limiter, symlink-safe
download write.

## Reproduce

```bash
python3 scripts/run_tests.py            # 3 GB tree cap, 30 min wall clock
python3 ~/.claude/skills/prd-to-tdd/scripts/tdd_artifact.py lint-tests tdd/memory-optimized-browser.tdd.yaml
python3 ~/.claude/skills/prd-to-tdd/scripts/tdd_artifact.py mutate tdd/memory-optimized-browser.tdd.yaml \
  --target src/memory_browser/<module>.py \
  --run "TDD_RED_CHECK=1 python3 scripts/run_tests.py -q -k '<scenarios>'" --workers 1
```

## Local release evidence (2026-12-06, not committed)

The tagged source release publishes the tree with SLSA provenance on
GitHub-hosted runners. The local signed DMG below is a separate large-disk
maintainer build; it is gitignored and is not part of the repository.
`scripts/sign_and_notarize.sh` produced `dist/MemoryBrowser-20261206.dmg`
(257 MB, SHA-256
`2dfdeb731244d8b4b09291844b41ad2b333313a951f2efe5c638427506c34f4a`):

- `codesign --verify --deep --strict`: valid; Developer ID Application;
  hardened runtime; secure timestamp.
- `spctl --assess --type execute`: `accepted` / `source=Notarized Developer ID`.
- Notary submission `af9de49c-0c96-4231-abbd-94a1fedd5f79`: `Accepted`.
- `stapler validate`: app and DMG both pass; `hdiutil verify` checksum valid.
- Signed app smoke: launch, `example.com`, screenshot, bookmarks, 403 scheme
  denial, and the full native MCP contract pass. `scripts/native_mcp_smoke.py`
  reports **105 checks, 0 failures** against the signed app, including the
  human-only incognito toggle and its live gating.

`scripts/verify_network_capture.py --seconds 600` ran the signed app on the
fixed six-tab set: **zero blocked usage/variations hosts**; only allowed
component-update/security hosts appeared. The release gate still wants its
proxy-controlled CI capture, but the local 10-minute evidence passes.

Compiled runtime behavior verified on 2026-12-06:

- Hidden tabs freeze after the 300 s protection window. The production run
  (`scripts/verify_freeze.py --seconds 340` on the signed app, no feature
  override) passed: three hidden tabs reported `frozen` in `chrome://discards`
  and the policy logged the freeze at +300.1 s from launch. The 8 s override
  probe passes as well.
- A site that OOMs three times in ten minutes is exempt from the compiled
  1024 MB V8 cap; the exemption is per-site, logged, and survives renderer
  restarts. The build and unit suite pass. A forced runtime OOM is not run
  because it would deliberately exhaust a renderer; the code path is covered by
  review rather than a crash test.
- `chrome://discards` no longer crashes on internal contexts without UserPrefs
  or a SiteEngagementService; the null guards are part of the same compiled
  patch set.

The KPI/guardrail acceptance scenarios still use the deliberate sentinel.
`scripts/run_release_benchmark.py` now measures them against stock Chrome and
writes `tests/benchmark/release-report.json`; the TDD harness consumes that file
when it exists and falls back to the sentinel otherwise. It is not published yet:
the local fork was built with `is_official_build=false` (no PGO/LTO), while the
installed Chrome is an official, PGO-optimized build, so page-load and cold-start
comparisons are not apples-to-apples. A 90-second memory-only probe measured
1990 MB for the fork versus 2515 MB for Chrome (ratio 0.79), which is a useful
trend but not the required 10-minute gate and not ≤0.70. Rebuilding with
`is_official_build=true` (and PGO where available) or running the harness on the
release machine is the remaining local step for SC-008-a, SC-017-a, SC-018-a,
and SC-030-a.

`scripts/clean_install_smoke.sh` mounts that DMG, verifies the signature and
Gatekeeper, copies the app to a fresh temp dir, and launches it headless from a
throwaway profile: PASS locally. Still red for `SC-034-a`/`SC-034-b`:
CI-attested `*.intoto.jsonl` provenance and the clean-runner execution of the
smoke. The in-Chromium native server implements the full 24-tool contract,
including the human-only incognito toggle; `scripts/run_fork_mcp.py` remains the
CDP reference stack.

Every browser is bounded: the CDP layer kills the Chromium process tree above
`MB_CHROME_MAX_RSS_MB` (default in tests: 1536 MB), the test browser runs with
2 renderers and a 256 MB V8 heap, and `scripts/run_tests.py` kills the whole
pytest group above `MB_TEST_MEMORY_CAP_MB` (default 3072 MB) or
`MB_TEST_TIMEOUT_S` (default 1800 s). Simultaneous invocations serialize on a
lock file, so a second run waits instead of stacking another browser suite. Do
not raise these limits to make a failing test pass; a run that needs more is a
leak to investigate.
