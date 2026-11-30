"""AAC-ELD-Encoder für den Spiegel-Ton, über libfdk-aac (ctypes).

Manche AirPlay-Fernseher (etwa LG und Roku mit AirPlay 377.40) spielen beim
Spiegeln nur AAC-ELD ab, so wie iPhones es schicken; ALAC nehmen sie an,
bleiben aber stumm. libfdk-aac ist die einzige verbreitete Bibliothek mit
AAC-ELD-Encoder; GStreamers ``fdkaacenc`` bietet ELD nicht an, darum wird sie
hier direkt angesprochen.

Einstellungen wie beim Spiegeln von Apple-Geräten: Objekttyp 39 (ER AAC ELD),
44,1 kHz Stereo, 480 Abtastwerte je Rahmen, ohne SBR, roher Bitstrom (ein
Access Unit je RTP-Paket), 256 kbit/s.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading

SAMPLE_RATE = 44100
CHANNELS = 2
FRAME_SAMPLES = 480
FRAME_BYTES = FRAME_SAMPLES * CHANNELS * 2         # S16LE
BITRATE = 256_000
AAC_ELD_CT = 8                                       # „ct“ im SETUP des Ton-Streams

# aacenc_lib.h
_AACENC_OK = 0
_AACENC_AOT = 0x0100
_AACENC_BITRATE = 0x0101
_AACENC_SAMPLERATE = 0x0103
_AACENC_SBR_MODE = 0x0104
_AACENC_GRANULE_LENGTH = 0x0105
_AACENC_CHANNELMODE = 0x0106
_AACENC_CHANNELORDER = 0x0107
_AACENC_TRANSMUX = 0x0300
_AOT_ER_AAC_ELD = 39
_MODE_2 = 2
_TT_MP4_RAW = 0
_IN_AUDIO_DATA = 0
_OUT_BITSTREAM_DATA = 3
_MAX_OUT = 2048

_LIBRARY_NAMES = ("libfdk-aac.so.2", "libfdk-aac.so.1", "libfdk-aac.so")


class _BufDesc(ctypes.Structure):
    _fields_ = [("numBufs", ctypes.c_int),
                ("bufs", ctypes.POINTER(ctypes.c_void_p)),
                ("bufferIdentifiers", ctypes.POINTER(ctypes.c_int)),
                ("bufSizes", ctypes.POINTER(ctypes.c_int)),
                ("bufElSizes", ctypes.POINTER(ctypes.c_int))]


class _InArgs(ctypes.Structure):
    _fields_ = [("numInSamples", ctypes.c_int), ("numAncBytes", ctypes.c_int)]


class _OutArgs(ctypes.Structure):
    # numOutBytes, numInSamples, numAncBytes, bitResState + Reserve
    _fields_ = [("numOutBytes", ctypes.c_int), ("rest", ctypes.c_int * 15)]


class _Info(ctypes.Structure):
    # maxOutBufBytes, maxAncBytes, inBufFillLevel, inputChannels, frameLength, nDelay,
    # nDelayCore, confBuf[64], confSize – dahinter Reserve für neuere Fassungen
    _fields_ = [("head", ctypes.c_uint * 7), ("confBuf", ctypes.c_ubyte * 64),
                ("confSize", ctypes.c_uint), ("rest", ctypes.c_ubyte * 1024)]


class EldError(RuntimeError):
    """libfdk-aac fehlt oder lehnt die Einstellungen ab."""


_lib = None
_lib_lock = threading.Lock()


def _library():
    global _lib
    with _lib_lock:
        if _lib is None:
            names = list(_LIBRARY_NAMES)
            found = ctypes.util.find_library("fdk-aac")
            if found:
                names.append(found)
            for name in names:
                try:
                    lib = ctypes.CDLL(name)
                except OSError:
                    continue
                lib.aacEncOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint,
                                           ctypes.c_uint]
                lib.aacEncoder_SetParam.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
                lib.aacEncInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Info)]
                lib.aacEncEncode.argtypes = [ctypes.c_void_p, ctypes.POINTER(_BufDesc),
                                             ctypes.POINTER(_BufDesc), ctypes.POINTER(_InArgs),
                                             ctypes.POINTER(_OutArgs)]
                lib.aacEncClose.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
                for fn in (lib.aacEncOpen, lib.aacEncoder_SetParam, lib.aacEncInfo,
                           lib.aacEncEncode, lib.aacEncClose):
                    fn.restype = ctypes.c_uint
                _lib = lib
                break
            else:
                _lib = False
        return _lib or None


class EldEncoder:
    """Ein Encoder je Ton-Stream: :meth:`encode` nimmt genau 480 Stereo-Werte."""

    def __init__(self) -> None:
        lib = _library()
        if lib is None:
            raise EldError("libfdk-aac nicht gefunden")
        self._lib = lib
        self._lock = threading.Lock()
        self._handle = ctypes.c_void_p()
        if lib.aacEncOpen(ctypes.byref(self._handle), 0, CHANNELS) != _AACENC_OK:
            raise EldError("aacEncOpen fehlgeschlagen")
        try:
            for param, value in ((_AACENC_AOT, _AOT_ER_AAC_ELD),
                                 (_AACENC_SAMPLERATE, SAMPLE_RATE),
                                 (_AACENC_CHANNELMODE, _MODE_2),
                                 (_AACENC_CHANNELORDER, 1),
                                 (_AACENC_BITRATE, BITRATE),
                                 (_AACENC_TRANSMUX, _TT_MP4_RAW),
                                 (_AACENC_SBR_MODE, 0),
                                 (_AACENC_GRANULE_LENGTH, FRAME_SAMPLES)):
                if lib.aacEncoder_SetParam(self._handle, param, value) != _AACENC_OK:
                    raise EldError(f"Einstellung {param:#x}={value} abgelehnt")
            # Leerer Aufruf übernimmt die Einstellungen
            if lib.aacEncEncode(self._handle, None, None, None, None) != _AACENC_OK:
                raise EldError("Encoder lässt sich nicht einrichten")
            info = _Info()
            if lib.aacEncInfo(self._handle, ctypes.byref(info)) != _AACENC_OK:
                raise EldError("aacEncInfo fehlgeschlagen")
            if info.head[4] != FRAME_SAMPLES:
                raise EldError(f"Rahmenlänge {info.head[4]} statt {FRAME_SAMPLES}")
            #: AudioSpecificConfig des Stroms (für Decoder; der Empfänger kennt sie aus ct=8)
            self.config = bytes(info.confBuf[:min(info.confSize, 64)])
        except EldError:
            self.close()
            raise
        self._in = ctypes.create_string_buffer(FRAME_BYTES)
        self._out = ctypes.create_string_buffer(_MAX_OUT)

    def encode(self, pcm: bytes) -> bytes:
        """S16LE-Stereo (480 Werte) → ein AAC-ELD-Access-Unit (kann leer sein).

        Nach :meth:`close` – die Tonaufnahme kann noch einen Puffer nachreichen –
        kommt nichts mehr heraus."""
        if len(pcm) != FRAME_BYTES:
            raise ValueError(f"AAC-ELD braucht {FRAME_BYTES} Byte PCM, nicht {len(pcm)}")
        with self._lock:
            if not self._handle:
                return b""
            return self._encode(pcm)

    def _encode(self, pcm: bytes) -> bytes:
        ctypes.memmove(self._in, pcm, FRAME_BYTES)
        in_ptr = (ctypes.c_void_p * 1)(ctypes.cast(self._in, ctypes.c_void_p))
        out_ptr = (ctypes.c_void_p * 1)(ctypes.cast(self._out, ctypes.c_void_p))
        in_desc = _BufDesc(1, in_ptr, (ctypes.c_int * 1)(_IN_AUDIO_DATA),
                           (ctypes.c_int * 1)(FRAME_BYTES), (ctypes.c_int * 1)(2))
        out_desc = _BufDesc(1, out_ptr, (ctypes.c_int * 1)(_OUT_BITSTREAM_DATA),
                            (ctypes.c_int * 1)(_MAX_OUT), (ctypes.c_int * 1)(1))
        in_args = _InArgs(FRAME_SAMPLES * CHANNELS, 0)
        out_args = _OutArgs()
        result = self._lib.aacEncEncode(self._handle, ctypes.byref(in_desc),
                                        ctypes.byref(out_desc), ctypes.byref(in_args),
                                        ctypes.byref(out_args))
        if result != _AACENC_OK:
            raise EldError(f"aacEncEncode: Fehler {result:#x}")
        size = out_args.numOutBytes
        if not 0 <= size <= _MAX_OUT:
            raise EldError(f"aacEncEncode: ungültige Länge {size}")
        return self._out.raw[:size]

    def close(self) -> None:
        with self._lock:
            if self._handle:
                self._lib.aacEncClose(ctypes.byref(self._handle))
                self._handle = ctypes.c_void_p()


def available() -> bool:
    """Lässt sich ein AAC-ELD-Encoder mit den Spiegel-Einstellungen öffnen?"""
    try:
        EldEncoder().close()
    except EldError:
        return False
    return True
