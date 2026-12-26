"""Gerätesuche über Wi-Fi Direct: Runden, Pausen beim Senden, Liste der Empfänger.

Den NetworkManager spielt eine Attrappe; der echte Systembus bleibt gesperrt
(``conftest.py``).
"""
from __future__ import annotations

import threading

import pytest

from app import discovery
from app.discovery import Discovery, ReceiverInfo
from app.mirror.miracast_stream import p2p, wfd
from app.service import _list_order
from tests._miracast_sink import wait_for

DEVICE = "/org/freedesktop/NetworkManager/Devices/3"
SINK = wfd.DeviceInfo(wfd.DEVICE_PRIMARY_SINK, True, wfd.CONTROL_PORT)


def _peer(path: str = "/peer/1", mac: str = "02:00:00:00:00:01",
          name: str = "Wohnzimmer") -> p2p.Peer:
    return p2p.Peer(path, name, mac, "Stick", SINK)


class FakeClient:
    def __init__(self, device: str | None = DEVICE) -> None:
        self._device = device
        self.found: list[p2p.Peer] = []
        self.finds: list[tuple[str, int]] = []
        self.stops = 0
        self.find_error: Exception | None = None
        self.peers_error: Exception | None = None

    def device(self):
        if isinstance(self._device, Exception):
            raise self._device
        return self._device

    def start_find(self, device, timeout_s):
        if self.find_error is not None:
            raise self.find_error
        self.finds.append((device, timeout_s))

    def stop_find(self, device):
        self.stops += 1

    def peers(self, device):
        if self.peers_error is not None:
            raise self.peers_error
        return list(self.found)


class _Zeroconf:
    def close(self) -> None:
        pass


@pytest.fixture
def found(monkeypatch):
    monkeypatch.setattr(discovery.zeroconf, "Zeroconf", _Zeroconf)
    monkeypatch.setattr(discovery, "P2P_POLL_S", 0.01)
    listed: dict[str, ReceiverInfo] = {}
    events: list[tuple[str, str]] = []

    def add(info: ReceiverInfo) -> None:
        listed[info.uuid] = info
        events.append(("add", info.uuid))

    def remove(uuid: str) -> None:
        listed.pop(uuid, None)
        events.append(("remove", uuid))

    def make(client: FakeClient | None = None) -> Discovery:
        d = Discovery(add, remove, client)
        d.listed, d.events = listed, events
        return d

    return make


def _run(d: Discovery) -> threading.Thread:
    thread = threading.Thread(target=d._miracast_loop, daemon=True)
    thread.start()
    return thread


def _end(d: Discovery, thread: threading.Thread) -> None:
    d._p2p_stop.set()
    thread.join(2)
    assert not thread.is_alive()


# -- Liste ------------------------------------------------------------------------------

def test_peers_become_receivers_and_vanish_again(found):
    client = FakeClient()
    d = found(client)
    client.found = [_peer()]
    d._update_miracast(client, DEVICE)
    info = d.listed["miracast:02:00:00:00:00:01"]
    assert (info.kind, info.name, info.host, info.port, info.model) == (
        "miracast", "Wohnzimmer", "02:00:00:00:00:01", wfd.CONTROL_PORT, "Stick")
    assert info.raw == p2p.Target(DEVICE, client.found[0])
    d._update_miracast(client, DEVICE)                       # unverändert: kein Ereignis
    assert d.events == [("add", "miracast:02:00:00:00:00:01")]
    client.found = []
    d._update_miracast(client, DEVICE)
    assert d.listed == {} and d.events[-1] == ("remove", "miracast:02:00:00:00:00:01")


def test_a_new_peer_object_replaces_the_old_entry(found):
    client = FakeClient()
    d = found(client)
    client.found = [_peer("/peer/1")]
    d._update_miracast(client, DEVICE)
    client.found = [_peer("/peer/9")]
    d._update_miracast(client, DEVICE)
    assert d.events == [("add", "miracast:02:00:00:00:00:01"),
                        ("remove", "miracast:02:00:00:00:00:01"),
                        ("add", "miracast:02:00:00:00:00:01")]
    assert d.listed["miracast:02:00:00:00:00:01"].raw.peer.path == "/peer/9"


def test_a_failing_peer_list_changes_nothing(found):
    client = FakeClient()
    d = found(client)
    client.found = [_peer()]
    d._update_miracast(client, DEVICE)
    client.peers_error = p2p.P2PError("weg")
    d._update_miracast(client, DEVICE)
    assert list(d.listed) == ["miracast:02:00:00:00:00:01"]


# -- Runden -----------------------------------------------------------------------------

@pytest.mark.parametrize("client", [None, FakeClient(device=None),
                                    FakeClient(device=p2p.P2PError("kein NM"))])
def test_without_a_managed_p2p_device_nothing_happens(found, client):
    d = found(client)
    d._miracast_loop()                       # kehrt sofort zurück
    if client is not None:
        assert client.finds == [] and client.stops == 0


def test_rounds_search_and_list_until_stopped(found):
    client = FakeClient()
    client.found = [_peer()]
    d = found(client)
    thread = _run(d)
    assert wait_for(lambda: "miracast:02:00:00:00:00:01" in d.listed)
    assert client.finds == [(DEVICE, discovery.P2P_FIND_S)]
    _end(d, thread)
    assert client.stops == 1                 # die laufende Suche endet mit dem Thread


def test_streaming_pauses_the_search(found):
    client = FakeClient()
    d = found(client)
    thread = _run(d)
    assert wait_for(lambda: client.finds)
    d.set_p2p_search(False)
    assert wait_for(lambda: client.stops == 1)
    _end(d, thread)
    assert client.stops == 1                 # keine zweite Absage beim Ende


def test_a_group_pauses_search_and_list(found, monkeypatch):
    monkeypatch.setattr(discovery, "P2P_FIND_S", 0)
    monkeypatch.setattr(discovery, "P2P_PAUSE_S", 0.05)
    client = FakeClient()
    d = found(client)
    p2p.connected.set()
    thread = _run(d)
    try:
        client.found = [_peer()]
        assert not wait_for(lambda: d.listed or client.finds, timeout=0.2)
        p2p.connected.clear()
        d.set_p2p_search(True)
        assert wait_for(lambda: d.listed and client.finds)
    finally:
        _end(d, thread)


def test_a_refused_search_still_lists(found, capsys):
    client = FakeClient()
    client.find_error = p2p.P2PError("Funk aus")
    client.found = [_peer()]
    d = found(client)
    thread = _run(d)
    assert wait_for(lambda: d.listed)
    _end(d, thread)
    assert client.stops == 0 and "Funk aus" in capsys.readouterr().out


def test_set_and_stop_flags(found):
    d = found(FakeClient())
    assert d._may_find()
    d.set_p2p_search(False)
    assert not d._may_find()
    d.set_p2p_search(True)
    p2p.connected.set()
    assert not d._may_find()
    d.stop()
    assert d._p2p_stop.is_set()


# -- Reihenfolge in der Liste -------------------------------------------------------------

def test_miracast_comes_last_among_equal_names():
    def info(kind: str) -> ReceiverInfo:
        return ReceiverInfo(kind, f"{kind}:tv", "Wohnzimmer", "192.0.2.5", 0, "")

    order = sorted([info("miracast"), info("chromecast"), info("airplay")], key=_list_order)
    assert [i.kind for i in order] == ["airplay", "chromecast", "miracast"]
