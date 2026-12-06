# Release process

MemoryBrowser has two release paths: a source release that runs on GitHub-hosted
runners, and an optional signed binary build that needs a Mac with a large disk.

## Source release (GitHub-hosted)

Push a `v*` tag. `.github/workflows/release.yml` runs on GitHub-hosted runners
and:

1. creates `memory-optimized-browser-<tag>.tar.gz` from the tagged tree,
2. writes `SHA256SUMS`,
3. creates a draft GitHub release and attaches both files,
4. asks the SLSA generic generator for `*.intoto.jsonl` provenance and attaches
   it to the release,
5. runs the clean-clone source smoke (`uv sync --frozen` and
   `scripts/local_smoke.py`) on a hosted macOS runner.

No self-hosted runner or Apple secret is needed for this path.

## Shared-profile DMG (large-disk maintainer build)

`scripts/package_shared_dmg.sh` builds, signs, notarizes, and staples a DMG
containing both `MemoryBrowser.app` and `MemoryBrowser Shared.app`. The Shared
launcher copies Chrome's profile, backs it up, restores the last session, and
offers a refresh on later launches. It strips live cookies and storage so it
cannot invalidate the running Chrome session; sign in once in MemoryBrowser.
It uses the same Developer ID and notary key as the browser build.

## Signed binary (large-disk maintainer build)

The compiled browser is a Chromium checkout and build. Chromium needs roughly
100 GB of free disk and at least 16 GB of RAM. GitHub-hosted macOS runners have
a 14 GB SSD, so they cannot hold the build. The signed DMG therefore remains a
maintainer build on a Mac (or a runner with a large attached disk):

```bash
export MEMORY_BROWSER_CHROMIUM_DIR="$HOME/chromium-memorybrowser"
scripts/build_chromium.sh
APPLE_KEY_ID=... ASC_ISSUER_ID=... \
MB_SIGN_IDENTITY="Developer ID Application: ..." \
scripts/sign_and_notarize.sh
```

`dist/` is gitignored; upload the resulting DMG and its checksum manually, or
add a separate large-disk workflow once that infrastructure exists.

The optional binary release needs these repository secrets if it is automated
later:

- `APPLE_KEY_ID`
- `APPLE_API_KEY_P8` (base64-encoded `.p8`)
- `ASC_ISSUER_ID`
- `APPLE_CERT_P12` and `APPLE_CERT_PASSWORD` if signing on a fresh runner

The signing identity is not stored in the repository.

## Release checklist

- [ ] `uv run python scripts/run_tests.py` passes (84 passed, 8 expected-red
      release gates).
- [ ] `uv run python scripts/native_mcp_smoke.py` passes against the signed
      binary.
- [ ] `uv run python scripts/verify_network_capture.py --seconds 600` passes.
- [ ] `uv run python scripts/verify_freeze.py --seconds 340` passes.
- [ ] `scripts/clean_install_smoke.sh dist/MemoryBrowser-*.dmg` passes.
- [ ] Tag the commit and publish the draft source release after checking the
      attached archive and provenance.
