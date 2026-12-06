# Maintainers

This file is the human-readable source of truth for project maintainers. Mirror
these entries to GitHub repository permissions through the
`ryabinski-labs/maintainers` team or explicit collaborator access.

Maintainers can merge pull requests to the default branch after required
CI/status checks pass. A blanket approving review is not required by default,
and non-maintainers must not be able to merge even if checks pass.

| Maintainer | GitHub | Contact | Areas |
| --- | --- | --- | --- |
| Project lead | [@cigan1](https://github.com/cigan1) | cigan1@gmail.com | Chromium patches, native MCP, release signing, security |

## Release access

- Only the project lead can create `v*` tags and approve the protected
  `release` environment.
- Apple notarization credentials live in the `release` environment, never in
  the repository.
- Security reports go to cigan1@gmail.com as described in `SECURITY.md`.
