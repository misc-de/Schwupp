"""Steuerkanal einer Miracast-Sitzung (Wi-Fi Display, RTSP M1–M16).

Ablauf, wenn der Empfänger sich verbunden hat:

* **M1** Sender fragt, ob der Empfänger Wi-Fi Display spricht (OPTIONS),
* **M2** Empfänger fragt dasselbe zurück,
* **M3** Sender fragt Formate, Ton und RTP-Port ab (GET_PARAMETER),
* **M4** Sender legt fest, was er schickt (SET_PARAMETER),
* **M5** Sender bittet um SETUP, **M6/M7** Empfänger schickt SETUP und PLAY,
* danach Keep-alive (GET_PARAMETER) und bei Bedarf ein Schlüsselbild
  (``wfd_idr_request``), am Ende TEARDOWN – von welcher Seite auch immer.

Ein Lesethread zerlegt die Verbindung in Nachrichten: Antworten weckt er
beim wartenden Aufrufer, Anfragen des Empfängers beantwortet er selbst.
"""
from __future__ import annotations

import contextlib
import secrets
import socket
import threading
import time
from collections.abc import Callable

from ...i18n import t
from . import rtsp, wfd

WFD_URI = "rtsp://localhost/wfd1.0"
REQUIRE = "org.wfa.wfd1.0"
PUBLIC = ("org.wfa.wfd1.0, SETUP, TEARDOWN, PLAY, PAUSE, GET_PARAMETER, "
          "SET_PARAMETER")
# So lange wartet jeder Schritt auf die Antwort
STEP_TIMEOUT_S = 6.0
# Bis SETUP und PLAY nach M5 da sind
PLAY_TIMEOUT_S = 10.0
# Laufzeit der Sitzung, die M6 nennt, und Abstand der Keep-alives davor
SESSION_TIMEOUT_S = 30
KEEPALIVE_S = 25.0
# So lange bekommt der Empfänger nach unserem TEARDOWN-Wunsch Zeit
TEARDOWN_WAIT_S = 2.0


class WfdSession:
    def __init__(self, sock: socket.socket, server_port: int, *,
                 on_idr: Callable[[], None] | None = None,
                 on_pause: Callable[[], None] | None = None,
                 on_play: Callable[[], None] | None = None,
                 on_teardown: Callable[[], None] | None = None,
                 on_failure: Callable[[str], None] | None = None,
                 step_timeout: float = STEP_TIMEOUT_S,
                 keepalive_s: float = KEEPALIVE_S) -> None:
        self.sock = sock
        self.server_port = server_port
        self.local_host = sock.getsockname()[0]
        self.peer_host = sock.getpeername()[0]
        self._on_idr = on_idr
        self._on_pause = on_pause
        self._on_play = on_play
        self._on_teardown = on_teardown
        self._on_failure = on_failure
        self._step_timeout = step_timeout
        self._keepalive_s = keepalive_s
        self.session_id = str(secrets.randbelow(90_000_000) + 10_000_000)
        self.selection: wfd.Selection | None = None
        self.client_port = 0
        self._cseq = 0
        self._send_lock = threading.Lock()
        self._cond = threading.Condition()
        self._responses: dict[int, rtsp.Message] = {}
        self._options_seen = threading.Event()
        self._playing = threading.Event()
        self._teardown_seen = threading.Event()
        self._closed = False
        self._error = ""
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                         name="miracast-rtsp")
        self._reader.start()

    # -- Senden und Warten ---------------------------------------------------------
    def _send(self, data: bytes) -> None:
        with self._send_lock:
            self.sock.sendall(data)

    def _request(self, method: str, uri: str = WFD_URI, body: str = "",
                 headers: dict[str, str] | None = None) -> rtsp.Message:
        with self._cond:
            self._cseq += 1
            cseq = self._cseq
        try:
            self._send(rtsp.request(method, uri, cseq, headers, body))
        except OSError as exc:
            raise wfd.WfdError(f"{method}: {exc}") from exc
        deadline = time.monotonic() + self._step_timeout
        with self._cond:
            while cseq not in self._responses:
                if self._error:
                    raise wfd.WfdError(self._error)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise wfd.WfdError(t("miracast.no_answer", method=method))
                self._cond.wait(left)
            answer = self._responses.pop(cseq)
        if answer.status != 200:
            raise wfd.WfdError(t("miracast.refused", method=method,
                                   status=f"{answer.status} {answer.reason}".strip()))
        return answer

    def _wait(self, event: threading.Event, timeout: float, what: str) -> None:
        deadline = time.monotonic() + timeout
        while not event.wait(0.1):
            if self._error:
                raise wfd.WfdError(self._error)
            if time.monotonic() > deadline:
                raise wfd.WfdError(t("miracast.missing_step", what=what))

    # -- Ablauf --------------------------------------------------------------------
    def negotiate(self, height: int, fps: int, audio: bool) -> wfd.Selection:
        """M1–M4: Fähigkeiten abfragen und festlegen, was gesendet wird."""
        answer = self._request("OPTIONS", "*", headers={"Require": REQUIRE})
        if REQUIRE not in answer.headers.get("public", ""):
            raise wfd.WfdError(t("miracast.not_wfd"))
        self._wait(self._options_seen, self._step_timeout, "OPTIONS (M2)")
        answer = self._request("GET_PARAMETER", body=wfd.query_body())
        params = wfd.parse_parameters(answer.text())
        selection = wfd.select(params, height, fps, audio)
        self._request("SET_PARAMETER", body=wfd.set_parameters(selection, self.local_host))
        self.selection = selection
        return selection

    def start(self, timeout: float = PLAY_TIMEOUT_S) -> tuple[str, int]:
        """M5–M7: SETUP anstoßen, auf PLAY warten. Gibt das RTP-Ziel zurück."""
        if self.selection is None:
            raise wfd.WfdError("Sitzung ist nicht ausgehandelt")
        self._request("SET_PARAMETER", body=wfd.trigger_body("SETUP"))
        self._wait(self._playing, timeout, "PLAY")
        threading.Thread(target=self._keepalive_loop, daemon=True,
                         name="miracast-keepalive").start()
        return self.peer_host, self.client_port or self.selection.rtp_port

    def request_idr(self) -> None:
        if self._on_idr is not None:
            self._on_idr()

    def close(self) -> None:
        """Beendet die Sitzung: TEARDOWN anstoßen, kurz warten, Verbindung zu.

        Blockiert nicht: Den Rest erledigt ein Hintergrundthread.
        """
        if self._closed:
            return
        playing = self._playing.is_set() and not self._teardown_seen.is_set()
        self._closed = True
        if not playing:
            self._shutdown()
            return
        with self._cond:
            self._cseq += 1
            cseq = self._cseq
        with contextlib.suppress(OSError):
            self._send(rtsp.request("SET_PARAMETER", WFD_URI, cseq,
                                    {"Session": self.session_id},
                                    wfd.trigger_body("TEARDOWN")))

        def finish() -> None:
            self._teardown_seen.wait(TEARDOWN_WAIT_S)
            self._shutdown()

        threading.Thread(target=finish, daemon=True, name="miracast-teardown").start()

    def _shutdown(self) -> None:
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            self.sock.close()

    # -- Lesen ---------------------------------------------------------------------
    def _read_loop(self) -> None:
        reader = rtsp.Reader()
        reason = t("miracast.closed")
        try:
            while True:
                data = self.sock.recv(65536)
                if not data:
                    break
                reader.feed(data)
                while (message := reader.next()) is not None:
                    self._dispatch(message)
        except rtsp.RtspError as exc:
            reason = t("miracast.broken", error=exc)
        except OSError:
            pass
        self._fail(reason)

    def _fail(self, reason: str) -> None:
        with self._cond:
            if not self._error:
                self._error = reason
            self._cond.notify_all()
        if not self._closed and self._on_failure is not None:
            self._on_failure(reason)

    def _dispatch(self, message: rtsp.Message) -> None:
        if not message.is_request:
            with self._cond:
                self._responses[message.cseq] = message
                self._cond.notify_all()
            return
        handler = {
            "OPTIONS": self._on_options,
            "GET_PARAMETER": self._on_get_parameter,
            "SET_PARAMETER": self._on_set_parameter,
            "SETUP": self._on_setup,
            "PLAY": self._on_play_request,
            "PAUSE": self._on_pause_request,
            "TEARDOWN": self._on_teardown_request,
        }.get(message.method)
        if handler is None:
            self._reply(message, 501)
            return
        handler(message)

    def _reply(self, message: rtsp.Message, status: int = 200,
               headers: dict[str, str] | None = None, body: str = "") -> None:
        with contextlib.suppress(OSError):
            self._send(rtsp.response(message.cseq, status, headers, body))

    def _session_header(self) -> dict[str, str]:
        return {"Session": f"{self.session_id};timeout={SESSION_TIMEOUT_S}"}

    def _on_options(self, message: rtsp.Message) -> None:
        self._reply(message, headers={"Public": PUBLIC})
        self._options_seen.set()

    def _on_get_parameter(self, message: rtsp.Message) -> None:
        # Leere Anfrage = Keep-alive des Empfängers; nach unseren Werten fragt keiner
        self._reply(message)

    def _on_set_parameter(self, message: rtsp.Message) -> None:
        self._reply(message)
        if "wfd_idr_request" in message.text():
            self.request_idr()

    def _on_setup(self, message: rtsp.Message) -> None:
        port = rtsp.client_port(message.headers.get("transport", ""))
        if port:
            self.client_port = port
        port = self.client_port or (self.selection.rtp_port if self.selection else 0)
        transport = (f"RTP/AVP/UDP;unicast;client_port={port};"
                     f"server_port={self.server_port}-{self.server_port + 1}")
        self._reply(message, headers={**self._session_header(), "Transport": transport})

    def _on_play_request(self, message: rtsp.Message) -> None:
        self._reply(message, headers={**self._session_header(), "Range": "npt=now-"})
        resumed = self._playing.is_set()
        self._playing.set()
        if resumed and self._on_play is not None:
            self._on_play()

    def _on_pause_request(self, message: rtsp.Message) -> None:
        self._reply(message, headers=self._session_header())
        if self._on_pause is not None:
            self._on_pause()

    def _on_teardown_request(self, message: rtsp.Message) -> None:
        self._reply(message, headers=self._session_header())
        self._teardown_seen.set()
        if not self._closed and self._on_teardown is not None:
            self._on_teardown()

    # -- Keep-alive ----------------------------------------------------------------
    def _keepalive_loop(self) -> None:
        while not self._closed and not self._error:
            time.sleep(self._keepalive_s)
            if self._closed or self._error:
                return
            try:
                self._request("GET_PARAMETER", headers={"Session": self.session_id})
            except wfd.WfdError as exc:
                # Die Verbindung selbst zeigt ein Ende verlässlicher als ein
                # ausgebliebenes Keep-alive; hier nur ins Journal
                print(f"[miracast] Keep-alive ohne Antwort: {exc}")
