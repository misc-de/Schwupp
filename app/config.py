"""Einfache, persistente Konfiguration (JSON unter XDG_CONFIG_HOME/schwupp)."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

_DEFAULTS: dict[str, Any] = {
    # Welche Engine fürs Bildschirm-Spiegeln genutzt wird:
    #   "native" – eigenes Cast-Streaming (<1 s, live bestätigt) [Standard]
    #   "hls"    – GStreamer -> HLS -> Default Media Receiver (robust, ~7 s)
    #   "dlnats" – endloser MPEG-TS an DLNA-Renderer (~1–3 s, gerätabhängig)
    "mirror_engine": "native",
    # Video-Parameter fürs Spiegeln
    "mirror_bitrate_kbps": 6000,
    "mirror_fps": 30,
    "mirror_height": 1080,   # 16:9-Zielhöhe (Breite wird daraus berechnet)
    "mirror_target_delay_ms": 150,  # Playout-Puffer am Receiver (native Engine)
    # Systemton mitspiegeln (Monitor der Standard-Ausgabe). Fehlt die Quelle
    # oder lehnt der Receiver den Audio-Stream ab, läuft das Bild trotzdem.
    "mirror_audio": True,
    # H.264-Encoder: "auto" nimmt den ersten verfügbaren (x264enc bevorzugt),
    # sonst "x264" | "openh264" | "vaapi" | "v4l2" erzwingen.
    "mirror_encoder": "auto",
    # Farbsättigung des gespiegelten Bildes (1.0 = unverändert). Fernseher zeigen es
    # sonst flau gegenüber dem Bildschirm, von dem es kommt; 0.5–2.0.
    "mirror_saturation": 1.1,
    # Codec der AirPlay-Spiegelung: "h264" oder "hevc". HEVC verlangt die größte
    # Fläche, die der Empfänger meldet (oft 4K) – manche Geräte zeigen dann nur
    # ein Standbild, siehe docs/MIRRORING.md.
    "mirror_airplay_codec": "h264",
    # Nimmt dieses AirPlay-Gerät Bewegtbild an? Wird beim ersten abgelehnten
    # Versuch auf false gesetzt; danach bietet Schwupp dort keine Videos mehr an
    # (Ton und Bildschirmspiegelung laufen weiter). Manuell wieder einschaltbar.
    "airplay_video": True,
    # Zuletzt genutztes Gerät (UUID) – für Auto-Reconnect-Komfort
    "last_device_uuid": "",
    # Zeitpunkt der letzten Update-Prüfung (ISO-String, vom Updater gesetzt)
    "last_update_check": "",
    # Gespeicherte webOS-client_keys je TV-Host: {"192.168.0.33": "<key>"}
    "webos_keys": {},
    # Gespeicherte AirPlay-Pairing-Credentials je TV-Host (pyatv-Format)
    "airplay_creds": {},
    # Kopplungen fürs Spiegeln je Host, wo der Empfänger dafür eine eigene will
    # (Apple-Geräte: Typ 5 mit Freigabe für die Bildschirmaufnahme)
    "airplay_mirror_creds": {},
    # AirPlay-Hosts, die PTP anbieten, aber keine Uhr liefern: dort gleich NTP
    "airplay_ntp_only": [],
    # Gerätespezifische Overrides der DEVICE_KEYS je Geräte-UUID:
    #   {"cast:…": {"mirror_engine": "hls", "mirror_bitrate_kbps": 4000}}
    "device_overrides": {},
    # Fernseher, für die es Einstellungen gibt oder die schon gespiegelt haben:
    #   {"cast:…": {"name": "Wohnzimmer", "kind": "chromecast", "host": "…", "model": "…"}}
    # Damit können Einstellungs-Oberflächen (GNOME-Einstellungen über D-Bus)
    # ein Gerät auch zeigen, wenn es gerade nicht im Netz ist.
    "known_devices": {},
}

# Diese Schlüssel sind pro Gerät überschreibbar; sonst gilt der globale Default.
DEVICE_KEYS = (
    "mirror_engine", "mirror_bitrate_kbps", "mirror_fps",
    "mirror_height", "mirror_target_delay_ms", "mirror_audio", "mirror_encoder",
    "mirror_airplay_codec", "airplay_video", "mirror_saturation",
)


def device_keys(info: Any) -> list[str]:
    """Kandidaten-Schlüssel für Geräte-Overrides eines ReceiverInfo.

    Die uuid eines Cast-Geräts ist nicht stabil: Es kann über den CastBrowser
    (echte ``cast:<uuid>``) ODER über den SSDP/AirPlay-Fallback (``cast:<host>``)
    erscheinen. Damit Geräte-Einstellungen über einen solchen Pfad-Wechsel hinweg
    erhalten bleiben, werden beide Schlüssel (uuid zuerst, dann host) gepflegt
    und gelesen.
    """
    keys: list[str] = []
    uuid = getattr(info, "uuid", None)
    if uuid:
        keys.append(uuid)
    host = getattr(info, "host", None)
    # Prefix aus der uuid ableiten ("cast"/"webos"/"dlna") – NICHT aus ``kind``:
    # bei Cast ist die uuid ``cast:…``, das kind aber ``chromecast`` (Discovery
    # setzt ``cast:<host>`` als host-Fallback, siehe discovery.py).
    if uuid and host and ":" in uuid:
        host_key = f"{uuid.split(':', 1)[0]}:{host}"
        if host_key not in keys:
            keys.append(host_key)
    return keys


def _config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "schwupp" / "config.json"


class Config:
    """Dict-ähnlicher Zugriff mit Defaults und Speichern auf Wunsch."""

    def __init__(self) -> None:
        self._path = _config_path()
        # Tiefe Kopie: setdefault() auf device_overrides/known_devices darf die
        # Defaults selbst nicht verändern.
        self._data: dict[str, Any] = copy.deepcopy(_DEFAULTS)
        self._load()

    def _load(self) -> None:
        try:
            with self._path.open(encoding="utf-8") as fh:
                self._data.update(json.load(fh))
        except (FileNotFoundError, json.JSONDecodeError):
            pass

    def save(self) -> None:
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Nur für den Nutzer lesbar (mkstemp legt 0600 an): Die Datei hält die
        # webOS-Schlüssel und die AirPlay-Kopplungsdaten, mit denen man sich als
        # dieser Rechner beim Fernseher anmeldet. Eine ältere Datei mit 0644
        # ersetzt das os.replace. Eigener Name je Aufruf, weil auch
        # Verbindungs-Threads speichern.
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix="config.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2)
            os.replace(tmp, self._path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def __getitem__(self, key: str) -> Any:
        return self._data.get(key, _DEFAULTS.get(key))

    def __setitem__(self, key: str, value: Any) -> None:
        self._data[key] = value

    # -- Gerätespezifische Werte (mit globalem Default als Fallback) ----------
    def device_value(self, uuid: str, key: str) -> Any:
        ov = (self._data.get("device_overrides") or {}).get(uuid, {})
        return ov[key] if key in ov else self[key]

    def set_device_value(self, uuid: str, key: str, value: Any) -> None:
        devs = self._data.setdefault("device_overrides", {})
        devs.setdefault(uuid, {})[key] = value

    # -- Robuster Zugriff über mehrere Geräte-Schlüssel (uuid + host) ----------
    def device_value_for(self, info: Any, key: str) -> Any:
        """Geräte-Override über alle :func:`device_keys` (uuid bevorzugt)."""
        overrides = self._data.get("device_overrides") or {}
        for dev_key in device_keys(info):
            ov = overrides.get(dev_key, {})
            if key in ov:
                return ov[key]
        return self[key]

    def set_device_value_for(self, info: Any, key: str, value: Any) -> None:
        """Override unter allen :func:`device_keys` setzen (überlebt uuid-Wechsel)."""
        for dev_key in device_keys(info):
            self.set_device_value(dev_key, key, value)

    def has_device_values(self, info: Any) -> bool:
        """Gibt es für das Gerät eigene Werte (unter irgendeinem Geräte-Schlüssel)?"""
        overrides = self._data.get("device_overrides") or {}
        return any(overrides.get(k) for k in device_keys(info))

    def reset_device_values(self, info: Any) -> None:
        """Eigene Werte des Geräts löschen – danach gelten die globalen Defaults."""
        overrides = self._data.get("device_overrides") or {}
        for dev_key in device_keys(info):
            overrides.pop(dev_key, None)

    # -- Bekannte Geräte (für Einstellungen ohne laufende Suche) -------------
    def remember_device(self, info: Any) -> bool:
        """Gerät in ``known_devices`` merken; True, wenn sich etwas geändert hat."""
        entry = {"name": info.name, "kind": info.kind,
                 "host": info.host, "model": info.model or ""}
        known = self._data.setdefault("known_devices", {})
        if known.get(info.uuid) == entry:
            return False
        known[info.uuid] = entry
        return True

    def forget_device(self, uuid: str) -> None:
        (self._data.get("known_devices") or {}).pop(uuid, None)
