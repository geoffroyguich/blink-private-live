# Blink Private Live

**Home Assistant custom integration · v0.1.11 beta**

View your Blink cameras live in Home Assistant using the login you already set up in the official Blink integration. The optional **Blink Multiview** dashboard opens on snapshots. Select a camera for a single view or start a group with one tap.

**[Open in Home Assistant Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=geoffroyguich&repository=blink-private-live&category=integration)** · [Setup](#set-up-live-view) · [Privacy](#privacy-and-compatibility) · [Troubleshooting](#limits-and-troubleshooting)

Five real cameras played together on one Home Assistant Core 2026.12.4 installation. Ten simultaneous feeds were tested with simulated cameras. Your results depend on Blink, the camera models, your network, your Home Assistant host and the device playing the video.

## Install

Start with a backup. Set up the official [Blink integration](https://www.home-assistant.io/integrations/blink/) and check that your cameras are available. Choose **one** installation method below. This is an unofficial custom repository.

### Home Assistant Marketplace

1. Use the Marketplace link above or go to **Settings → Marketplace → Add from link**. Connect GitHub if prompted.
2. Enter `https://github.com/geoffroyguich/blink-private-live` and choose **Add**. If asked for a type, choose **Integration**.
3. Open **Blink Private Live**, choose **Install**, then restart Home Assistant. Continue with [Set up live view](#set-up-live-view).

See [Home Assistant's instructions for custom repositories](https://www.home-assistant.io/integrations/marketplace/#custom-repositories).

### HACS

In **HACS → ⋮ → Custom repositories**, add `https://github.com/geoffroyguich/blink-private-live` as an **Integration**. Open **Blink Private Live** and download it. If the release is hidden, check the available versions for pre-releases. Restart Home Assistant and continue below. See the [HACS custom repository guide](https://www.hacs.xyz/docs/faq/custom_repositories/).

### Manual installation

Download and extract [the source for v0.1.11](https://github.com/geoffroyguich/blink-private-live/archive/refs/tags/v0.1.11.zip). Copy the entire `custom_components/blink_private_live` folder into your Home Assistant configuration directory under `custom_components`. Check that `config/custom_components/blink_private_live/manifest.json` exists, check your configuration and fully restart Home Assistant.

## Set up live view

1. Go to **Settings → Devices & services → Add integration → Blink Private Live**.
2. Select **Show Blink Multiview in the admin sidebar**. Set **Maximum simultaneous cameras** to **2** for the first test with a pair. The default is **1**.
3. Open **Blink Multiview** from the sidebar. The integration creates the dashboard from your cameras. No separate dashboard download, custom card or YAML is needed.
4. Select a snapshot, then return to snapshots and try **Watch two**. Use **Configure** to increase the limit when ready. A locked group means the limit is too low.

**For cameras with Blink model code `white`** — Read the [privacy notes](#privacy-and-compatibility) first. To opt in, close your viewers and select **Configure → Use direct Blink WebRTC for White cameras**. Leave the older relay hostname blank and verification off. This switch reloads the integration. The model code is independent of the enclosure color.


### Upgrading from 0.1.10

Close viewers first. Keep the old folder as a verified rollback copy. Do not add a second integration entry. Your existing camera IDs, direct White selection and configured limit are retained. Use **Configure** to enable the new dashboard. Any existing hand-built dashboard remains separate and unchanged. The new limit warnings only appear on the generated dashboard.

## Watching ten cameras

The sidebar entry **Blink Multiview** opens at `/blink-multiview/home`. Bookmark that page. Opening a live subview URL directly can start the corresponding cameras. Use a wide screen for the first test. Leave preloading off and avoid live cards on unattended displays.

| Button | What opens |
| --- | --- |
| A snapshot | The usual camera viewer |
| Watch two | The first two cameras in the grid |
| Cameras 1–5 | The first five |
| Cameras 6–10 | The next five |
| Watch all 10 | The ten cameras together |

Direct White cameras appear first, then the remaining cameras in name order. Groups adapt to the number of active cameras. Hidden and disabled cameras are excluded when the panel is generated. Refresh the dashboard after changing names, visibility or limits. If more than ten are present, the dashboard offers smaller groups.

A lock icon means the configured limit is too low for that group. The button opens instructions without starting a camera. Raise the limit in **Configure**, return to snapshots and refresh before trying again. The limit is shared across viewers. Other live sessions may use some of the available capacity.

Test two first. Once both are playing, return to snapshots. Wait for all sessions to end before setting the limit to five and testing each half separately. Finally set it to ten and try all ten once. Check for concurrent moving pictures. A thumbnail change or an idle state alone is inconclusive. If cameras disconnect, return to snapshots and use a smaller group. After a busy response, wait several minutes before trying again. Raising the configured maximum by itself makes no live request.

### Limits and troubleshooting

- Each camera has up to 20 seconds to start and up to 30 seconds of video. Sessions start independently. Regular-camera launch requests are staggered and sent one at a time. A slow initial response can reduce the startup time left for later cameras. In group mode there is one initial request per regular camera per launch.
- The default daily ceiling is 900 seconds per camera over a rolling 24 hours. Startup and cleanup can count. Usage resets on integration reload or restart. A limit-only change preserves usage. Rest is normally 10 seconds after successful activation and 15 seconds after a failed start.
- **Close live view · Back to snapshots** removes the players on this page. Other viewers and delayed stream cleanup can keep the camera active. HLS workers may continue until the session limit. A resting message at the White timeout is expected.
- The server-generated dashboard is read-only. It is registered while the integration is loaded and the option is enabled. Disable the option to remove it. It does not write to your existing dashboards, change the default or edit configuration.yaml. An existing panel at the same URL prevents creation. Camera entities work independently.
- For a failed view inspect only `last_live_view`, `last_live_view_detail`, `last_live_view_diagnostics`, `max_live_cameras` and `live_seconds_last_24h` in Developer Tools → Template. Never share the full state, access token, camera URL, SDP, ICE data or credentials.
- A failed live view may reflect a camera model, an internet connection or an account limit. For known-good cameras check the configured limit before changing any settings. Test the camera in the Blink app separately. If needed, restore the entire prior component folder, check configuration and restart.

## Privacy and compatibility

The sidebar is registered for admins by default. Sidebar visibility is not a separate security boundary. The layout references camera entity IDs. Use Home Assistant permissions to control access. Use this build only on a trusted installation. No external dashboard resources, telemetry service, new credentials, recordings or additional Python requirements are included.

The dashboard uses Home Assistant's Lovelace interfaces. Future frontend or Core changes can affect it. If the dashboard cannot register, leave the option off and use the individual entities. The package leaves the official Blink integration and its pinned BlinkPy dependency unchanged.

The experimental White WebRTC option uses the existing Blink OAuth **access token** for a fixed, community-documented Blink signalling endpoint, `wss://api.prod.signalling.blink.amazon.dev/ws`. It uses the official integration's cached camera record if it can verify the match. Otherwise it reads the v4 homescreen from the existing regional Blink REST service over HTTPS to identify the device. It leaves login, persistence and token renewal to the official integration. The new path reads neither the password nor the refresh token. It never puts the Blink account token in the browser, a URL, an entity attribute or a WebRTC message.

The White client requires public IP resolution, certificate trust and hostname validation. Redirects are refused. It does not connect to the changing port 8560 hostname or accept arbitrary Amazon subdomains. Enabling the option authorizes use of the fixed signalling service. Blink has not provided a compatibility guarantee for this unofficial client. WebRTC exchanges network connection details, potentially including the viewer's IP addresses, with the service. Media travels between the viewer and the negotiated WebRTC peer. The component does not save recordings or include analytics. Keep debug and packet capture off on a real installation.

This implementation avoids a competing REST live-view command. A community developer reported that it could leave the camera busy for several minutes. Older relay approval is ignored during direct mode. If a previous approval exists, turning off direct mode restores that prior behaviour.

The White client label ending in 0.1.8 is intentionally retained for interoperability. Normal server verification is set to require, with trust-all disabled. Keep the shipped security settings.

## Credits and testing

This project is independent of Blink, Amazon and Home Assistant. See the [third-party notices](THIRD_PARTY_NOTICES.md) for acknowledgments and upstream license information.

The lab used Home Assistant Core 2026.12.4 and local simulated Blink services. In Chromium, nine HLS players and one direct White WebRTC player decoded frames during the same interval. Separate tests used go2rtc and FFmpeg. Ten real Blink cameras and a browser with ten simultaneous go2rtc WebRTC connections remain untested. The 307 unit tests passed with BlinkPy 0.25.9, 0.26.0 and 0.27.0 in staggered runs. Four timing-sensitive tests initially failed under heavy parallel load. The five-camera field test used manual installation. Marketplace and HACS download have yet to be verified end to end.

- BlinkPy issue 1375, the developer's observations on Blink RMS and direct WebRTC — https://github.com/fronzbot/blinkpy/issues/1375
- BitWise-0x Homebridge Blink Security, protocol behaviour and camera routing reference — https://github.com/BitWise-0x/homebridge-blink-security/commit/2417f8e85f1e4a19464c589f330333cdeb4af5de
- Blink iOS signalling hostname observation — https://github.com/home-assistant/core/issues/190856
- Home Assistant camera API and WebRTC client interface — https://developers.home-assistant.io/docs/core/entity/camera/
- Home Assistant frontend 20261125.7, the player whose restart rules 0.1.9 answers to — https://github.com/home-assistant/frontend/blob/20261125.7/src/components/ha-web-rtc-player.ts
- Home Assistant Blink integration and the BlinkPy client and protocol notes — https://www.home-assistant.io/integrations/blink/ and https://github.com/fronzbot/blinkpy/blob/dev/API.md
- Blink Live Proxy, local relay design reference — https://github.com/CReimer/blink-live-proxy
- Blink Live View Proxy, compact request and camera interoperability observations — https://github.com/Teethree89/ha-blink-live-view-proxy
- Blink Camera Relay and Homebridge Blink Cameras, certificate provenance and protocol references inherited from v0.1.4 — https://github.com/centauri/blink-camera-relay and https://github.com/sealad886/homebridge-blink-cameras-new-api
