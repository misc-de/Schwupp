"""Wi-Fi Display (Miracast): Geräteangaben, Formate und Parameter.

Ein Miracast-Empfänger (Fire TV, viele Fernseher, Windows-PCs) meldet sich
über Wi-Fi Direct mit einem WFD-Informationselement: Gerätetyp, ob er gerade
frei ist, und an welchem Port seine Gegenseite den Steuerkanal öffnet. Den
Rest handeln Sender und Empfänger über RTSP aus (``wfd_video_formats``,
``wfd_audio_codecs`` …); die Werte sind Hex-Bitmasken aus der Wi-Fi-Display-
Spezifikation 1.0. Hier steht nur, was das Spiegeln braucht: H.264 im
Constrained-Baseline-Profil (das jeder Empfänger können muss), Bildformate der
CEA-Tabelle und AAC-Ton mit 48 kHz in Stereo.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from ...i18n import t

# Port unseres Steuerkanals: steht im WFD-Element, der Empfänger verbindet sich dorthin
CONTROL_PORT = 7236
# Höchster Durchsatz in Mbit/s, den das Element nennt (Empfänger planen danach nicht)
MAX_THROUGHPUT_MBPS = 50

# Unterelemente des WFD-Informationselements
SUBELEMENT_DEVICE_INFO = 0

# WFD Device Information, Bits 1:0 = Gerätetyp, Bits 5:4 = Sitzung möglich
DEVICE_SOURCE = 0
DEVICE_PRIMARY_SINK = 1
DEVICE_SECONDARY_SINK = 2
DEVICE_DUAL_ROLE = 3
SESSION_AVAILABLE = 1

# Profil- und Level-Bits in wfd_video_formats
PROFILE_CBP = 0x01          # Constrained Baseline: muss jeder Empfänger können
PROFILE_CHP = 0x02          # Constrained High
LEVEL_31, LEVEL_32, LEVEL_40, LEVEL_41, LEVEL_42 = 0x01, 0x02, 0x04, 0x08, 0x10

# Level-Bit -> Angabe für die H.264-Caps in GStreamer
LEVEL_NAMES = {LEVEL_31: "3.1", LEVEL_32: "3.2", LEVEL_40: "4", LEVEL_41: "4.1",
               LEVEL_42: "4.2"}
# Höchste Bitrate je Level (Baseline, kbit/s): mehr darf der Sender nicht schicken
LEVEL_MAX_KBPS = {LEVEL_31: 14000, LEVEL_32: 20000, LEVEL_40: 20000, LEVEL_41: 50000,
                  LEVEL_42: 50000}

# AAC-Modi: Bit 0 = 48 kHz, 2 Kanäle
AAC_48K_STEREO = 0x00000001


@dataclass(frozen=True)
class Mode:
    """Ein Bildformat der CEA-Tabelle."""

    index: int          # Bitnummer in der CEA-Maske
    width: int
    height: int
    fps: int
    interlaced: bool = False

    @property
    def bit(self) -> int:
        return 1 << self.index

    @property
    def level(self) -> int:
        """Kleinstes H.264-Level, das dieses Format trägt."""
        pixels_per_s = self.width * self.height * self.fps
        if pixels_per_s <= 1280 * 720 * 30:
            return LEVEL_31
        if pixels_per_s <= 1280 * 720 * 60 and self.height <= 720:
            return LEVEL_32
        if pixels_per_s <= 1920 * 1080 * 30:
            return LEVEL_40
        return LEVEL_42


# Tabelle der CEA-Formate (Wi-Fi Display 1.0, Bit 0 bis 16)
CEA_MODES = (
    Mode(0, 640, 480, 60), Mode(1, 720, 480, 60), Mode(2, 720, 480, 60, True),
    Mode(3, 720, 576, 50), Mode(4, 720, 576, 50, True), Mode(5, 1280, 720, 30),
    Mode(6, 1280, 720, 60), Mode(7, 1920, 1080, 30), Mode(8, 1920, 1080, 60),
    Mode(9, 1920, 1080, 60, True), Mode(10, 1280, 720, 25), Mode(11, 1280, 720, 50),
    Mode(12, 1920, 1080, 25), Mode(13, 1920, 1080, 50), Mode(14, 1920, 1080, 50, True),
    Mode(15, 1280, 720, 24), Mode(16, 1920, 1080, 24),
)
# 640×480 mit 60 Bildern: muss jeder Empfänger können
FALLBACK_MODE = CEA_MODES[0]


class WfdError(Exception):
    """Der Empfänger sagt etwas, womit sich nicht spiegeln lässt."""


# -- WFD-Informationselement ------------------------------------------------------

def device_info_ie(device_type: int = DEVICE_SOURCE, port: int = CONTROL_PORT,
                   throughput: int = MAX_THROUGHPUT_MBPS) -> bytes:
    """WFD-Element mit dem Unterelement Device Information (für NetworkManager)."""
    info = device_type & 0x3 | SESSION_AVAILABLE << 4
    return struct.pack(">BHHHH", SUBELEMENT_DEVICE_INFO, 6, info, port, throughput)


@dataclass(frozen=True)
class DeviceInfo:
    device_type: int
    available: bool
    port: int

    @property
    def is_sink(self) -> bool:
        """Zeigt dieses Gerät Bilder? (Zweitempfänger nehmen nur Ton)"""
        return self.device_type in (DEVICE_PRIMARY_SINK, DEVICE_DUAL_ROLE)


def parse_device_info(ies: bytes) -> DeviceInfo | None:
    """Device Information aus den WFD-Elementen eines Geräts, sonst None.

    *ies* sind die Unterelemente, wie NetworkManager sie je Gegenstelle liefert
    (``WfdIEs``): je 1 Byte Kennung, 2 Byte Länge, Inhalt.
    """
    pos = 0
    while pos + 3 <= len(ies):
        ident, length = ies[pos], struct.unpack_from(">H", ies, pos + 1)[0]
        body = ies[pos + 3:pos + 3 + length]
        if len(body) < length:
            return None
        if ident == SUBELEMENT_DEVICE_INFO and length >= 6:
            info, port, _throughput = struct.unpack_from(">HHH", body)
            return DeviceInfo(info & 0x3, (info >> 4) & 0x3 == SESSION_AVAILABLE, port)
        pos += 3 + length
    return None


# -- Parameter des Empfängers (Antwort auf M3) ---------------------------------------

def parse_parameters(body: str) -> dict[str, str]:
    """``name: wert``-Zeilen eines text/parameters-Rumpfs (Namen klein)."""
    params: dict[str, str] = {}
    for line in body.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip():
            params[name.strip().lower()] = value.strip()
    return params


@dataclass(frozen=True)
class VideoCodec:
    profile: int
    level: int
    cea: int
    frame_skipping: bool


def parse_video_formats(value: str) -> list[VideoCodec]:
    """H.264-Angaben aus ``wfd_video_formats`` (``none`` = Empfänger ohne Bild).

    Aufbau: ``<native> <bevorzugt> <codec>[, <codec>]*``, jeder Codec ``<profil>
    <level> <CEA> <VESA> <HH> <latenz> <min-slice> <slice-enc> <frc> <max-h> <max-v>``.
    Unlesbare Einträge fallen weg.
    """
    value = value.strip()
    if not value or value.lower() == "none":
        return []
    parts = value.split(None, 2)
    if len(parts) < 3:
        return []
    codecs: list[VideoCodec] = []
    for desc in parts[2].split(","):
        fields = desc.split()
        if len(fields) < 9:
            continue
        try:
            profile, level, cea = (int(f, 16) for f in fields[:3])
            frc = int(fields[8], 16)
        except ValueError:
            continue
        codecs.append(VideoCodec(profile, level, cea, bool(frc & 0x1)))
    return codecs


def parse_audio_modes(value: str, codec: str = "AAC") -> int:
    """Modus-Bitmaske eines Ton-Codecs aus ``wfd_audio_codecs`` (0 = nicht genannt)."""
    modes = 0
    for desc in value.split(","):
        fields = desc.split()
        if len(fields) >= 2 and fields[0].upper() == codec:
            try:
                modes |= int(fields[1], 16)
            except ValueError:
                continue
    return modes


def parse_rtp_ports(value: str) -> tuple[int, int]:
    """(RTP-Port, zweiter Port) aus ``wfd_client_rtp_ports``."""
    fields = value.split()
    if len(fields) < 3 or not fields[0].upper().startswith("RTP/AVP/UDP"):
        raise WfdError(t("miracast.no_rtp_port"))
    try:
        first, second = int(fields[1]), int(fields[2])
    except ValueError as exc:
        raise WfdError(t("miracast.no_rtp_port")) from exc
    if not 0 < first < 65536:
        raise WfdError(t("miracast.no_rtp_port"))
    return first, second


# -- Auswahl ------------------------------------------------------------------------

@dataclass(frozen=True)
class Selection:
    """Was der Sender schickt: Format, Level, Ton."""

    mode: Mode
    level: int
    frame_skipping: bool
    audio: bool
    rtp_port: int
    rtp_port2: int

    @property
    def level_name(self) -> str:
        return LEVEL_NAMES[self.level]

    @property
    def max_kbps(self) -> int:
        return LEVEL_MAX_KBPS[self.level]


def choose_codec(codecs: list[VideoCodec]) -> VideoCodec:
    """Der Eintrag mit Constrained Baseline, bei mehreren der mit dem höchsten Level.

    Nennt ein Empfänger kein Baseline (gegen die Spezifikation), nimmt er den
    ersten Eintrag – ein Baseline-Strom ist auch für High lesbar.
    """
    baseline = [c for c in codecs if c.profile & PROFILE_CBP]
    if baseline:
        return max(baseline, key=lambda c: c.level)
    if codecs:
        return codecs[0]
    raise WfdError(t("miracast.no_video_format"))


def choose_mode(codec: VideoCodec, height: int, fps: int) -> Mode:
    """Bildformat für die gewünschte Höhe und Bildrate, das der Empfänger kann.

    Bevorzugt das größte Format bis zur gewünschten Höhe, dann die höchste
    Bildrate bis zur gewünschten. Liegt alles darüber, das kleinste. Ohne
    Treffer bleibt 640×480, das jeder Empfänger können muss.
    """
    usable = [m for m in CEA_MODES
              if not m.interlaced and codec.cea & m.bit and m.level <= max(codec.level, LEVEL_31)]
    if not usable:
        return FALLBACK_MODE
    below = [m for m in usable if m.height <= height]
    if below:
        top = max(m.height for m in below)
        same = [m for m in below if m.height == top]
        slower = [m for m in same if m.fps <= fps]
        return max(slower, key=lambda m: m.fps) if slower else min(same, key=lambda m: m.fps)
    return min(usable, key=lambda m: (m.height, m.fps))


def select(params: dict[str, str], height: int, fps: int, audio: bool) -> Selection:
    """Format, Level und Ton aus der Antwort des Empfängers auf M3."""
    codec = choose_codec(parse_video_formats(params.get("wfd_video_formats", "")))
    mode = choose_mode(codec, height, fps)
    port, port2 = parse_rtp_ports(params.get("wfd_client_rtp_ports", ""))
    with_audio = audio and bool(parse_audio_modes(params.get("wfd_audio_codecs", ""))
                                & AAC_48K_STEREO)
    return Selection(mode, mode.level, codec.frame_skipping, with_audio, port, port2)


# -- Unsere Angaben (M4) ---------------------------------------------------------------

def video_format_line(selection: Selection) -> str:
    """``wfd_video_formats`` für M4: genau ein Codec, genau ein Format."""
    native = selection.mode.index << 3          # Tabelle 0 = CEA
    frc = 1 if selection.frame_skipping else 0
    return (f"{native:02X} 00 {PROFILE_CBP:02X} {selection.level:02X} "
            f"{selection.mode.bit:08X} 00000000 00000000 00 0000 0000 {frc:02X} none none")


def audio_codec_line(selection: Selection) -> str:
    return f"AAC {AAC_48K_STEREO:08X} 00" if selection.audio else "none"


def set_parameters(selection: Selection, local_host: str) -> str:
    """Rumpf von M4."""
    lines = [
        f"wfd_video_formats: {video_format_line(selection)}",
        f"wfd_audio_codecs: {audio_codec_line(selection)}",
        f"wfd_presentation_URL: rtsp://{local_host}/wfd1.0/streamid=0 none",
        f"wfd_client_rtp_ports: RTP/AVP/UDP;unicast {selection.rtp_port} "
        f"{selection.rtp_port2} mode=play",
    ]
    return "\r\n".join(lines) + "\r\n"


# Was M3 abfragt: genau die Pflichtangaben
QUERY_PARAMETERS = ("wfd_video_formats", "wfd_audio_codecs", "wfd_client_rtp_ports")


def query_body() -> str:
    return "\r\n".join(QUERY_PARAMETERS) + "\r\n"


def trigger_body(method: str) -> str:
    return f"wfd_trigger_method: {method}\r\n"
