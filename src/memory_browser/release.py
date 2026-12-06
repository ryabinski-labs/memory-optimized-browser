"""Release gates: restore drill (§11) and open-source readiness audit (S9)."""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import profile as profile_mod

GOVERNANCE_FILES = ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SECURITY.md", "README.md")
REQUIRED_LICENSES = ("LICENSE", "NOTICE")
SECURITY_REVIEW = Path("docs") / "security-review.md"
WORKFLOWS = Path(".github") / "workflows"

_SHA = re.compile(r"^[0-9a-fA-F]{40}$")
_USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>[^\s#]+)")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{36}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
)


def _manifest(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def run_restore_drill(fixture_dir: Path) -> int:
    """backup -> mutate -> restore on a synthetic fixture; exit 0 on success.

    Paths stay confined to fixture_dir — never real user data.
    """
    fixture_dir = Path(fixture_dir)
    profile_dir = fixture_dir / "profile"
    backup_dir = fixture_dir / "backup"
    if not profile_dir.is_dir():
        return 1
    try:
        if not profile_dir.resolve().is_relative_to(fixture_dir.resolve()):
            return 1
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        shutil.copytree(profile_dir, backup_dir, symlinks=True)
        (profile_dir / "drill-mutation.txt").write_text("mutated", encoding="utf-8")
        bookmarks = profile_dir / "Bookmarks"
        if bookmarks.exists():
            bookmarks.write_text("mutated after backup", encoding="utf-8")
        result = profile_mod.restore_backup(profile_dir, backup_dir, "RESTORE")
        if not result.ok:
            return 1
        if _manifest(profile_dir) != _manifest(backup_dir):
            return 1
        return 0
    except OSError:
        return 1


@dataclass
class AuditResult:
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _check_license(repo_root: Path, blockers: list[str]) -> None:
    for name in REQUIRED_LICENSES:
        path = repo_root / name
        if not path.is_file():
            blockers.append(f"missing {name}")
    license_path = repo_root / "LICENSE"
    if license_path.is_file():
        text = license_path.read_text(encoding="utf-8", errors="replace")
        if "BSD 3-Clause" not in text and "Redistribution and use in source and binary forms" not in text:
            blockers.append("LICENSE is not BSD-3-Clause")


def _check_governance(repo_root: Path, blockers: list[str]) -> None:
    for name in GOVERNANCE_FILES:
        if not (repo_root / name).is_file():
            blockers.append(f"missing {name}")


def _check_workflows(repo_root: Path, blockers: list[str], notes: list[str]) -> None:
    workflows_dir = repo_root / WORKFLOWS
    files = sorted(workflows_dir.glob("*.y*ml")) if workflows_dir.is_dir() else []
    if not files:
        blockers.append("no CI workflow under .github/workflows")
        return
    for workflow in files:
        for line in workflow.read_text(encoding="utf-8").splitlines():
            match = _USES_RE.match(line)
            if not match:
                continue
            ref = match.group("ref").split("#", 1)[0].strip()
            if ref.startswith("./") or ref.startswith("docker://"):
                continue
            if "@" not in ref or not _SHA.match(ref.rsplit("@", 1)[1]):
                blockers.append(f"{workflow.name}: action not SHA-pinned: {ref}")
    if not any("uses:" in path.read_text(encoding="utf-8") for path in files):
        notes.append("CI uses only run steps (no third-party actions to pin)")


def _check_secrets(repo_root: Path, blockers: list[str]) -> None:
    skip = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".tdd", "dist"}
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file() or any(part in skip for part in path.parts):
            continue
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".dmg", ".zip", ".gz"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern in _SECRET_PATTERNS:
            if pattern.search(text):
                blockers.append(f"possible secret in {path.relative_to(repo_root)}")
                break


def _check_security_review(repo_root: Path, blockers: list[str]) -> None:
    path = repo_root / SECURITY_REVIEW
    if not path.is_file():
        blockers.append(f"missing {SECURITY_REVIEW}")
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    if "Status: no open blockers" not in text:
        blockers.append("security review has open blockers")


def readiness_audit(repo_root: Path) -> AuditResult:
    """license/NOTICE, governance files, SHA-pinned workflows, secret scanning,
    security review findings — zero blockers required before the public tag."""
    repo_root = Path(repo_root)
    result = AuditResult()
    if not repo_root.is_dir():
        result.blockers.append("repository root not found")
        return result
    _check_license(repo_root, result.blockers)
    _check_governance(repo_root, result.blockers)
    _check_workflows(repo_root, result.blockers, result.notes)
    _check_secrets(repo_root, result.blockers)
    _check_security_review(repo_root, result.blockers)
    return result
