"""Ton beim AirPlay-Spiegeln: ALAC, RTP, Redundanz, Sync, Nachforderungen.

Die Vektoren am Anfang sind byte-genau gegen doubletake (Go) geprüft – dem
Sender, mit dem der Hisense samt Ton spiegelt. Die Sitzungstests lassen den
Python-Empfänger (``_airplay_receiver``) jedes Ton-Paket entschlüsseln und
das ALAC wieder in PCM zurückverwandeln.
"""
from __future__ import annotations

import hashlib
import struct

import pytest
from _airplay_receiver import FakeReceiver, wait_for

from app.mirror.airplay_stream import audio, session
from app.mirror.airplay_stream import eld as eld_mod
from app.mirror.airplay_stream.audio import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    AudioPacketizer,
    alac_verbatim,
    red_header_length,
    red_payload,
    retransmit_answers,
    sync_packet,
)
from app.mirror.airplay_stream.session import MirrorSession

REAL_ELD_AVAILABLE = eld_mod.available          # vor dem Austausch in der Vorgabe-Fixture
KEY = bytes(i * 3 for i in range(32))
PCM = bytes(((i * 7919 + 13) % 256) for i in range(FRAME_BYTES))


def alac_decode(frame: bytes) -> bytes:
    """Umkehrung von alac_verbatim (prüft den Kopf und das Ende-Element)."""
    value = int.from_bytes(frame, "big")
    bits = len(frame) * 8
    head = value >> (bits - 55)
    assert head >> 52 == 0b001 and head >> 32 & 0b1111 == 0b1001   # CPE, Größe, verbatim
    count = head & 0xFFFFFFFF
    body_bits = count * 2 * 16
    body = (value >> (bits - 55 - body_bits)) & ((1 << body_bits) - 1)
    end = (value >> (bits - 55 - body_bits - 3)) & 0b111
    assert end == 0b111
    samples = struct.unpack(f">{count * 2}h", body.to_bytes(body_bits // 8, "big"))
    return struct.pack(f"<{count * 2}h", *samples)


# -- Vektoren (gegen doubletake geprüft) ------------------------------------------

def test_alac_frames_match_the_reference_sender():
    frame = alac_verbatim(PCM)
    assert len(frame) == 1416
    assert hashlib.sha256(frame).hexdigest() == \
        "a914ead260ea35da42da7042643dfe911b312a4ee7b690d33b2da09afea6ac04"
    assert frame[:12].hex() == "200012000002c1f81bb5d771" and frame[-4:].hex() == "a33d5fc0"
    assert alac_decode(frame) == PCM


def test_audio_packets_match_the_reference_sender():
    packets = AudioPacketizer(KEY)
    assert packets.packet(b"hallo ton", 352, 1).hex() == (
        "80600001000001600000000074468a0d97de5436a4e5c6cd740ec16f1c9bd9d34e"
        "6c8a1e720000000000000000")
    red = red_payload(b"drei", 704, [(b"eins", 0), (b"zwei", 352)],
                      AudioPacketizer.max_plain_payload())
    assert red.hex() == "e00b0004e00580046065696e737a77656964726569"
    assert packets.packet(red, 704, 3, audio.PT_RED, red_header_length(red)).hex() == (
        "80610003000002c000000000e00b0004e00580046055c7c9cc05e5f79f60ab4f4d11cfcb123b2774"
        "61f2589f637ac52e340100000000000000")
    assert AudioPacketizer.max_plain_payload() == 1436


def test_sync_packets_match_the_reference_sender():
    assert sync_packet("NTP", 0xE123456789ABCDEF, 0, 10000, 6615, True).hex() == \
        "90d4000400000d39e123456789abcdef00002710"
    assert sync_packet("PTP", 0x0000123480000000, 0x4454424C54414B45, 10000, 6615,
                       False).hex() == \
        "80d7000400000d390000043d1b726d0000000d394454424c54414b45"


# -- Bausteine --------------------------------------------------------------------

def test_redundancy_keeps_within_limits_and_rejects_broken_headers():
    big = b"x" * 0x400                                  # zu groß für ein Längenfeld
    assert red_payload(b"neu", 1000, [(big, 648)], 1436) == bytes([audio.PT_DATA]) + b"neu"
    far = [(b"alt", 0)]
    assert red_payload(b"neu", 0x4000, far, 1436) == bytes([audio.PT_DATA]) + b"neu"
    three = red_payload(b"d", 1056, [(b"a", 0), (b"b", 352), (b"c", 704)], 1436)
    assert red_header_length(three) == 9 and three.endswith(b"bcd")   # nur zwei Vorgänger
    for broken in (b"", b"\xe0\x00\x00", b"\x22"):
        with pytest.raises(ValueError):
            red_header_length(broken)


def test_retransmit_requests_are_answered_until_history_ends():
    history = {5: b"funf", 6: b"sechs"}
    request = struct.pack(">BBHHH", 0x80, 0xD5, 9, 5, 4)
    answers = retransmit_answers(request, history)
    assert answers[0] == b"\x80\xd6\x00\x09funf" and answers[1] == b"\x80\xd6\x00\x09sechs"
    assert answers[2] == struct.pack(">BBHHH", 0x80, 0xD6, 9, 7, 0)    # abgelaufen
    assert len(answers) == 3
    assert retransmit_answers(b"\x80\xd5", history) == []


def test_packet_history_is_bounded():
    packets = AudioPacketizer(KEY)
    for seq in range(audio.HISTORY + 10):
        packets.remember(seq, b"p")
    assert len(packets.history) == audio.HISTORY and 0 not in packets.history


def test_receivers_that_take_alac():
    assert audio.receiver_takes_alac({}, 0)
    assert audio.receiver_takes_alac({}, 1 << 19)
    assert not audio.receiver_takes_alac({}, 1 << 21)                  # nur AAC-ELD
    assert audio.receiver_takes_alac({"supportedFormats": {"screenStream": 0x40000}}, 0)
    assert not audio.receiver_takes_alac({"supportedFormats": {"screenStream": 0x1000000}}, 0)
    assert audio.receiver_takes_alac({"supportedFormats": {"screenStream": "x"}}, 0)


def test_audio_ports_are_read_from_both_answer_shapes():
    assert session.audio_ports({"streams": [{"type": 96, "dataPort": 5, "controlPort": 6}]}) \
        == (5, 6)
    modern = {"streams": [{"type": 110}, {"type": 96, "streamConnections": {
        "streamConnectionTypeRTP": {"streamConnectionKeyPort": 7},
        "streamConnectionTypeRTCP": {"streamConnectionKeyPort": 8}}}]}
    assert session.audio_ports(modern) == (7, 8)
    assert session.audio_ports({}) == (0, 0)


# -- Ganze Sitzungen --------------------------------------------------------------

IDR = (b"\x00\x00\x00\x01\x67\x42\xc0\x1e\x95\xa0\x00\x00\x01\x68\xce\x3c\x80"
       b"\x00\x00\x01\x65\x88\x84\x21")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    # ALAC-Weg als Vorgabe; die AAC-ELD-Tests schalten den Encoder selbst ein
    monkeypatch.setattr(session.eld, "available", lambda: False)
    monkeypatch.setattr(session, "_HEARTBEAT_INTERVAL", 0.05)
    monkeypatch.setattr(session, "_FEEDBACK_INTERVAL", 0.05)
    monkeypatch.setattr(audio, "SYNC_INTERVAL", 0.05)


def _mirror(rx: FakeReceiver, **kwargs) -> MirrorSession:
    s = MirrorSession("127.0.0.1", port=rx.port, pin_callback=lambda: rx.pin,
                      port_range=None, log=lambda _m: None, **kwargs)
    s.connect()
    s.setup(1920, 1080, audio=True)
    return s


def test_sound_follows_the_picture_and_arrives_intact():
    rx = FakeReceiver()
    s = _mirror(rx, latency_ms=150)
    try:
        assert s.audio is not None and not s.audio.rfc2198
        s.send_audio(PCM)                                  # vor dem ersten Bild: verworfen
        assert s.send_access_unit(IDR)
        second = bytes(reversed(PCM))
        s.send_audio(PCM + second[:100], local_ns=10_000_000_000)
        s.send_audio(second[100:])                        # Rest ergänzt den zweiten Rahmen
        assert wait_for(lambda: len(rx.audio_frames) == 2)
        assert wait_for(lambda: len(rx.audio_syncs) >= 2)
    finally:
        s.close()
        rx.close()
    assert rx.frame_errors == []
    (pt1, seq1, rtp1, f1), (_pt2, seq2, rtp2, f2) = rx.audio_frames
    assert (pt1, seq1, rtp1, seq2, rtp2) == (audio.PT_DATA, 1, FRAME_SAMPLES, 2, 2 * FRAME_SAMPLES)
    assert alac_decode(f1) == PCM and alac_decode(f2) == second
    first = rx.audio_syncs[0]
    latency = 150 * 44100 // 1000
    assert first[:2] == b"\x90\xd4"
    playhead, network, rtp_now = struct.unpack(">IQI", first[4:20])
    assert rtp_now == FRAME_SAMPLES and playhead == (FRAME_SAMPLES - latency) & 0xFFFFFFFF
    # Netzzeit = Zeit des ersten Werts mit NTP-Epoche
    assert network == session.compact(10_000_000_000) + (session.NTP_EPOCH_OFFSET << 32)
    assert rx.audio_syncs[1][:2] == b"\x80\xd4"                       # laufende Sync-Pakete


def test_lost_sound_is_sent_again_on_request():
    rx = FakeReceiver()
    s = _mirror(rx)
    try:
        assert s.send_access_unit(IDR)
        s.send_audio(PCM * 2)
        assert wait_for(lambda: len(rx.audio_frames) == 2)
        rx.request_audio(2, 2)
        assert wait_for(lambda: len(rx.audio_answers) == 2)
    finally:
        s.close()
        rx.close()
    again, expired = rx.audio_answers
    assert again[:4] == b"\x80\xd6\x00\x09"
    assert rx.open_audio_packet(again[4:])[1] == 2                   # Originalpaket Nr. 2
    assert expired == struct.pack(">BBHHH", 0x80, 0xD6, 9, 3, 0)


def test_rfc2198_receivers_get_red_packets_with_whole_frames():
    """Unkomprimierte ALAC-Rahmen (1416 Byte) passen nicht ins 10-Bit-Längenfeld
    von RFC 2198 und nicht zweimal in ein Datagramm: Das 0x61-Paket trägt dann
    nur den aktuellen Rahmen, verlorene kommen über die Nachforderung."""
    rx = FakeReceiver(features=FakeReceiver.LEGACY_FEATURES | (1 << 61))
    s = _mirror(rx)
    try:
        assert s.audio.rfc2198
        assert s.send_access_unit(IDR)
        s.send_audio(PCM * 3)
        assert wait_for(lambda: len(rx.audio_frames) == 3)
    finally:
        s.close()
        rx.close()
    pt, seq, rtp, payload = rx.audio_frames[2]
    assert pt == audio.PT_RED and seq == 3
    assert red_header_length(payload) == 1
    assert payload[1:] == alac_verbatim(PCM)
    assert len(rx.audio_frames[2][3]) + 12 + 16 + 8 <= audio.MAX_DATAGRAM


def test_ptp_sessions_announce_sound_on_the_receivers_timeline():
    rx = FakeReceiver(features=FakeReceiver.PTP_FEATURES, ptp=True, session_first=True)
    s = _mirror(rx)
    try:
        assert s.send_access_unit(IDR)
        s.send_audio(PCM)
        assert wait_for(lambda: rx.audio_syncs)
    finally:
        s.close()
        rx.close()
    sync = rx.audio_syncs[0]
    assert sync[1] == audio.PT_SYNC_PTP
    assert struct.unpack(">Q", sync[20:28])[0] == 0x4454424C54414B45


@pytest.mark.parametrize("knobs, features", [
    ({"no_audio_ports": True}, FakeReceiver.LEGACY_FEATURES),
    ({}, (FakeReceiver.LEGACY_FEATURES & ~(1 << 19)) | (1 << 21)),     # nur AAC-ELD, ohne fdk
])
def test_without_ports_or_a_common_format_mirroring_stays_silent(knobs, features):
    rx = FakeReceiver(features=features, **knobs)
    s = _mirror(rx)
    try:
        assert s.audio is None
        assert s.send_access_unit(IDR)
        s.send_audio(PCM)                                  # wird ignoriert
        assert wait_for(lambda: rx.frames)
    finally:
        s.close()
        rx.close()
    assert rx.audio_frames == []


def test_modern_receivers_get_sound_through_stream_connections():
    rx = FakeReceiver(features=FakeReceiver.LEGACY_FEATURES | (1 << 59))
    s = _mirror(rx)
    try:
        assert s.audio is not None
        assert s.send_access_unit(IDR)
        s.send_audio(PCM)
        assert wait_for(lambda: rx.audio_frames)
    finally:
        s.close()
        rx.close()
    descriptor = next(r for r in rx.setups if r.get("streams")
                      and r["streams"][0]["type"] == 96)["streams"][0]
    assert descriptor["streamConnections"]["streamConnectionTypeRTP"][
        "streamConnectionKeyUseStreamEncryptionKey"] is True


def test_a_closed_sender_sends_nothing_more():
    rx = FakeReceiver()
    s = _mirror(rx)
    sender = s.audio
    try:
        assert s.send_access_unit(IDR)
    finally:
        s.close()
        rx.close()
    sender.push(PCM)
    assert sender.frames_sent == 0
    sender._send(alac_verbatim(PCM), 0)                # Socket zu: still verworfen
    assert sender.frames_sent == 0


# -- Formatwahl -------------------------------------------------------------------

ALL_FORMATS = (1 << 18) | (1 << 19) | (1 << 20) | (1 << 21)     # wie LG/Roku (AirPlay 377.40)


@pytest.mark.parametrize("info, features, eld_ok, expected", [
    ({}, 0, True, audio.ALAC),                                        # keine Angabe
    ({}, ALL_FORMATS, True, audio.AAC_ELD),                           # LG: ELD bevorzugt
    ({}, ALL_FORMATS, False, audio.ALAC),                             # ohne libfdk-aac
    ({}, 1 << 21, False, None),                                       # nur ELD, ohne fdk
    ({}, 1 << 18, True, None),                                        # nur PCM
    ({"supportedFormats": {"screenStream": 0x40000}}, ALL_FORMATS, True, audio.ALAC),
    ({"supportedFormats": {"screenStream": 0x1440800}}, 0, True, audio.AAC_ELD),
    ({"supportedFormats": {"screenStream": "x"}}, 1 << 21, True, audio.ALAC),
])
def test_codec_choice(info, features, eld_ok, expected):
    assert audio.choose_codec(info, features, eld_ok) == expected


def test_screen_formats_from_feature_bits():
    assert audio.screen_formats({}, ALL_FORMATS) == 0x1440800


# -- AAC-ELD ----------------------------------------------------------------------

needs_fdk = pytest.mark.skipif(not REAL_ELD_AVAILABLE(), reason="libfdk-aac fehlt")


def _tone(frames: int, start: int = 0) -> bytes:
    import math
    values = (int(9000 * math.sin(2 * math.pi * 440 * (start + i) / 44100))
              for i in range(frames))
    return b"".join(struct.pack("<hh", v, -v) for v in values)


def _eld_decode(config: bytes, units: list[bytes]) -> list[bytes]:
    """Dekodiert rohe AAC-ELD-Access-Units mit dem FDK-Decoder (wie ein Empfänger)."""
    import ctypes

    lib = ctypes.CDLL("libfdk-aac.so.2")
    lib.aacDecoder_Open.restype = ctypes.c_void_p
    lib.aacDecoder_Open.argtypes = [ctypes.c_int, ctypes.c_uint]
    lib.aacDecoder_ConfigRaw.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p),
                                         ctypes.POINTER(ctypes.c_uint)]
    lib.aacDecoder_Fill.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p),
                                    ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
    lib.aacDecoder_DecodeFrame.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_uint]
    lib.aacDecoder_Close.argtypes = [ctypes.c_void_p]
    dec = lib.aacDecoder_Open(0, 1)                                    # TT_MP4_RAW
    try:
        conf = ctypes.c_char_p(config)
        assert lib.aacDecoder_ConfigRaw(dec, ctypes.byref(conf),
                                        ctypes.byref(ctypes.c_uint(len(config)))) == 0
        out = (ctypes.c_short * 4096)()
        pcm = []
        for unit in units:
            buf = ctypes.c_char_p(unit)
            left = ctypes.c_uint(len(unit))
            assert lib.aacDecoder_Fill(dec, ctypes.byref(buf),
                                       ctypes.byref(ctypes.c_uint(len(unit))),
                                       ctypes.byref(left)) == 0
            assert lib.aacDecoder_DecodeFrame(dec, out, 4096, 0) == 0
            pcm.append(bytes(out)[:audio.AAC_ELD.spf * 4])
        return pcm
    finally:
        lib.aacDecoder_Close(dec)


@needs_fdk
def test_eld_encoder_makes_decodable_frames():
    from app.mirror.airplay_stream import eld

    assert REAL_ELD_AVAILABLE()
    enc = eld.EldEncoder()
    try:
        assert enc.config[:2] == bytes.fromhex("f8e8")        # AOT 39 (ELD), 44,1 kHz
        units = [enc.encode(_tone(480, n * 480)) for n in range(20)]
    finally:
        enc.close()
    assert all(100 < len(u) < 600 for u in units)             # ≈ 256 kbit/s
    pcm = _eld_decode(enc.config, units)
    peak = max(abs(v) for v in struct.unpack(f"<{480 * 2}h", pcm[-1]))
    assert 7000 < peak < 11000                                 # der Ton kommt wieder heraus
    assert enc.encode(_tone(480)) == b""                       # geschlossen: nichts mehr
    with pytest.raises(ValueError):
        enc.encode(b"\0" * 10)


def test_eld_without_library(monkeypatch):
    from app.mirror.airplay_stream import eld

    monkeypatch.setattr(eld, "_lib", False)
    with pytest.raises(eld.EldError):
        eld.EldEncoder()
    assert not REAL_ELD_AVAILABLE()


@needs_fdk
def test_lg_like_receivers_get_aac_eld(monkeypatch):

    monkeypatch.setattr(session.eld, "available", lambda: True)
    rx = FakeReceiver(features=FakeReceiver.LEGACY_FEATURES | ALL_FORMATS)
    s = _mirror(rx)
    try:
        assert s.audio is not None and s.audio.codec == audio.AAC_ELD
        assert s.send_access_unit(IDR)
        s.send_audio(_tone(480 * 3 + 100))
        assert wait_for(lambda: len(rx.audio_frames) == 3)
    finally:
        s.close()
        rx.close()
    descriptor = next(r for r in rx.setups if r.get("streams")
                      and r["streams"][0]["type"] == 96)["streams"][0]
    assert (descriptor["ct"], descriptor["spf"], descriptor["audioFormat"]) == (8, 480, 0x1000000)
    assert [(seq, rtp) for _pt, seq, rtp, _f in rx.audio_frames] == [(1, 480), (2, 960), (3, 1440)]
    pcm = _eld_decode(bytes.fromhex("f8e85000"), [f for *_x, f in rx.audio_frames])
    assert len(pcm) == 3
    assert s._encoder.encode(_tone(480)) == b""                # mit der Sitzung geschlossen


def test_empty_encoder_output_keeps_the_clock_running():
    sent = []

    class Sock:
        def sendto(self, packet, addr):
            sent.append(packet)

        def close(self):
            pass

    outputs = iter([b"", b"x" * 10])
    sender = audio.AudioSender(Sock(), Sock(), ("h", 1), ("h", 2), KEY, latency_samples=0,
                               rfc2198=False, timing="NTP", clock=lambda _n: (0, 0),
                               now=lambda: 0, codec=audio.AAC_ELD,
                               encode=lambda _pcm: next(outputs))
    sender.push(_tone(960))
    data = [p for p in sent if p[1] == audio.PT_DATA]
    assert len(data) == 1 and struct.unpack(">I", data[0][4:8])[0] == 960


def test_eld_unavailable_during_setup_leaves_mirroring_silent(monkeypatch):
    from app.mirror.airplay_stream import eld

    monkeypatch.setattr(session.eld, "available", lambda: True)

    def broken():
        raise eld.EldError("kaputt")

    monkeypatch.setattr(session.eld, "EldEncoder", broken)
    rx = FakeReceiver(features=FakeReceiver.LEGACY_FEATURES | ALL_FORMATS)
    s = _mirror(rx)
    try:
        assert s.audio is None
        assert s.send_access_unit(IDR)
    finally:
        s.close()
        rx.close()


class _FakeFdk:
    """Steht für libfdk-aac, um jede Fehlerantwort durchzuspielen."""

    def __init__(self, **fail):
        self.fail = fail
        self.closed = 0

    def aacEncOpen(self, handle, _mods, _channels):  # noqa: N802
        if self.fail.get("open"):
            return 0x20
        handle._obj.value = 1
        return 0

    def aacEncoder_SetParam(self, _h, param, _value):  # noqa: N802
        return 0x30 if self.fail.get("param") == param else 0

    def aacEncInfo(self, _h, info):  # noqa: N802
        if self.fail.get("info"):
            return 0x40
        info._obj.head[4] = self.fail.get("frame", 480)
        return 0

    def aacEncEncode(self, _h, in_desc, _out, _args, out_args):  # noqa: N802
        if in_desc is None:
            return 0x60 if self.fail.get("init") else 0
        if self.fail.get("encode"):
            return 0x80
        out_args._obj.numOutBytes = self.fail.get("size", 4)
        return 0

    def aacEncClose(self, handle):  # noqa: N802
        self.closed += 1
        handle._obj.value = None
        return 0


@pytest.mark.parametrize("fail", [{"open": True}, {"param": 0x0100}, {"init": True},
                                  {"info": True}, {"frame": 512}])
def test_eld_encoder_refuses_unusable_setups(monkeypatch, fail):
    from app.mirror.airplay_stream import eld

    fake = _FakeFdk(**fail)
    monkeypatch.setattr(eld, "_lib", fake)
    with pytest.raises(eld.EldError):
        eld.EldEncoder()
    assert fake.closed == (0 if "open" in fail else 1)


@pytest.mark.parametrize("fail", [{"encode": True}, {"size": -1}, {"size": 99999}])
def test_eld_encoder_reports_broken_frames(monkeypatch, fail):
    from app.mirror.airplay_stream import eld

    monkeypatch.setattr(eld, "_lib", _FakeFdk(**fail))
    enc = eld.EldEncoder()
    with pytest.raises(eld.EldError):
        enc.encode(_tone(480))


def test_eld_library_lookup(monkeypatch):
    from app.mirror.airplay_stream import eld

    tried = []

    def cdll(name):
        tried.append(name)
        raise OSError(name)

    monkeypatch.setattr(eld, "_lib", None)
    monkeypatch.setattr(eld.ctypes, "CDLL", cdll)
    monkeypatch.setattr(eld.ctypes.util, "find_library", lambda _n: "libfdk-aac.so.9")
    assert eld._library() is None
    assert tried == [*eld._LIBRARY_NAMES, "libfdk-aac.so.9"]
