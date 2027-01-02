# Blink Private Live 0.1.24 · Local validation

3 January 2027

## Scope

This test build adds camera ordering and favourites to Blink Multiview. Five of the 28 files from the v0.1.23 release changed. They are the options flow, dashboard generator, manifest and two English text files. The new `layout.py` holds the layout rules. All 23 other integration files match the stable release byte for byte, including the streaming engine, camera entities, refresh queue, group resolution, security services and TLS checks.

## Regression tests

The local lab used CPython 3.14.11 on Linux x86-64. The integration was tested with simulated Blink replies and local test servers. No real Blink credentials, footage or physical cameras were used.

| Home Assistant Core | BlinkPy | Regression tests passed | Setup and reload checks passed |
| --- | --- | ---: | ---: |
| 2026.11.0 | 0.25.9 | 454 | 26 |
| 2026.11.3 | 0.25.9 | 454 | 26 |
| 2026.12.0 | 0.25.9 | 454 | 26 |
| 2026.12.2 | 0.25.9 | 454 | 26 |
| 2026.12.4 | 0.25.9 | 454 | 26 |
| 2026.12.4 | 0.26.0 | 454 | Separate library test only |
| 2026.12.4 | 0.27.0 | 454 | Separate library test only |

All 454 tests passed without skips in each local environment, including 17 new layout tests. The private ZIP has not been published or run on GitHub Actions. The [workflow](.github/workflows/tests.yml) tests the same seven combinations. See [GitHub Actions](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) for run results and [the test instructions](tests/README.md) to reproduce the checks.

## Compatibility

The oldest version tested was Core 2026.11.0, now the declared HACS minimum. The tested November releases pin PyAV 19.0.0. Its maintainers [withdrew that version](https://pypi.org/project/av/19.0.0/) due to a problem decoding audio with custom channel layouts. Prefer a patched December release in this range. The December releases tested here pin 19.0.2. This integration does not install or override these libraries.

Each startup check used a temporary configuration, the matching frontend package, the official Blink integration and five synthetic camera records. The probe restricts networking to loopback and substitutes the Blink account and unavailable optional voice processors. It checked idle entities, sidebar registration, model labels, empty initial protocol evidence, all four tabs, an ordered preferred group and preservation of settings, IDs and an existing dashboard through reload.

## Dashboard checks

- Compared 420 generated dashboards with v0.1.23 across 0–13 cameras, limits 1–10 and automatic, saved and preferred group configurations. With no layout preferences, the generated dashboards were identical. Another 420 comparisons with a custom order and favourites checked the same system controls, confirmations and per-camera targets. Automatic groups used the displayed order, while saved groups and the preferred pair retained their members and order.
- Used Home Assistant Core 2026.12.4 and Chromium with six simulated cameras. The desktop and phone-width run passed 13 initial checks and 15 checks after a Core restart. A second run with touch emulation passed the same 28 checks. The desktop viewport was 1520 pixels wide. The phone viewport was 393 pixels wide.
- Confirmed the visible order on all four tabs, including two pinned favourites. The system controls kept their positions. Clearing the stars retained the underlying order. Resetting the layout restored the default. The cameras stayed idle and the tests issued no live, security or photo commands.
- A separate 16-check options test covered renamed cameras, duplicate labels, invalid display names and settings changed in another editor. The startup probe also tested a shared Sync Module on all five Core versions.

## Limits

These checks used isolated Home Assistant instances and simulated cameras. They do not establish physical camera performance, live playback, Marketplace installation, native phone app behaviour or Blink cloud behaviour for this build. Dashboard comparisons and browser checks were separate lab runs. The regression suite and setup probe are included in this archive.
