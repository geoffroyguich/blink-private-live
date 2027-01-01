# Blink Private Live 0.1.17 · Test report

Tests ran on 1 January 2027 in an isolated Home Assistant Core 2026.12.4 environment with Chromium, simulated Blink services and generated camera feeds. No personal Home Assistant installation, Blink account or real camera was used.

## What changed

The dashboard generator now separates Snapshots and Live View. The manifest version and initial English setup description were updated. The other 21 integration files match 0.1.16 byte for byte. The settings form, group storage and streaming code are unchanged.

## Browser checks

| Scenario | Result | Observed behavior |
| --- | --- | --- |
| Upgrade and layout | 13/13 | The five entities and two test groups survived the upgrade. The new tabs showed five cached pictures each at 320, 393, 767, 768 and 1440 CSS pixels. The grid changed from two columns to three at 768 pixels. |
| Tab navigation | 11/11 | All four tabs could be reached at 320 pixels. Tapping a photo on Snapshots left the viewer closed. Visiting tabs sent no live, photo or security commands. |
| Locked groups | 11/11 | Both an automatic group and a saved group above the limit opened explanations with no players. Back to Live View returned to the group list. |
| Photos | 21/21 | Refresh photo targeted one camera. Cancelling the batch sent no request. Confirming a batch sent one new request per camera. Five mock timestamps advanced and the recent count showed five changed. |
| Individual video | 10/10 | Tapping the White photo in Live View opened one direct WebRTC viewer. Its decoded frame count increased. Closing it left no player and caused no extra wake. |
| Five live feeds | 10/10 | Watch all 5 played four HLS streams and one direct White WebRTC stream. Each decoded frame count advanced over the same 2.2 seconds. Back to Live View removed the players. Each camera had one start and one stop. |

Home Assistant scrolls the tab bar on narrow phones. Swipe left along the tabs if Security is partly hidden. Physical phones and the companion app were outside the lab test.

This environment blocked network interface discovery for go2rtc. The regular cameras used Home Assistant's HLS path for playback checks. Regular-camera playback with go2rtc remains unverified in this build. HLS cleanup continued for about 15 seconds after returning from the group in the lab. Live playback on a particular installation still depends on its cameras, network and account.

## Automated checks

- Compared 420 dashboard configurations with 0.1.16, covering 0–13 cameras, limits 1–10 and automatic, saved and preferred groups. Photo targets, group destinations, camera ordering, single-camera choices, retry actions, Status and Security matched the previous build.
- All 393 tests passed on final runs with each of BlinkPy 0.25.9, 0.26.0 and 0.27.0.
- During two initial runs in parallel with browser tests, the existing 0.3-second daily allowance test missed its timing window. The unchanged test passed ten consecutive standalone runs. No timing thresholds were changed.
- The ZIP includes 69 tests covering dashboard generation, groups, snapshots and retry behavior. The full internal suite additionally covers the streaming and integration code.
