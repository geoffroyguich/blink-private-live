"""Run the complete offline suite and fail on silent skips or missing modules."""

import os
import sys
import unittest
from importlib.metadata import version


def main():
    core, client = version("homeassistant"), version("blinkpy")
    print(sys.version, "Core", core, "BlinkPy", client, flush=True)
    if core != os.environ.get("HA_CORE_VERSION", "2026.12.4") or client != os.environ.get("BLINKPY_VERSION", "0.25.9"):
        raise SystemExit("Unexpected test dependency version")
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped or result.testsRun < 454:
        raise SystemExit("Failing, skipped or missing regression tests")


if __name__ == "__main__":
    main()
