# Blink Private Live 0.1.23 · Validation and test notes

2 January 2027

## Scope

This local test build changes the dashboard generator and the manifest version. The other 26 integration files match the published v0.1.22 ZIP byte for byte. The streaming engine, security actions, account handling, refresh queue and camera entities are unchanged. The package also contains regression tests, updated previews and a six-page French guide.

## Regression tests

The local lab used CPython 3.14.11 on Linux x86-64. The integration was tested with simulated Blink replies and local test servers. No real Blink credentials, footage or physical cameras were used.

| Home Assistant Core | BlinkPy | Regression tests passed | Setup and reload checks passed |
| --- | --- | ---: | ---: |
| 2026.11.0 | 0.25.9 | 437 | 19 |
| 2026.11.3 | 0.25.9 | 437 | 19 |
| 2026.12.0 | 0.25.9 | 437 | 19 |
| 2026.12.2 | 0.25.9 | 437 | 19 |
| 2026.12.4 | 0.25.9 | 437 | 19 |
| 2026.12.4 | 0.26.0 | 437 | Separate library test only |
| 2026.12.4 | 0.27.0 | 437 | Separate library test only |

These are local results with no skipped tests. The [workflow](.github/workflows/tests.yml) tests the same seven combinations. See [GitHub Actions](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) for run results and [the test instructions](tests/README.md) to reproduce the checks.

## Compatibility

The oldest version tested was Core 2026.11.0, now the declared HACS minimum. The tested November releases pin PyAV 19.0.0. Its maintainers [withdrew that version](https://pypi.org/project/av/19.0.0/) due to a problem decoding audio with custom channel layouts. Prefer a patched December release in this range. The December releases tested here pin 19.0.2. This integration does not install or override these libraries.

Each startup check used a temporary configuration, the matching frontend package, the official Blink integration and five synthetic camera records. The probe restricts networking to loopback and substitutes the Blink account and unavailable optional voice processors. It checked idle entities, sidebar registration, model labels, empty initial protocol evidence, all four tabs, an ordered preferred group and preservation of settings, IDs and an existing dashboard through reload.

## Dashboard checks

- Compared 420 dashboard configurations with v0.1.22 across 0–13 cameras, limits 1–10 and three group arrangements. The Security tab, all group player and lock screens, Live View tap actions, refresh buttons and individual Status cards matched. Each new photo subview has one cached still and a route back to Snapshots.
- Ran two sets of 12 checks in Chromium against Home Assistant Core 2026.12.4 with six simulated cameras. Both passed. Opening a photo, navigating back, resizing and switching tabs produced no camera wakes, live use, refresh commands or changes to security settings.
- Checked the photo panel at desktop and mobile sizes. It uses the full dashboard width and keeps the Home Assistant header. On a short landscape phone, scroll vertically to see the whole image. Use the header arrow or the button below the image to return.
- Simulated an offline camera becoming unavailable while retaining an old offline attribute. The red label disappeared and the overview counted an unknown connection. After recovery, the overview showed six online and four monitoring. Restoring the offline report restored the red warning.
- Verified manual Marketplace instructions and the French guide’s navigation targets. The preview images come from simulated devices.

## Limits

These tests cover the dashboard and simulated backend. They do not establish physical camera performance, live playback, a new Marketplace installation, the native phone app or Blink cloud behavior for this build. The overview uses cached reports. Its monitoring count describes settings and connectivity, which cannot guarantee notification or recording delivery.
