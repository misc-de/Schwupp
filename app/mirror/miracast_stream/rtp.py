"""RTP-Versand des MPEG-TS-Stroms an den Miracast-Empfänger.

Der Muxer liefert je Puffer sieben TS-Pakete (1316 Byte): genau die Nutzlast
eines RTP-Pakets mit Typ 33 (MP2T). Kopf und Zeitstempel (90 kHz ab dem
Versand) setzt diese Klasse selbst; so lässt sich der Strom anhalten, wenn der
Empfänger PAUSE schickt, und das Ziel erst nach PLAY setzen.
"""
from __future__ import annotations

import contextlib
import random
import socket
import struct
import threading
import time

PAYLOAD_TYPE = 33          # MP2T
TS_PACKET = 188
PACKETS_PER_RTP = 7        # 1316 Byte, passt in jedes WLAN-MTU
CLOCK_RATE = 90000


def rtp_header(seq: int, timestamp: int, ssrc: int, marker: bool = False) -> bytes:
    return struct.pack(">BBHII", 0x80, PAYLOAD_TYPE | (0x80 if marker else 0),
                       seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc)


class RtpSender:
    """Schickt TS-Daten als RTP an einen Empfänger (UDP, ein Socket)."""

    def __init__(self, bind_host: str = "0.0.0.0") -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((bind_host, 0))
        self.port = self.sock.getsockname()[1]
        self._dest: tuple[str, int] | None = None
        self._paused = False
        self._seq = random.randrange(1 << 16)
        self._ssrc = random.randrange(1, 1 << 32)
        self._start = time.monotonic()
        self._lock = threading.Lock()
        self.sent = 0            # Pakete, für Tests und Log

    def set_destination(self, host: str, port: int) -> None:
        with self._lock:
            self._dest = (host, port)

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def send_ts(self, data: bytes) -> None:
        """Teilt *data* in RTP-Pakete zu je sieben TS-Paketen und schickt sie."""
        with self._lock:
            dest = self._dest
            if dest is None or self._paused:
                return
            timestamp = int((time.monotonic() - self._start) * CLOCK_RATE)
            chunk = TS_PACKET * PACKETS_PER_RTP
            for pos in range(0, len(data), chunk):
                packet = rtp_header(self._seq, timestamp, self._ssrc) + data[pos:pos + chunk]
                self._seq = (self._seq + 1) & 0xFFFF
                try:
                    self.sock.sendto(packet, dest)
                except OSError:
                    # Volles Sendefenster oder Empfänger kurz weg: dieses Paket fehlt,
                    # der nächste Schlüsselrahmen heilt das Bild
                    continue
                self.sent += 1

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.close()
