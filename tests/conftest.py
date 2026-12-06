"""Resource ceilings for the whole test session.

The TDD suite launches a real headless Chromium. Left unbounded, a hung test
or several mutation workers can pile up renderers and exhaust the machine, so
every browser gets a hard RSS ceiling (CDP watchdog kills its process tree)
and the test instance runs with a small renderer/JS-heap cap. Override any of
these with the matching environment variable; set MB_CHROME_MAX_RSS_MB=0 to
disable the per-browser ceiling.
"""

import os

os.environ.setdefault("MB_CHROME_MAX_RSS_MB", "1536")
os.environ.setdefault("MB_TEST_RENDERER_LIMIT", "2")
os.environ.setdefault("MB_TEST_V8_CAP_MB", "256")
