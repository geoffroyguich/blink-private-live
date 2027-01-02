# Blink Private Live 0.1.18 · Security tab test report

2 January 2027 · v0.1.18 beta

Among the 25 existing integration files, only the dashboard generator and the version in the manifest changed from v0.1.17. The release also includes LICENSE and NOTICE in the component directory for installations that only copy this folder. There are no new dependencies. Live streaming, camera discovery, group handling, security services, credentials and strict video server verification are unchanged.

## Home Assistant and browser checks

The lab used Home Assistant Core 2026.12.4, BlinkPy 0.25.9, Chromium, a simulated Blink cloud, four systems and five cameras with synthetic thumbnails. Two cameras shared one system. All commands were confined to the lab.

| Check | Result | Observations |
| --- | --- | --- |
| Upgrade from 0.1.17 | Passed | Both integrations loaded. The five entity IDs, sidebar setting, limit of five and direct White WebRTC setting were preserved. |
| Responsive layout | Passed | Tested at 320, 393, 768, 1024 and 1440 CSS pixels with light and dark themes. Five images loaded, each with the expected system badge. The page generated no camera wakes, refresh requests or control changes. |
| Browser interactions | 35/35 in each theme | Tapping an image, system badge or selected mode did nothing. The opposite mode and Detection tile prompted for confirmation. Cancelling sent no command. Confirming changed just the intended system or camera. Unavailable controls stopped accepting changes and recovered when the test states returned. |
| Authorization and routing | 13/13 | Requests from non-admins, calls without a user, and mismatched control targets were rejected before any upstream command. |
| Dashboard comparison | 420/420 | Compared 0–13 cameras, live limits 1–10 and three group configurations. The other tabs and all subviews matched 0.1.17. All security command targets, confirmation messages and thumbnail identities matched. |

## Automated tests

All 397 development tests passed independently with BlinkPy 0.25.9, 0.26.0 and 0.27.0. These runs exercised local fixtures. They do not change which BlinkPy version Home Assistant installs.

The public [test suite](tests/README.md) includes 397 automated tests in 19 Python modules. Four tests extend the previous 393 to cover the new Security layout and its controls. The browser and upgrade scenarios above ran separately in the development lab.

## Field installation check

An installation over v0.1.17 on Home Assistant passed configuration validation and restart. Both integrations loaded. The dashboard retained the four tabs, saved groups, systems and cameras. This check used cached data only. No live viewing, photo refresh or security changes were attempted.

## Limits

The automated runs used simulated cameras and no real Blink account. Phone widths were simulated in Chromium. Home Assistant can shorten long system names at 320 px. The confirmation lists the system and up to five camera names, with a count for additional cameras. On a phone, swipe the tab bar to reach Security. For the first installation check, simply compare the displayed states with the official integration. Leave the controls alone.
