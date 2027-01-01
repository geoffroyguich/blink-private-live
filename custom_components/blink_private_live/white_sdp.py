"""Bounded WebRTC descriptions. Never log their contents or ICE addresses."""
from __future__ import annotations

import re


class SignalError(Exception):
    """Only locally written messages and short status numbers belong here."""


def _sections(text: str) -> list[list[str]]:
    if (not isinstance(text, str) or len(text) > 131072 or "\x00" in text
            or not text.startswith(("v=0\r\n", "v=0\n"))):
        raise SignalError("Invalid WebRTC description")
    groups = [[]]
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line:
            continue
        if "\r" in line or len(line) > 8192:
            raise SignalError("Invalid WebRTC line")
        if line.startswith("m="):
            groups.append([])
        groups[-1].append(line)
    if len(groups) > 10 or not any(g[0].startswith("m=video ") for g in groups[1:]):
        raise SignalError("WebRTC description has no usable video")
    return groups


def _join(groups):
    return "".join(line + "\r\n" for group in groups for line in group)


def candidate_line(value):
    if not isinstance(value, str) or len(value) > 2048 or not value.isascii() or not value.isprintable():
        return ""
    value = value.removeprefix("a=")
    return value if value.startswith("candidate:") else ""


def _enabled(groups, section, kind):
    if not section[0].startswith("m=" + kind + " ") or "a=inactive" in section:
        return False
    if not section[0].startswith("m=" + kind + " 0 "):
        return True
    # A bundled secondary m-line can have port 0 without being rejected.
    mids = {line[6:] for line in section if line.startswith("a=mid:")}
    return "a=bundle-only" in section and any(
        mids.intersection(line.split()[1:]) for line in groups[0]
        if line.startswith("a=group:BUNDLE ")
    )


_RTPMAP = re.compile(r"a=rtpmap:([0-9]{1,3})[ \t]+([^ \t]+)[ \t]*", re.I)
_SCOPED = re.compile(r"a=(?:rtpmap|fmtp|rtcp-fb|framesize|imageattr):([0-9]+)(?:\s|$)", re.I)
_RID_PT = re.compile(r"(?<=[ ;])pt=([0-9]+(?:,[0-9]+)*)(?=;|$)", re.I)


def _payloads(group, codec):
    """Retain only mappings actually offered in this particular m-line."""
    types = set(group[0].split()[3:])
    mapping = {}
    for line in group:
        m = _RTPMAP.fullmatch(line)
        if m and m[1] in types and int(m[1]) <= 127:
            value = m[2].lower()
            if mapping.setdefault(m[1], value) != value:
                raise SignalError("Conflicting WebRTC codec declarations")
    return {pt for pt, value in mapping.items() if value == codec}


def _has_video(groups):
    return any(_enabled(groups, g, "video") and _payloads(g, "h264/90000")
               for g in groups[1:])


def _narrow(group, keep):
    """Preserve order, profiles, transport, directions and browser payload IDs."""
    def restrict(match):
        allowed = [pt for pt in match[1].split(",") if pt in keep]
        if not allowed:
            # Removing an entire RID restriction would expand the offer.
            raise SignalError("WebRTC stream restriction excludes the selected codec")
        return "pt=" + ",".join(allowed)

    media = group[0].split()
    lines = [" ".join(media[:3] + [pt for pt in media[3:] if pt in keep])]
    for line in group[1:]:
        scoped = _SCOPED.match(line)
        if scoped and scoped[1] not in keep:
            continue
        if line.startswith("a=rid:"):
            line = _RID_PT.sub(restrict, line)
        lines.append(line)
    group[:] = lines


class Offer:
    """Collect early candidates in the SDP, then send later ones separately."""

    def __init__(self, text):
        self.groups = _sections(text)
        self.mids = {}
        self.known = set()
        self._h264 = self._opus = 0
        for index, group in enumerate(self.groups[1:]):
            for j, line in enumerate(group):
                if line.startswith("a=mid:"):
                    self.mids[line[6:]] = index
                if line.startswith("a=candidate:"):
                    self.known.add((index, line[2:]))
                # This integration has no talk-back or microphone feature.
                if line == "a=sendrecv":
                    group[j] = "a=recvonly"
                elif line == "a=sendonly":
                    group[j] = "a=inactive"
            if group[0].startswith(("m=audio ", "m=video ")) and not (
                    "a=recvonly" in group or "a=inactive" in group):
                # Implicit sendrecv or a session-level direction.
                blocked = "a=sendonly" in self.groups[0] or "a=inactive" in self.groups[0]
                group.append("a=inactive" if blocked else "a=recvonly")
            if _enabled(self.groups, group, "video"):
                keep = _payloads(group, "h264/90000")
                self._h264 += len(keep)
            elif _enabled(self.groups, group, "audio"):
                keep = _payloads(group, "opus/48000/2")
                self._opus += len(keep)
            else:
                continue
            if keep:
                _narrow(group, keep)
            else:
                # Preserve the section and its BUNDLE slot. Never invent a codec.
                group[group.index("a=recvonly")] = "a=inactive"
        if not self._h264:
            raise SignalError("Browser did not offer H.264 video")
        self.audio = self._opus > 0

    def candidate(self, candidate, embedded):
        index = candidate.sdp_m_line_index
        if index is None:
            index = self.mids.get(candidate.sdp_mid)
        line = candidate_line(candidate.candidate)
        if (not line or type(index) is not int or not 0 <= index < len(self.groups) - 1
                or (index, line) in self.known or len(self.known) >= 64):
            return None
        self.known.add((index, line))
        if embedded:
            section = self.groups[index + 1]
            at = section.index("a=end-of-candidates") if "a=end-of-candidates" in section else len(section)
            section.insert(at, "a=" + line)
            return None
        return {"ice": line, "mlineindex": index}

    def text(self):
        return _join(self.groups)

    def summary(self):
        size = len(self.text().encode("utf-8"))
        return f"SDP {size} bytes, H264 {self._h264}, Opus {self._opus}"

    def answer(self, sdp):
        groups = _sections(sdp)
        if not _has_video(groups):
            raise SignalError("Blink did not negotiate H.264 video")
        # Some gateways say sendrecv even when the dashboard only receives.
        for offered, returned in zip(self.groups[1:], groups[1:]):
            if "a=recvonly" in offered and "a=sendrecv" in returned:
                returned[returned.index("a=sendrecv")] = "a=sendonly"
        return _join(groups)
