# Blink Private Live 0.1.14 · Lab verification

Tested with Home Assistant Core 2026.12.4, BlinkPy 0.25.9 and Chromium on 1 January 2027. All camera images were test patterns served by simulated Blink endpoints. The lab used no real user data or Blink hardware.

## Phone and desktop

The same five camera cards were measured before and after the update. Sizes below are rendered card boxes, rounded to the nearest CSS pixel.

| Browser width | 0.1.13 | 0.1.14 | New layout |
| --- | --- | --- | --- |
| 393 px | 126 × 75 | 193 × 109 | Two columns |
| 402 px | 129 × 75 | 197 × 112 | Two columns |
| 1440 px | 389 × 219 | 389 × 220 | Three columns |

The new Cameras tab was also checked at 320, 375, 430, 767, 768 and 900 pixels wide. Each run displayed five pictures, five individual refresh buttons and the three group controls. The narrow view displayed one short heading above each picture. At 768 pixels the layout returned to three columns. Returning to desktop width produced the original desktop geometry. Resizing and switching tabs sent no live or snapshot command.

In the 393 × 852 touch test the bottom of the fifth refresh button was about 798 pixels from the top with the dashboard at rest. The iOS app, Safari, text zoom, safe areas, long names, progress feedback and camera-limit notices can change the available space and require scrolling.

## Checks

- 352 unit tests passed, including explicit checks of both screen layouts, individual refresh targets, display names and single-player behavior in live groups.
- Upgrading the lab from 0.1.13 kept the same five camera IDs, limit of five and direct White option.
- The component diff is limited to dashboard.py and the manifest version. The other 21 component files match 0.1.13. The Status and Security previews are retained from that version.
- The touch-enabled mobile run tested two quick taps on one photo refresh button, cancellation of a group request and a confirmed request for five cameras. The six total official Blink actions reached the expected simulated endpoints. No manual refresh was issued while resizing.
- The five- and ten-camera live playback scenarios each passed 9 checks, including overlapping playback, return navigation and one start and stop per requested camera. These runs used a desktop browser with simulated cameras. The live group grid itself is unchanged.

This lab run used simulated cameras. It did not test the Blink cloud, physical cameras, the iOS Companion app, Safari or an installation through Marketplace or HACS.
