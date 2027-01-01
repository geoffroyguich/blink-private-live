"""The certificate Blink's video servers are expected to hold.

Blink's video ("immis") servers are reported to present a certificate of
Blink's own making, not one from a public authority, and Blink's API can name
them by number, where the usual way of checking a TLS server has nothing to go
by. BlinkPy does not check them at all. Blink's own app is reported to carry
certificates of its own and to accept a video server only if the server holds
the key to one. (A server that Blink names by a host name under its own domain
may present a public certificate instead. That is checked the usual way; see
live.py.)

WHAT IS TRUSTED. One certificate, the one below. Two open-source projects
report, each from its own work, that it is in Blink's signed Android app and
that a real Blink video server presented exactly this certificate:

* blink-camera-relay (github.com/centauri/blink-camera-relay, MIT licence), file
  bridge/certificates/blink-immis.pem and the notes next to it;
* homebridge-blink-cameras-new-api (github.com/sealad886/
  homebridge-blink-cameras-new-api, MIT licence), file
  docs/audits/2026-10-11-immis-tls-trust.md.

Both were read on 2026-12-31. The author of this integration could NOT repeat
either step: there is no Blink account and no copy of the app where this was
built. One report of its own has come in since: on 2026-12-31 a user ran
v0.1.3 with the check set to "require", and the video server of one of their
cameras passed it with exactly this certificate, and played. That is one
camera on one account. What can be said from here:

* it is a public certificate and holds no key. It is self-signed, for
  "*.immedia-semi.com", organisation "Amazon", unit "Blink", and runs from
  2016-12-31 to 2039-01-17;
* its SHA-256 fingerprint is the constant below, and this module hands the
  certificate out only if the text below really has that fingerprint;
* a server passes because it PROVES, in the TLS handshake, that it holds the
  key to this certificate. If this were not Blink's certificate, the proof
  would simply never succeed.

WHAT IS ONLY NAMED. The second project lists ten certificates in Blink's app,
of which the one above is the first. The fingerprints of the other nine are
kept below so that a refusal can say "that is number N of that list" instead
of only "unknown". They are NOT trusted: one project's word is not enough for
that. The setting TRUST_ALL_LISTED_CERTIFICATES in const.py changes this for
those who decide to rely on that list.

Nothing here is added to any list of trusted certificates of Home Assistant or
of the system. It is used for the video connections of this integration only.
"""

from __future__ import annotations

import base64
import hashlib

BLINK_CERTIFICATE_SHA256 = "b1bfa71ba445f0de14172a1382db19e8848f93b850eb78bd13fdabc1be7e2481"

# When the certificate is in date, in seconds since 1970: 2016-12-31 23:00:02 to
# 2039-01-17 23:00:00 UTC. (The nine below were made in the same batch and differ
# by a second or two; this is the time during which all ten are in date.)
BLINK_CERTIFICATE_NOT_BEFORE = 1483225202
BLINK_CERTIFICATE_NOT_AFTER = 2178918000

# Numbers 2 to 10 of the other project's list. Named in diagnostics, not trusted.
LISTED_CERTIFICATE_SHA256 = (
    "5d5ad97b7ddd81a9d644ed590abe98a3206370c924cf0f78855f8b81d6b224f9",
    "3d7264910172d0efbeba5ddb6f1d00218687fb48dec0dbf14618a8d6c3dfa070",
    "79331784354dc9ed24743a5213992f16b722ebe7ae7971e249bd705947a7a9ff",
    "4dd3900914576bba84e2486e3cc7e4fed6c30f6134dfc4994ca2c25d29f6d900",
    "3e25037c63760ce47d02192e5a19ecb580d254b59ef1224761f05ef1bbda2292",
    "33bdd91a730e1ed29370131423529f0c0b9809907278c5278f7eb22e5bfb72c2",
    "337e7270e146af16d5ca83dca3f0651becd7d9f900e9a678a98c6f783b72c75e",
    "00f66b95d7bac4c96bc9928776ce9c3bd0d61965dc9f2577b6682b76df3d00c6",
    "7eddc4cf2feafe969cea5f852f8374e02abf357b9273d5d8769e8598d65219bd",
)

_CERTIFICATE_BASE64 = """
MIIECTCCAvGgAwIBAgIJANiVYtwQer2wMA0GCSqGSIb3DQEBCwUAMIGaMQswCQYDVQQGEwJVUzEW
MBQGA1UECAwNTWFzc2FjaHVzZXR0czEPMA0GA1UEBwwGQm9zdG9uMQ8wDQYDVQQKDAZBbWF6b24x
DjAMBgNVBAsMBUJsaW5rMRswGQYDVQQDDBIqLmltbWVkaWEtc2VtaS5jb20xJDAiBgkqhkiG9w0B
CQEWFWFkbWluQGltbWVkaWFzZW1pLmNvbTAeFw0xNjEyMzEyMzAwMDBaFw0zOTAxMTcyMzAwMDBa
MIGaMQswCQYDVQQGEwJVUzEWMBQGA1UECAwNTWFzc2FjaHVzZXR0czEPMA0GA1UEBwwGQm9zdG9u
MQ8wDQYDVQQKDAZBbWF6b24xDjAMBgNVBAsMBUJsaW5rMRswGQYDVQQDDBIqLmltbWVkaWEtc2Vt
aS5jb20xJDAiBgkqhkiG9w0BCQEWFWFkbWluQGltbWVkaWFzZW1pLmNvbTCCASIwDQYJKoZIhvcN
AQEBBQADggEPADCCAQoCggEBAJMeg6NsRJe3jA5FwkVZvzXXXKLQ9Gr6FHyQWg1BaNf3Ra+EM/+I
BIBZMAKNl5PNAU/XEsh7/Mbfsom/+qmRyIXI7V4AFNbcRa5aXJRHdtXQnUdF4Bk20DHQGmuE1NqS
kB1MWfy/KDFx9Vy0MwHjBlfkAqjBjZxE7JYUSgv9SpfRfu5wKGACnfxBcPXNil8Q6l0gEQIzxAse
uPFluugdYSeygbHNF9pCGpj6RMOMjlTyH+PMWtVZreO3IUjed5rJp+Ux9b594X6m7CiqN7vphdVI
AgbAdtL6KFdf4RCiVCWJgsu1rhqdKVotDpOpCdYBLrg6loux6JNEfqtFDeJrThECAwEAAaNQME4w
HQYDVR0OBBYEFJ+eefswfz4IjsNOevws6dxD5/ViMB8GA1UdIwQYMBaAFJ+eefswfz4IjsNOevws
6dxD5/ViMAwGA1UdEwQFMAMBAf8wDQYJKoZIhvcNAQELBQADggEBACqKbnlnCTtEmBjZao5rjSPm
jKxZJuRZk2bosuSWDnnIqDQDYQcL5fZv4wGgz7r76CiRma77z46aYKJAVSQkHVv1BpJgf1aBHmXu
WdHcvXMSH8HOdkGLG1d/UIDAdI2X6DlOwN/ALuxt7PlPb9C+Urh5bvBdxn0kJqQ6gMujoPN8ZtKq
WW+WW5/Zs5ZAbT4Ppgbte7febtbwA6e0ttmRwqxsnBNUtlDscXFA/BL5AWQ0cEQUmXrwcThQR2Dt
REu31kd9+M/CUqzO7mjIIsTygQ/rLAgJLVlpm/2Drsy3vh6Nj9NgblpUmW3ZPdnqJ1YyDXkLPe2M
o+MgXNhsl4fAq7k=
"""


def _load() -> bytes:
    try:
        der = base64.b64decode("".join(_CERTIFICATE_BASE64.split()), validate=True)
    except ValueError:
        return b""
    return der if hashlib.sha256(der).hexdigest() == BLINK_CERTIFICATE_SHA256 else b""


# The certificate itself (DER), or nothing if the text above has been altered.
BLINK_CERTIFICATE_DER = _load()
