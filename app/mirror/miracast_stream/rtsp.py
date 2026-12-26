"""RTSP für Wi-Fi Display: Nachrichten in beide Richtungen auf einer Verbindung.

Anders als bei AirPlay ist der Sender hier der Server: Der Empfänger öffnet
die TCP-Verbindung, danach fragen beide Seiten an. Der Sender beginnt (M1),
der Empfänger fragt zurück (M2), später kommen SETUP und PLAY vom Empfänger,
Keep-alive und Ende vom Sender. Ein Leser zerlegt den Strom in Anfragen und
Antworten; wer was beantwortet, entscheidet die Sitzung.
"""
from __future__ import annotations

from dataclasses import dataclass, field

_HEADER_LIMIT = 64 * 1024
_BODY_LIMIT = 64 * 1024
VERSION = "RTSP/1.0"


class RtspError(Exception):
    """Kaputter Strom oder geschlossene Verbindung: Die Sitzung ist zu Ende."""


@dataclass
class Message:
    """Anfrage (``method`` gesetzt) oder Antwort (``status`` gesetzt)."""

    method: str = ""
    uri: str = ""
    status: int = 0
    reason: str = ""
    headers: dict[str, str] = field(default_factory=dict)   # Namen klein
    body: bytes = b""

    @property
    def is_request(self) -> bool:
        return bool(self.method)

    @property
    def cseq(self) -> int:
        try:
            return int(self.headers.get("cseq", ""))
        except ValueError:
            return -1

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def parse_head(head: bytes) -> Message:
    """Erste Zeile und Header (ohne Leerzeile)."""
    lines = head.decode("latin-1").split("\r\n")
    first = lines[0].split(" ", 2)
    if len(first) < 2:
        raise RtspError(f"ungültige erste Zeile {lines[0]!r}")
    if first[0].startswith("RTSP/"):
        try:
            message = Message(status=int(first[1]), reason=first[2] if len(first) > 2 else "")
        except ValueError as exc:
            raise RtspError(f"ungültiger Status {first[1]!r}") from exc
    elif len(first) == 3 and first[2].startswith("RTSP/"):
        message = Message(method=first[0].upper(), uri=first[1])
    else:
        raise RtspError(f"ungültige erste Zeile {lines[0]!r}")
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if not sep:
            raise RtspError(f"ungültiger Header {line!r}")
        message.headers[name.strip().lower()] = value.strip()
    return message


class Reader:
    """Zerlegt den TCP-Strom in Nachrichten (``feed`` + ``next``)."""

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, data: bytes) -> None:
        self._buffer += data

    def next(self) -> Message | None:
        """Nächste vollständige Nachricht oder None, wenn noch Bytes fehlen."""
        # Leerzeilen zwischen Nachrichten (manche Empfänger schicken sie) überspringen
        self._buffer = self._buffer.lstrip(b"\r\n")
        end = self._buffer.find(b"\r\n\r\n")
        if end < 0:
            if len(self._buffer) > _HEADER_LIMIT:
                raise RtspError("Header zu groß")
            return None
        message = parse_head(self._buffer[:end])
        try:
            length = int(message.headers.get("content-length", "0") or 0)
        except ValueError as exc:
            raise RtspError("ungültige Content-Length") from exc
        if not 0 <= length <= _BODY_LIMIT:
            raise RtspError(f"Content-Length {length} außerhalb der Grenzen")
        start = end + 4
        if len(self._buffer) < start + length:
            return None
        message.body = self._buffer[start:start + length]
        self._buffer = self._buffer[start + length:]
        return message


def _serialize(first: str, cseq: int, headers: dict[str, str], body: bytes,
               content_type: str) -> bytes:
    lines = [first, f"CSeq: {cseq}"]
    lines += [f"{name}: {value}" for name, value in headers.items()]
    if body:
        if content_type:
            lines.append(f"Content-Type: {content_type}")
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def request(method: str, uri: str, cseq: int, headers: dict[str, str] | None = None,
            body: str = "", content_type: str = "text/parameters") -> bytes:
    return _serialize(f"{method} {uri} {VERSION}", cseq, headers or {},
                      body.encode(), content_type)


REASONS = {200: "OK", 400: "Bad Request", 454: "Session Not Found",
           455: "Method Not Valid in This State", 501: "Not Implemented"}


def response(cseq: int, status: int = 200, headers: dict[str, str] | None = None,
             body: str = "") -> bytes:
    return _serialize(f"{VERSION} {status} {REASONS.get(status, 'OK')}", cseq,
                      headers or {}, body.encode(), "text/parameters")


def client_port(transport: str) -> int:
    """RTP-Port des Empfängers aus einem Transport-Header (``client_port=19000[-19001]``)."""
    for part in transport.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.lower() == "client_port":
            try:
                return int(value.split("-")[0])
            except ValueError:
                break
    return 0
