# Contributing

Thanks for helping build MemoryBrowser.

## Ground rules

- All changes ship via pull request; never push to `main`.
- Every behavior change starts from the TDD artifact in
  `tdd/memory-optimized-browser.tdd.yaml`. Add or update the scenario first,
  make the test fail for the right reason, then implement.
- Never weaken an assertion to make a test pass. If a scenario is wrong,
  change the PRD and regenerate the artifact.
- Tests must never touch a real Chrome profile, the user's Keychain, or a
  personal browser session. Use the synthetic fixtures in `tests/fixtures`
  and `tests/tdd/helpers.py`.

## Development

```bash
python3 scripts/run_tests.py        # expected-failure markers active
TDD_RED_CHECK=1 python3 scripts/run_tests.py   # red/green checks, markers off
```

The browser-backed scenarios drive a headless Chromium binary. Set
`MEMORY_BROWSER_BINARY` to the fork build; otherwise the installed Google
Chrome is used on a throwaway profile with `--use-mock-keychain`. Run tests
through `scripts/run_tests.py`, not bare pytest: it kills the whole test tree
at a 3 GB memory ceiling (and strands no Chromium processes). Test browsers
are capped at 1.5 GB RSS, 2 renderers, and a 256 MB V8 heap.

## Quality gates

- `tdd_artifact.py lint-tests` — no errors or warnings.
- `tdd_artifact.py verify-red` — recorded before implementation.
- Mutation testing on unit, integration, and contract modules at green.
- No secrets in the tree; the readiness audit in `src/memory_browser/release.py`
  scans for credential patterns.

## Code of conduct

Participation is covered by `CODE_OF_CONDUCT.md`.
