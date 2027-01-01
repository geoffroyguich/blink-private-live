# Blink Private Live

**Home Assistant custom integration · v0.1.14 beta**

See your Blink cameras together in Home Assistant using the account already connected to the official Blink integration. Blink Multiview opens on snapshots. Choose a picture to watch one camera, or use a group button to watch several together.

[Open in Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=geoffroyguich&repository=blink-private-live&category=integration) · [Install](#install) · [Update](#update) · [Privacy](#privacy-and-compatibility) · [Troubleshooting](#limits-and-troubleshooting)

## What's new since v0.1.11

Refresh individual photos or a batch from **Cameras**. Check the last reported connection and battery readings in **Status**. Review motion and arming in **Security**. All three tabs share one sidebar entry. Manual photo requests can wake battery cameras. Arming and disarming apply to a whole Blink system, including any hidden cameras.


**Larger photos on phones.** On a screen under 768 CSS pixels wide, Cameras shows up to two photos per row. Each camera name sits above its photo. Tap the photo for live video, or the compact **Refresh photo** button for a new still. The display drops the repeated “Private Live” suffix and keeps your existing camera names and entity IDs in Home Assistant.

[Phone preview](preview/Blink_Phone.png) · [Desktop preview](preview/Blink_Multiview.png)

At 768 pixels and above, five cameras keep the three-column layout. Rotating a phone or resizing the browser can switch layouts. The live group players keep their original layout. Compared with v0.1.13, the layout change is limited to snapshots on the Cameras tab.

Blink Multiview has one sidebar entry and three tabs. The Status and Security thumbnails are small cached pictures. They have no tap, hold or double-tap action. Only a picture on Cameras opens a live viewer.

| Tab | Address | What it does |
| --- | --- | --- |
| [Cameras](preview/Blink_Multiview.png) | `/blink-multiview/home` | Manual snapshot requests, single live views and live groups |
| [Status](preview/Blink_Status.png) | `/blink-multiview/status` | Picture, last reported connection, battery, temperature, Wi-Fi, Sync Module signal and snapshot age |
| [Security](preview/Blink_Security.png) | `/blink-multiview/security` | Picture, system arming, motion detection switch and latest motion indication |

The links above open lab screenshots with generated test patterns. See [test results](TEST_RESULTS.md) for what was verified.

## Install

Set up the official [Blink integration](https://www.home-assistant.io/integrations/blink/) first and check that it shows your cameras. Choose one installation method. If Blink Private Live is already installed, go to [Update](#update).

**This version is a beta.** If it is missing from Marketplace, open **Settings → Devices & services → Marketplace**, choose the Blink Private Live device, enable its **Pre-release** entity and turn on the switch. In HACS, check the available versions and include pre-releases.

### Home Assistant Marketplace

1. Use the Marketplace link above or open **Settings → Marketplace → Add from link**. Connect GitHub if prompted.
2. Enter `https://github.com/geoffroyguich/blink-private-live`, then select **Add**. If asked for a type, select **Integration**.
3. Open **Blink Private Live**, choose **Install**, and restart Home Assistant. Continue with [Set up live view](#set-up-live-view).

See [Home Assistant's custom repository instructions](https://www.home-assistant.io/integrations/marketplace/#custom-repositories).

### HACS

In **HACS → ⋮ → Custom repositories**, add `https://github.com/geoffroyguich/blink-private-live` as an **Integration**. Open **Blink Private Live**, download the release and restart Home Assistant. Continue with setup below. See the [HACS custom repository guide](https://www.hacs.xyz/docs/faq/custom_repositories/).

### Manual installation

Download the [v0.1.14 source ZIP](https://github.com/geoffroyguich/blink-private-live/archive/refs/tags/v0.1.14.zip) and extract it. From the extracted directory, use `shasum -a 256 -c SHA256SUMS.txt` on macOS or `sha256sum -c SHA256SUMS.txt` on Linux to check the files. Stop on any mismatch. Copy only the complete `custom_components/blink_private_live` folder into `/config/custom_components/`. Confirm that `/config/custom_components/blink_private_live/manifest.json` exists, check the Home Assistant configuration and restart Core.

## Set up live view

1. Go to **Settings → Devices & services → Add integration → Blink Private Live**.
2. Select **Show Blink Multiview in the admin sidebar**. The default camera limit is **1**. Set it to **2** to try a pair.
3. Open **Blink Multiview** from the admin sidebar. Home Assistant builds the dashboard from the available cameras. No separate dashboard installation, custom cards or YAML edits are needed.
4. Tap a photo to open one live view. Close it before trying **Watch two**. Adjust the simultaneous camera limit in **Configure** when ready. A lock icon means that a group exceeds the configured limit.

**Cameras with Blink model code `white`** can use experimental direct WebRTC. Read the [privacy notes](#privacy-and-compatibility) first. To opt in, close viewers and select **Configure → Use direct Blink WebRTC for White cameras**. Leave the older relay hostname blank and verification off. The switch reloads the integration. A white enclosure alone does not identify this model code.

## Update

Close any live viewers. Use the same installer that manages your copy. Choose the available update in Marketplace or HACS, then fully restart Home Assistant Core. For a manual install, verify the download and replace only the component folder following the manual steps above. Avoid merging files from different versions.

Keep the existing integration entry, camera settings and scripts. Reload the dashboard or reopen the Companion app. The sidebar option controls all three tabs. If you used the temporary separate Status panel in v0.1.12, open **Blink Multiview → Status** instead. User-created dashboards are left in place.

## Verify the upgrade without changing security settings

- Check the camera count, existing limit and White WebRTC setting. In Cameras check the stills and refresh buttons. Navigation to any of the three tabs should leave idle streams idle when preloading is off.
- Compare Status values with the official Blink device pages. Do not wake a camera to investigate an offline report. Confirm Security groups cameras under their correct systems and includes a small thumbnail on each row. A missing control may mean the corresponding official entity is disabled, hidden, unavailable or cannot be matched. Refresh the dashboard when that changes.
- With five visible cameras the phone should show rows of two, two and one. On a wide desktop expect three and two. Keep security settings unchanged.
- To test manual photos, press **Refresh photo** once on a working camera. Compare the cached picture and snapshot age after the next Blink update. You can check both tabs without starting any live view.

## Security controls

**Arm system** requests Arm Away. **Disarm system** applies to that entire Blink system. Both affect all its cameras, even ones hidden from the dashboard. **Enable motion** and **Disable motion** apply only to the camera shown. The detection switch and the separate motion indication have different meanings. A camera needs both an armed system and enabled detection to monitor motion. A clear indication reports no motion in the latest available data. It does not guarantee the device is reachable.

The dashboard asks for confirmation on every security change. Private Live resolves the matching official Blink entities through the registry and checks the binding again at dispatch. Its two explicit security actions require a signed-in Home Assistant administrator and use the official alarm and switch services. An administrator calling an action directly outside the dashboard bypasses the dashboard dialog. Keep Home Assistant access restricted. A cached status can lag behind the app. Verify important arming changes in the Blink app.

## Reading Status

Status uses cached data from the official Blink integration. The integration checks local fields every 15 seconds. Opening the tab does not send any new snapshot or live command. The displayed snapshot age advances once a minute.

| Field | How to interpret it |
| --- | --- |
| Last report | Online or Offline is Blink's last reported state. A matching cached Blink homescreen record that explicitly reports offline takes precedence. Missing or conflicting identities are ignored. Either cache may be stale. This is not a live reachability check. |
| Battery | OK or Low. A cached OK reading does not rule out a battery problem. |
| Temperature | Calibrated camera temperature when available, otherwise the camera reading. Uses Home Assistant units. |
| Wi-Fi | Signal strength in dBm. Closer to zero indicates a stronger reported signal. |
| Sync signal | Raw Blink low-frequency signal level when provided. Displayed separately from Wi-Fi. No assumed conversion to bars, percent or dBm. |
| Snapshot age | Time since Blink's thumbnail timestamp. An image can change before the timestamp is published. Age alone cannot establish connectivity. |

Unknown means the data was missing or unsuitable. Source unavailable indicates that the official integration's data could not be accessed. A failed live view by itself does not prove a camera is offline.

## How manual photos work

- The admin action `blink_private_live.refresh_snapshots` takes explicit Private Live camera entity IDs. It finds the corresponding official Blink entities in the registry and calls `blink.trigger_camera` for each. It uses the existing Blink account. No script names or camera names are hard-coded.
- **Refresh all** acts on the visible cameras listed when the page loaded. The count follows your cameras. It is independent of the simultaneous live-view limit. The batch continues after leaving the dashboard. For photos, only the group button asks for confirmation.
- The queue spaces requests by at least 6.1 seconds for BlinkPy 0.25.9. A five-camera batch takes at least 24 seconds to dispatch. The official Blink integration can take several minutes to publish a new thumbnail or timestamp. A button press can wake a battery camera.
- The queue skips cameras reported offline or unavailable and cameras already busy in Private Live when checked. It cannot detect every outside viewer. It ignores repeated presses for a camera while the batch runs and for 15 seconds after its individual call returns. A command times out after 35 seconds and an unsent job expires after three minutes. Restarting or unloading cancels queued jobs. No automatic captures or retries were added.
- **Recent refreshes** counts the latest result per camera. **Changed** means the cached picture bytes changed. It cannot identify what triggered that change. **Pending** includes queued requests and waiting for the cache. **Unconfirmed** means the call timed out or no change was observed within 6½ minutes after it returned. A very similar or unchanged picture can still be current. **Skipped** or **Failed** indicates that a request was skipped or the official action raised an error. Results normally clear after four minutes. Per-camera detail is in the `snapshot_refresh` attribute.

## Live view and larger groups

The sidebar entry **Blink Multiview** opens at `/blink-multiview/home`. Bookmark that page. Opening a live subview URL directly can start the corresponding cameras. Use a wide screen for the first test. Leave preloading off and avoid live cards on unattended displays.

| Button | What opens |
| --- | --- |
| A snapshot | The usual camera viewer |
| Watch two | The first two cameras in the grid |
| Cameras 1–5 | The first five |
| Cameras 6–10 | The next five |
| Watch all 10 | The ten cameras together |

Direct White cameras appear first, then the remaining cameras in name order. Groups adapt to the number of active cameras. Hidden and disabled cameras are excluded when the panel is generated. Refresh the dashboard after changing names, visibility or limits. If more than ten are present, the dashboard offers smaller groups.

A lock icon means the configured limit is too low for that group. The button opens instructions without starting a camera. Raise the limit in **Configure**, return to Cameras and refresh before trying again. The limit is shared across viewers. Other live sessions may use some of the available capacity.

Test two first. Once both are playing, return to Cameras. Wait for all sessions to end before setting the limit to five and testing each half separately. Finally set it to ten and try all ten once. Check for concurrent moving pictures. A thumbnail change or an idle state alone is inconclusive. If cameras disconnect, return to Cameras and use a smaller group. After a busy response, wait several minutes before trying again. Raising the configured maximum by itself makes no live request.

### Limits and troubleshooting

- Each camera has up to 20 seconds to start and up to 30 seconds of video. Sessions start independently. Regular-camera launch requests are staggered and sent one at a time. A slow initial response can reduce the startup time left for later cameras. In group mode there is one initial request per regular camera per launch.
- The default daily ceiling is 900 seconds per camera over a rolling 24 hours. Startup and cleanup can count. Usage resets on integration reload or restart. A limit-only change preserves usage. Rest is normally 10 seconds after successful activation and 15 seconds after a failed start.
- **Close live view · Back to cameras** removes the players on this page. Other viewers and delayed stream cleanup can keep the camera active. HLS workers may continue until the session limit. A resting message at the White timeout is expected.
- The generated dashboard layout is read-only. It appears while the integration is loaded and the sidebar option is enabled. The integration does not write to your existing dashboards, change the default or edit configuration.yaml. An existing panel at the same URL prevents creation. Camera entities work independently.
- For a failed view inspect only `last_live_view`, `last_live_view_detail`, `last_live_view_diagnostics`, `max_live_cameras` and `live_seconds_last_24h` in Developer Tools → Template. Never share the full state, access token, camera URL, SDP, ICE data or credentials.
- A failed live view may reflect a camera model, an internet connection or an account limit. For known-good cameras check the configured limit before changing any settings. Test the camera in the Blink app separately.

## Privacy and compatibility

The sidebar is registered for admins by default. Sidebar visibility is not a separate security boundary. The layout references camera entity IDs. Use Home Assistant permissions to control access. Use this build only on a trusted installation. No external dashboard resources, telemetry service, new credentials, recordings or additional Python requirements are included.

The dashboard uses Home Assistant's Lovelace interfaces. Future frontend or Core changes can affect it. If the dashboard cannot register, leave the option off and use the individual entities. The package leaves the official Blink integration and its pinned BlinkPy dependency unchanged.

The experimental White WebRTC option uses the existing Blink OAuth **access token** for a fixed, community-documented Blink signalling endpoint, `wss://api.prod.signalling.blink.amazon.dev/ws`. It uses the official integration's cached camera record if it can verify the match. Otherwise it reads the v4 homescreen from the existing regional Blink REST service over HTTPS to identify the device. It leaves login, persistence and token renewal to the official integration. The new path reads neither the password nor the refresh token. It never puts the Blink account token in the browser, a URL, an entity attribute or a WebRTC message.

The White client requires public IP resolution, certificate trust and hostname validation. Redirects are refused. It does not connect to the changing port 8560 hostname or accept arbitrary Amazon subdomains. Enabling the option authorizes use of the fixed signalling service. Blink has not provided a compatibility guarantee for this unofficial client. WebRTC exchanges network connection details, potentially including the viewer's IP addresses, with the service. Media travels between the viewer and the negotiated WebRTC peer. The component does not save recordings or include analytics. Keep debug and packet capture off on a real installation.

This implementation avoids a competing REST live-view command. A community developer reported that it could leave the camera busy for several minutes. Older relay approval is ignored during direct mode. If a previous approval exists, turning off direct mode restores that prior behaviour.

The White client label ending in 0.1.8 is intentionally retained for interoperability. Normal server verification is set to require, with trust-all disabled. Keep the shipped security settings.

## Credits and testing

This project is independent of Blink, Amazon and Home Assistant. See the [third-party notices](THIRD_PARTY_NOTICES.md) for acknowledgments and upstream license information.

See [test results](TEST_RESULTS.md) for the scope of the lab checks and remaining field tests.

- BlinkPy issue 1375, the developer's observations on Blink RMS and direct WebRTC — https://github.com/fronzbot/blinkpy/issues/1375
- BitWise-0x Homebridge Blink Security, protocol behaviour and camera routing reference — https://github.com/BitWise-0x/homebridge-blink-security/commit/2417f8e85f1e4a19464c589f330333cdeb4af5de
- Blink iOS signalling hostname observation — https://github.com/home-assistant/core/issues/190856
- Home Assistant camera API and WebRTC client interface — https://developers.home-assistant.io/docs/core/entity/camera/
- Home Assistant frontend 20261125.7, the player whose restart rules 0.1.9 answers to — https://github.com/home-assistant/frontend/blob/20261125.7/src/components/ha-web-rtc-player.ts
- Home Assistant Blink integration and the BlinkPy client and protocol notes — https://www.home-assistant.io/integrations/blink/ and https://github.com/fronzbot/blinkpy/blob/dev/API.md
- Blink Live Proxy, local relay design reference — https://github.com/CReimer/blink-live-proxy
- Blink Live View Proxy, compact request and camera interoperability observations — https://github.com/Teethree89/ha-blink-live-view-proxy
- Blink Camera Relay and Homebridge Blink Cameras, certificate provenance and protocol references inherited from v0.1.4 — https://github.com/centauri/blink-camera-relay and https://github.com/sealad886/homebridge-blink-cameras-new-api
