# Running the regression tests

Run these checks on a separate development machine. This repository contains 454 tests in 22 modules and a separate 26-check Home Assistant startup test. No real account or camera is needed. Only the component folder belongs in Home Assistant.

The [workflow](../.github/workflows/tests.yml) runs on branch pushes, pull requests and manual dispatch. It requests read-only repository permissions and uses no Blink credentials. All five Core versions use the bundled BlinkPy version, 0.25.9. Core 2026.12.4 also runs the regression suite with BlinkPy 0.26.0 and 0.27.0. See the [test report](../TEST_RESULTS.md) for the local results and limitations.

## Regression suite

Use a fresh virtual environment for each combination. The commands below target Ubuntu 24.04 x86-64 with CPython 3.14.11. Run them from the repository root.

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends libturbojpeg ffmpeg
python3.14 -m venv .venv
source .venv/bin/activate
export HA_CORE_VERSION=2026.12.4
export BLINKPY_VERSION=0.25.9
python -m pip install -r "tests/requirements/$HA_CORE_VERSION.txt" "blinkpy==$BLINKPY_VERSION"
python -m pip check
python -B tests/run_ci.py
```

The runner checks both versions and fails for errors, skips or fewer than 454 tests. The default `requirements-test.txt` selects Core 2026.12.4. The files under `tests/requirements` provide the matching pins for each tested release. The November fixtures use Core's exact [PyAV 19.0.0 pin](https://pypi.org/project/av/19.0.0/) in isolated test environments. Its maintainers withdrew that version over an audio decoding issue. Do not use these environments for media playback.

## Startup and reload

Home Assistant checks for the FFmpeg executable during startup, even with all cameras idle. The installation command above provides it. With BlinkPy 0.25.9, install Core's matching frontend and supporting dependencies, then launch the disposable setup check in a separate process.

```bash
python -B tests/setup_probe.py --requirements > .venv/boot-requirements.txt
python -m pip install -r .venv/boot-requirements.txt
python -m pip check
python -B tests/setup_probe.py
```

This script creates a temporary configuration and restricts the test process to loopback. It runs the official Blink integration with a simulated account, substitutes unused optional voice processors when missing and verifies the custom integration's configuration flow, dashboard and reload. It also changes the display order, pins favourites, checks the system controls and preferred pair, reloads the integration and clears the layout. It does not open a video stream or connect to your Home Assistant.
