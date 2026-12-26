"""Miracast: Steuerkanal M1–M7, Wünsche des Empfängers, Keep-alive und Ende.

Die Gegenseite spielt ``_miracast_sink.FakeSink`` über eine echte TCP-
Verbindung auf 127.0.0.1.
"""
from __future__ import annotations

import re
import socket

import pytest

from app.i18n import t
from app.mirror.miracast_stream import session as session_mod
from app.mirror.miracast_stream import wfd
from app.mirror.miracast_stream.session import WfdSession
from tests._miracast_sink import FakeSink, wait_for

SERVER_PORT = 40000


class Calls:
    def __init__(self) -> None:
        self.idr = self.pause = self.play = self.teardown = 0
        self.failures: list[str] = []

    def kwargs(self) -> dict:
        return {"on_idr": lambda: setattr(self, "idr", self.idr + 1),
                "on_pause": lambda: setattr(self, "pause", self.pause + 1),
                "on_play": lambda: setattr(self, "play", self.play + 1),
                "on_teardown": lambda: setattr(self, "teardown", self.teardown + 1),
                "on_failure": self.failures.append}


@pytest.fixture
def pair():
    """Baut Sender und Test-Empfänger zusammen; räumt beide wieder ab."""
    made = []

    def make(sink: FakeSink | None = None, **kwargs):
        sink = sink or FakeSink()
        listener = socket.create_server(("127.0.0.1", 0))
        sink.connect("127.0.0.1", listener.getsockname()[1])
        sock, _addr = listener.accept()
        listener.close()
        calls = Calls()
        kwargs.setdefault("step_timeout", 3.0)
        session = WfdSession(sock, SERVER_PORT, **calls.kwargs(), **kwargs)
        made.append((session, sink))
        return session, sink, calls

    yield make
    for session, sink in made:
        session._closed = True
        session._shutdown()
        sink.close()


def _setup_answer(sink: FakeSink):
    return next((m for m in sink.responses if "transport" in m.headers), None)


def _play(session: WfdSession, height: int = 1080, fps: int = 30) -> wfd.Selection:
    selection = session.negotiate(height, fps, audio=True)
    session.start(timeout=3.0)
    return selection


def test_full_handshake_up_to_play(pair):
    session, sink, _calls = pair()
    selection = session.negotiate(1080, 30, audio=True)
    assert (selection.mode.width, selection.mode.height, selection.mode.fps) == (1920, 1080, 30)
    assert selection.audio and selection.rtp_port == sink.rtp_port
    assert sink.m4["wfd_audio_codecs"] == "AAC 00000001 00"
    assert sink.m4["wfd_presentation_url"] == "rtsp://127.0.0.1/wfd1.0/streamid=0 none"
    assert session.start(timeout=3.0) == ("127.0.0.1", sink.rtp_port)
    assert sink.methods() == ["OPTIONS", "GET_PARAMETER", "SET_PARAMETER", "SET_PARAMETER"]
    assert sink.requests[0].headers["require"] == "org.wfa.wfd1.0"
    assert "wfd_trigger_method: SETUP" in sink.bodies()[3]
    setup_answer = _setup_answer(sink)
    assert setup_answer.headers["transport"] == (
        f"RTP/AVP/UDP;unicast;client_port={sink.rtp_port};server_port=40000-40001")
    assert setup_answer.headers["session"] == f"{session.session_id};timeout=30"
    m2_answer = sink.responses[0]
    assert "org.wfa.wfd1.0" in m2_answer.headers["public"]


def test_wishes_of_the_sink_reach_the_callbacks(pair):
    session, sink, calls = pair()
    _play(session)
    sink.send_request("SET_PARAMETER", body="wfd_idr_request\r\n")
    sink.send_request("PAUSE", headers={"Session": session.session_id})
    sink.send_request("PLAY", headers={"Session": session.session_id})
    sink.send_request("SET_PARAMETER", body="wfd_route: secondary\r\n")
    assert wait_for(lambda: (calls.idr, calls.pause, calls.play) == (1, 1, 1))
    assert wait_for(lambda: len(sink.responses) >= 7)
    assert all(m.status == 200 for m in sink.responses)
    sink.send_request("ANNOUNCE")
    assert wait_for(lambda: sink.responses[-1].status == 501)


def test_a_sink_teardown_ends_the_session(pair):
    session, sink, calls = pair()
    _play(session)
    sink.send_request("TEARDOWN", headers={"Session": session.session_id})
    assert wait_for(lambda: calls.teardown == 1)
    session.close()                         # schon beendet: kein TEARDOWN-Wunsch mehr
    assert wait_for(sink.ended.is_set)
    assert not any("TEARDOWN" in body for body in sink.bodies())


def test_close_asks_the_sink_to_tear_down(pair):
    session, sink, calls = pair()
    _play(session)
    session.close()
    session.close()                         # zweiter Aufruf tut nichts
    assert wait_for(sink.ended.is_set)
    assert "wfd_trigger_method: TEARDOWN" in sink.bodies()[-1]
    assert calls.teardown == 0 and calls.failures == []   # gewolltes Ende, kein Fehler


def test_close_before_play_just_hangs_up(pair):
    session, sink, calls = pair()
    session.close()
    assert wait_for(sink.ended.is_set)
    assert calls.failures == []


def test_keepalive_follows_play(pair, capsys):
    session, sink, _calls = pair(keepalive_s=0.05)
    _play(session)
    assert wait_for(lambda: sink.methods().count("GET_PARAMETER") >= 3)
    keepalive = sink.requests[-1]
    assert keepalive.headers["session"] == session.session_id and keepalive.body == b""

    session2, sink2, _ = pair(FakeSink(answer_keepalive=False), keepalive_s=0.05,
                              step_timeout=0.2)
    _play(session2)
    assert wait_for(lambda: "Keep-alive" in capsys.readouterr().out)


def test_keepalive_stops_after_close(pair):
    session, sink, _calls = pair(keepalive_s=0.2)
    _play(session)
    session._closed = True
    seen = len(sink.requests)
    assert not wait_for(lambda: len(sink.requests) > seen, timeout=0.5)


def test_keepalive_stops_when_the_connection_broke():
    session = WfdSession.__new__(WfdSession)
    session._closed, session._error, session._keepalive_s = False, "", 0
    session.session_id = "1"
    asked = []

    def request(*args, **kwargs):
        session._error = "weg"
        asked.append(args)

    session._request = request
    session._keepalive_loop()               # erste Runde fragt, dann ist der Fehler da
    assert len(asked) == 1


# -- Scheitern ---------------------------------------------------------------------

def test_a_sink_without_wifi_display_is_refused(pair):
    session, _sink, _ = pair(FakeSink(public="GET_PARAMETER"))
    with pytest.raises(wfd.WfdError, match=re.escape(t("miracast.not_wfd"))):
        session.negotiate(1080, 30, True)


def test_a_missing_m2_is_named(pair):
    session, _sink, _ = pair(FakeSink(send_m2=False), step_timeout=0.3)
    with pytest.raises(wfd.WfdError, match="M2"):
        session.negotiate(1080, 30, True)


def test_a_refused_m4_names_method_and_status(pair):
    session, _sink, _ = pair(FakeSink(m4_status=400))
    with pytest.raises(wfd.WfdError) as err:
        session.negotiate(1080, 30, True)
    assert "SET_PARAMETER" in str(err.value) and "400 Bad Request" in str(err.value)
    assert session.selection is None


def test_a_sink_without_formats_is_refused(pair):
    session, _sink, _ = pair(FakeSink(formats="none"))
    with pytest.raises(wfd.WfdError, match=re.escape(t("miracast.no_video_format"))):
        session.negotiate(1080, 30, True)


def test_a_sink_that_hangs_up_fails_the_waiting_step(pair):
    session, sink, calls = pair(FakeSink(close_after_m1=True))
    with pytest.raises(wfd.WfdError, match=re.escape(t("miracast.closed"))):
        session.negotiate(1080, 30, True)
    assert wait_for(lambda: calls.failures == [t("miracast.closed")])


def test_a_sink_that_never_plays(pair):
    session, _sink, _ = pair(FakeSink(play=False))
    session.negotiate(1080, 30, True)
    with pytest.raises(wfd.WfdError, match="PLAY"):
        session.start(timeout=0.3)


def test_start_needs_a_negotiation(pair):
    session, _sink, _ = pair()
    with pytest.raises(wfd.WfdError):
        session.start()


def test_garbage_from_the_sink_is_a_failure(pair):
    session, sink, calls = pair()
    sink.sock.sendall(b"KAPUTT\r\n\r\n")
    assert wait_for(lambda: len(calls.failures) == 1)
    assert calls.failures[0].startswith(t("miracast.broken", error="X").split("X")[0])
    with pytest.raises(wfd.WfdError):       # alles Weitere scheitert sofort
        session._request("GET_PARAMETER")


def test_a_reset_connection_is_a_failure(pair):
    _session, sink, calls = pair()
    sink.reset()
    assert wait_for(lambda: calls.failures == [t("miracast.closed")])


def test_keepalives_of_the_sink_are_answered(pair):
    session, sink, _ = pair()
    _play(session)
    sink.send_request("GET_PARAMETER", headers={"Session": session.session_id})
    assert wait_for(lambda: len(sink.responses) == 4)
    assert sink.responses[-1].status == 200


def test_failures_after_close_stay_quiet(pair):
    session, sink, calls = pair()
    session._closed = True
    sink.close()
    assert wait_for(lambda: bool(session._error))
    assert calls.failures == []


def test_an_unanswered_step_times_out(pair):
    session, _sink, _ = pair(FakeSink(answer_keepalive=False), step_timeout=0.2)
    with pytest.raises(wfd.WfdError, match="GET_PARAMETER"):
        session._request("GET_PARAMETER")


def test_send_errors_become_session_errors(pair, monkeypatch):
    session, _sink, _ = pair()

    def broken(_data):
        raise OSError("Broken pipe")

    monkeypatch.setattr(session, "_send", broken)
    with pytest.raises(wfd.WfdError, match="OPTIONS: Broken pipe"):
        session.negotiate(1080, 30, True)


def test_setup_without_client_port_takes_the_m3_port(pair):
    session, sink, _ = pair(FakeSink(setup=False))
    session.negotiate(720, 30, True)
    session._request("SET_PARAMETER", body=wfd.trigger_body("SETUP"))
    sink.send_request("SETUP", headers={"Transport": "RTP/AVP/UDP;unicast"})
    assert wait_for(lambda: _setup_answer(sink) is not None)
    assert f"client_port={sink.rtp_port};" in _setup_answer(sink).headers["transport"]


def test_setup_before_negotiation_has_no_port(pair):
    session, sink, _ = pair()
    sink.send_request("SETUP", headers={"Transport": "RTP/AVP/UDP;unicast"})
    assert wait_for(lambda: _setup_answer(sink) is not None)
    assert "client_port=0;" in _setup_answer(sink).headers["transport"]


def test_idr_without_callback_is_harmless():
    session = WfdSession.__new__(WfdSession)
    session._on_idr = None
    session.request_idr()


def test_constants_fit_together():
    assert session_mod.KEEPALIVE_S < session_mod.SESSION_TIMEOUT_S
