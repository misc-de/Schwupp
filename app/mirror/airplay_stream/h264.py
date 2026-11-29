"""H.264 für den AirPlay-Videostrom: Annex B → AVCC und die avcC-Konfiguration.

Der Encoder liefert je Bild eine Zugriffseinheit im Annex-B-Format
(Startcodes). AirPlay will dagegen NAL-Einheiten mit 4-Byte-Längenpräfix (AVCC)
und SPS/PPS getrennt davon als eigenes, unverschlüsseltes Konfigurationspaket.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

NAL_SLICE_IDR = 5
NAL_SPS = 7
NAL_PPS = 8
NAL_AUD = 9


def split_annexb(data: bytes) -> list[bytes]:
    """NAL-Einheiten ohne Startcodes (3 oder 4 Byte) in Reihenfolge."""
    units: list[bytes] = []
    i, n = 0, len(data)
    start = -1
    while i + 3 <= n:
        if data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 1:
            if start >= 0:
                units.append(data[start:i].rstrip(b"\x00") if i > start else b"")
            i += 3
            start = i
            continue
        i += 1
    if start >= 0 and start < n:
        units.append(data[start:])
    return [u for u in units if u]


def avcc_config(sps: bytes, pps: bytes) -> bytes:
    """avcC-Eintrag (ein SPS, ein PPS, 4-Byte-Längen) plus 4-Byte-Anhang.

    Den Anhang (0x02 0 0 0) schicken echte Sender mit; Empfänger, die ihn
    erwarten, werten das Paket sonst als unvollständig.
    """
    if len(sps) < 4 or not pps:
        raise ValueError("SPS/PPS unvollständig")
    return (bytes((1, sps[1], sps[2], sps[3], 0xFF, 0xE1)) + struct.pack(">H", len(sps)) + sps
            + b"\x01" + struct.pack(">H", len(pps)) + pps + b"\x02\x00\x00\x00")


# Profile, deren SPS chroma_format_idc, Bittiefen und Skalierungslisten tragen
_HIGH_PROFILES = frozenset((100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135))


class _Bits:
    """Liest die RBSP eines SPS Bit für Bit (Exp-Golomb wie in H.264 7.2)."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def u(self, n: int) -> int:
        value = 0
        for _ in range(n):
            if self.pos >= len(self.data) * 8:
                raise ValueError("SPS zu kurz")
            value = (value << 1) | ((self.data[self.pos >> 3] >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while not self.u(1):
            zeros += 1
            if zeros > 31:
                raise ValueError("SPS kaputt")
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _unescape(nal: bytes) -> bytes:
    """Emulationsschutz (00 00 03) entfernen: NAL-Einheit → RBSP."""
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def _escape(rbsp: bytes) -> bytes:
    """RBSP → NAL-Einheit: 03 nach zwei Nullen, wenn 00–03 folgt."""
    out = bytearray()
    zeros = 0
    for b in rbsp:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def _skip_scaling_list(r: _Bits, size: int) -> None:
    last = nxt = 8
    for _ in range(size):
        if nxt:
            nxt = (last + r.se()) % 256
        last = nxt or last


def _skip_to_vui_flag(r: _Bits) -> None:
    """Liest ein SPS (ohne NAL-Kopf) bis vor vui_parameters_present_flag."""
    profile = r.u(8)
    r.u(16)                                   # Einschränkungen, Level
    r.ue()                                    # seq_parameter_set_id
    if profile in _HIGH_PROFILES:
        chroma = r.ue()
        if chroma == 3:
            r.u(1)
        r.ue()
        r.ue()                                # Bittiefen
        r.u(1)
        if r.u(1):                            # seq_scaling_matrix_present_flag
            for i in range(12 if chroma == 3 else 8):
                if r.u(1):
                    _skip_scaling_list(r, 16 if i < 6 else 64)
    r.ue()                                    # log2_max_frame_num_minus4
    poc_type = r.ue()
    if poc_type == 0:
        r.ue()
    elif poc_type == 1:
        r.u(1)
        r.se()
        r.se()
        for _ in range(r.ue()):
            r.se()
    r.ue()                                    # max_num_ref_frames
    r.u(1)
    r.ue()
    r.ue()                                    # Breite, Höhe in Makroblöcken
    if not r.u(1):                            # frame_mbs_only_flag
        r.u(1)
    r.u(1)
    if r.u(1):                                # frame_cropping_flag
        for _ in range(4):
            r.ue()


def _bits_of(data: bytes, start: int, end: int) -> str:
    return "".join(str((data[i >> 3] >> (7 - (i & 7))) & 1) for i in range(start, end))


def with_full_range(sps: bytes) -> bytes:
    """Dasselbe SPS mit ``video_full_range_flag`` = 1 (Werte 0–255 statt 16–235).

    MediaTeks Encoder (Plinius) kennzeichnet seinen Strom immer als begrenzten
    Bereich, gleich was hineingeht. Fehlt im SPS die Angabe, kommt sie dazu (Format
    „nicht angegeben“, ohne Farbbeschreibung); fehlt der VUI-Teil ganz, ein
    kleinster mit nur ihr. Ein SPS, das sich nicht lesen lässt, bleibt, wie es ist.
    """
    try:
        rbsp = _unescape(sps)
        r = _Bits(rbsp[1:])
        _skip_to_vui_flag(r)
        bit_len = (len(rbsp) - 1) * 8
        payload = r.data
        stop = bit_len - 1                    # rbsp_stop_one_bit: letzte 1
        while stop >= r.pos and not (payload[stop >> 3] >> (7 - (stop & 7))) & 1:
            stop -= 1
        if stop < r.pos:
            raise ValueError("SPS ohne Abschluss")
        head = _bits_of(payload, 0, r.pos)
        if not r.u(1):                        # ohne VUI: eine mit nur dem Signaltyp
            # vui da, kein Seitenverhältnis/Overscan, Signaltyp (Format 5, voll, ohne
            # Farbangabe), dann ohne Chroma-Lage, Zeit, HRD, pic_struct, Einschränkungen
            bits = head + "1" + "0" + "0" + "1" + "101" + "1" + "0" + "000000"
        else:
            if r.u(1) and r.u(8) == 255:      # aspect_ratio_info
                r.u(32)
            if r.u(1):                        # overscan_info
                r.u(1)
            if r.u(1):                        # video_signal_type_present_flag
                r.u(3)
                cut = r.pos
                bits = _bits_of(payload, 0, cut) + "1" + _bits_of(payload, cut + 1, stop)
            else:
                cut = r.pos
                bits = (_bits_of(payload, 0, cut - 1) + "1" + "101" + "1" + "0"
                        + _bits_of(payload, cut, stop))
    except (ValueError, IndexError):
        return sps
    bits += "1"
    bits += "0" * (-len(bits) % 8)
    body = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
    return sps[:1] + _escape(body)


@dataclass
class Frame:
    payload: bytes = b""     # AVCC, ohne Parametersätze
    keyframe: bool = False
    has_picture: bool = False


@dataclass
class Packetizer:
    """Zerlegt Zugriffseinheiten und merkt sich, wann SPS/PPS neu zu senden sind."""

    sps: bytes = b""
    pps: bytes = b""
    _sent: tuple[bytes, bytes] = field(default=(b"", b""))
    primed: bool = False
    # SPS als vollen Bereich kennzeichnen (die Bilder kommen dann in 0–255)
    full_range: bool = False

    def packetize(self, access_unit: bytes) -> Frame:
        frame = Frame()
        payload = bytearray()
        for nal in split_annexb(access_unit):
            nal_type = nal[0] & 0x1F
            if nal_type == NAL_SPS:
                self.sps = with_full_range(nal) if self.full_range else nal
                continue
            if nal_type == NAL_PPS:
                self.pps = nal
                continue
            if nal_type == NAL_AUD:
                continue
            if 1 <= nal_type <= 5:
                frame.has_picture = True
            if nal_type == NAL_SLICE_IDR:
                frame.keyframe = True
            payload += struct.pack(">I", len(nal)) + nal
        frame.payload = bytes(payload)
        return frame

    def ready(self, frame: Frame) -> bool:
        """Gesendet wird erst ab einem Schlüsselbild mit bekannten SPS/PPS."""
        return frame.has_picture and (
            self.primed or (frame.keyframe and bool(self.sps) and bool(self.pps)))

    def needs_config(self) -> bool:
        return not self.primed or (self.sps, self.pps) != self._sent

    def config(self) -> bytes:
        return avcc_config(self.sps, self.pps)

    def configured(self) -> None:
        self._sent = (self.sps, self.pps)
        self.primed = True
