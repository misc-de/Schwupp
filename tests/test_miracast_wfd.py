"""Miracast: WFD-Element, Formate des Empfängers und unsere Auswahl (M3/M4)."""
from __future__ import annotations

import pytest

from app.mirror.miracast_stream import wfd

SINK_FORMATS = ("40 00 02 10 0001FFFF 3FFFFFFF 00000FFF 00 0000 0000 11 none none, "
                "01 10 0001FFFF 3FFFFFFF 00000FFF 00 0000 0000 11 none none")


# -- WFD-Element ---------------------------------------------------------------------

def test_our_element_says_source_available_on_the_control_port():
    ie = wfd.device_info_ie()
    assert ie.hex() == "00000600101c440032"
    info = wfd.parse_device_info(ie)
    assert info == wfd.DeviceInfo(wfd.DEVICE_SOURCE, True, 7236)
    assert not info.is_sink


@pytest.mark.parametrize(("kind", "sink"), [(wfd.DEVICE_PRIMARY_SINK, True),
                                            (wfd.DEVICE_DUAL_ROLE, True),
                                            (wfd.DEVICE_SECONDARY_SINK, False)])
def test_only_sinks_with_a_picture_count(kind, sink):
    info = wfd.parse_device_info(wfd.device_info_ie(kind))
    assert info.is_sink is sink


def test_device_info_is_found_behind_other_subelements():
    other = bytes([7, 0, 2, 0xAA, 0xBB])
    busy = bytes.fromhex("0000060001" + "1c44" + "0032")   # Sink, Sitzung nicht frei
    info = wfd.parse_device_info(other + busy)
    assert info.device_type == wfd.DEVICE_PRIMARY_SINK and not info.available


@pytest.mark.parametrize("ies", [b"", b"\x00\x00", bytes.fromhex("000006001101"),
                                 bytes([7, 0, 2, 1, 2])])
def test_broken_or_missing_device_info_is_none(ies):
    assert wfd.parse_device_info(ies) is None


# -- Parameter des Empfängers ----------------------------------------------------------

def test_parameters_are_split_into_lower_case_names():
    params = wfd.parse_parameters("WFD_Audio_Codecs: AAC 00000001 00\r\nkaputt\r\n: x\r\n")
    assert params == {"wfd_audio_codecs": "AAC 00000001 00"}


def test_video_formats_list_every_codec():
    codecs = wfd.parse_video_formats(SINK_FORMATS)
    assert [(c.profile, c.level) for c in codecs] == [(2, 0x10), (1, 0x10)]
    assert codecs[1].cea == 0x0001FFFF and codecs[1].frame_skipping


@pytest.mark.parametrize("value", ["", "none", "00 00", "00 00 01 10 zz 0 0 00 0000 0000 00",
                                   "00 00 01 10 1"])
def test_unreadable_video_formats_are_empty(value):
    assert wfd.parse_video_formats(value) == []


def test_audio_modes_per_codec():
    value = "LPCM 00000003 00, AAC 00000001 00, AAC zz 00, AC3"
    assert wfd.parse_audio_modes(value) == wfd.AAC_48K_STEREO
    assert wfd.parse_audio_modes(value, "LPCM") == 3
    assert wfd.parse_audio_modes("none") == 0


def test_rtp_ports():
    assert wfd.parse_rtp_ports("RTP/AVP/UDP;unicast 19000 0 mode=play") == (19000, 0)
    for bad in ("", "TCP 1 2", "RTP/AVP/UDP;unicast x 0 mode=play",
                "RTP/AVP/UDP;unicast 0 0 mode=play", "RTP/AVP/UDP;unicast 70000 0 mode=play"):
        with pytest.raises(wfd.WfdError):
            wfd.parse_rtp_ports(bad)


# -- Auswahl ---------------------------------------------------------------------------

def test_levels_of_the_cea_modes():
    by_index = {m.index: m.level for m in wfd.CEA_MODES}
    assert by_index[0] == by_index[5] == by_index[15] == wfd.LEVEL_31      # bis 720p30
    assert by_index[6] == by_index[11] == wfd.LEVEL_32                    # 720p50/60
    assert by_index[7] == by_index[12] == by_index[16] == wfd.LEVEL_40    # 1080p bis 30
    assert by_index[8] == by_index[13] == wfd.LEVEL_42                    # 1080p50/60


def test_baseline_with_the_highest_level_wins():
    low = wfd.VideoCodec(wfd.PROFILE_CBP, wfd.LEVEL_31, 0xFF, False)
    high = wfd.VideoCodec(wfd.PROFILE_CBP, wfd.LEVEL_42, 0xFF, False)
    chp = wfd.VideoCodec(wfd.PROFILE_CHP, wfd.LEVEL_42, 0xFF, False)
    assert wfd.choose_codec([chp, low, high]) is high
    assert wfd.choose_codec([chp]) is chp            # gegen die Regel: das, was da ist
    with pytest.raises(wfd.WfdError):
        wfd.choose_codec([])


def _codec(cea: int = 0x1FFFF, level: int = wfd.LEVEL_42) -> wfd.VideoCodec:
    return wfd.VideoCodec(wfd.PROFILE_CBP, level, cea, False)


@pytest.mark.parametrize(("height", "fps", "expected"), [
    (1080, 30, (1920, 1080, 30)),
    (1080, 60, (1920, 1080, 60)),
    (720, 30, (1280, 720, 30)),
    (2160, 30, (1920, 1080, 30)),        # 4K gibt es hier nicht: das größte darunter
    (1080, 20, (1920, 1080, 24)),        # nichts bis 20 Bilder: das langsamste
])
def test_mode_follows_height_and_frame_rate(height, fps, expected):
    mode = wfd.choose_mode(_codec(), height, fps)
    assert (mode.width, mode.height, mode.fps) == expected


def test_mode_stays_within_the_level_of_the_sink():
    mode = wfd.choose_mode(_codec(level=wfd.LEVEL_31), 1080, 30)
    assert (mode.height, mode.fps) == (720, 30)


def test_mode_above_the_wish_when_nothing_is_below():
    only_720p60 = 1 << 6
    mode = wfd.choose_mode(_codec(cea=only_720p60), 480, 30)
    assert (mode.height, mode.fps) == (720, 60)


def test_mode_falls_back_to_640x480():
    assert wfd.choose_mode(_codec(cea=1 << 2), 1080, 30) is wfd.FALLBACK_MODE  # nur 480i


def test_selection_from_the_m3_answer():
    params = {"wfd_video_formats": SINK_FORMATS,
              "wfd_audio_codecs": "LPCM 00000003 00, AAC 00000001 00",
              "wfd_client_rtp_ports": "RTP/AVP/UDP;unicast 19000 0 mode=play"}
    sel = wfd.select(params, 1080, 30, audio=True)
    assert (sel.mode.height, sel.level, sel.audio, sel.rtp_port) == \
        (1080, wfd.LEVEL_40, True, 19000)
    assert sel.level_name == "4" and sel.max_kbps == 20000 and sel.frame_skipping
    assert not wfd.select(params, 1080, 30, audio=False).audio
    params["wfd_audio_codecs"] = "LPCM 00000003 00"
    assert not wfd.select(params, 1080, 30, audio=True).audio        # LPCM nehmen wir nicht


def test_m4_names_exactly_one_codec_and_mode():
    sel = wfd.Selection(wfd.CEA_MODES[7], wfd.LEVEL_40, True, True, 19000, 0)
    assert wfd.video_format_line(sel) == \
        "38 00 01 04 00000080 00000000 00000000 00 0000 0000 01 none none"
    body = wfd.set_parameters(sel, "192.168.49.10")
    assert body.splitlines() == [
        "wfd_video_formats: 38 00 01 04 00000080 00000000 00000000 00 0000 0000 01 none none",
        "wfd_audio_codecs: AAC 00000001 00",
        "wfd_presentation_URL: rtsp://192.168.49.10/wfd1.0/streamid=0 none",
        "wfd_client_rtp_ports: RTP/AVP/UDP;unicast 19000 0 mode=play",
    ]
    silent = wfd.Selection(wfd.CEA_MODES[5], wfd.LEVEL_31, False, False, 1, 2)
    assert wfd.audio_codec_line(silent) == "none"
    assert " 00 none none" in wfd.video_format_line(silent)


def test_query_and_trigger_bodies():
    assert wfd.query_body() == "wfd_video_formats\r\nwfd_audio_codecs\r\nwfd_client_rtp_ports\r\n"
    assert wfd.trigger_body("SETUP") == "wfd_trigger_method: SETUP\r\n"
