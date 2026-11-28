"""Gerätesuche: ein Fernseher mit Cast und AirPlay steht zweimal in der Liste."""
from __future__ import annotations

import pytest
from zeroconf import ServiceStateChange

from app import discovery
from app.discovery import Discovery, ReceiverInfo

TV = "192.0.2.33"
VIDEO = "0x5A7FFEE6,0x0"      # Bit 0 (Video) und Bit 7 (Bildschirm) gesetzt
AUDIO_ONLY = "0x445F8A00,0x1C340"


class FakeServiceInfo:
    def __init__(self, props: dict[str, str], host: str = TV, port: int = 7000) -> None:
        self.properties = {k.encode(): v.encode() for k, v in props.items()}
        self.port = port
        self._host = host

    def parsed_addresses(self, version):  # noqa: ANN001
        return [self._host] if self._host else []


class FakeZeroconf:
    def __init__(self, info: FakeServiceInfo | None) -> None:
        self.info = info

    def get_service_info(self, service_type, name, timeout=0):  # noqa: ANN001
        return self.info

    def close(self) -> None:
        pass


@pytest.fixture
def found(monkeypatch):
    monkeypatch.setattr(discovery.zeroconf, "Zeroconf", lambda: FakeZeroconf(None))
    listed: dict[str, ReceiverInfo] = {}
    events: list[tuple[str, str]] = []

    def add(info: ReceiverInfo) -> None:
        listed[info.uuid] = info
        events.append(("add", info.uuid))

    def remove(uuid: str) -> None:
        listed.pop(uuid, None)
        events.append(("remove", uuid))

    d = Discovery(add, remove)
    d.events = events
    return d, listed


def announce(d: Discovery, props: dict[str, str], name: str = "Gallery._airplay._tcp.local.",
             host: str = TV) -> None:
    d._airplay_change(FakeZeroconf(FakeServiceInfo(props, host)), discovery.AIRPLAY_SERVICE,
                      name, ServiceStateChange.Added)


def vanish(d: Discovery, name: str = "Gallery._airplay._tcp.local.") -> None:
    d._airplay_change(FakeZeroconf(None), discovery.AIRPLAY_SERVICE, name,
                      ServiceStateChange.Removed)


def receiver(kind: str, uuid: str, host: str = TV, port: int = 0, raw: object = None) -> ReceiverInfo:
    return ReceiverInfo(kind=kind, uuid=uuid, name="Gallery", host=host, port=port,
                        model="OLED", raw=raw)


def test_lg_with_cast_receiver_is_listed_as_cast_and_airplay(found, monkeypatch):
    d, listed = found
    monkeypatch.setattr(discovery, "_is_cast_receiver", lambda host: True)
    announce(d, {"manufacturer": "LG", "model": "OLED55", "features": VIDEO})
    assert set(listed) == {f"cast:{TV}", f"airplay:{TV}"}
    assert {i.name for i in listed.values()} == {"Gallery"}
    assert listed[f"airplay:{TV}"].port == 7000
    assert listed[f"cast:{TV}"].port == 8009


def test_lg_without_cast_receiver_is_webos_and_airplay(found, monkeypatch):
    d, listed = found
    monkeypatch.setattr(discovery, "_is_cast_receiver", lambda host: False)
    announce(d, {"manufacturer": "lg", "features": VIDEO})
    assert set(listed) == {f"webos:{TV}", f"airplay:{TV}"}


def test_lg_without_video_keeps_only_its_cast_way(found, monkeypatch):
    d, listed = found
    monkeypatch.setattr(discovery, "_is_cast_receiver", lambda host: True)
    announce(d, {"manufacturer": "LG", "features": AUDIO_ONLY})
    assert set(listed) == {f"cast:{TV}"}


def test_chromecast_from_mdns_stays_next_to_airplay(found):
    d, listed = found
    d._emit_add(receiver("chromecast", "cast:abc", port=8009, raw=object()))
    announce(d, {"manufacturer": "Hisense", "features": VIDEO})
    assert set(listed) == {"cast:abc", f"airplay:{TV}"}
    # Ein späterer 8009-Probe desselben TVs verdrängt die echte CastInfo nicht
    d._emit_add(receiver("chromecast", f"cast:{TV}", port=8009))
    assert set(listed) == {"cast:abc", f"airplay:{TV}"}


def test_speaker_without_video_is_not_a_mirror_target(found):
    d, listed = found
    announce(d, {"manufacturer": "Sonos", "features": AUDIO_ONLY})
    announce(d, {"features": AUDIO_ONLY}, host="")
    assert listed == {}
    assert d._airplay_by_service == {}


def test_missing_service_info_is_ignored(found):
    d, listed = found
    d._airplay_change(FakeZeroconf(None), discovery.AIRPLAY_SERVICE, "x._airplay._tcp.local.",
                      ServiceStateChange.Added)
    assert listed == {}


def test_airplay_replaces_dlna_and_raop_of_the_same_tv(found):
    d, listed = found
    d._emit_add(receiver("dlna", f"dlna:{TV}"))
    announce(d, {"manufacturer": "Hisense", "features": VIDEO})
    assert set(listed) == {f"airplay:{TV}"}
    assert ("remove", f"dlna:{TV}") in d.events
    # Die nächsten DLNA-Runden und das RAOP-Announcement kommen nicht dazu
    d._emit_add(receiver("dlna", f"dlna:{TV}"))
    d._emit_add(receiver("raop", "raop:AA", port=7000))
    assert set(listed) == {f"airplay:{TV}"}


def test_airplay_leaves_a_cast_entry_on_the_host_in_place(found):
    d, listed = found
    d._emit_add(receiver("chromecast", f"cast:{TV}", port=8009))
    announce(d, {"features": VIDEO})
    assert set(listed) == {f"cast:{TV}", f"airplay:{TV}"}
    assert not any(e[0] == "remove" for e in d.events)


def test_repeated_announcement_adds_nothing_new(found):
    d, listed = found
    announce(d, {"features": VIDEO})
    announce(d, {"features": VIDEO})
    assert d.events == [("add", f"airplay:{TV}")]


def test_vanished_tv_takes_both_entries_along(found, monkeypatch):
    d, listed = found
    monkeypatch.setattr(discovery, "_is_cast_receiver", lambda host: True)
    announce(d, {"manufacturer": "LG", "features": VIDEO})
    vanish(d)
    assert listed == {}
    # Ein zweites Removed findet nichts mehr
    vanish(d)
    assert listed == {}


def test_vanish_keeps_an_entry_that_a_better_backend_took_over(found, monkeypatch):
    d, listed = found
    monkeypatch.setattr(discovery, "_is_cast_receiver", lambda host: True)
    announce(d, {"manufacturer": "LG", "features": VIDEO})
    # pychromecast findet denselben TV mit echter CastInfo und anderer UUID
    d._emit_add(receiver("chromecast", "cast:real", port=8009, raw=object()))
    vanish(d)
    assert set(listed) == {"cast:real"}


def test_dlna_returns_after_airplay_is_gone(found):
    d, listed = found
    announce(d, {"features": VIDEO})
    vanish(d)
    d._emit_add(receiver("dlna", f"dlna:{TV}"))
    assert set(listed) == {f"dlna:{TV}"}


def test_cast_group_and_other_networks(found):
    d, listed = found
    d._emit_add(receiver("chromecast", f"cast:{TV}", port=8009))
    d._emit_add(receiver("dlna", f"dlna:{TV}"))          # Cast schlägt DLNA
    d._emit_add(receiver("chromecast", "cast:group", port=32187))   # Gruppe: eigener Eintrag
    assert set(listed) == {f"cast:{TV}", "cast:group"}
    # Derselbe AirPlay-TV in einem zweiten Netz bleibt ein Eintrag
    announce(d, {"features": VIDEO})
    announce(d, {"features": VIDEO}, name="Gallery-2._airplay._tcp.local.", host="198.51.100.33")
    assert sum(1 for i in d._by_host.values() if i.kind == "airplay") == 2
    d._emit_add(receiver("airplay", f"airplay:{TV}", host="198.51.100.7"))
    assert [k for k, i in d._by_host.items() if i.uuid == f"airplay:{TV}"] == ["198.51.100.7#airplay"]
