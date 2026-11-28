"""Die Verzögerung, die ein Cast-Receiver meldet, steht im Journal."""

import struct

from app.mirror.native import AUDIO_SSRC, VIDEO_SSRC, NativeMirrorEngine


def _feedback(media_ssrc: int, delay_ms: int) -> bytes:
    body = struct.pack("!II", 1, media_ssrc) + b"CAST" + struct.pack("!BBH", 0, 0, delay_ms)
    return struct.pack("!BBH", 0x8F, 206, len(body) // 4) + body


def _engine() -> NativeMirrorEngine:
    return NativeMirrorEngine(None, None, {"mirror_target_delay_ms": 150})


def test_logs_each_new_delay_once(capsys):
    engine = _engine()
    engine._target_delay = 150
    engine._clock_offset = -0.012
    engine._note_playout_delay(VIDEO_SSRC, 400)
    engine._note_playout_delay(VIDEO_SSRC, 400)
    engine._note_playout_delay(AUDIO_SSRC, 400)
    engine._note_playout_delay(VIDEO_SSRC, 150)
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "[native] Receiver spielt Bild mit 400 ms Verzögerung ab "
        "(angeboten 150 ms, Uhrversatz -12 ms)",
        "[native] Receiver spielt Ton mit 400 ms Verzögerung ab "
        "(angeboten 150 ms, Uhrversatz -12 ms)",
        "[native] Receiver spielt Bild mit 150 ms Verzögerung ab "
        "(angeboten 150 ms, Uhrversatz -12 ms)",
    ]


class _Socket:
    def __init__(self, engine, packets):
        self.engine = engine
        self.packets = list(packets)

    def settimeout(self, _seconds):
        pass

    def recvfrom(self, _size):
        if not self.packets:
            self.engine._running = False
            raise TimeoutError
        return self.packets.pop(0), ("192.0.2.5", 0)


def test_feedback_without_losses_still_reports_the_delay(capsys, monkeypatch):
    engine = _engine()
    resent = []
    monkeypatch.setattr(engine, "_retransmit", lambda *a: resent.append(a))
    engine._sock = _Socket(engine, [_feedback(VIDEO_SSRC, 900)])
    engine._running = True
    engine._rx_loop()
    assert "Bild mit 900 ms Verzögerung" in capsys.readouterr().out
    assert resent == []
