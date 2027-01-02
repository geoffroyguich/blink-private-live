# Running the regression tests

The 406 tests in 20 modules cover dashboard generation, status and monitoring templates, security controls, camera groups, retries, snapshots, status data, live streaming, server identity and WebRTC signaling. They use simulated data and local test servers. No Home Assistant configuration, Blink account or camera is required.

The [GitHub Actions workflow](../.github/workflows/tests.yml) tests each branch push and pull request. Maintainers can also start it manually. Three independent jobs pair Home Assistant Core 2026.12.4 with BlinkPy 0.25.9, 0.26.0 and 0.27.0. The workflow has read-only repository access and uses no Blink secrets.

## Run locally

Use a development machine separate from your Home Assistant installation. The following commands target Ubuntu 24.04 x86-64 with CPython 3.14.11 installed. Run them from the repository root.

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends libturbojpeg
python3.14 -m venv .venv
source .venv/bin/activate
export BLINKPY_VERSION=0.25.9
python -m pip install -r requirements-test.txt "blinkpy==$BLINKPY_VERSION"
python -m pip check
python -B tests/run_ci.py
```

For a different matrix entry, use a fresh environment and set BLINKPY_VERSION to the version you want to test. The runner checks both versions and rejects failures, skipped tests and runs with fewer than 406 tests. The browser and upgrade checks described in the [test report](../TEST_RESULTS.md) are separate lab exercises.

Only the integration folder belongs in Home Assistant. Never install the test dependency list into your Home Assistant environment.
