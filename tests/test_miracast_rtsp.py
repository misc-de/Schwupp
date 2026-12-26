"""Miracast: RTSP-Nachrichten in beide Richtungen und RTP-Versand."""
from __future__ import annotations

import socket
import struct

import pytest

from app.mirror.miracast_stream import rtp, rtsp


def test_reader_splits_requests_and_responses_in_any_chunks():
    data = (b"\r\nOPTIONS * RTSP/1.0\r\nCSeq: 1\r\nRequire: org.wfa.wfd1.0\r\n\r\n"
            b"RTSP/1.0 200 OK\r\nCSeq: 2\r\nContent-Length: 5\r\n\r\nhallo"
            b"SET_PARAMETER rtsp://localhost/wfd1.0 RTSP/1.0\r\nCSeq: 3\r\n"
            b"Content-Length: 3\r\n\r\nabc")
    reader = rtsp.Reader()
    messages = []
    for i in range(0, len(data), 7):
        reader.feed(data[i:i + 7])
        while (message := reader.next()) is not None:
            messages.append(message)
    options, answer, setparam = messages
    assert options.is_request and options.method == "OPTIONS" and options.uri == "*"
    assert options.headers["require"] == "org.wfa.wfd1.0" and options.cseq == 1
    assert not answer.is_request and answer.status == 200 and answer.text() == "hallo"
    assert setparam.body == b"abc" and reader.next() is None


@pytest.mark.parametrize("head", [b"KAPUTT\r\n\r\n", b"RTSP/1.0 abc OK\r\n\r\n",
                                  b"GET / HTTP/1.1\r\n\r\n",
                                  b"RTSP/1.0 200 OK\r\nohne Doppelpunkt\r\n\r\n",
                                  b"RTSP/1.0 200 OK\r\nContent-Length: x\r\n\r\n",
                                  b"RTSP/1.0 200 OK\r\nContent-Length: 999999999\r\n\r\n"])
def test_broken_messages_end_the_session(head):
    reader = rtsp.Reader()
    reader.feed(head)
    with pytest.raises(rtsp.RtspError):
        reader.next()


def test_huge_header_ends_the_session():
    reader = rtsp.Reader()
    reader.feed(b"X" * (70 * 1024))
    with pytest.raises(rtsp.RtspError):
        reader.next()


def test_bad_cseq_is_minus_one():
    assert rtsp.Message(headers={"cseq": "x"}).cseq == -1


def test_serialized_request_and_response():
    assert rtsp.request("GET_PARAMETER", "rtsp://localhost/wfd1.0", 4, {"Session": "1"},
                        "wfd_audio_codecs\r\n") == (
        b"GET_PARAMETER rtsp://localhost/wfd1.0 RTSP/1.0\r\nCSeq: 4\r\nSession: 1\r\n"
        b"Content-Type: text/parameters\r\nContent-Length: 18\r\n\r\nwfd_audio_codecs\r\n")
    assert rtsp.response(5, 501) == b"RTSP/1.0 501 Not Implemented\r\nCSeq: 5\r\n\r\n"
    assert rtsp.request("OPTIONS", "*", 1) == b"OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n"


def test_client_port_from_transport():
    assert rtsp.client_port("RTP/AVP/UDP;unicast;client_port=19000-19001") == 19000
    assert rtsp.client_port("RTP/AVP/UDP;unicast;client_port=x") == 0
    assert rtsp.client_port("RTP/AVP/UDP;unicast") == 0


# -- RTP -------------------------------------------------------------------------------

def test_rtp_header_is_mp2t():
    header = rtp.rtp_header(0x1FFFF, 0x1_0000_0001, 42, marker=True)
    assert struct.unpack(">BBHII", header) == (0x80, 0x80 | 33, 0xFFFF, 1, 42)


def test_sender_splits_into_seven_ts_packets_and_honours_pause():
    sink = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sink.bind(("127.0.0.1", 0))
    sink.settimeout(1)
    sender = rtp.RtpSender("127.0.0.1")
    try:
        ts = bytes([0x47]) + bytes(187)
        sender.send_ts(ts * 7)                      # noch kein Ziel: nichts
        assert sender.sent == 0
        sender.set_destination("127.0.0.1", sink.getsockname()[1])
        sender.send_ts(ts * 10)
        first, second = sink.recv(2048), sink.recv(2048)
        assert len(first) == 12 + 7 * 188 and len(second) == 12 + 3 * 188
        seq1, seq2 = (struct.unpack_from(">H", p, 2)[0] for p in (first, second))
        assert (seq2 - seq1) & 0xFFFF == 1 and first[1] == 33
        sender.pause()
        sender.send_ts(ts * 7)
        assert sender.sent == 2
        sender.resume()
        sender.send_ts(ts)
        assert sender.sent == 3
    finally:
        sender.close()
        sink.close()


def test_send_errors_only_lose_the_packet(monkeypatch):
    sender = rtp.RtpSender("127.0.0.1")
    sender.set_destination("127.0.0.1", 9)

    def refuse(*_args):
        raise OSError("voll")

    monkeypatch.setattr(sender, "sock", type("S", (), {"sendto": refuse, "close": lambda s: None})())
    sender.send_ts(bytes(188))
    assert sender.sent == 0
    sender.close()
