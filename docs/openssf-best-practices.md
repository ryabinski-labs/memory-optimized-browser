# OpenSSF Best Practices submission

The project is ready for the OpenSSF Best Practices **passing** badge. The badge
is registered on <https://www.bestpractices.dev/> with a GitHub login; this file
is the prepared evidence for that form so the submission is fast and factual.

## Registration

1. Sign in to bestpractices.dev with GitHub.
2. Add project `https://github.com/ryabinski-labs/memory-optimized-browser`.
3. Use the answers below; attach the linked files as evidence where the form
   allows a URL.
4. Add the resulting badge to the README once the project is approved.

## Prepared answers

| Criterion | Status | Evidence |
| --- | --- | --- |
| FLOSS license | Met | `LICENSE` is BSD-3-Clause; `pyproject.toml` declares `BSD-3-Clause`. |
| Public source | Met | Public GitHub repository. |
| Documentation | Met | `README.md` has purpose, audience, quickstart, build, tests, support, and security. |
| Contribution process | Met | `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue and PR templates. |
| Security policy | Met | `SECURITY.md` with private reporting and a 72-hour acknowledgement target. |
| Vulnerability reports | Met | GitHub private vulnerability reporting and cigan1@gmail.com. |
| Automated tests | Met | `uv run python scripts/run_tests.py` — 84 passing scenarios, 8 expected-red release gates. |
| CI | Met | GitHub Actions: `ci.yml`, `codeql.yml`, `oss-compliance.yml`, `fuzz.yml`, `scorecard.yml`. |
| Static analysis | Met | CodeQL for Python and Actions; zizmor for workflows. |
| Dependency updates | Met | Dependabot for GitHub Actions and pip, with major action bumps held for review. |
| Signed releases | Partial | Source releases get SLSA provenance on GitHub-hosted runners. The signed DMG is a large-disk maintainer build; see `docs/release.md`. |
| Fuzzing | Met | Atheris harness in `fuzz/` with a scheduled GitHub Actions job. |
| Governance | Met | `MAINTAINERS.md` and `CODEOWNERS`; maintainer-only merge after CI. |
| Roadmap / release notes | Met | `CHANGELOG.md`; release workflow. |
| English documentation | Met | All public docs are English. |

## Known limitations to state honestly

- The browser binary is a Chromium build and needs roughly 100 GB of disk; the
  GitHub-hosted macOS runner has 14 GB, so binary releases are not automated on
  hosted runners.
- The release gates for the memory KPI, page-load, cold-start, and WCAG scan are
  documented as red in `docs/quality-gates.md`; they are not claimed as passing.
- The project is maintained by one person. There is no commercial support
  contract or guaranteed response time beyond the security acknowledgement.
