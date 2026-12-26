"""Miracast-Empfänger (Fire TV, Fernseher mit „Screen Mirroring“, Windows-PCs …).

Diese Geräte spiegeln nur: Sie nehmen weder Dateien noch Links an. Verbunden
wird über Wi-Fi Direct (:mod:`app.mirror.miracast_stream.p2p`), direkt von
Gerät zu Gerät und ohne Router. Danach öffnet der Empfänger den Steuerkanal
zu uns (TCP 7236); deshalb horcht dieser Receiver schon vor dem Aufbau der
Gruppe. Verbindungen, die nicht aus der Gruppe kommen, weist er ab.
"""
from __future__ import annotations

import contextlib
import socket
import time

from ..i18n import t
from ..mirror.miracast_stream import p2p, wfd
from ..mirror.miracast_stream.p2p import Target
from .base import Feature, Receiver

_FEATURES = {Feature.MIRROR_MIRACAST}
# So lange wartet der Aufbau auf den Steuerkanal des Empfängers
SINK_TIMEOUT_S = 20.0


class MiracastReceiver(Receiver):
    kind = "miracast"

    def __init__(self, info, context, p2p_client: p2p.P2P | None = None) -> None:  # noqa: ANN001
        super().__init__(info, context)
        self._p2p = p2p_client
        self._listener: socket.socket | None = None
        self.group: p2p.Group | None = None

    # -- Verbindung ---------------------------------------------------------------
    def connect(self, prompt_cb=None, pin_cb=None) -> None:  # noqa: ANN001
        target = self.info.raw
        if not isinstance(target, Target):
            raise RuntimeError(t("miracast.not_found"))
        self._listener = self._listen()
        try:
            client = self._p2p or p2p.P2P()
            self._p2p = client
            self.group = client.connect(target.device, target.peer, target.peer.hw_address,
                                        self.info.name)
        except Exception:
            self._close_listener()
            raise

    @staticmethod
    def _listen() -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", wfd.CONTROL_PORT))
        except OSError as exc:
            sock.close()
            raise RuntimeError(t("miracast.port_busy", port=wfd.CONTROL_PORT)) from exc
        sock.listen(4)
        return sock

    def accept_sink(self, timeout: float = SINK_TIMEOUT_S) -> socket.socket:
        """Wartet auf den Steuerkanal des Empfängers – nur aus der Gruppe.

        Der Port horcht auf allen Adressen, weil die der Gruppe erst nach dem
        Aufbau feststeht; wer über ein anderes Netz kommt, wird abgewiesen.
        """
        listener, group = self._listener, self.group
        if listener is None or group is None:
            raise RuntimeError(t("miracast.not_connected"))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(t("miracast.no_control"))
            listener.settimeout(left)
            try:
                sock, _peer = listener.accept()
            except TimeoutError as exc:
                raise RuntimeError(t("miracast.no_control")) from exc
            if sock.getsockname()[0] == group.address:
                sock.settimeout(None)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return sock
            sock.close()

    def _close_listener(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            with contextlib.suppress(OSError):
                listener.close()

    def disconnect(self) -> None:
        self._close_listener()
        group, self.group = self.group, None
        if group is not None and self._p2p is not None:
            self._p2p.disconnect(group.active)

    # -- Inhalte --------------------------------------------------------------------
    def play_media(self, url, mime, *, title=None, live=False) -> None:  # noqa: ANN001
        raise NotImplementedError(t("miracast.mirror_only"))

    def supports(self, feature: str) -> bool:
        return feature in _FEATURES
