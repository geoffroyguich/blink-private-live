<img src="custom_components/blink_private_live/brand/icon@2x.png" width="96" height="96" align="right" alt="Blink Private Live icon">

# Blink Private Live

**Home Assistant custom integration · v0.1.24 test build**

Watch a Blink camera with **[one-way audio](#one-way-audio)** in Home Assistant, or view up to 10 cameras together in a muted grid. Browse saved photos and request fresh thumbnails on demand. Blink Multiview uses your existing official Blink integration and Home Assistant's built-in cards.

[Install from the repository](#install) · [Previews](#dashboard-previews) · [Update](#update) · [Camera order and favourites](#camera-order-and-favourites) · [Create a group](#create-your-first-group) · [Privacy](#privacy-and-compatibility) · [Troubleshooting](#limits-and-troubleshooting)

**[Guide en français (v0.1.23, PDF, 6 pages)](Guide_Blink_Private_Live_FR.pdf)** · Installation, écoute en direct, création de groupes et visite illustrée des quatre onglets.

## What's new in v0.1.24

- **Custom camera order.** Drag cameras into the order you want. Snapshots, Live View, Status and Security use the same list.
- **Favourites.** Pin frequently used cameras at the top with a ★. Each camera appears once. Removing a star puts that camera back in its original position in your list.

This private build is for local testing. The installation links, preview images and French guide cover the public release. See [Camera order and favourites](#camera-order-and-favourites) below for this build's new settings.

### Snapshot ages and refresh results

Each camera on **Snapshots** shows the age of its saved photo under **Refresh photo**. The clock uses the same Blink timestamp as **Status** and updates every minute. On phones, the clock icon stands in for the words “Snapshot age”.

After a manual refresh, a [short result](#how-manual-photos-work) appears beside that camera's age or directly below it. If the image arrives first, you may see **Image changed** and **Time pending** alongside the previous age. When Blink supplies a qualifying timestamp, the age, the camera's **New photo** label and the **Recent refreshes** totals update automatically. There is no need to press Refresh again.

**Compatibility** starts at Home Assistant Core 2026.11.0. We recommend a current patched December 2026 release for the tested setup. The November releases we tested pin [PyAV 19.0.0](https://pypi.org/project/av/19.0.0/), withdrawn by its maintainers because of an audio decoding issue. Update Home Assistant as a unit. Private Live does not install or replace these libraries.

The dashboard retains the same four tabs, camera groups and security confirmations. Streaming settings and TLS verification are unchanged.

[Full regression suite](tests/README.md) · [GitHub Actions](https://github.com/geoffroyguich/blink-private-live/actions/workflows/tests.yml) · [Apache License 2.0](LICENSE)

## One dashboard, four tabs

| Tab | Address | What you can do |
| --- | --- | --- |
| Snapshots | `/blink-multiview/home` | Enlarge a saved photo and check its age and refresh result. Refresh one camera or request new thumbnails from all visible cameras. |
| Live View | `/blink-multiview/live` | Tap a photo to watch and listen to one camera, or choose a group for a muted grid. |
| Status | `/blink-multiview/status` | Read the overview, then check each camera's last reported connection, battery, temperature, Wi-Fi, Sync Module signal, snapshot age, model family and last live request. |
| Security | `/blink-multiview/security` | Check monitoring, motion and system status. Change detection or arm or disarm a system after confirmation. |

**Snapshots** shows the camera count, the estimated update time and recent refresh results. Tap a photo to enlarge the saved image. Use the header arrow or **Back to Snapshots** below the photo to return. On a small screen you may need to scroll. Only the refresh buttons request a new photo. Use **Refresh photo** below a camera to request one picture, or **Refresh all thumbnails** to review and confirm a batch. With a single camera, only the individual button is needed.

**Live View** shows the camera count, the simultaneous limit and the 30-second viewing duration. The photos here are cached until you choose one. There are no refresh controls on this tab. Closing a group with **Back to Live View** returns to the selection screen. The group limit and retry rules still apply.

The **Offline** label reflects the last known report. An old photo, an idle camera or a failed live view alone cannot trigger it. An unavailable source hides the label, so its absence does not prove that a camera is online. The label leaves saved groups and live controls unchanged.

On a narrow phone, swipe the tab bar left to reach **Security**. On both camera tabs, a phone narrower than 768 CSS pixels shows up to two photos per row with the name above each photo. Five cameras occupy three columns on wider screens. The live players within a group keep a single layout when the screen rotates.

### One-way audio

Open **Blink Multiview → Live View** and tap a camera thumbnail. If the video starts muted, tap the video to show the controls, then select the **speaker** icon. Listening requires no microphone permission. Blink Private Live does not support talkback.

**Watching a group?** Home Assistant mutes the grid. Select **Back to Live View**, then open the camera you want to hear.

Listening has been confirmed on Indoor (1st gen, direct WebRTC), Indoor/Outdoor (3rd gen) and Outdoor 4 cameras. Availability depends on the camera, its settings and the player. If you hear nothing, check your device’s media volume and, where available, [Audio Streaming in Blink’s privacy settings](https://support.blinkforhome.com/new-device-layout-settings).

## Dashboard previews

[See all four tabs side by side on desktop and mobile](preview/README.md) · [Skip to installation](#install)

Captured in Home Assistant Core 2026.12.4 with Blink Private Live v0.1.23, six simulated cameras, AI-generated photos and sample readings. No private footage or account data appears in these previews.

### Snapshots

Tap a thumbnail in Snapshots to enlarge the cached image. Refresh one camera or request a batch. The red label identifies Studio as offline. Kitchen and Driveway have new photos. Front Door has a different image and is still waiting for its timestamp.

<table>
  <tr><th width="76%">Desktop</th><th width="24%">Mobile</th></tr>
  <tr>
    <td valign="top" width="76%"><a href="preview/snapshots-desktop.webp"><img src="preview/snapshots-desktop.webp" width="100%" alt="Snapshots on desktop. Six camera thumbnails with photo ages and three recent refresh results"></a></td>
    <td valign="top" width="24%"><a href="preview/snapshots-mobile.webp"><img src="preview/snapshots-mobile.webp" width="100%" alt="Snapshots on mobile. Two-column photo grid with individual refresh buttons and a pending timestamp for Front Door"></a></td>
  </tr>
</table>

[Full-size desktop](preview/snapshots-desktop.webp) · [Full-size mobile](preview/snapshots-mobile.webp)

<details>
<summary><strong>Live View</strong> · Camera groups and live viewing limits</summary>

Choose a camera or a saved group. Studio carries the same red Offline label here. The limit is four in this example, so **Watch all 6** is locked. Opening the tab alone leaves the cameras idle with preloading off.

<table>
  <tr><th width="76%">Desktop</th><th width="24%">Mobile</th></tr>
  <tr>
    <td valign="top" width="76%"><a href="preview/live-view-desktop.webp"><img src="preview/live-view-desktop.webp" width="100%" alt="Live View on desktop. Live View selector with Entrances and Backyard groups and a locked Watch all 6 button"></a></td>
    <td valign="top" width="24%"><a href="preview/live-view-mobile.webp"><img src="preview/live-view-mobile.webp" width="100%" alt="Live View on mobile. Group buttons above the six camera choices, with no active stream"></a></td>
  </tr>
</table>

[Full-size desktop](preview/live-view-desktop.webp) · [Full-size mobile](preview/live-view-mobile.webp)

</details>

<details>
<summary><strong>Status</strong> · Connectivity, battery and last live request</summary>

The overview shows five cameras online, one offline, three monitoring and one with a low battery. Studio is the offline camera in the desktop example. The phone view shows the first two cameras.

<table>
  <tr><th width="76%">Desktop</th><th width="24%">Mobile</th></tr>
  <tr>
    <td valign="top" width="76%"><a href="preview/status-desktop.webp"><img src="preview/status-desktop.webp" width="100%" alt="Status on desktop. Six camera reports, including Studio offline with a low battery"></a></td>
    <td valign="top" width="24%"><a href="preview/status-mobile.webp"><img src="preview/status-mobile.webp" width="100%" alt="Status on mobile. Kitchen and Driveway reports showing WebRTC and IMMIS respectively"></a></td>
  </tr>
</table>

[Full-size desktop](preview/status-desktop.webp) · [Full-size mobile](preview/status-mobile.webp)

</details>

<details>
<summary><strong>Security</strong> · Arming, motion and monitoring</summary>

Check system arming and each camera’s motion detection separately. Kitchen is disarmed even though detection is on. The phone view shows all four systems and the first three cameras.

<table>
  <tr><th width="76%">Desktop</th><th width="24%">Mobile</th></tr>
  <tr>
    <td valign="top" width="76%"><a href="preview/security-desktop.webp"><img src="preview/security-desktop.webp" width="100%" alt="Security on desktop. System controls and six camera cards with monitoring, disarmed, detection disabled and offline indicators"></a></td>
    <td valign="top" width="24%"><a href="preview/security-mobile.webp"><img src="preview/security-mobile.webp" width="100%" alt="Security on mobile. Four Blink systems and the motion and detection states of Kitchen, Driveway and Front Door"></a></td>
  </tr>
</table>

[Full-size desktop](preview/security-desktop.webp) · [Full-size mobile](preview/security-mobile.webp)

</details>

## Install

Already using Blink Private Live? Go to [Update](#update) and keep your existing integration entry.

### Home Assistant Marketplace

You can add the GitHub repository directly in Home Assistant, even if search does not show it or the web shortcut asks you to choose a server. You need administrator access and a GitHub connection for a custom repository. No Samba, ZIP or YAML is needed.

1. Open **Settings → Devices & services**. Set up the official [Blink integration](https://www.home-assistant.io/integrations/blink/) and check that it lists your cameras. Keep it enabled.
2. Go to **Settings → Marketplace**. On your first visit, review the community software warning. Accept it if you agree.
3. Select **Add from link** in the upper right (the chain icon with a plus). Connect GitHub if prompted, then return to **Add from link**.
4. Paste the following address into **GitHub link** and select **Add**. If a **Type** field appears, choose **Integration** and select **Add** again.

   ```text
   https://github.com/geoffroyguich/blink-private-live
   ```

5. Open **Blink Private Live** in Marketplace. Choose **Install**, check the offered version, then confirm **Install**. If the repository was already listed, go straight to this step.
6. Restart Home Assistant if prompted. Continue with [Set up live view](#set-up-live-view). If setup opens automatically, use that dialog.

The repository address above points to the project root. A release page, ZIP link or branch URL will not work in this field. Keep GitHub connected to receive custom repository updates.

[Home Assistant’s custom repository instructions](https://www.home-assistant.io/integrations/marketplace/#custom-repositories) · [Optional Marketplace shortcut](https://my.home-assistant.io/redirect/marketplace_repository/?owner=geoffroyguich&repository=blink-private-live&category=integration)

### HACS

If your system still uses HACS, configure the official Blink integration first. In **HACS → ⋮ → Custom repositories**, add `https://github.com/geoffroyguich/blink-private-live` as an **Integration**. Open **Blink Private Live**, download the release and restart Home Assistant. Continue with setup below. See the [HACS custom repository guide](https://www.hacs.xyz/docs/faq/custom_repositories/).

### Manual installation

Use this file-copy method only for a manually managed installation. Configure the official Blink integration first. Get the release ZIP and its matching SHA-256 from [GitHub Releases](https://github.com/geoffroyguich/blink-private-live/releases). Check the hash before extraction, then extract the ZIP into a new folder. From the extracted directory, use `shasum -a 256 -c SHA256SUMS.txt` on macOS or `sha256sum -c SHA256SUMS.txt` on Linux to check the files. Stop on any mismatch. Copy only the complete `custom_components/blink_private_live` folder into `/config/custom_components/`. Confirm that `/config/custom_components/blink_private_live/manifest.json` exists, check the Home Assistant configuration and restart Core.

## Set up live view

1. If setup did not open after installation, go to **Settings → Devices & services → Add integration → Blink Private Live**.
2. Select **Show Blink Multiview in the admin sidebar**. The default camera limit is **1**. Set it to **2** to try a pair.
3. Open **Blink Multiview** from the admin sidebar. Home Assistant builds the dashboard from the available cameras. No separate dashboard installation, custom cards or YAML edits are needed.
4. Open **Live View** and tap a photo to open one live view. Close it before trying **Watch two**. Adjust the simultaneous camera limit in **Configure** when ready. Tap a lock to see whether the limit is too low or a saved camera is missing, hidden or disabled.

**Cameras with Blink model code `white`** can use experimental direct WebRTC. Read the [privacy notes](#privacy-and-compatibility) first. To opt in, close viewers and select **Configure → Use direct Blink WebRTC for White cameras**. Leave the older relay hostname blank and verification off. The switch reloads the integration. A white enclosure alone does not identify this model code.

## Update

Close live viewers. Keep both integration entries and update through the same installer that manages your copy.

- **Marketplace** — Go to **Settings → Updates** and select the available Blink Private Live update. A newly published version can take time to appear. You only need to add the repository once.
- **HACS** — Open the existing repository in HACS and download the update.
- **Manual files** — Verify the ZIP and replace the complete component folder following the [manual steps](#manual-installation). Avoid merging versions.

After updating, fully restart Home Assistant Core.

Keep your existing integration entry, groups, camera settings and scripts. Your former Cameras bookmark now opens Snapshots. To watch a camera, select **Live View**. Reload the dashboard or reopen the Companion app. The sidebar option controls all four tabs. If you used the temporary separate Status panel in v0.1.12, open **Blink Multiview → Status** instead. User-created dashboards are left in place.

## Camera order and favourites

1. Close live viewers. Open **Settings → Devices & services → Blink Private Live → Configure** as an administrator.
2. Tick **Camera order and favourites** and select **Submit**. Leave **Manage camera groups** unticked.
3. Drag the handles under **Camera order**. This list shows the underlying order before any cameras are pinned.
4. Tick the cameras you want under **Favourites**. Select **Submit** and reload **Blink Multiview**.

The layout is shared by everyone with dashboard access. Favourites come first in the order you set, regardless of which box you ticked first. For example, if you arrange **Gate, Hall, Garage, Garden** and star **Garden** and **Hall**, you see **★ Hall, ★ Garden, Gate, Garage**. Clearing both stars restores your four-camera order. **Reset order and clear favourites** restores the original automatic layout and removes every star, including those on hidden cameras.

**Security** keeps one arm/disarm control per Blink system in its existing row. The cards below follow your order even when cameras on the same Sync Module are far apart. The badge on each card identifies its system. Arming still applies to the whole system.

**Live View** keeps saved groups and your preferred pair in their own viewing order. Without a preferred pair, **Watch two** follows the first two displayed cameras when at least three are visible. The numbered buttons and **Watch all** also follow the dashboard order. Check the new order before starting a group. Bookmark the Live View tab, since changing the layout can change automatic group links.

Removing an item from the order list leaves the camera visible. Unlisted and newly added cameras follow the ordered ones in the default order, with favourites still pinned first. Preferences track registry entries across renames. Hiding a camera temporarily keeps its preferences, while deleting and re-adding an entity may give it a new registry entry. Editing the layout alone sends no command to Blink.

## Create your first group

1. Close live viewers. As a Home Assistant administrator, open **Settings → Devices & services → Blink Private Live → Configure**.
2. Leave the current sidebar, camera limit, White WebRTC and relay options as they are. Directly below **Maximum simultaneous cameras**, tick **Manage camera groups** and select **Submit**.
3. Choose **Create a group → Next**. Enter a unique name of 1–32 characters, for example **Entrances**.
4. Under **Cameras in viewing order**, use **Add** to select 2–10 different cameras in the order you want. To reorder a selection, remove and add the relevant cameras again. If two camera names match, use the displayed entity IDs to distinguish them.
5. For exactly two cameras, optionally tick **Use this pair for Watch two**. Select **Submit** and reload Blink Multiview. Saving the group and opening the Live View tab leave the cameras asleep when preloading is off.
6. Open **Live View** and find your button under **My groups · Tap to watch**. Pressing an unlocked group starts live video. Use **Back to Live View** when finished.

To edit a group, return to **Manage camera groups** and select **Edit** beside its name. To delete it, select the group, tick **Remove the selected group when I continue** and continue. This removes only the group. Clearing the preferred checkbox or deleting that pair restores the automatic selection.

Groups are stored in the Private Live integration options and shared by its administrators. They track Home Assistant registry entries, so renaming a camera keeps its place. After changing the camera list, reload the dashboard. A hidden, disabled or missing member locks the entire saved group until you restore the camera or edit the selection. A camera that is still listed but reported offline can remain a group member. Leave it out of groups you plan to open. Bookmark **Snapshots** or **Live View** because editing a group can change its address.

## Renaming cameras and systems

In the Blink app, give each camera a distinct name. The Security badge uses the Blink **system** name. To update labels after a rename, close live viewers. In Home Assistant, open **Settings → Devices & services → Blink** and use **⋮ → Reload** on the account. Once it loads, reload **Blink Private Live** and reopen Multiview. An ordinary refresh can leave old names visible.

Home Assistant display name overrides can keep a custom label. Leave entity IDs unchanged to preserve references in scripts and automations. Saved groups use registry entries, and names you gave the groups stay the same. Reloading Private Live resets its in-memory viewing counters.

## Retry one live camera

- If the integration detects a failed start or a dropped feed in a live group, the tile shows **Camera resting**. **Retry live** appears after the rest period, normally 15 seconds and up to five minutes after a White busy response. Waiting alone does not start a new session.
- Tap **Retry live** once. The dashboard opens a player for that camera. The other players keep their existing deadlines. If the first camera took a long time to fail, the others may reach their 30-second limit before it reconnects.
- On a regular camera, a retry uses Home Assistant's HLS player to avoid a go2rtc stream-list error when another feed is playing. Allow a few extra seconds for buffering. An HLS session can stay active until the normal cap after you close the page. The direct White camera keeps using WebRTC.
- A reported offline camera, a full session limit, a busy camera or an exhausted allowance can prevent the retry. A normal timeout or a problem visible only inside the browser may show no retry button. For an individual camera viewer, close it and reopen it after the rest period.
- Retry state belongs to the camera. A failure can leave its retry button visible the next time you open any group that contains it. Retrying can also re-enable that same tile in another open group view. Keep one live grid open at a time. A stale button after an integration reload requires a dashboard reload.
- All four tabs display cached images until you request video or a fresh snapshot. The group controls work with Home Assistant's native cards and need no additional script or frontend download.

## Verify the upgrade without changing security settings

- Check the camera count, existing limit and White WebRTC setting. Confirm that the refresh buttons appear only on **Snapshots** and that your group buttons appear only on **Live View**. With preloading off, visiting the four tabs should keep idle cameras idle.
- Compare Status values with the official Blink device pages. Do not wake a camera to investigate an offline report. Check the system badges beside the camera names and confirm each camera has its own thumbnail. Cameras that share a system should show the same badge. A missing control may mean the corresponding official entity is disabled, hidden, unavailable or cannot be matched. Refresh the dashboard when that changes.
- Compare the indicator below each thumbnail with the [monitoring table](#monitoring-indicator). Leave any offline camera alone.
- On Security, expect two cameras per row on wide screens and one per row on phones. The Snapshots and Live View tabs retain their existing layouts. Keep security settings unchanged.
- On **Snapshots**, enlarge a saved photo and return to the grid. Check the red **Offline** label against the last report and compare the overview counts with the camera cards. For a cache-only check, leave the refresh buttons, live controls and security actions untouched. See [test results](TEST_RESULTS.md) for the checks run in the lab.

## Security controls

**Blink systems** shows the latest reported state of each matched system. The filled icon marks its current mode. The outlined icon opens a confirmation. Use the crossed shield to disarm or the lock to arm away. Each command affects the entire system, including cameras hidden from the dashboard. Read the system name and camera list before confirming. On very narrow screens Home Assistant may shorten long names.

**Cameras** shows the last cached image beside two tiles. The image, camera name and system badge have no control action.

- **Motion** is read-only. It shows whether Blink last reported motion. Clear does not establish that the camera is online.
- **Detection** shows whether motion detection is on or off. Tap this tile to change detection for one camera after confirmation. Its Blink system keeps its current mode. Monitoring motion requires both detection and an armed system.

Unavailable controls cannot send a command. When a control is missing at dashboard load, reload the dashboard after the official Blink entity becomes available.

The dashboard asks for confirmation on every security change. Private Live resolves the matching official Blink entities through the registry and checks the binding again at dispatch. Its two explicit security actions require a signed-in Home Assistant administrator and use the official alarm and switch services. An administrator calling an action directly outside the dashboard bypasses the dashboard dialog. Keep Home Assistant access restricted. A cached status can lag behind the app. Verify important arming changes in the Blink app.

### Monitoring indicator

Each camera gets its own read-only indicator under its thumbnail. These colors describe the default Home Assistant themes.

| Indicator | Meaning |
| --- | --- |
| Green check · **Monitoring** | The camera last reported online, the system is armed away and detection is on for this camera. |
| Amber warning · **Detection disabled** | The camera last reported online and its system is armed, but detection is off for this camera. |
| Blue information icon · **Disarmed** | The camera last reported online and its system is disarmed. Its detection setting may still be on. |
| Red exclamation mark · **Offline** | The last available camera report says offline. This takes priority over the system and detection settings. |
| Amber warning · **Unknown** | Home Assistant lacks enough information to determine monitoring. This includes an unavailable camera or an unmatched system. |

Two online cameras on the same armed system can have different indicators because each has a separate detection switch. **Motion** can show **Clear** while a camera is monitoring. These indicators summarize cached settings and connectivity. They cannot confirm that Blink will deliver a notification or save a recording.

## Reading Status

**System overview** counts the cameras visible in Blink Multiview. Online, offline and unknown together make up the camera total. **Monitoring** counts online cameras with an armed system and motion detection enabled, using the same rule as [Security](#monitoring-indicator). A shared system can contribute several cameras. **Low battery** counts cameras whose last available battery report says Low, even when the camera is offline. Missing connectivity or battery readings appear separately as unknown. The monitoring and battery counts can overlap with connectivity counts.

Status uses cached data from the official Blink integration. The integration checks local fields every 15 seconds. Opening the tab does not send any new snapshot or live command. The displayed snapshot age advances once a minute.

| Field | How to interpret it |
| --- | --- |
| Last report | Green **Online** and red **Offline** show Blink's last reported state. Amber **No data** means the source is unavailable. Amber **Unknown** means the connection could not be determined. A matching cached Blink homescreen record that explicitly reports offline takes precedence. Missing or conflicting identities are ignored. Either cache may be stale. This is not a live reachability check. |
| Battery | OK or Low. A cached OK reading does not rule out a battery problem. |
| Temperature | Calibrated camera temperature when available, otherwise the camera reading. Uses Home Assistant units. |
| Wi-Fi | Signal strength in dBm. Closer to zero indicates a stronger reported signal. |
| Sync signal | Raw Blink low-frequency signal level when provided. Displayed separately from Wi-Fi. No assumed conversion to bars, percent or dBm. |
| Snapshot age | Time since Blink's thumbnail timestamp. An image can change before the timestamp is published. Age alone cannot establish connectivity. |
| Model family | An estimate based on recognized Blink product codes or a broad device category. Unrecognized codes are hidden. |
| Last live request | The upstream protocol and evidence from the last completed attempt in this integration session. A restart or reload clears this history. |

Unknown means the data was missing or unsuitable. **No data** indicates that the official integration's data could not be accessed. A failed live view by itself does not prove a camera is offline.

### Camera families and live requests

For example, `catalina` covers both Indoor and Outdoor (3rd gen), `sedona` suggests Outdoor 4 and `orchid` indicates a Video Doorbell with no generation inferred. The code `white` refers to the early Indoor family. A newer camera sold with a white shell can have a different code. Device names, regions and model labels do not select a streaming protocol.

The configured path can be **Blink relay** or **Direct WebRTC**. Before the first completed request, the dashboard reports **No live request yet**. The integration does not probe cameras for this information.

- **IMMIS**, **RTSPS** or **RTSP** identifies the scheme in Blink's reply. **Other** hides unrecognized schemes. An unsupported offer is still reported. This release adds no new transports.
- **Video data received** means video data reached the integration. The viewer can still encounter a playback issue. **No video received** can also occur if the viewer closed early.
- **WebRTC · SDP answer received** means Blink answered a direct WebRTC request. The media goes to the browser and the integration cannot check whether it played. If there is no valid answer, the protocol field remains empty.
- **No protocol observed** means no protocol could be identified for this attempt. It does not establish that the camera is offline.

In Developer Tools → Template, use individual attributes `blink_model_family`, `blink_model_code`, `live_view_path`, `last_live_protocol` and `last_live_evidence`. Never share the full camera state.

## How manual photos work

- The admin action `blink_private_live.refresh_snapshots` takes explicit Private Live camera entity IDs. It finds the corresponding official Blink entities in the registry and calls `blink.trigger_camera` for each. It uses the existing Blink account. No script names or camera names are hard-coded.
- **Refresh all thumbnails** acts on the visible cameras listed when the page loaded. The confirmation shows the number of cameras. It is independent of the simultaneous live-view limit. The batch continues after leaving the dashboard. Only the batch request asks for confirmation.
- The queue spaces requests by at least 6.1 seconds for BlinkPy 0.25.9. A five-camera batch takes at least 24 seconds to dispatch. The official Blink integration can take several minutes to publish a new thumbnail or timestamp. A button press can wake a battery camera.
- The queue skips cameras reported offline or unavailable and cameras already busy in Private Live when checked. It cannot detect every outside viewer. It ignores repeated presses for a camera while the batch runs and for 15 seconds after its individual call returns. A command times out after 35 seconds and an unsent job expires after three minutes. Restarting or unloading cancels queued jobs. No automatic captures or retries were added.

**Recent refreshes** counts each camera once, using its latest accepted request. A batch shares one 15-minute window starting at the button press. A later manual request replaces that camera's result. The regular 15-second cache check can improve an incomplete result without issuing another camera command. The temporary captions disappear together at the first check after expiry. The age stays visible on both **Snapshots** and **Status**. A missing, invalid or future timestamp gives **Unknown**. The age reflects the last timestamp Blink reported, which can lag behind the image you see.

| Caption | Evidence |
| --- | --- |
| New photo | The cached image differs from the original and the same check found a valid Blink timestamp later than this camera's request. |
| Image changed · Time pending | The picture changed, but the timestamp is missing, too early, in the future or otherwise unsuitable. |
| Time updated · Image unconfirmed | Blink's timestamp advanced past the request. The picture has no comparable change, for example when the initial cache was empty. |
| Queued or Waiting for photo | The request is waiting to run, is in progress or is waiting for the official cache. |
| No update confirmed | The service timed out or neither signal arrived within 6½ minutes after the service returned. |
| Skipped or Request failed | The queue skipped this request or the official action reported an error. |
| Unavailable | Home Assistant has no usable state for this camera. This warning can appear even without a recent request. |

For example, you refresh two cameras. One shows **New photo**. The other says **Image changed · Time pending** and still shows an age of 3 hours. If the second camera's timestamp catches up during the result window, both cameras show **New photo** and the total reads **2 new photos**. If the timestamp never arrives, the dashboard keeps the last reported age.

A same-second timestamp cannot prove that capture followed the request. Even when both signals agree, a concurrent update from the Blink app could have supplied the newer photo. The existing `snapshot_refresh` attribute remains available. The additional `snapshot_freshness` attribute gives `newer_photo`, `image_only`, `time_only`, `unconfirmed` or an empty value.

## Live view and larger groups

In **Blink Multiview**, select **Live View** to choose cameras. Bookmark `/blink-multiview/live` to open the selection screen directly. Opening a live subview URL directly can start the corresponding cameras. Use a wide screen for the first test. Leave preloading off and avoid live cards on unattended displays.

| Button | What opens |
| --- | --- |
| A photo on Live View | The usual viewer for that camera |
| Watch two | Your preferred pair when set, otherwise the first two cameras if there are at least three |
| A saved group | The selected cameras in your chosen order |
| Cameras 1–5 | The first five |
| Cameras 6–10 | The next five |
| Watch all 7 | All seven visible cameras, if the limit is at least seven |
| Watch all 10 | All ten visible cameras, if the limit is ten |

By default, direct White cameras appear first, then the remaining cameras in name order. [Camera order and favourites](#camera-order-and-favourites) lets you change this. Groups adapt to the number of active cameras. Hidden and disabled cameras are excluded when the panel is generated. Refresh the dashboard after changing names, visibility or limits. If more than ten are present, the dashboard offers smaller groups.

A lock means the group exceeds your configured limit or a saved member is missing, disabled or hidden. Tap the lock to see the reason without starting any camera. Adjust the limit or the membership in **Configure**, return to **Live View** and refresh before trying again. The limit is shared across viewers. Other live sessions may use some of the available capacity.

For a live test, start with two working cameras. Close the group and let both sessions end before trying a larger group. Confirm simultaneous moving pictures. A thumbnail change or an idle state alone is inconclusive. If a camera disconnects, try a smaller group after the rest period. Raising the limit alone starts no video.

### Limits and troubleshooting

- Each camera has up to 20 seconds to start and up to 30 seconds of video. Sessions start independently. Regular-camera launch requests are staggered and sent one at a time. A slow initial response can reduce the startup time left for later cameras. In group mode there is one initial request per regular camera per launch.
- The default daily ceiling is 900 seconds per camera over a rolling 24 hours. Startup and cleanup can count. Usage resets on integration reload or restart. A limit-only change preserves usage. Rest is normally 10 seconds after successful activation and 15 seconds after a failed start.
- **Back to Live View** removes the players on this page. Other viewers and delayed stream cleanup can keep the camera active. HLS workers may continue until the session limit. A resting message at the White timeout is expected.
- The generated dashboard layout is read-only. It appears while the integration is loaded and the sidebar option is enabled. The integration does not write to your existing dashboards, change the default or edit configuration.yaml. An existing panel at the same URL prevents creation. Camera entities work independently.
- For a failed view inspect only `multiview_retry`, `last_live_view`, `last_live_view_detail`, `last_live_view_diagnostics`, `max_live_cameras` and `live_seconds_last_24h` in Developer Tools → Template. Never share the full state, access token, camera URL, SDP, ICE data or credentials.
- A failed live view may reflect a camera model, an internet connection or an account limit. For known-good cameras check the configured limit before changing any settings. Test the camera in the Blink app separately.

## Privacy and compatibility

The sidebar is registered for admins by default. Sidebar visibility is not a separate security boundary. The layout references camera entity IDs. Use Home Assistant permissions to control access. Use this build only on a trusted installation. No external dashboard resources, telemetry service, new credentials, recordings or additional Python requirements are included.

The dashboard uses Home Assistant's Lovelace interfaces. Future frontend or Core changes can affect it. If the dashboard cannot register, leave the option off and use the individual entities. The package leaves the official Blink integration and its pinned BlinkPy dependency unchanged.

The experimental White WebRTC option uses the existing Blink OAuth **access token** for a fixed, community-documented Blink signalling endpoint, `wss://api.prod.signalling.blink.amazon.dev/ws`. It uses the official integration's cached camera record if it can verify the match. Otherwise it reads the v4 homescreen from the existing regional Blink REST service over HTTPS to identify the device. It leaves login, persistence and token renewal to the official integration. The new path reads neither the password nor the refresh token. It never puts the Blink account token in the browser, a URL, an entity attribute or a WebRTC message.

The White client requires public IP resolution, certificate trust and hostname validation. Redirects are refused. It does not connect to the changing port 8560 hostname or accept arbitrary Amazon subdomains. Enabling the option authorizes use of the fixed signalling service. Blink has not provided a compatibility guarantee for this unofficial client. WebRTC exchanges network connection details, potentially including the viewer's IP addresses, with the service. Media travels between the viewer and the negotiated WebRTC peer. The component does not save recordings or include analytics. Keep debug and packet capture off on a real installation.

This implementation avoids a competing REST live-view command. A community developer reported that it could leave the camera busy for several minutes. Older relay approval is ignored during direct mode. If a previous approval exists, turning off direct mode restores that prior behaviour.

The White client label ending in 0.1.8 is intentionally retained for interoperability. Normal server verification is set to require, with trust-all disabled. Keep the shipped security settings.

## License

The original integration and test code are licensed under the [Apache License, Version 2.0](LICENSE). Preserve the [NOTICE](NOTICE) and applicable [third-party terms](THIRD_PARTY_NOTICES.md) when redistributing the project.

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
