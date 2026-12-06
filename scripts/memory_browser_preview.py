#!/usr/bin/env python3
"""MemoryBrowser developer preview launcher.

    python3 scripts/memory_browser_preview.py --demo        # synthetic profile, safe
    python3 scripts/memory_browser_preview.py --snapshot    # clone of your Chrome profile
    python3 scripts/memory_browser_preview.py --snapshot --self-test --headless

The preview launches stock Chromium on a snapshot, applies the product's
memory flags, starts the reference MCP server, and opens a local panel. The
original Chrome profile is never modified. This is not the compiled fork.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from memory_browser import guards, preview, profile  # noqa: E402


def refuse(message: str) -> int:
    print(f"refused: {message}")
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="MemoryBrowser developer preview")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="synthetic profile (safe)")
    mode.add_argument("--snapshot", action="store_true", help="snapshot of your Chrome profile (default)")
    mode.add_argument("--live", action="store_true", help="launch on the real user data dir (advanced)")
    parser.add_argument("--user-data", type=Path, default=preview.DEFAULT_USER_DATA)
    parser.add_argument("--binary", default=None,
                        help="Chromium binary (default: MEMORY_BROWSER_BINARY, else Google Chrome)")
    parser.add_argument("--headless", action="store_true", help="no browser window (testing)")
    parser.add_argument("--yes", action="store_true", help="skip the snapshot consent prompt")
    parser.add_argument("--no-secrets", action="store_true", help="do not request Keychain access")
    parser.add_argument("--quit-chrome", action="store_true", help="quit Google Chrome cleanly first")
    parser.add_argument("--self-test", action="store_true", help="run automated checks and exit")
    parser.add_argument("--keep", action="store_true", help="keep the temporary work dir")
    args = parser.parse_args()

    if args.self_test:
        args.headless = True
        if not args.demo and not args.snapshot:
            args.demo = True
    if not args.demo and not args.snapshot:
        args.snapshot = True

    binary = preview.resolve_binary(args.binary)
    if not Path(binary).exists():
        return refuse(f"browser binary not found: {binary}")

    work = Path(tempfile.mkdtemp(prefix="mb-preview-"))
    session = None
    try:
        if args.demo:
            user_data, reference_profile, key = preview.prepare_demo(work, binary)
            profile_dir = reference_profile
            backups = work / "backups"
            backup = profile.create_backup(profile_dir, backups, first_use=True)
            mock_keychain = True
            degraded = False
            source_label = "synthetic fixture profile"
            mode_name = "demo"
        else:
            source_path = Path(args.user_data)
            source_profile = source_path / "Default"
            if not source_profile.is_dir():
                return refuse(f"Chrome profile not found at {source_profile}")
            if preview.chrome_running():
                if args.quit_chrome:
                    print("Google Chrome is running; quitting it cleanly…")
                    if not preview.quit_chrome():
                        return refuse(guards.format_guard_message(guards.CHROME_DID_NOT_QUIT))
                else:
                    return refuse(
                        guards.format_guard_message(guards.REFUSE_CHROME)
                        + " (or pass --quit-chrome)"
                    )
            base = preview.binary_version(binary)
            version = preview.read_version(source_path)
            if base and version and guards.compare_versions(version, base) > 0:
                return refuse(
                    guards.format_guard_message(
                        guards.REFUSE_VERSION, profile_version=version, base_version=base
                    )
                )
            if not args.yes:
                if not sys.stdin.isatty():
                    return refuse("consent required: re-run with --yes")
                print(
                    "This preview will back up your Chrome profile, then launch a COPY\n"
                    f"({source_path}) in stock Chromium with the memory flags. Your original\n"
                    "profile is not modified. The local MCP server and panel run only on "
                    "127.0.0.1."
                )
                if input("Type CONSENT to continue: ").strip() != "CONSENT":
                    return refuse("consent not granted")
            backup = profile.create_backup(
                source_profile,
                preview.APP_SUPPORT / "backups",
                first_use=not profile.has_first_use_backup(preview.APP_SUPPORT / "backups"),
            )
            if not backup.ok:
                return refuse(
                    guards.format_guard_message(guards.REFUSE_BACKUP, reason=backup.reason)
                )
            print(f"backup: {backup.path} (mode 0700)")
            key = None
            degraded = True
            if not args.no_secrets:
                if args.yes or input(
                    "Read Chrome Safe Storage from the Keychain (read-only) to enable "
                    "cookie/password MCP tools? [y/N] "
                ).strip().lower() in {"y", "yes"}:
                    key_raw = preview.keychain_safe_storage()
                    if key_raw:
                        from memory_browser import crypto

                        key = crypto.derive_key(key_raw)
                        degraded = False
                    else:
                        print("Keychain access denied or unavailable; MCP secrets are degraded.")
            if args.live:
                user_data = source_path
                source_label = str(source_path)
                mode_name = "live"
                print("WARNING: live mode writes to the real Chrome profile.")
            else:
                print(f"cloning {source_path} → snapshot (original untouched)…")
                user_data = preview.snapshot_user_data(source_path, work)
                source_label = str(source_path)
                mode_name = "snapshot"
            profile_dir = user_data / "Default"
            backups = preview.APP_SUPPORT / "backups"
            mock_keychain = False

        if not backup.ok:
            return refuse(backup.reason or "backup failed")

        session = preview.PreviewSession(
            work,
            user_data,
            profile_dir,
            key,
            mode=mode_name,
            source=str(source_label),
            headless=args.headless,
            mock_keychain=mock_keychain,
            degraded=degraded,
            backups_dir=backups,
            binary=binary,
        ).start()

        print()
        print(f"MemoryBrowser Preview — {mode_name} (Chromium)")
        print(f"binary:   {session.binary} ({preview.binary_version(binary)})")
        print(f"profile:  {session.profile_dir}")
        print(f"version:  {session.engine.version or 'unknown'}")
        if session.engine.launch_state.banner:
            print(f"degraded: {session.engine.launch_state.banner}")
        print(f"backup:   {backup.path}")
        print(f"panel:    {session.panel.url()}")
        print(f"mcp:      {session.mcp_config_path()} (0600)")
        print(f"policy:   freeze {session.engine.thresholds['freeze_seconds']} s hidden; "
              "auto-discard off in the preview")
        print()

        if args.self_test:
            ok = preview.run_self_test(session)
            print("SELF-TEST PASS" if ok else "SELF-TEST FAIL")
            return 0 if ok else 1

        print("Chrome is opening the panel. Ctrl-C to stop the preview.")
        try:
            while not session._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        print("stopping preview…")
        return 0
    finally:
        if session is not None:
            session.close()
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"work dir kept: {work}")


if __name__ == "__main__":
    raise SystemExit(main())
