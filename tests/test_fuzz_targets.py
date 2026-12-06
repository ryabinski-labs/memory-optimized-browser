"""Smoke the Atheris target without requiring the Linux-only fuzzer wheel."""

from fuzz.mcp_policy_target import fuzz_one_input


def test_fuzz_target_accepts_seed_inputs() -> None:
    seeds = [
        b"",
        b"https://example.com/",
        b"chrome://settings/passwords",
        b"file:///etc/passwd",
        b"../../escape.txt",
        b"http://127.0.0.1/",
        b"http://169.254.169.254/latest/meta-data",
        b"password=fixture-secret",
        b"140.0.8204.0",
        b"RESTORE",
        b"Name [1]: 64-bit Footprint: 10 MB\n    phys_footprint: 10 MB\n",
    ]
    for seed in seeds:
        fuzz_one_input(seed)


def test_compare_versions_ignores_non_ascii_digits() -> None:
    from memory_browser import guards

    # U+00B9 is str.isdigit() true but int("¹") raises; Chrome versions are
    # ASCII, so it must be treated as a non-digit component.
    assert guards.compare_versions("140.¹", "140.0") == 0
    assert guards.compare_versions("140.0", "140.¹") == 0
