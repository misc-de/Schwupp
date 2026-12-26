"""Miracast-Engine: Ablauf, Pipelines, Wünsche des Empfängers und ein echter Durchlauf.

Der echte Durchlauf schickt ein Testbild und stillen Testton durch GStreamer
(H.264, AAC, MPEG-TS) per RTP an ``_miracast_sink.FakeSink`` auf 127.0.0.1;
Bildschirm, Systemton und PipeWire bleiben unberührt.
"""
from __future__ import annotations

import socket

import pytest

from app.i18n import t
from app.mirror import miracast
from app.mirror.engine import gst_element_exists
from app.mirror.miracast import MiracastMirrorEngine
from app.mirror.miracast_stream import wfd
from tests._miracast_sink import FakeSink, wait_for


class _Config(dict):
    def __getitem__(self, key):
        return self.get(key)

    def device_value_for(self, info, key):  # noqa: ARG002
        return self.get(key)


class _Info:
    name = "Wohnzimmer"


class _Receiver:
    kind = "miracast"
    info = _Info()

    def __init__(self, sock=None) -> None:
        self.sock = sock

    def accept_sink(self):
        return self.sock


def _engine(receiver=None, **config):
    base = {"mirror_fps": 30, "mirror_bitrate_kbps": 6000, "mirror_height": 1080,
            "mirror_encoder": "auto", "mirror_audio": True}
    base.update(config)
    errors: list[str] = []
    engine = MiracastMirrorEngine(receiver or _Receiver(), None, _Config(base),
                                  on_error=errors.append)
    engine._running = True
    return engine, errors


# 720p30, Level 3.1, ohne Bildauslassen, mit Ton
SELECTION = wfd.Selection(wfd.CEA_MODES[5], wfd.LEVEL_31, False, True, 19000, 0)


# -- Attrappen für GStreamer ------------------------------------------------------------

class _Element:
    def __init__(self) -> None:
        self.signals: dict[str, object] = {}
        self.events: list = []
        self.pushed: list = []

    def connect(self, name, handler):
        self.signals[name] = handler

    def add_signal_watch(self):
        pass

    def send_event(self, event):
        self.events.append(event)

    def emit(self, name, buf):
        self.pushed.append(buf)


class _Pipeline:
    def __init__(self, desc: str) -> None:
        self.desc = desc
        self.state = None
        self.elements: dict[str, _Element] = {}
        self.bus = _Element()

    def get_by_name(self, name):
        if name == "portalsrc":
            return None
        return self.elements.setdefault(name, _Element())

    def get_bus(self):
        return self.bus

    def set_state(self, state):
        self.state = state


class _Gst:
    class State:
        PLAYING = "playing"
        NULL = "null"

    def __init__(self, fail_on: str = "") -> None:
        self.pipelines: list[_Pipeline] = []
        self.fail_on = fail_on

    def parse_launch(self, desc):
        if self.fail_on and self.fail_on in desc:
            raise RuntimeError("kein Element")
        pipeline = _Pipeline(desc)
        self.pipelines.append(pipeline)
        return pipeline


@pytest.fixture
def fake_gst(monkeypatch):
    gst = _Gst()
    monkeypatch.setattr(miracast, "gst_init", lambda: gst)
    monkeypatch.setattr(miracast, "h264_encoder_desc",
                        lambda bitrate, fps, pref, sat, level: f"enc b={bitrate} l={level}")
    monkeypatch.setattr(miracast, "audio_source_desc",
                        lambda: "pulsesrc provide-clock=false ! audioconvert")
    monkeypatch.setattr(miracast, "route_sound_to_tv", lambda name: ("tv.monitor", "sink"))
    monkeypatch.setattr(miracast, "aac_encoder", lambda: "fdkaacenc")
    return gst


# -- Vorbedingungen ---------------------------------------------------------------------

def test_only_miracast_devices(monkeypatch):
    from app.mirror import engine as engine_module

    started = []
    monkeypatch.setattr(engine_module.MirrorEngine, "start", lambda self: started.append(1))
    other = _Receiver()
    other.kind = "airplay"
    engine, errors = _engine(other)
    engine.start()
    assert errors == [t("miracast.only_miracast")] and not started
    engine, errors = _engine()
    engine.start()
    assert started == [1] and errors == []


def test_availability(monkeypatch):
    from app.mirror import capture

    monkeypatch.setattr(capture, "available_encoders", lambda: [])
    assert MiracastMirrorEngine.check_available() == (False, t("miracast.no_encoder"))
    monkeypatch.setattr(capture, "available_encoders", lambda: ["x264"])
    monkeypatch.setattr(miracast, "gst_element_exists", lambda name: name != "mpegtsmux")
    assert MiracastMirrorEngine.check_available() == (
        False, t("miracast.missing_element", element="mpegtsmux"))
    monkeypatch.setattr(miracast, "gst_element_exists", lambda name: True)
    monkeypatch.setattr(capture, "capture_available", lambda: (True, "X11"))
    assert MiracastMirrorEngine.check_available() == (True, "X11")


def test_aac_encoder_order(monkeypatch):
    monkeypatch.setattr(miracast, "gst_element_exists", lambda name: name == "avenc_aac")
    assert miracast.aac_encoder() == "avenc_aac"
    monkeypatch.setattr(miracast, "gst_element_exists", lambda name: False)
    assert miracast.aac_encoder() is None


def test_sound_only_when_wanted_and_possible(monkeypatch):
    monkeypatch.setattr(miracast, "audio_source_desc", lambda: "pulsesrc")
    monkeypatch.setattr(miracast, "aac_encoder", lambda: "fdkaacenc")
    assert _engine()[0]._want_audio()
    assert not _engine(mirror_audio=False)[0]._want_audio()
    monkeypatch.setattr(miracast, "aac_encoder", lambda: None)
    assert not _engine()[0]._want_audio()
    monkeypatch.setattr(miracast, "audio_source_desc", lambda: None)
    assert not _engine()[0]._want_audio()


def test_the_stream_pipeline_uses_the_pids_of_the_spec():
    desc = miracast.mux_desc(audio=True)
    assert "mpegtsmux name=mux alignment=7" in desc
    assert "mux.sink_4113" in desc and "mux.sink_4352" in desc
    assert "rate=48000,channels=2,framed=true" in desc
    assert "asrc" not in miracast.mux_desc(audio=False)


# -- Pipelines --------------------------------------------------------------------------

def test_launch_scales_into_the_chosen_mode_and_level(fake_gst):
    engine, _ = _engine()
    engine._launch("videotestsrc", SELECTION, 4000)
    mux, video, audio = fake_gst.pipelines
    assert mux.state == video.state == audio.state == "playing"
    assert "appsrc name=asrc" in mux.desc
    assert "video/x-raw,width=1280,height=720,pixel-aspect-ratio=1/1" in video.desc
    assert "enc b=4000 l=3.1" in video.desc
    assert "profile=(string){constrained-baseline,baseline},level=(string)3.1" in video.desc
    assert 'pulsesrc device="tv.monitor" provide-clock=false' in audio.desc
    assert "fdkaacenc bitrate=128000 ! aacparse" in audio.desc
    assert engine._sound_sink == "sink"
    assert set(mux.elements["ts"].signals) == {"new-sample"}
    assert set(video.elements["sink"].signals) == {"new-sample"}
    assert set(audio.elements["asink"].signals) == {"new-sample"}


def test_launch_without_sound(fake_gst):
    engine, _ = _engine()
    silent = wfd.Selection(wfd.CEA_MODES[7], wfd.LEVEL_40, False, False, 19000, 0)
    engine._launch("videotestsrc", silent, 4000)
    assert len(fake_gst.pipelines) == 2
    assert "asrc" not in fake_gst.pipelines[0].desc


def test_sound_without_device_keeps_the_default_source(fake_gst, monkeypatch):
    monkeypatch.setattr(miracast, "route_sound_to_tv", lambda name: (None, None))
    engine, _ = _engine()
    engine._launch("videotestsrc", SELECTION, 4000)
    assert fake_gst.pipelines[2].desc.startswith("pulsesrc provide-clock=false")


def test_a_broken_sound_pipeline_keeps_the_picture(fake_gst, capsys):
    fake_gst.fail_on = "fdkaacenc"
    engine, errors = _engine()
    engine._launch("videotestsrc", SELECTION, 4000)
    assert len(fake_gst.pipelines) == 2 and errors == []
    assert "stumm" in capsys.readouterr().out


def test_gstreamer_errors(capsys):
    engine, errors = _engine()
    message = type("M", (), {"parse_error": lambda self: ("kaputt", "debug")})()
    engine._on_audio_error(None, message)
    assert errors == [] and "Bild läuft weiter" in capsys.readouterr().out
    engine._on_bus_error(None, message)
    assert errors == [t("miracast.gst_error", error="kaputt")]


# -- Ablauf mit einer Attrappe der Sitzung ------------------------------------------------

class _Sock:
    def getsockname(self):
        return ("127.0.0.1", 7236)


class _FakeSession:
    instances: list[_FakeSession] = []

    def __init__(self, sock, server_port, **callbacks) -> None:
        self.callbacks = callbacks
        self.started = self.closed = False
        self.negotiated: tuple | None = None
        _FakeSession.instances.append(self)

    def negotiate(self, height, fps, audio):
        self.negotiated = (height, fps, audio)
        return SELECTION

    def start(self):
        self.started = True
        return ("127.0.0.1", 9)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_session(monkeypatch):
    _FakeSession.instances = []
    monkeypatch.setattr(miracast, "WfdSession", _FakeSession)
    return _FakeSession


def test_run_negotiates_launches_and_sends(fake_session, monkeypatch):
    engine, _ = _engine(_Receiver(_Sock()), mirror_bitrate_kbps=30000)
    monkeypatch.setattr(engine, "_want_audio", lambda: False)
    launched, keys = [], []
    monkeypatch.setattr(engine, "_launch", lambda *args: launched.append(args))
    monkeypatch.setattr(engine, "_force_key_unit", lambda: keys.append(1))
    engine.run("videotestsrc")
    session = fake_session.instances[0]
    assert session.negotiated == (1080, 30, False) and session.started
    assert launched == [("videotestsrc", SELECTION, SELECTION.max_kbps)]   # Level begrenzt
    assert engine._rtp._dest == ("127.0.0.1", 9) and keys == [1]
    engine.stop()
    assert session.closed and engine._rtp is None


def test_a_stop_during_negotiation_launches_nothing(fake_session, monkeypatch):
    engine, _ = _engine(_Receiver(_Sock()))
    monkeypatch.setattr(engine, "_want_audio", lambda: False)
    original = _FakeSession.negotiate

    def negotiate(self, *args):
        engine._running = False
        return original(self, *args)

    monkeypatch.setattr(_FakeSession, "negotiate", negotiate)
    monkeypatch.setattr(engine, "_launch", lambda *args: pytest.fail("gestartet"))
    engine.run("videotestsrc")
    assert not fake_session.instances[0].started
    engine.stop()


def test_wishes_of_the_sink(fake_session, monkeypatch):
    engine, errors = _engine(_Receiver(_Sock()))
    keys = []
    monkeypatch.setattr(engine, "_force_key_unit", lambda: keys.append(1))
    engine._rtp = rtp = miracast.RtpSender("127.0.0.1")
    try:
        rtp.pause()
        engine._resume()
        assert not rtp._paused and keys == [1]
        engine._on_session_failure("weg")
        assert errors == ["weg"] and not engine.running
        engine._on_session_failure("noch mal")
        engine._on_teardown()
        assert errors == ["weg"]                    # nach dem Ende bleibt es still
        engine._running = True
        engine._on_teardown()
        assert errors[-1] == t("miracast.ended")
    finally:
        rtp.close()


def test_stop_tears_everything_down():
    engine, _ = _engine()
    engine._Gst = _Gst()
    pipelines = [_Pipeline("a"), _Pipeline("b"), _Pipeline("c")]
    engine._pipeline, engine._audio_pipeline, engine._mux = pipelines
    engine._session = session = _FakeSession(None, 0)
    engine._rtp = rtp = miracast.RtpSender("127.0.0.1")

    class Sink:
        def stop(self):
            raise RuntimeError("schon weg")

    engine._sound_sink = Sink()
    engine.stop()
    assert [p.state for p in pipelines] == ["null"] * 3
    assert session.closed and rtp.sock.fileno() == -1
    assert engine._sound_sink is None and not engine.running
    engine.stop()


# -- Daten ------------------------------------------------------------------------------

class _Buffer:
    def __init__(self, data: bytes, delta: bool = False, mappable: bool = True) -> None:
        self.data, self.delta, self.mappable = data, delta, mappable

    def map(self, flags):  # noqa: ARG002
        return (self.mappable, type("I", (), {"data": self.data})())

    def unmap(self, info):  # noqa: ARG002
        pass

    def has_flags(self, flag):  # noqa: ARG002
        return self.delta


class _Sample:
    def __init__(self, buf) -> None:
        self.buf = buf

    def get_buffer(self):
        return self.buf


class _Sink:
    def __init__(self, sample) -> None:
        self.sample = sample

    def emit(self, name):
        assert name == "pull-sample"
        return self.sample


def _real_gst():
    from app.mirror.engine import gst_init

    return gst_init()


def test_samples_go_into_the_stream_and_out_as_rtp():
    Gst = _real_gst()
    engine, _ = _engine()
    engine._Gst = Gst
    engine._mux = mux = _Pipeline("mux")
    assert engine._on_video(_Sink(_Sample(_Buffer(b"\x00\x00\x01", delta=True)))) == \
        Gst.FlowReturn.OK
    assert engine._on_audio(_Sink(_Sample(_Buffer(b"\xff\xf1")))) == Gst.FlowReturn.OK
    video, audio = mux.elements["vsrc"].pushed[0], mux.elements["asrc"].pushed[0]
    assert video.has_flags(Gst.BufferFlags.DELTA_UNIT)
    assert not audio.has_flags(Gst.BufferFlags.DELTA_UNIT)
    assert video.pts == Gst.CLOCK_TIME_NONE          # appsrc stempelt beim Eingang

    sent = []
    engine._rtp = type("R", (), {"send_ts": lambda self, data: sent.append(data)})()
    engine._on_ts(_Sink(_Sample(_Buffer(b"\x47" * 188))))
    assert sent == [b"\x47" * 188]


def test_samples_that_cannot_be_used_are_skipped():
    Gst = _real_gst()
    engine, _ = _engine()
    engine._Gst = Gst
    engine._mux = mux = _Pipeline("mux")
    engine._on_video(_Sink(None))
    engine._on_video(_Sink(_Sample(_Buffer(b"x", mappable=False))))
    assert mux.elements == {}
    engine._on_ts(_Sink(_Sample(_Buffer(b"x"))))        # noch kein RTP: verworfen
    engine._mux = None
    engine._push("vsrc", b"x", False)                    # Strom schon zu: nichts
    engine._mux = type("M", (), {"get_by_name": lambda self, name: None})()
    engine._push("vsrc", b"x", False)
    engine._mux = mux
    engine._running = False
    engine._on_audio(_Sink(_Sample(_Buffer(b"x"))))     # nach dem Ende: nichts mehr
    assert mux.elements == {}


def test_key_unit_requests_go_upstream_from_the_sink():
    Gst = _real_gst()
    engine, _ = _engine()
    engine._force_key_unit()                             # noch keine Pipeline
    engine._Gst = Gst
    engine._pipeline = pipeline = _Pipeline("video")
    engine._force_key_unit()
    (event,) = pipeline.elements["sink"].events
    assert event.type == Gst.EventType.CUSTOM_UPSTREAM
    engine._pipeline = type("P", (), {"get_by_name": lambda self, name: None})()
    engine._force_key_unit()                             # ohne Senke: nichts


# -- Echter Durchlauf -------------------------------------------------------------------

def _gst_ready() -> bool:
    try:
        return all(gst_element_exists(e) for e in (
            "x264enc", "fdkaacenc", "mpegtsmux", "videotestsrc", "audiotestsrc", "h264parse",
            "aacparse"))
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _gst_ready(), reason="GStreamer mit x264, fdk-aac und mpegtsmux fehlt")
def test_a_real_run_reaches_the_sink_with_picture_and_sound(monkeypatch):
    monkeypatch.setattr(miracast, "audio_source_desc",
                        lambda: "audiotestsrc is-live=true wave=silence ! audioconvert "
                                "! audioresample")
    monkeypatch.setattr(miracast, "route_sound_to_tv", lambda name: (None, None))
    sink = FakeSink()
    listener = socket.create_server(("127.0.0.1", 0))
    sink.connect("127.0.0.1", listener.getsockname()[1])
    control, _addr = listener.accept()
    listener.close()
    engine, errors = _engine(_Receiver(control), mirror_height=480, mirror_encoder="x264",
                             mirror_bitrate_kbps=1000)
    try:
        engine.run("videotestsrc is-live=true pattern=ball ! video/x-raw,framerate=30/1")
        assert wait_for(lambda: {miracast.VIDEO_PID, miracast.AUDIO_PID} <= sink.ts_pids(),
                        timeout=10), sink.ts_pids()
        selection = engine._session.selection
        assert (selection.mode.width, selection.mode.height) == (640, 480)
        assert sink.m4["wfd_video_formats"] == wfd.video_format_line(selection)
        assert errors == []
        engine.stop()
        assert wait_for(lambda: any("TEARDOWN" in b for b in sink.bodies()))
        assert wait_for(sink.ended.is_set)
    finally:
        engine.stop()
        sink.close()
