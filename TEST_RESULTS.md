# Blink Private Live 0.1.22 · Validation and test notes

2 January 2027

## Stable release checks

Version 0.1.22 keeps the v0.1.21 camera and dashboard code. Only the integration manifest changed inside the component. It now lists the camera category, cloud connectivity and the new version in Home Assistant’s preferred field order. See the [regression and startup runs](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) and [HACS and Hassfest checks](https://github.com/geoffroyguich/blink-private-live/actions/workflows/marketplace.yml) on the release commit. Verify the manual ZIP with its own SHA256SUMS.txt.

## v0.1.21 baseline

The following results describe the beta that supplied the integration code for v0.1.22.

The local lab used CPython 3.14.11 on Linux x86-64. The integration was tested with simulated Blink replies and local test servers. No real Blink credentials, footage or physical cameras were used.

| Home Assistant Core | BlinkPy | Regression tests passed | Setup and reload checks passed |
| --- | --- | ---: | ---: |
| 2026.11.0 | 0.25.9 | 430 | 19 |
| 2026.11.3 | 0.25.9 | 430 | 19 |
| 2026.12.0 | 0.25.9 | 430 | 19 |
| 2026.12.2 | 0.25.9 | 430 | 19 |
| 2026.12.4 | 0.25.9 | 430 | 19 |
| 2026.12.4 | 0.26.0 | 430 | Separate library test only |
| 2026.12.4 | 0.27.0 | 430 | Separate library test only |

These are local results with no skipped tests. The [workflow](.github/workflows/tests.yml) tests the same seven combinations. See [GitHub Actions](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) for run results and [the test instructions](tests/README.md) to reproduce the checks.

## Compatibility

The oldest version tested was Core 2026.11.0, now the declared HACS minimum. The tested November releases pin PyAV 19.0.0. Its maintainers [withdrew that version](https://pypi.org/project/av/19.0.0/) due to a problem decoding audio with custom channel layouts. Prefer a patched December release in this range. The December releases tested here pin 19.0.2. This integration does not install or override these libraries.

Each startup check used a temporary configuration, the matching frontend package, the official Blink integration and five synthetic camera records. The probe restricts networking to loopback and substitutes the Blink account and unavailable optional voice processors. It checked idle entities, sidebar registration, model labels, empty initial protocol evidence, all four tabs, an ordered preferred group and preservation of settings, IDs and an existing dashboard through reload.

## Snapshots

- Compared 420 dashboard configurations against v0.1.20 across 0–13 cameras, simultaneous limits 1–10 and three group arrangements. Status, Security, Live View and all group subviews matched exactly. The Snapshots buttons, grid column counts and tap actions also matched.
- Ran the Home Assistant frontend in Chromium with five simulated cameras on Core 2026.12.4. All 11 checks passed. The lab used 320, 393, 768 and 1440 pixel viewports in light and dark modes. The captions fit the available widths.
- Simulated an image arriving before its timestamp. The correct tile showed **Image changed** and **Time pending** at **3 h 11 min ago**. When the timestamp arrived, the age became **1 min ago**, the label became **New photo** and the count reached **2 new photos**. Clearing the temporary results left the ages visible.
- Checked queued, waiting, skipped, unconfirmed, failed and missing-time cases at the narrowest width. The dashboard issued no new photo, live or security commands during these checks.
- The only component files changed since v0.1.20 are the dashboard generator and the manifest. Camera communication, refresh timing and account handling are unchanged.

## Limits

The lab used synthetic images. The browser checks covered the dashboard layout and labels. This build has no new live playback, physical camera, Blink cloud, Raspberry Pi or native mobile app test. Photo age uses the timestamp supplied by Blink. It may lag behind a changed image.
