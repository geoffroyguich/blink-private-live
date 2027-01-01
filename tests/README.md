# Dashboard regression tests

These 69 offline tests cover dashboard layout, custom camera groups, snapshot requests and individual live retries. They use simulated camera data. Run them from the repository root in a separate Python environment with Home Assistant Core 2026.12.4 and BlinkPy 0.25.9 installed.

```sh
python -B -m unittest discover -s tests
```

Install only the integration folder on Home Assistant. See the [test report](../TEST_RESULTS.md) for the scope of the larger lab suite.
