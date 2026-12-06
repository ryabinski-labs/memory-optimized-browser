# Security policy

## Reporting a vulnerability

Do not open a public issue for a security problem. Use GitHub's private
vulnerability reporting on this repository when it is enabled, or email
cigan1@gmail.com with:

- the affected version or commit,
- a description and, if possible, a proof of concept,
- the impact you believe it has.

You will receive an acknowledgement within 72 hours and a triage decision
within 7 days. Please give us a reasonable window to fix the issue before
disclosing it publicly.

## Supported versions

Only the latest tagged release is supported with security fixes. Pre-release
builds from `main` are development artifacts.

## Security posture (v1)

- The MCP server binds 127.0.0.1 only and requires a 256-bit per-install token.
- Secrets never leave the browser: MCP responses never include stored
  passwords or cookie values; audit logs hold no payloads.
- The fork reads Chrome's Safe Storage item read-only with consent and never
  writes to or overwrites it.
- Incident response, threat model, and review evidence: `docs/security-review.md`.
