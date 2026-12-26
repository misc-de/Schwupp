"""Miracast: Wi-Fi Direct über NetworkManager – gegen einen nachgebauten Bus.

Den echten Systembus fasst kein Test an (``conftest.py``): Eine Suche wechselt
den Funkkanal der WLAN-Karte, ein Aufbau verbände sich mit einem Gerät.
"""
from __future__ import annotations

import getpass

import pytest

from app.i18n import t
from app.mirror.miracast_stream import p2p, wfd

DEVICE = "/org/freedesktop/NetworkManager/Devices/3"
ACTIVE = "/org/freedesktop/NetworkManager/ActiveConnection/7"
IP4 = "/org/freedesktop/NetworkManager/IP4Config/9"
SINK_IE = list(wfd.device_info_ie(wfd.DEVICE_PRIMARY_SINK))


class FakeBus:
    def __init__(self) -> None:
        self.props: dict[str, dict] = {
            "/dev/1": {"DeviceType": 2, "State": 100},                  # WLAN
            "/dev/2": {"DeviceType": 30, "State": 10},                  # P2P, nicht verwaltet
            DEVICE: {"DeviceType": 30, "State": 30, "IpInterface": "p2p-wlan0-0",
                     "Peers": ["/peer/1", "/peer/2", "/peer/3", "/peer/4", "/peer/gone"]},
            "/peer/1": {"Name": "Wohnzimmer", "HwAddress": "02:00:00:00:00:01",
                        "WfdIEs": SINK_IE, "Model": "", "Manufacturer": "Beispiel"},
            "/peer/2": {"Name": "Drucker", "HwAddress": "02:00:00:00:00:02", "WfdIEs": []},
            "/peer/3": {"Name": "Telefon", "HwAddress": "02:00:00:00:00:03",
                        "WfdIEs": list(wfd.device_info_ie(wfd.DEVICE_SOURCE))},
            "/peer/4": {"Name": "", "HwAddress": "02:00:00:00:00:04", "WfdIEs": SINK_IE,
                        "Model": "Stick"},
            ACTIVE: {"Ip4Config": IP4},
            IP4: {"AddressData": [{"prefix": 24}, {"address": "192.168.49.10", "prefix": 24}]},
        }
        self.devices = ["/dev/1", "/dev/broken", "/dev/2", DEVICE]
        self.states = [1, 1, p2p.AC_ACTIVATED]
        self.fail: set[str] = set()
        self.calls: list[tuple] = []

    def call(self, path, iface, method, signature=None, args=()):
        self.calls.append((path, iface, method, signature, args))
        if method in self.fail:
            raise p2p.P2PError(f"{method} abgelehnt")
        if method == "GetDevices":
            return (self.devices,)
        if method == "AddAndActivateConnection2":
            return ("/Settings/1", ACTIVE, {})
        return ()

    def get(self, path, iface, name):
        if path == ACTIVE and name == "State":
            if "State" in self.fail:
                raise p2p.P2PError("weg")
            return self.states.pop(0) if len(self.states) > 1 else self.states[0]
        try:
            return self.props[path][name]
        except KeyError as exc:
            raise p2p.P2PError(f"{path} {name}") from exc

    def get_all(self, path, iface):
        if path not in self.props:
            raise p2p.P2PError(path)
        return self.props[path]

    def variant(self, signature, value):
        return (signature, value)

    def methods(self) -> list[str]:
        return [c[2] for c in self.calls]


@pytest.fixture
def bus(monkeypatch):
    monkeypatch.setattr(p2p, "_POLL_S", 0)
    return FakeBus()


def test_the_real_bus_is_locked_in_tests():
    with pytest.raises(p2p.P2PError):
        p2p.P2P()


def test_only_a_managed_p2p_device_is_used(bus):
    client = p2p.P2P(bus)
    assert client.device() == DEVICE
    bus.devices = ["/dev/1", "/dev/2"]
    assert client.device() is None


def test_find_runs_for_the_given_time_and_stops_quietly(bus):
    client = p2p.P2P(bus)
    client.start_find(DEVICE, 12)
    assert bus.calls[-1] == (DEVICE, p2p.WIFI_P2P, "StartFind", "a{sv}",
                             ({"timeout": ("i", 12)},))
    bus.fail.add("StopFind")
    client.stop_find(DEVICE)                      # lief nicht mehr: kein Fehler
    assert bus.methods()[-1] == "StopFind"


def test_peers_are_only_sinks_with_a_picture(bus):
    peers = p2p.P2P(bus).peers(DEVICE)
    assert [(p.path, p.name, p.hw_address, p.model) for p in peers] == [
        ("/peer/1", "Wohnzimmer", "02:00:00:00:00:01", "Beispiel"),
        ("/peer/4", "02:00:00:00:00:04", "02:00:00:00:00:04", "Stick"),
    ]
    assert peers[0].info.is_sink and peers[0].info.port == wfd.CONTROL_PORT
    bus.props["/peer/1"]["HwAddress"] = ""
    assert [p.path for p in p2p.P2P(bus).peers(DEVICE)] == ["/peer/4"]


def test_connect_builds_a_volatile_group_of_the_user(bus):
    client = p2p.P2P(bus)
    peer = client.peers(DEVICE)[0]
    group = client.connect(DEVICE, peer, peer.hw_address, peer.name)
    assert group == p2p.Group(ACTIVE, "p2p-wlan0-0", "192.168.49.10")
    assert p2p.connected.is_set()
    call = next(c for c in bus.calls if c[2] == "AddAndActivateConnection2")
    connection, device, peer_path, options = call[4]
    assert (device, peer_path) == (DEVICE, "/peer/1")
    assert connection["connection"]["id"] == ("s", "Miracast Wohnzimmer")
    assert connection["connection"]["permissions"] == ("as", [f"user:{getpass.getuser()}"])
    assert connection["wifi-p2p"]["peer"] == ("s", "02:00:00:00:00:01".upper())
    assert connection["wifi-p2p"]["wfd-ies"] == ("ay", wfd.device_info_ie())
    assert connection["ipv4"]["never-default"] == ("b", True)
    assert options == {"persist": ("s", "volatile"),
                       "bind-activation": ("s", "dbus-client")}
    client.disconnect(group.active)
    assert not p2p.connected.is_set()
    assert bus.calls[-1][2:] == ("DeactivateConnection", "o", (ACTIVE,))


def test_a_peer_path_works_as_well(bus):
    group = p2p.P2P(bus).connect(DEVICE, "/peer/4", "02:00:00:00:00:04")
    assert group.address == "192.168.49.10"
    call = next(c for c in bus.calls if c[2] == "AddAndActivateConnection2")
    assert call[4][0]["connection"]["id"] == ("s", "Miracast 02:00:00:00:00:04")


def test_a_refused_activation_names_the_reason(bus):
    bus.fail.add("AddAndActivateConnection2")
    with pytest.raises(p2p.P2PError, match="abgelehnt"):
        p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01")
    assert not p2p.connected.is_set()


@pytest.mark.parametrize("states", [[1, p2p.AC_DEACTIVATED], [1, p2p.AC_DEACTIVATING]])
def test_a_declining_tv_dissolves_the_group(bus, states):
    bus.states = states
    with pytest.raises(p2p.P2PError, match=t("miracast.rejected")):
        p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01")
    assert "DeactivateConnection" in bus.methods() and not p2p.connected.is_set()


def test_a_vanished_activation_counts_as_declined(bus):
    bus.fail.add("State")
    with pytest.raises(p2p.P2PError, match=t("miracast.rejected")):
        p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01")


def test_a_silent_tv_times_out(bus):
    bus.states = [1]
    with pytest.raises(p2p.P2PError, match=t("miracast.p2p_timeout")):
        p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01", timeout_s=-1)
    assert "DeactivateConnection" in bus.methods()


@pytest.mark.parametrize("change", [{ACTIVE: {"Ip4Config": "/"}},
                                    {IP4: {"AddressData": [{"prefix": 24}]}}])
def test_a_group_without_address_is_useless(bus, change):
    bus.props.update(change)
    with pytest.raises(p2p.P2PError, match=t("miracast.no_address")):
        p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01")


def test_the_interface_name_is_optional(bus):
    del bus.props[DEVICE]["IpInterface"]
    group = p2p.P2P(bus).connect(DEVICE, "/peer/1", "02:00:00:00:00:01")
    assert group.interface == ""


def test_disconnect_twice_is_fine(bus):
    p2p.connected.set()
    bus.fail.add("DeactivateConnection")
    p2p.P2P(bus).disconnect(ACTIVE)
    assert not p2p.connected.is_set()


# -- Die Hülle um Gio ------------------------------------------------------------------

class _Conn:
    def __init__(self, result=None, error=None) -> None:
        self.result, self.error, self.args = result, error, None

    def call_sync(self, *args):
        self.args = args
        if self.error is not None:
            raise self.error
        return self.result


def _bus(conn: _Conn) -> p2p.Bus:
    from gi.repository import Gio, GLib

    bus = p2p.Bus.__new__(p2p.Bus)
    bus._Gio, bus._GLib, bus._conn = Gio, GLib, conn
    return bus


def test_bus_wraps_arguments_and_unpacks_answers():
    from gi.repository import GLib

    conn = _Conn(GLib.Variant("(v)", (GLib.Variant("u", 30),)))
    bus = _bus(conn)
    assert bus.get(DEVICE, p2p.DEVICE, "DeviceType") == 30
    name, path, iface, method, params = conn.args[:5]
    assert (name, path, iface, method) == (p2p.NM, DEVICE, p2p.PROPS, "Get")
    assert params.unpack() == (p2p.DEVICE, "DeviceType")
    conn.result = GLib.Variant("(a{sv})", ({"Name": GLib.Variant("s", "TV")},))
    assert bus.get_all("/peer/1", p2p.PEER) == {"Name": "TV"}
    conn.result = None
    assert bus.call(DEVICE, p2p.WIFI_P2P, "StopFind") == ()
    assert conn.args[4] is None
    assert bus.variant("i", 5).unpack() == 5


def test_bus_errors_become_p2p_errors():
    from gi.repository import GLib

    bus = _bus(_Conn(error=GLib.Error("org.freedesktop.NetworkManager.Device.NotActive")))
    with pytest.raises(p2p.P2PError, match="NotActive"):
        bus.call(DEVICE, p2p.WIFI_P2P, "StopFind")
