"""Miracast-Bildschirmspiegelung (Wi-Fi Display) – eigenes Protokoll.

Für Empfänger, die nur Miracast können: Fire TV, viele Fernseher („Screen
Mirroring“, „Screen Share“), Windows-PCs. Der Receiver baut die Wi-Fi-Direct-
Gruppe auf und wartet auf den Steuerkanal; hier wird ausgehandelt
(:mod:`.miracast_stream.session`) und gesendet.

Drei Pipelines, wie beim AirPlay-Spiegeln getrennt, damit eine stockende
Quelle die andere nicht aufhält:

* **Bild**: Aufnahme → Encoder (H.264 Constrained Baseline, das jeder
  Empfänger kann; auf dem Telefon der Hardware-Encoder) → appsink,
* **Ton**: Monitor der TV-Ausgabe → AAC (48 kHz, Stereo) → appsink,
* **Strom**: zwei appsrc → mpegtsmux (Bild auf PID 0x1011, Ton auf 0x1100,
  wie die Spezifikation es vorgibt) → RTP an den Empfänger.

Die Quellen stempeln ihre Bilder unterschiedlich (das Portal nach Laufzeit
seit dem Systemstart); erst der Strom stempelt alles beim Eingang, so laufen
Bild und Ton im selben Takt.
"""
from __future__ import annotations

import contextlib
import threading

from ..i18n import t
from .capture import (
    audio_source_desc,
    h264_encoder_desc,
    retime_portal_source,
    route_sound_to_tv,
    saturation_of,
)
from .engine import MirrorEngine, gst_element_exists, gst_init
from .miracast_stream import wfd
from .miracast_stream.rtp import RtpSender
from .miracast_stream.session import WfdSession

VIDEO_PID = 0x1011
AUDIO_PID = 0x1100
AUDIO_BITRATE = 128000
# Encoder für AAC, in dieser Reihenfolge
AAC_ENCODERS = ("fdkaacenc", "avenc_aac")
_H264_CAPS = "video/x-h264,stream-format=byte-stream,alignment=au"
_AAC_CAPS = "audio/mpeg,mpegversion=4,stream-format=adts,rate=48000,channels=2"


def aac_encoder() -> str | None:
    return next((name for name in AAC_ENCODERS if gst_element_exists(name)), None)


def mux_desc(audio: bool) -> str:
    """Strom-Pipeline: appsrc stempelt beim Eingang, mpegtsmux bündelt je sieben
    TS-Pakete (eine RTP-Nutzlast)."""
    live = "is-live=true do-timestamp=true format=time"
    desc = (f"mpegtsmux name=mux alignment=7 ! appsink name=ts emit-signals=true sync=false "
            f"appsrc name=vsrc {live} caps={_H264_CAPS} ! queue ! mux.sink_{VIDEO_PID} ")
    if audio:
        desc += (f"appsrc name=asrc {live} caps={_AAC_CAPS},framed=true ! queue "
                 f"! mux.sink_{AUDIO_PID}")
    return desc.strip()


class MiracastMirrorEngine(MirrorEngine):
    name = "miracast"
    display_name = "Miracast"

    def __init__(self, receiver, server, config, on_error=None,
                 on_started=None) -> None:  # noqa: ANN001
        super().__init__(receiver, server, config, on_error, on_started)
        self._Gst = None
        self._session: WfdSession | None = None
        self._rtp: RtpSender | None = None
        self._pipeline = None
        self._audio_pipeline = None
        self._mux = None
        self._sound_sink = None
        self._lock = threading.Lock()

    @staticmethod
    def check_available() -> tuple[bool, str]:
        from .capture import available_encoders, capture_available

        if not available_encoders():
            return False, t("miracast.no_encoder")
        for element in ("mpegtsmux", "appsrc", "appsink"):
            if not gst_element_exists(element):
                return False, t("miracast.missing_element", element=element)
        return capture_available()

    def start(self) -> None:
        if getattr(self.receiver, "kind", None) != "miracast":
            self.fail(t("miracast.only_miracast"))
            return
        super().start()

    # -- Ablauf ---------------------------------------------------------------
    def run(self, source_desc: str) -> None:
        sock = self.receiver.accept_sink()
        rtp = RtpSender(sock.getsockname()[0])
        self._rtp = rtp
        session = WfdSession(sock, rtp.port, on_idr=self._force_key_unit, on_pause=rtp.pause,
                             on_play=self._resume, on_teardown=self._on_teardown,
                             on_failure=self._on_session_failure)
        self._session = session
        height = self.cfg_int("mirror_height", 1080)
        fps = self.cfg_int("mirror_fps", 30)
        selection = session.negotiate(height, fps, self._want_audio())
        mode = selection.mode
        print(f"[miracast] {mode.width}×{mode.height} mit {mode.fps} Bildern/s, "
              f"Level {selection.level_name}, Ton {'AAC' if selection.audio else 'aus'}")
        if not self._running:
            return
        bitrate = min(self.cfg_int("mirror_bitrate_kbps", 6000), selection.max_kbps)
        self._launch(source_desc, selection, bitrate)
        host, port = session.start()
        rtp.set_destination(host, port)
        # Der Empfänger beginnt erst mit einem Schlüsselbild
        self._force_key_unit()

    def _want_audio(self) -> bool:
        return bool(self.cfg("mirror_audio")) and audio_source_desc() is not None \
            and aac_encoder() is not None

    # -- Pipelines -----------------------------------------------------------
    def _launch(self, source_desc: str, selection: wfd.Selection, bitrate: int) -> None:
        Gst = gst_init()
        self._Gst = Gst
        mux = Gst.parse_launch(mux_desc(selection.audio))
        mux.get_by_name("ts").connect("new-sample", self._on_ts)
        self._watch(mux, self._on_bus_error)
        self._mux = mux
        mux.set_state(Gst.State.PLAYING)

        mode = selection.mode
        encoder = h264_encoder_desc(bitrate, mode.fps, str(self.cfg("mirror_encoder") or "auto"),
                                    saturation_of(self.cfg), level=selection.level_name)
        desc = (
            f"{source_desc} ! videoconvert ! videoscale add-borders=true "
            f"! video/x-raw,width={mode.width},height={mode.height},pixel-aspect-ratio=1/1 "
            f"! {encoder} "
            f"! video/x-h264,profile=(string){{constrained-baseline,baseline}},"
            f"level=(string){selection.level_name} "
            f"! h264parse config-interval=-1 ! {_H264_CAPS} "
            f"! appsink name=sink emit-signals=true sync=false max-buffers=1 drop=true async=false"
        )
        self._pipeline = Gst.parse_launch(desc)
        retime_portal_source(self._pipeline, Gst)
        self._pipeline.get_by_name("sink").connect("new-sample", self._on_video)
        self._watch(self._pipeline, self._on_bus_error)
        self._pipeline.set_state(Gst.State.PLAYING)
        if selection.audio:
            self._launch_audio()

    def _launch_audio(self) -> None:
        Gst = self._Gst
        src = audio_source_desc()
        name = getattr(getattr(self.receiver, "info", None), "name", "") or "Miracast"
        device, self._sound_sink = route_sound_to_tv(name)
        if device and src.startswith("pulsesrc"):
            src = src.replace("pulsesrc ", f'pulsesrc device="{device}" ', 1)
        desc = (f"{src} ! audio/x-raw,rate=48000,channels=2 "
                f"! {aac_encoder()} bitrate={AUDIO_BITRATE} ! aacparse ! {_AAC_CAPS} "
                f"! appsink name=asink emit-signals=true sync=false max-buffers=32 drop=false")
        try:
            self._audio_pipeline = Gst.parse_launch(desc)
        except Exception as exc:  # noqa: BLE001
            print(f"[miracast] Systemton nicht verfügbar ({exc}) – Spiegelung bleibt stumm")
            return
        self._audio_pipeline.get_by_name("asink").connect("new-sample", self._on_audio)
        self._watch(self._audio_pipeline, self._on_audio_error)
        self._audio_pipeline.set_state(Gst.State.PLAYING)

    @staticmethod
    def _watch(pipeline, handler) -> None:  # noqa: ANN001
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", handler)

    def _on_bus_error(self, _bus, message) -> None:  # noqa: ANN001
        err, _dbg = message.parse_error()
        self.fail(t("miracast.gst_error", error=err))

    def _on_audio_error(self, _bus, message) -> None:  # noqa: ANN001
        err, _dbg = message.parse_error()
        print(f"[miracast] Systemton-Pipeline gestoppt: {err} – Bild läuft weiter")

    # -- Daten -----------------------------------------------------------------
    def _sample_bytes(self, sink):  # noqa: ANN001, ANN202
        sample = sink.emit("pull-sample")
        if sample is None or not self._running:
            return None, None
        buf = sample.get_buffer()
        ok, info = buf.map(self._Gst.MapFlags.READ)
        if not ok:
            return None, None
        try:
            return bytes(info.data), buf
        finally:
            buf.unmap(info)

    def _push(self, name: str, data: bytes, delta: bool) -> None:
        mux = self._mux
        src = mux.get_by_name(name) if mux is not None else None
        if src is None:
            return
        Gst = self._Gst
        out = Gst.Buffer.new_wrapped(data)      # ohne Zeitstempel: appsrc stempelt
        if delta:
            out.set_flags(Gst.BufferFlags.DELTA_UNIT)
        src.emit("push-buffer", out)

    def _on_video(self, sink):  # noqa: ANN001
        data, buf = self._sample_bytes(sink)
        if data is not None:
            self._push("vsrc", data, buf.has_flags(self._Gst.BufferFlags.DELTA_UNIT))
        return self._Gst.FlowReturn.OK

    def _on_audio(self, sink):  # noqa: ANN001
        data, _buf = self._sample_bytes(sink)
        if data is not None:
            self._push("asrc", data, False)
        return self._Gst.FlowReturn.OK

    def _on_ts(self, sink):  # noqa: ANN001
        data, _buf = self._sample_bytes(sink)
        rtp = self._rtp
        if data is not None and rtp is not None:
            rtp.send_ts(data)
        return self._Gst.FlowReturn.OK

    # -- Wünsche des Empfängers ---------------------------------------------------
    def _force_key_unit(self) -> None:
        pipeline, Gst = self._pipeline, self._Gst
        if pipeline is None or Gst is None:
            return
        import gi

        gi.require_version("GstVideo", "1.0")
        from gi.repository import GstVideo

        event = GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0)
        sink = pipeline.get_by_name("sink")
        if sink is not None:
            sink.send_event(event)

    def _resume(self) -> None:
        if self._rtp is not None:
            self._rtp.resume()
        self._force_key_unit()

    def _on_teardown(self) -> None:
        if self._running:
            self.fail(t("miracast.ended"))

    def _on_session_failure(self, message: str) -> None:
        if self._running:
            self.fail(message)

    def fail(self, message) -> None:  # noqa: ANN001
        print(f"[miracast] Abbruch: {message}")
        super().fail(message)

    # -- Ende ------------------------------------------------------------------
    def stop(self) -> None:
        self._running = False
        with self._lock:
            session, self._session = self._session, None
            pipelines = [self._pipeline, self._audio_pipeline, self._mux]
            self._pipeline = self._audio_pipeline = self._mux = None
            rtp, self._rtp = self._rtp, None
            sink, self._sound_sink = self._sound_sink, None
        if session is not None:
            session.close()
        for pipeline in pipelines:
            if pipeline is not None and self._Gst is not None:
                with contextlib.suppress(Exception):
                    pipeline.set_state(self._Gst.State.NULL)
        if rtp is not None:
            rtp.close()
        if sink is not None:
            with contextlib.suppress(Exception):
                sink.stop()
        self._stop_capture()
