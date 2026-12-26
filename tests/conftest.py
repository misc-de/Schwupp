"""Gemeinsame Vorkehrungen für alle Tests."""
from __future__ import annotations

import pytest

from app.mirror.miracast_stream import p2p


@pytest.fixture(autouse=True)
def _no_system_bus(monkeypatch):
    """Kein Test spricht den echten NetworkManager an: Eine Wi-Fi-Direct-Suche
    wechselte am Rechner des Entwicklers den Funkkanal. Tests geben ihren
    eigenen Bus mit."""
    def refuse(self) -> None:  # noqa: ANN001
        raise p2p.P2PError("Tests nutzen den Systembus nicht")

    monkeypatch.setattr(p2p.Bus, "__init__", refuse)
    p2p.connected.clear()
    yield
    p2p.connected.clear()
