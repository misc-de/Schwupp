"""Ein kleiner Miracast-Empfänger für die Tests der eigenen Engine.

Er spielt die Gegenseite so, wie Fernseher sie sprechen: verbindet sich mit dem
Steuerport des Senders, beantwortet M1, fragt mit M2 zurück, nennt in M3 seine
Formate, nimmt M4 an, schickt auf M5 SETUP und PLAY und empfängt danach den
RTP-Strom. Was er sieht, steht in Attributen, die die Tests auswerten.
"""
from __future__ import annotations

import contextlib
import socket
import struct
import threading
import time

from app.mirror.miracast_stream import rtsp

# So meldet sich ein üblicher Empfänger: Baseline bis Level 4.2 mit allen CEA-
# Formaten bis 1080p60, dazu High; Ton LPCM und AAC
FORMATS = ("40 00 02 10 0001FFFF 3FFFFFFF 00000FFF 00 0000 0000 11 none none, "
           "01 10 0001FFFF 3FFFFFFF 00000FFF 00 0000 0000 11 none none")
AUDIO = "LPCM 00000003 00, AAC 00000001 00"


def wait_for(predicate, timeout: float = 5.0) -> bool:  # noqa: ANN001
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeSink:
    def __init__(self, *, formats: str = FORMATS, audio: str = AUDIO,
                 public: str = "org.wfa.wfd1.0, GET_PARAMETER, SET_PARAMETER",
                 send_m2: bool = True, m4_status: int = 200, answer_keepalive: bool = True,
                 setup: bool = True, play: bool = True, close_after_m1: bool = False) -> None:
        self.formats = formats
        self.audio = audio
        self.public = public
        self.send_m2 = send_m2
        self.m4_status = m4_status
        self.answer_keepalive = answer_keepalive
        self.do_setup = setup
        self.do_play = play
        self.close_after_m1 = close_after_m1
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind(("127.0.0.1", 0))
        self.rtp.settimeout(0.2)
        self.rtp_port = self.rtp.getsockname()[1]
        self.requests: list[rtsp.Message] = []      # vom Sender
        self.responses: list[rtsp.Message] = []     # auf unsere Anfragen
        self.m4: dict[str, str] = {}
        self.packets: list[bytes] = []
        self.sock: socket.socket | None = None
        self.ended = threading.Event()              # Sender hat die Verbindung beendet
        self._cseq = 100
        self._lock = threading.Lock()
        self._stop = False

    # -- Verbindung -------------------------------------------------------------
    def attach(self, sock: socket.socket) -> None:
        """Übernimmt die Gegenseite einer bestehenden Verbindung."""
        self.sock = sock
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._receive_rtp, daemon=True).start()

    def connect(self, host: str, port: int) -> None:
        self.attach(socket.create_connection((host, port), timeout=5))

    def close(self) -> None:
        self._stop = True
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)
            self.sock.close()
        self.rtp.close()

    def send_request(self, method: str, uri: str = "rtsp://localhost/wfd1.0",
                     headers: dict[str, str] | None = None, body: str = "") -> None:
        with self._lock:
            self._cseq += 1
            cseq = self._cseq
        self.sock.sendall(rtsp.request(method, uri, cseq, headers, body))

    def reset(self) -> None:
        """Bricht die Verbindung hart ab (RST statt FIN).

        Erst den eigenen Lesethread lösen: Solange er in recv() hängt, hält er
        den Socket offen, und close() schickte gar nichts.
        """
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.sock.shutdown(socket.SHUT_RD)
        self.ended.wait(2)
        self.sock.close()

    def methods(self) -> list[str]:
        return [m.method for m in self.requests]

    def bodies(self) -> list[str]:
        return [m.text() for m in self.requests]

    # -- Lesen ------------------------------------------------------------------
    def _read(self) -> None:
        reader = rtsp.Reader()
        try:
            while not self._stop:
                data = self.sock.recv(65536)
                if not data:
                    self.ended.set()
                    return
                reader.feed(data)
                while (message := reader.next()) is not None:
                    if message.is_request:
                        self.requests.append(message)
                        self._answer(message)
                    else:
                        self.responses.append(message)
                        self._after_response(message)
        except OSError:
            self.ended.set()

    def _answer(self, message: rtsp.Message) -> None:
        text = message.text()
        if message.method == "OPTIONS":
            self.sock.sendall(rtsp.response(message.cseq, headers={"Public": self.public}))
            if self.close_after_m1:
                self.sock.shutdown(socket.SHUT_RDWR)
                return
            if self.send_m2:
                self.send_request("OPTIONS", "*", {"Require": "org.wfa.wfd1.0"})
        elif message.method == "GET_PARAMETER" and text.strip():
            body = (f"wfd_video_formats: {self.formats}\r\n"
                    f"wfd_audio_codecs: {self.audio}\r\n"
                    f"wfd_client_rtp_ports: RTP/AVP/UDP;unicast {self.rtp_port} 0 mode=play\r\n")
            self.sock.sendall(rtsp.response(message.cseq, body=body))
        elif message.method == "GET_PARAMETER":
            if self.answer_keepalive:
                self.sock.sendall(rtsp.response(message.cseq))
        elif message.method == "SET_PARAMETER" and "wfd_trigger_method" in text:
            self.sock.sendall(rtsp.response(message.cseq))
            if "SETUP" in text and self.do_setup:
                self.send_request("SETUP", "rtsp://127.0.0.1/wfd1.0/streamid=0",
                                  {"Transport": f"RTP/AVP/UDP;unicast;client_port={self.rtp_port}"})
            elif "TEARDOWN" in text:
                self.send_request("TEARDOWN", "rtsp://127.0.0.1/wfd1.0/streamid=0")
        elif message.method == "SET_PARAMETER":
            from app.mirror.miracast_stream import wfd
            self.m4 = wfd.parse_parameters(text)
            self.sock.sendall(rtsp.response(message.cseq, self.m4_status))
        else:
            self.sock.sendall(rtsp.response(message.cseq, 501))

    def _after_response(self, message: rtsp.Message) -> None:
        if "transport" in message.headers and self.do_play:
            self.session = message.headers.get("session", "").split(";")[0]
            self.send_request("PLAY", "rtsp://127.0.0.1/wfd1.0/streamid=0",
                              {"Session": self.session})

    # -- Strom ------------------------------------------------------------------
    def _receive_rtp(self) -> None:
        while not self._stop:
            try:
                packet, _addr = self.rtp.recvfrom(2048)
            except TimeoutError:
                continue
            except OSError:
                return
            self.packets.append(packet)

    def ts_pids(self) -> set[int]:
        """PIDs aller TS-Pakete, die als RTP (Typ 33) ankamen."""
        pids: set[int] = set()
        for packet in list(self.packets):
            if len(packet) < 12 or packet[1] & 0x7F != 33:
                continue
            payload = packet[12:]
            for pos in range(0, len(payload) - 187, 188):
                if payload[pos] == 0x47:
                    pids.add(struct.unpack_from(">H", payload, pos + 1)[0] & 0x1FFF)
        return pids
