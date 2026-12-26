"""Wi-Fi Direct über NetworkManager: Empfänger suchen, Gruppe aufbauen, trennen.

NetworkManager führt für jede WLAN-Karte mit P2P ein eigenes Gerät
(``wifi-p2p``). Darüber sucht Schwupp nach Gegenstellen; Miracast-Empfänger
melden sich mit WFD-Elementen (:mod:`.wfd`). Verbunden wird mit einer
flüchtigen Verbindung (``persist=volatile``), die an Schwupps Bus-Verbindung
hängt (``bind-activation=dbus-client``): Endet Schwupp unerwartet, löst
NetworkManager die Gruppe selbst auf. Ist das Telefon Gruppenleiter, verteilt
NetworkManager die Adressen (Methode ``auto`` wird dort zu ``shared``).

Gesucht wird nur auf P2P-Geräten, die NetworkManager verwaltet. Ein Gerät, das
die Konfiguration auslässt (``unmanaged-devices``), bleibt unberührt – so
lässt sich Wi-Fi Direct je Telefon freigeben.

Alle Aufrufe sind synchron und dürfen aus Worker-Threads kommen.
"""
from __future__ import annotations

import contextlib
import getpass
import threading
import time
from dataclasses import dataclass

from ...i18n import t
from . import wfd

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
PROPS = "org.freedesktop.DBus.Properties"
DEVICE = f"{NM}.Device"
WIFI_P2P = f"{NM}.Device.WifiP2P"
PEER = f"{NM}.WifiP2PPeer"
ACTIVE = f"{NM}.Connection.Active"
IP4 = f"{NM}.IP4Config"

DEVICE_TYPE_WIFI_P2P = 30
# Ab diesem Gerätezustand verwaltet NetworkManager das Gerät und es ist bereit
STATE_DISCONNECTED = 30
AC_ACTIVATED, AC_DEACTIVATING, AC_DEACTIVATED = 2, 3, 4
# Wie lange NetworkManager je Suche sucht (StartFind nimmt 1–600 s)
FIND_TIMEOUT_S = 30
# Bis die Gruppe steht – mancher Fernseher fragt erst, ob er die Verbindung annimmt
CONNECT_TIMEOUT_S = 60.0
_POLL_S = 0.3
_CALL_TIMEOUT_MS = 10_000

# Solange eine Gruppe steht, sucht niemand: Eine Suche wechselt den Kanal und
# risse Lücken in den Strom
connected = threading.Event()


class P2PError(Exception):
    """Wi-Fi Direct ist nicht da oder der Aufbau der Gruppe scheiterte."""


class Bus:
    """Dünne Hülle um den Systembus (für Tests austauschbar)."""

    def __init__(self) -> None:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        self._Gio, self._GLib = Gio, GLib
        self._conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    def call(self, path: str, iface: str, method: str, signature: str | None = None,
             args: tuple = ()):  # noqa: ANN201
        params = self._GLib.Variant(f"({signature})", args) if signature else None
        try:
            result = self._conn.call_sync(NM, path, iface, method, params, None,
                                          self._Gio.DBusCallFlags.NONE, _CALL_TIMEOUT_MS, None)
        except self._GLib.Error as exc:
            raise P2PError(exc.message) from exc
        return result.unpack() if result is not None else ()

    def get(self, path: str, iface: str, name: str):  # noqa: ANN201
        return self.call(path, PROPS, "Get", "ss", (iface, name))[0]

    def get_all(self, path: str, iface: str) -> dict:
        return self.call(path, PROPS, "GetAll", "s", (iface,))[0]

    def variant(self, signature: str, value):  # noqa: ANN001, ANN201
        return self._GLib.Variant(signature, value)


@dataclass(frozen=True)
class Peer:
    path: str
    name: str
    hw_address: str
    model: str
    info: wfd.DeviceInfo


@dataclass(frozen=True)
class Target:
    """``ReceiverInfo.raw`` eines Miracast-Geräts: wo NetworkManager es führt."""

    device: str        # P2P-Gerät von NetworkManager
    peer: Peer


@dataclass(frozen=True)
class Group:
    active: str        # Pfad der aktiven Verbindung
    interface: str     # z. B. p2p-wlan0-0
    address: str       # eigene IPv4-Adresse in der Gruppe


class P2P:
    def __init__(self, bus: Bus | None = None) -> None:
        self.bus = bus if bus is not None else Bus()

    # -- Gerät ------------------------------------------------------------------
    def device(self) -> str | None:
        """Pfad des ersten P2P-Geräts, das NetworkManager verwaltet, sonst None."""
        for path in self.bus.call(NM_PATH, NM, "GetDevices")[0]:
            try:
                kind = self.bus.get(path, DEVICE, "DeviceType")
                state = self.bus.get(path, DEVICE, "State")
            except P2PError:
                continue
            if kind == DEVICE_TYPE_WIFI_P2P and state >= STATE_DISCONNECTED:
                return path
        return None

    # -- Suche ------------------------------------------------------------------
    def start_find(self, device: str, timeout_s: int = FIND_TIMEOUT_S) -> None:
        options = {"timeout": self.bus.variant("i", int(timeout_s))}
        self.bus.call(device, WIFI_P2P, "StartFind", "a{sv}", (options,))

    def stop_find(self, device: str) -> None:
        with contextlib.suppress(P2PError):       # Suche lief nicht (mehr)
            self.bus.call(device, WIFI_P2P, "StopFind")

    def peers(self, device: str) -> list[Peer]:
        """Gefundene Miracast-Empfänger (Gegenstellen ohne Bild fallen weg)."""
        found: list[Peer] = []
        for path in self.bus.get(device, WIFI_P2P, "Peers"):
            try:
                props = self.bus.get_all(path, PEER)
            except P2PError:
                continue        # gerade verschwunden
            info = wfd.parse_device_info(bytes(props.get("WfdIEs") or b""))
            mac = str(props.get("HwAddress") or "").lower()
            if info is None or not info.is_sink or not mac:
                continue
            model = str(props.get("Model") or props.get("Manufacturer") or "")
            found.append(Peer(path, str(props.get("Name") or mac), mac, model, info))
        return found

    # -- Gruppe -----------------------------------------------------------------
    def connect(self, device: str, peer: Peer | str, hw_address: str, name: str = "",
                timeout_s: float = CONNECT_TIMEOUT_S) -> Group:
        """Baut die Gruppe mit dem Empfänger auf und wartet, bis sie Adressen hat."""
        peer_path = peer.path if isinstance(peer, Peer) else peer
        v = self.bus.variant
        connection = {
            "connection": {
                "id": v("s", f"Miracast {name or hw_address}"),
                "type": v("s", "wifi-p2p"),
                "autoconnect": v("b", False),
                # Eigene Verbindung des Nutzers: braucht nur das Recht dazu, keine Admin-PIN
                "permissions": v("as", [f"user:{getpass.getuser()}"]),
            },
            "wifi-p2p": {
                "peer": v("s", hw_address.upper()),
                "wfd-ies": v("ay", wfd.device_info_ie()),
            },
            "ipv4": {"method": v("s", "auto"), "never-default": v("b", True)},
            "ipv6": {"method": v("s", "disabled")},
        }
        options = {"persist": v("s", "volatile"), "bind-activation": v("s", "dbus-client")}
        try:
            _path, active, _result = self.bus.call(
                NM_PATH, NM, "AddAndActivateConnection2", "a{sa{sv}}ooa{sv}",
                (connection, device, peer_path, options))
        except P2PError as exc:
            raise P2PError(t("miracast.p2p_failed", error=exc)) from exc
        connected.set()
        try:
            self._wait_activated(active, timeout_s)
            return Group(active, self._interface(device), self._address(active))
        except Exception:
            self.disconnect(active)
            raise

    def _wait_activated(self, active: str, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                state = self.bus.get(active, ACTIVE, "State")
            except P2PError as exc:
                # Die aktive Verbindung verschwindet, wenn der Aufbau scheitert
                raise P2PError(t("miracast.rejected")) from exc
            if state == AC_ACTIVATED:
                return
            if state in (AC_DEACTIVATING, AC_DEACTIVATED):
                raise P2PError(t("miracast.rejected"))
            if time.monotonic() > deadline:
                raise P2PError(t("miracast.p2p_timeout"))
            time.sleep(_POLL_S)

    def _interface(self, device: str) -> str:
        try:
            return str(self.bus.get(device, DEVICE, "IpInterface") or "")
        except P2PError:
            return ""

    def _address(self, active: str) -> str:
        config = self.bus.get(active, ACTIVE, "Ip4Config")
        if not config or config == "/":
            raise P2PError(t("miracast.no_address"))
        for entry in self.bus.get(config, IP4, "AddressData"):
            address = str(entry.get("address") or "")
            if address:
                return address
        raise P2PError(t("miracast.no_address"))

    def disconnect(self, active: str) -> None:
        """Löst die Gruppe auf (mehrfach aufrufbar)."""
        try:
            self.bus.call(NM_PATH, NM, "DeactivateConnection", "o", (active,))
        except P2PError:
            pass        # schon weg
        finally:
            connected.clear()
