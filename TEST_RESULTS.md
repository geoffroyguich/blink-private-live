# Blink Private Live 0.1.19 · Beta

2 January 2027

The only component changes from v0.1.18 are the dashboard generator, manifest version and two icon sizes. The two new readouts use built-in Home Assistant cards and existing entity states. Live streaming, Blink authentication, camera discovery, groups, snapshot refresh, security services and TLS verification are unchanged.

## Regression tests

The [offline suite](tests/README.md) passed locally on Python 3.14.11 and Home Assistant Core 2026.12.4. All 397 previous tests ran alongside nine new tests of the indicators. The new tests render the actual dashboard templates with Home Assistant states, including an unavailable source with a stale online attribute and two cameras sharing a system.

| BlinkPy | Tests passed | Skipped |
| --- | ---: | ---: |
| 0.25.9 | 406 | 0 |
| 0.26.0 | 406 | 0 |
| 0.27.0 | 406 | 0 |

The workflow runner now rejects runs with fewer than 406 tests. See the [workflow runs](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) for GitHub Actions results.

## Separate Home Assistant lab checks

The lab used Core 2026.12.4, BlinkPy 0.25.9, simulated Blink services and synthetic camera images. All security commands were confined to simulated systems.

| Check | Result |
| --- | --- |
| Upgrade from v0.1.18 | Both integrations loaded. Five camera entity IDs, the sidebar setting, the simultaneous limit and the direct White option were preserved. |
| Dashboard comparisons | 420 configurations with 0–13 cameras, limits 1–10 and three group configurations. Snapshots, Live View, subviews, system controls and security command targets and confirmations matched v0.1.18. |
| Chromium layouts | Status and Security at 320, 393, 768, 1024 and 1440 CSS pixels in both light and dark themes. Checked labels, colored icons, backgrounds and five thumbnails. On the narrowest screen, Detection disabled can wrap between words. |
| Read-only indicators | Checked online, offline, unavailable, unknown, recovery, shared arming and individual detection changes. Tapping thumbnails and indicators started no video, photo request or security command. |
| Confirmations | 35/35 checks in the interaction run. Cancelling sent no command. Confirming changed only the intended simulated camera or system. |
| Authorization and routing | 13/13 checks. Rejected unauthenticated, non-admin and mismatched calls before any simulated upstream command. |
| Renaming | 19/19 checks. An ordinary refresh kept old labels. Reloading official Blink updated the system badge. Reloading Private Live then updated the camera label. Entity IDs, the saved pair and manual name overrides survived. |

## Source availability check

An initial test changed only the displayed Home Assistant state to unavailable while its simulated Blink source stayed online. The regular 15-second metadata check restored the online report, so one browser assertion saw Monitoring. A separate run reproduced that timing. With the source itself unavailable, Status kept **No data** and Security kept **Unknown** across a refresh interval. Both recovered when the simulated source returned. The final browser run checked both the rendered labels and the corresponding Home Assistant states and passed all 21 assertions. No production change was needed for this test setup.

## Read-only installation check

A tester upgraded a Home Assistant installation from v0.1.18 to the v0.1.19 test build. Both integrations loaded, all four tabs appeared, and the existing groups and settings were preserved. The tester confirmed the Online, Offline, Disarmed and Monitoring indicators and verified that Offline took priority. The two amber states were tested in the lab only.

The tester used cached reports and left all cameras idle. The check did not start a live view, refresh a photo, change a security setting or test a rename. The public build adds the new 256 and 512 pixel icons and updates the documentation and checksums. Its runtime code matches the tested build.

## Limits

The connection badge reflects the last Blink report, which may be stale. Monitoring describes the combination of reported connectivity and settings. It cannot verify recording or notification delivery. For a field check, compare the labels with Home Assistant and the Blink app without changing any settings.
