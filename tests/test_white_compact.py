"""Synthetic browser offers, no WebRTC service required."""
from types import SimpleNamespace
from unittest import TestCase

from test_white_rtc import sdp


HEADER = "v=0\ns=-\nt=0 0\na=group:BUNDLE mic vid\na=fingerprint:sha-256 00:01\n"
AUDIO = (
    "m=audio 9 UDP/TLS/RTP/SAVPF 0 109 111 126\n"
    "a=mid:mic\na=sendrecv\na=rtpmap:0 PCMU/8000\n"
    "a=rtpmap:109 Opus/48000/2\na=fmtp:109 minptime=10;useinbandfec=1\n"
    "a=rtpmap:111 red/48000/2\na=fmtp:111 109/109\na=rtpmap:126 telephone-event/8000\n"
)
VIDEO = (
    "m=video 0 UDP/TLS/RTP/SAVPF 96 97 102 103 104 105 106\na=mid:vid\n"
    "a=bundle-only\na=rtcp-mux\na=recvonly\na=rtcp-fb:* nack\n"
    "a=rtpmap:96 VP8/90000\na=rtcp-fb:96 nack pli\na=rtpmap:97 rtx/90000\na=fmtp:97 apt=96\n"
    "a=rtpmap:102 H264/90000\na=fmtp:102 profile-level-id=42e01f;packetization-mode=1\n"
    "a=rtcp-fb:102 nack pli\na=rtpmap:103 rtx/90000\na=fmtp:103 apt=102\n"
    "a=rtpmap:104 h264/90000\na=fmtp:104 profile-level-id=64001f;packetization-mode=1\n"
    "a=rtpmap:105 red/90000\na=rtpmap:106 ulpfec/90000\n"
    "a=extmap:3 urn:ietf:params:rtp-hdrext:sdes:mid\na=ice-pwd:local-test-private\n"
    "a=candidate:1 1 udp 1234 192.0.2.15 11000 typ host\na=end-of-candidates\n"
)


class CompactOfferTests(TestCase):
    def test_keeps_original_profiles_numbers_order_and_section_count(self):
        offer = sdp.Offer(HEADER + AUDIO + VIDEO)
        text = offer.text()
        self.assertTrue(offer.audio)
        self.assertEqual(offer.mids, {"mic": 0, "vid": 1})
        self.assertEqual([line for line in text.splitlines() if line.startswith("m=")],
                         ["m=audio 9 UDP/TLS/RTP/SAVPF 109", "m=video 0 UDP/TLS/RTP/SAVPF 102 104"])
        for line in ("a=rtpmap:109 Opus/48000/2", "a=fmtp:109 minptime=10;useinbandfec=1",
                     "a=rtpmap:102 H264/90000", "a=rtpmap:104 h264/90000",
                     "a=fmtp:102 profile-level-id=42e01f;packetization-mode=1",
                     "a=fmtp:104 profile-level-id=64001f;packetization-mode=1",
                     "a=rtcp-fb:102 nack pli", "a=rtcp-fb:* nack"):
            self.assertIn(line, text.splitlines())
        self.assertNotRegex(text, r"a=(?:rtpmap|rtcp-fb|fmtp):(?:0|111|126|96|97|103|105|106) ")
        self.assertNotIn("apt=", text)
        self.assertEqual(text.count("a=recvonly"), 2)
        self.assertLess(len(text), len(HEADER + AUDIO + VIDEO))

    def test_transport_data_and_candidates_survive(self):
        extra = "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\na=mid:data\na=sctp-port:5000\n"
        offer = sdp.Offer(HEADER + AUDIO + VIDEO + extra)
        for line in (HEADER + extra).splitlines() + [
            "a=bundle-only", "a=rtcp-mux", "a=ice-pwd:local-test-private",
            "a=extmap:3 urn:ietf:params:rtp-hdrext:sdes:mid",
            "a=candidate:1 1 udp 1234 192.0.2.15 11000 typ host",
        ]:
            self.assertIn(line, offer.text().splitlines())
        self.assertEqual(sdp.Offer(offer.text()).text(), offer.text())
        self.assertEqual(len(offer.known), 1)

    def test_summary_only_counts_and_lengths(self):
        offer = sdp.Offer(HEADER + AUDIO + VIDEO)
        self.assertEqual(offer.summary(), f"SDP {len(offer.text().encode())} bytes, H264 2, Opus 1")
        before = offer.summary()
        offer.candidate(SimpleNamespace(candidate="candidate:2 1 udp 1234 192.0.2.16 11002 typ host",
                                        sdp_m_line_index=1), True)
        self.assertNotEqual(before, offer.summary())
        self.assertEqual(offer.summary(), f"SDP {len(offer.text().encode())} bytes, H264 2, Opus 1")

    def test_no_opus_disables_audio_without_fabricating_payloads(self):
        audio = "m=audio 9 UDP/TLS/RTP/SAVPF 0\na=mid:mic\na=rtpmap:0 PCMU/8000\n"
        offer = sdp.Offer(HEADER + audio + VIDEO)
        self.assertFalse(offer.audio)
        self.assertIn("a=inactive", offer.text().split("m=video")[0])
        self.assertEqual(offer.mids["vid"], 1)
        self.assertIn("Opus 0", offer.summary())

    def test_never_enable_sending(self):
        for direction in ("a=sendonly", "a=sendrecv", ""):
            offer = sdp.Offer(HEADER + AUDIO.replace("a=sendrecv", direction) + VIDEO)
            self.assertNotIn("a=send", offer.text())
            self.assertEqual(offer.audio, direction != "a=sendonly")
        with self.assertRaises(sdp.SignalError):
            sdp.Offer(HEADER + AUDIO + VIDEO.replace("a=recvonly", "a=sendonly"))

    def test_embedded_unadvertised_or_conflicting_payloads(self):
        for bad in (
                VIDEO.replace(" 102 103 104", " 103"),
                VIDEO.replace("264/90000", "264/900001"),
                VIDEO + "a=rtpmap:102 VP8/90000\n",
        ):
            with self.assertRaises(sdp.SignalError):
                sdp.Offer(HEADER + AUDIO + bad)

    def test_stream_restrictions_not_widened(self):
        line = "a=rid:feed recv pt=96,104,102;max-width=1280"
        offer = sdp.Offer(HEADER + AUDIO + VIDEO + line + "\n")
        self.assertIn("a=rid:feed recv pt=104,102;max-width=1280", offer.text())
        with self.assertRaises(sdp.SignalError):
            sdp.Offer(HEADER + AUDIO + VIDEO + "a=rid:feed recv pt=96;max-width=1280\n")
