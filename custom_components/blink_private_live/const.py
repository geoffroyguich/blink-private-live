"""Local settings for Blink Private Live.

The White WebRTC switch is in the integration options. The duration settings
below apply to both paths. Direct WebRTC measures from the SDP answer.

The two viewing limits follow the Blink app's own rule for battery cameras:
a live view lasts 30 seconds unless you choose to continue. Home Assistant has
no "Continue?" button; opening the camera again is the equivalent.
"""

DOMAIN = "blink_private_live"
WHITE_WEBRTC = "white_webrtc"

# How long the camera may take to deliver its first video. If nothing arrives
# in this time the attempt is given up. (The dashboard itself gives up after 20 s.)
START_SECONDS = 20.0

# Video time of one live view, counted from the first video. Blink app: 30 s.
VIEW_SECONDS = 30.0

# The camera rests this long between two live views. Someone who opens the
# camera again sooner simply waits for the rest of it.
COOLDOWN_SECONDS = 10.0

# When a live view ends while it is still open (viewing time used up, Blink
# dropped it, it never started), nothing that the still-open view does can wake
# the camera again. Opening the camera anew lifts this at once. A player that
# only reconnects on its own has to stay away this long first.
REARM_QUIET_SECONDS = 90.0

# After a live view that showed no video at all (Blink turned it away, or the
# camera did not deliver in time) the camera rests this long before another
# attempt. The dashboard tries again by itself one second after a failure; that
# must not wake the camera a second time. Wait this long, then open it again.
RETRY_REST_SECONDS = 15.0

# Hard ceiling on live seconds per camera in any 24 hours, counted from the
# moment Blink is asked to start. Resets when Home Assistant restarts.
# Set to 0 to switch the ceiling off.
DAILY_LIVE_SECONDS = 900.0

# When Home Assistant can play the camera over WebRTC (go2rtc, the default on
# Home Assistant OS), the dashboard is told to use WebRTC only. Otherwise it
# also starts an HLS stream whose background worker keeps the camera awake for
# 30-60 s after you close the view. Set to True only if live view never starts
# for you (for example when away from home on a connection without WebRTC).
HLS_ALONGSIDE_WEBRTC = False

# Blink hands out a token with every live view. BlinkPy 0.26 and the Blink app
# send it at sign-in, and BlinkPy's notes say that Blink's video servers ask
# for it. BlinkPy 0.25.9, the version inside Home Assistant 2026.12, sends an
# empty one; this integration fills the real one in. (With an empty one, four
# real cameras played in December 2026. The fifth plays neither way.) The
# token is only ever sent to a video server that has proved that it is
# Blink's, unless the check below is "off". Set to False only to compare.
SEND_LIVEVIEW_TOKEN = True

# What Blink's video server has to do before anything is sent to it. BlinkPy
# never asks: whoever answers at the address is sent the sign-in. This
# integration looks first. A server passes when it is at a public address on
# port 443 and
#   - holds the key to the certificate that Blink's own app trusts for these
#     connections (see blink_certificate.py), or
#   - is named by a host name under Blink's own domain (immedia-semi.com) and
#     presents a certificate that the public authorities vouch for under that
#     name. Blink's app accepts the same.
# Both kinds were seen on real cameras with v0.1.3 (December 2026).
#   "require"  a server that has not passed is sent nothing, and that live view
#              does not start. This is the setting to share with other people.
#   "auto"     a server that has not passed is sent the sign-in without the
#              live-view token: the camera's serial number and the number of
#              the connection, and nothing else. Once a camera's video server
#              has passed, a later one that does not is sent nothing, until the
#              integration is reloaded or Home Assistant restarts. A camera
#              that only plays with the token does not play through a server
#              that has not passed. The rules about the address (public,
#              port 443, Blink's domain for a host name) hold here as well.
#   "off"      nobody looks, at the address or at the server. Every server is
#              sent the sign-in with the token, as BlinkPy 0.26 does. Not for
#              an installation you share.
# Anything else is read as "require". If this integration's own stream code
# cannot be loaded, live view is switched off, except with "off".
VIDEO_SERVER_CHECK = "require"

# Blink's app is reported to trust ten certificates. Only the first is accepted
# here: two projects name it, and each saw a real video server present it. The
# other nine are known from one project alone. A server that presents one of
# them is turned away, and last_live_view_detail says which number it was. Set
# this to True only if you have decided to rely on that one project's list.
TRUST_ALL_LISTED_CERTIFICATES = False

# New and existing installations can opt in. Never claim a user's dashboard path.
SHOW_DASHBOARD = "show_dashboard"
DASHBOARD_PATH = "blink-multiview"
