"""Miracast-Receiver: horcht vor dem Aufbau, nimmt nur den Steuerkanal aus der Gruppe."""
from __future__ import annotations

import re
import socket

import pytest

from app.discovery import ReceiverInfo
from app.i18n import t
from app.mirror.miracast_stream import p2p, wfd
from app.receivers import create_receiver
from app.receivers.base import Context, Feature
from app.receivers.miracast import MiracastReceiver

PEER = p2p.Peer("/peer/1", "Wohnzimmer", "02:00:00:00:00:01", "",
                wfd.DeviceInfo(wfd.DEVICE_PRIMARY_SINK, True, wfd.CONTROL_PORT))


class FakeP2P:
    def __init__(self, address: str = "127.0.0.2", error: Exception | None = None) -> None:
        self.address, self.error = address, error
        self.connected: list[tuple] = []
        self.disconnected: list[str] = []

    def connect(self, device, peer, hw_address, name=""):
        if self.error is not None:
            raise self.error
        self.connected.append((device, peer, hw_address, name))
        return p2p.Group("/active/1", "p2p-wlan0-0", self.address)

    def disconnect(self, active):
        self.disconnected.append(active)


def _info(raw=p2p.Target("/dev/3", PEER)) -> ReceiverInfo:
    return ReceiverInfo("miracast", "miracast:02:00:00:00:00:01", "Wohnzimmer",
                        PEER.hw_address, wfd.CONTROL_PORT, "", raw)


@pytest.fixture(autouse=True)
def free_port(monkeypatch):
    """Ein freier Port statt 7236: Tests laufen auch neben einer echten Sitzung."""
    monkeypatch.setattr(wfd, "CONTROL_PORT", 0)


def _port(receiver: MiracastReceiver) -> int:
    return receiver._listener.getsockname()[1]


def test_the_factory_knows_miracast():
    receiver = create_receiver(_info(), Context())
    assert isinstance(receiver, MiracastReceiver) and receiver.kind == "miracast"


def test_connect_builds_the_group_and_takes_only_its_control_channel():
    client = FakeP2P()
    receiver = MiracastReceiver(_info(), Context(), client)
    receiver.connect()
    try:
        assert client.connected == [("/dev/3", PEER, PEER.hw_address, "Wohnzimmer")]
        port = _port(receiver)
        stranger = socket.create_connection(("127.0.0.1", port))   # anderes Netz
        sink = socket.create_connection(("127.0.0.2", port))       # aus der Gruppe
        control = receiver.accept_sink(timeout=2)
        assert control.getsockname()[0] == "127.0.0.2"
        assert control.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
        assert control.gettimeout() is None
        stranger.settimeout(1)
        assert stranger.recv(1) == b""                             # abgewiesen
        for sock in (stranger, sink, control):
            sock.close()
    finally:
        receiver.disconnect()
    assert client.disconnected == ["/active/1"] and receiver._listener is None
    receiver.disconnect()                                          # zweimal geht
    assert client.disconnected == ["/active/1"]


def test_a_tv_that_never_calls_back():
    receiver = MiracastReceiver(_info(), Context(), FakeP2P())
    receiver.connect()
    try:
        with pytest.raises(RuntimeError, match=re.escape(t("miracast.no_control"))):
            receiver.accept_sink(timeout=0.1)
        with pytest.raises(RuntimeError, match=re.escape(t("miracast.no_control"))):
            receiver.accept_sink(timeout=0)
    finally:
        receiver.disconnect()


def test_accept_needs_a_connection():
    receiver = MiracastReceiver(_info(), Context(), FakeP2P())
    with pytest.raises(RuntimeError, match=re.escape(t("miracast.not_connected"))):
        receiver.accept_sink()


def test_a_vanished_tv_is_named():
    receiver = MiracastReceiver(_info(raw=None), Context(), FakeP2P())
    with pytest.raises(RuntimeError, match=re.escape(t("miracast.not_found"))):
        receiver.connect()


def test_a_failed_group_closes_the_port():
    receiver = MiracastReceiver(_info(), Context(), FakeP2P(error=p2p.P2PError("nein")))
    with pytest.raises(p2p.P2PError):
        receiver.connect()
    assert receiver._listener is None and receiver.group is None


def test_without_a_client_the_system_bus_is_asked():
    # conftest sperrt den Systembus: Der Aufbau scheitert dort, der Port wird frei
    receiver = MiracastReceiver(_info(), Context())
    with pytest.raises(p2p.P2PError):
        receiver.connect()
    assert receiver._listener is None


def test_a_busy_control_port_is_named(monkeypatch):
    other = socket.create_server(("0.0.0.0", 0))
    port = other.getsockname()[1]
    monkeypatch.setattr(wfd, "CONTROL_PORT", port)
    try:
        receiver = MiracastReceiver(_info(), Context(), FakeP2P())
        with pytest.raises(RuntimeError, match=re.escape(t("miracast.port_busy", port=port))):
            receiver.connect()
    finally:
        other.close()


def test_mirroring_only():
    receiver = MiracastReceiver(_info(), Context(), FakeP2P())
    assert receiver.supports(Feature.MIRROR_MIRACAST)
    assert not receiver.supports(Feature.MEDIA)
    with pytest.raises(NotImplementedError):
        receiver.play_media("http://192.0.2.1/a.mp4", "video/mp4")
    receiver._close_listener()
    receiver.disconnect()
