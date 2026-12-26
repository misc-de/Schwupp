# Bildschirmspiegelung – Stand & Erkenntnisse

## ✅ Ergebnis: LG-Bildschirmspiegelung funktioniert (via Cast)

Der entscheidende Fund: **LG-webOS-TVs haben einen versteckten Google-Cast-Receiver
auf Port 8009** – sie kündigen ihn nur **nicht** per mDNS (`_googlecast`) an, deshalb
findet pychromecasts normale Discovery sie nie. Per **direkter Host-Verbindung**
(`get_chromecast_from_host`) geht Cast aber voll: Media, YouTube **und**
Bildschirmspiegelung via HLS.

| Empfänger | Spiegelung | Weg |
|---|---|---|
| **Chromecast / Google-TV** | ✅ | HLS-Engine (Default Media Receiver) |
| **LG webOS (OLED55G29LA)** | ✅ | versteckter Cast-Receiver (8009) + HLS-Engine |

Discovery probt bei LG-Geräten (gefunden via `_airplay`) den Port 8009 per
TLS-Handshake; bei Erfolg wird das Gerät als **Chromecast** angeboten.

### Was den Cast-HLS-Mirror zum Laufen brachte
Der LG-Cast-Receiver ist wählerischer als ein echter Chromecast. Nötig waren **alle**:
1. **CORS-Header** am HTTP-Server (`Access-Control-Allow-Origin: *`) – der Receiver
   lädt HLS-Segmente per XHR; ohne CORS → `idle_reason=ERROR`. ⭐ Der Hauptfehler.
2. **Master-Playlist** mit `CODECS`-Attribut (nicht nur die nackte Media-Playlist).
3. **H.264 Constrained-Baseline** + **stille AAC-Audiospur** (video-only wird verworfen).
4. **Segment-Vorlauf**: vor `play_media` warten, bis erste Segmente da sind (sonst IDLE).
5. **16:9-Rahmen mit `videoscale add-borders=true`** (Desktop ist 16:10 → sonst verzerrt).

Latenz: **~7 s** (HLS-Receiver-Puffer, kaum zu unterbieten). Für <1 s siehe „Nativ".

### Nativer Low-Latency-Mirror (Ausbaustufe, bestätigt machbar)
Der LG-Cast-Receiver unterstützt das **Cast-Streaming-Protokoll**:
- Mirroring-Receiver-Apps starten ✅ (`0F5096E8` „Chrome Mirroring`, `674A0243` „Screen Mirroring`)
- Namespace `urn:x-cast:com.google.cast.webrtc` vorhanden ✅
- **OFFER/ANSWER-Handshake erfolgreich** ✅ – Receiver liefert `udpPort`, akzeptiert
  H.264+Opus, meldet 3840×2160@60.

Es fehlt nur der **RTP-Sender** (Cast-RTP-Paketisierung + AES-128-CTR + RTCP, H.264
per UDP an den `udpPort`). Das ist openscreens `cast/streaming` in Python – ein
mehrtägiges Vorhaben, aber der Weg ist offen.

### ✅ GELÖST: Nativer Mirror läuft mit <1 s (nicht wahrnehmbar)
Der RTP-Sender ist gebaut und live bestätigt – die `native`-Engine ist jetzt **Default**
(`app/mirror/native.py`, PoC: `tools/native_mirror_v2.py`, Latenzmessung:
`tools/latency_probe.py`). Latenz „als Mensch nicht wahrnehmbar" (gespiegelte Stoppuhr
auf PC vs. TV praktisch synchron). Drei Bausteine, **jeder zwingend**:

1. **frame_id 0-basiert + erstes Frame = Keyframe.** Sonst wartet der Receiver ewig
   auf das nie existierende Frame 0 (Cast-NACK „frame 0 missing", ACK_frame=0xff =
   „nichts dekodiert", Abbruch nach ~10 s).
2. **RTCP-Sender-Report (PT=200)** mit Uhr, die an den letzten Frame gekoppelt **und um
   den TV-Uhr-Offset korrigiert** ist. Die LG-Uhr läuft ~0,8 s hinter der PC-Uhr → ohne
   Korrektur erscheinen Frames „aus der Zukunft" und werden 0,8 s zurückgehalten (= die
   gesamte Rest-Latenz). Offset wird laufend aus dem **XR-Paket** (PT=207, Receiver
   Reference Time) gemessen.
3. **Retransmission auf Cast-NACK** (PT=206, magic `CAST`): der Receiver fordert fehlende
   Pakete an; ein Paketpuffer der letzten ~90 Frames sendet sie erneut. Ohne Resend
   hungert der Decoder.

Datengetriebenes Erfolgssignal (ohne Hinschauen): **ACK_frame zählt mit der gesendeten
frame_id hoch (mod 256), loss bleibt 0.** Receiver-Feedback ist ein RTCP-**Compound**
(RR+XR+NACK) – beim Parsen alle Sub-Pakete durchlaufen. RTP+RTCP teilen sich **einen**
UDP-Port (rtcp-mux). `targetDelay` (150 ms) war übrigens *nicht* der Latenztreiber.

---

## Sackgassen (zur Doku, damit niemand sie erneut durchläuft)

Vor dem Cast-Fund wurden diese Wege erschöpfend getestet – **alle gescheitert**:

- **DLNA-Live** (7 Varianten: TS, fMP4, WebM, fake-size …): Der webOS-DLNA-Player
  (Chromium) braucht eine Datei mit komplettem Index; größenlose Live-Streams werden
  nach ~256 KB Probing verworfen („Datei kann nicht erkannt werden"). MP4-**Dateien**
  mit `faststart` laufen.
- **HLS im TV-Browser** (`com.webos.app.browser` + hls.js): Browser ignoriert die
  Ziel-URL (`target`), bleibt auf der Startseite; `close` → `403`.
- **AirPlay**: `/play`-Endpoint existiert (403 = nur Auth fehlt), aber Pairing scheitert
  – `/pair-pin-start` zeigt einen PIN, doch `/pair-setup-pin` → 403 und HAP `/pair-setup`
  → gekappt. Grund: `SupportsHKPairingAndAccessControl` (HomeKit-Zugriffskontrolle),
  keine TV-Option zum Lockern. AirPlay-*Mirror* bräuchte zudem FairPlay v3/v4 (Apples DRM).
- **Miracast/WFD**: Discovery + GO-Negotiation gelingen, aber die Wi-Fi-Direct-P2P-Gruppe
  ist unter NetworkManager nicht stabil (sofortiges `deinit`), dazu Single-Radio-Channel-
  Konflikt (STA 5 GHz Ch 52 vs. P2P Ch 149/157).


---

## Ton beim Spiegeln (seit 0.2.0)

Die native Engine sendet den Systemton als **zweiten RTP-Stream** (Opus, eigener
SSRC und eigener frame_id-Raum, PT=127, 48 kHz). Drei Punkte sind dabei wichtig:

1. **Der Receiver darf ablehnen.** Das ANSWER nennt in `sendIndexes`, welche der
   angebotenen Streams er tatsächlich will. Fehlt der Audio-Index, läuft die
   Spiegelung stumm weiter – kein Abbruch. Verschluckt ein Gerät ein OFFER mit
   Audio ganz, bietet der zweite Versuch nur noch Video an.
2. **NACKs müssen pro Stream zugeordnet werden.** Das Cast-Feedback trägt die
   `media_ssrc` in Byte 8–11; ohne Auswertung würden Audio-NACKs Video-Pakete
   erneut senden (und umgekehrt) und beide Decoder aushungern.
3. **Eigene Sender Reports je Stream.** Video und Audio haben getrennte
   RTP-Uhren (90 kHz bzw. 48 kHz); der Uhr-Offset zum Gerät wird gemeinsam aus
   den XR-Paketen gemessen und auf beide angewandt.

Die Tonquelle ist der Monitor der Standard-Ausgabe (`pulsesrc device=<sink>.monitor`,
funktioniert unter PulseAudio wie unter PipeWire). Die Audio-Pipeline läuft
bewusst getrennt von der Video-Pipeline: Fällt die Tonquelle aus (Gerätewechsel,
kein Monitor), stirbt nur sie – das Bild läuft weiter.

HLS und DLNA-TS führen den Ton als AAC-Spur mit; ohne verfügbare Tonquelle
bleibt dort die stille Spur, weil manche Receiver einen reinen Video-Stream
verwerfen.


---

## AirPlay-Fernseher, die nur Ton annehmen (Hisense 75A5FE, gemessen 09/2026)

Nicht jedes Gerät, das sich per AirPlay koppeln lässt, kann auch Video. Der
getestete Hisense koppelt sauber, spielt aber ausschließlich Audio:

| Schritt | Antwort |
|---|---|
| `POST /pair-verify` | 200 OK |
| `SETUP` / `RECORD` / `POST /feedback` | 200 OK |
| **`POST /play`** (Video) | **404 Not Found** |
| `POST /rate`, `PUT /setProperty` | 404 / 501 |
| Audio-Stream (RAOP, `stream_file`) | läuft, Ton kommt am TV an |

Die mDNS-Feature-Bits des Geräts melden `SupportsAirPlayVideoV2`,
`SupportsAirPlayScreen` und `SupportsAirPlayVideoPlayQueue` – **die Bits lügen**.
Verlässlich ist nur der Versuch.

Zwei Fallstricke bei der Fehlersuche:

* **Unauthentifiziert antwortet `/play` mit 403, nicht mit 404.** Das sieht nach
  „Endpunkt existiert, nur Auth fehlt" aus. Der Fernseher antwortet vor der
  Authentifizierung aber auf *jeden* Pfad mit 403; die ehrliche Antwort (404)
  kommt erst in der aufgebauten Sitzung.
* **Die Zugriffskontrolle ist eine eigene Hürde.** Steht am TV „Code bei jeder
  Verbindung", verlangt das Gerät zusätzlich zum gespeicherten Pairing pro
  Sitzung eine frische Freigabe und zeigt dabei einen neuen Code. Beim Umstellen
  dieser Einstellung verwirft der Fernseher bestehende Kopplungen – danach ist
  ein einmaliges Neu-Pairing nötig. Erkennbar daran, dass die zweite
  `pair-verify`-Antwort 6 statt 3 Byte lang ist (Fehler-TLV) und das folgende
  `SETUP` unbeantwortet bleibt.

### Was auf so einem Gerät nicht geht

Für dieses Modell wurden alle Alternativen durchprobiert – offen ist nur
Port 7000 (AirPlay) und 36669 (Hisense RemoteNOW):

- **AirPlay-Mirroring**: erfordert FairPlay (Apples DRM), wie schon beim LG.
- **Versteckter Cast-Receiver auf 8009**: Port geschlossen (der Trick, der bei
  LG funktioniert, greift hier nicht).
- **DLNA/UPnP**: keine SSDP-Antwort, kein AVTransport.
- **DIAL** (YouTube-App starten wie bei webOS): keine SSDP-Antwort.
- **Hisense RemoteNOW** (MQTT auf 36669): verlangt ein Client-Zertifikat, das
  nur in der Hersteller-App steckt – und böte ohnehin nur Fernbedienung.

Konsequenz im Code: `app/receivers/airplay.py` schickt Audiodateien direkt über
den RAOP-Weg (`stream_file`) und übersetzt eine 404/501-Absage beim Video in
eine Meldung, die den Grund nennt, statt in einen Zeitüberlauf zu laufen.


---

## ✅ GELÖST: AirPlay-Spiegelung auf Nicht-Apple-TVs (09/2026)

Derselbe Hisense, der oben kein Video über `play_url` annimmt, **spiegelt den
Bildschirm einwandfrei** – nur eben über das AirPlay-Mirroring-Protokoll, das
pyatv nicht spricht. Übernommen hat das [doubletake](https://github.com/omarroth/doubletake)
(Go, LGPL-3.0), das Schwupp als Hilfsprogramm aufrufen kann – wie `wf-recorder`
und `yt-dlp` auch. Engine: `app/mirror/doubletake.py`; inzwischen spricht
Schwupp das Protokoll auch selbst (siehe unten).

### Die Annahme, die uns aufgehalten hat

„AirPlay-Mirror braucht FairPlay (Apples DRM), also von Linux aus unmöglich" –
so stand es oben im Sackgassen-Kapitel, und für den LG stimmt es. Für dieses
Gerät nicht:

```
FairPlay SAP unsupported (receiver does not support FairPlay SAP:
FPSAP feature bit is not advertised) ; continuing with pair-verify DataStream setup
```

Der Fernseher kann FairPlay-SAP **gar nicht** und nimmt stattdessen den neueren
`pair-verify`-DataStream-Weg – ganz ohne DRM. Die Feature-Bits vor dem Versuch
zu deuten, führt also in die Irre; erst der Verbindungsaufbau zeigt die Wahrheit.

### Zwei Stellschrauben entscheiden über Erfolg

Beide erzeugen dasselbe schwer deutbare Fehlerbild – die Sitzung steht, das
Gerät meldet Erfolg, aber es kommt kein (bewegtes) Bild:

1. **H.264 statt HEVC.** Mit HEVC verlangt das Protokoll die größte Fläche, die
   der Empfänger meldet – hier 3840×2160. Der TV nahm den Strom an und zeigte
   ein **Standbild**. Mit `-video-codec h264` (1920×1080, ~4100 kbit/s) läuft es
   rund. Vorgabe in Schwupp ist deshalb `h264`, umstellbar über
   `mirror_airplay_codec`.
2. **Fester UDP-Portbereich für die Firewall.** Der Empfänger sondiert während
   des Verbindungsaufbaus per UDP einen Zeitsynchronisations-Port beim Sender.
   Verwirft eine Firewall das, kommt die Sitzung trotzdem zustande – **aber es
   erscheint nie ein Bild**. Schwupp gibt darum immer `-port-range 60000-60010`
   vor, sodass sich eine Regel angeben lässt:

   ```sh
   sudo ufw allow from <TV-IP> proto udp to any port 60000:60010 comment 'AirPlay Mirroring'
   ```

### Was die Oberfläche bei so einem Gerät anbietet

Nach den Messungen bleibt auf dem getesteten Hisense genau das übrig, was auch
funktioniert:

| Funktion | angeboten | Grund |
|---|---|---|
| Musikdatei | ja | Der Audio-Weg (RAOP) trägt |
| Mediendatei (Video) | nein | `POST /play` → 404 |
| Link casten | nein | Links sind Bewegtbild |
| Bildschirm spiegeln | ja | funktioniert samt Ton |
| Wiedergabe, Lautstärke | nein | Das Gerät quittiert die Befehle mit „ok" und ignoriert sie |

Die Wiedergabesteuerung ist deshalb kein Feature des AirPlay-Backends mehr.
Eine laufende Übertragung wird über den Zurück-Weg beendet, der die Verbindung
trennt.

### Kopplung (doubletake)

Beim ersten Mal zeigt der Fernseher einen Code, den Schwupp über denselben
Dialog abfragt wie das AirPlay-Pairing und dem Hilfsprogramm auf die
Standardeingabe reicht. Der Code gilt nur für einen Versuch – bei jedem neuen
Anlauf zeigt das Gerät einen neuen. Danach liegen die Zugangsdaten unter
`~/.config/schwupp/doubletake-credentials.json`.


---

## Eigene AirPlay-Spiegelung (11/2026)

doubletake bringt eine eigene Bildschirmaufnahme und eigene Encoder mit
(NVENC, VA-API, OpenH264, x264). Auf einem Telefon hieße das x264 in Software
bei 1080p – zu viel Last und Verzögerung –, dazu eine zweite Portal-Sitzung
neben der Einwilligung über die Schnelleinstellung. Schwupp spricht das
Protokoll deshalb selbst (`app/mirror/airplay_stream/`, Engine
`app/mirror/airplay.py`) und nimmt Bild und Encoder aus derselben Kette wie
beim Cast-Spiegeln, auf dem Telefon also den Hardware-Encoder. doubletake
bleibt als Weg „AirPlay (doubletake)“ wählbar, wo es installiert ist – für
Geräte, die FairPlay verlangen.

### Ablauf

1. `GET /info` im Klartext: Feature-Bits, Statusbits, Versionsstand.
   Meldet ein Gerät FairPlay-SAP (Bit 14, Apple TV/Mac), bricht die Engine
   mit einem Hinweis auf doubletake ab.
2. **Pair-Verify** mit der gespeicherten Kopplung, sonst Pair-Setup mit PIN.
   Fernseher anderer Hersteller koppeln mit `X-Apple-HKP: 3` – genau das tut
   auch pyatv beim Verbinden. Deren Kopplung (`airplay_creds`) gilt deshalb
   auch fürs Spiegeln: kein zweiter Code. Apple-Geräte wollen Typ 5 mit der
   Freigabe `com.apple.ScreenCapture` im M5; diese Kopplung liegt getrennt
   unter `airplay_mirror_creds`.
3. Danach läuft der Steuerkanal in HAP-Rahmen (ChaCha20-Poly1305, Schlüssel
   `Control-Salt`/`Control-Write-…`/`Control-Read-…`).
4. `SETUP` der Sitzung zuerst; antwortet der Empfänger mit 455 (oder 400/405/
   406/415/501), kommt die ältere Reihenfolge, in der der Ton-Stream die
   Sitzung anlegt. Der Ton-Stream (Typ 96, AAC-ELD oder ALAC) verlangt über den
   verschlüsselten Kanal einen eigenen 32-Byte-Schlüssel (`shk`); ohne Ton
   bleibt er ein Platzhalter ohne Pakete, den die Empfänger trotzdem erwarten.
5. Video-`SETUP` (Typ 110) → `dataPort`, TCP dorthin, `RECORD`.
6. Je Bild ein 128-Byte-Kopf (Länge, Typ, Schlüsselbild-Flag, Zeitstempel,
   Zeitachse) und die H.264-Daten als AVCC, mit ChaCha20-Poly1305
   verschlüsselt; der Kopf ist AAD, die Nonce zählt je Bild hoch. Der
   Schlüssel: HKDF-SHA512 über das Pair-Verify-Geheimnis,
   Salt `DataStream-Salt<streamConnectionID>`,
   Info `DataStream-Output-Encryption-Key`. SPS/PPS gehen als avcC
   unverschlüsselt voraus (Typ 1), bei jeder Änderung erneut.
7. Am Leben halten: `POST /feedback` alle 2 s, Heartbeat (Typ 2) jede Sekunde
   auf dem Datenkanal, Antworten auf die Zeitanfragen des Empfängers.

### Ton

- Der Monitor der Standard-Ausgabe (bzw. der TV-Ausgabe des Desktops) als
  S16LE, 44,1 kHz, Stereo.
- Format: Nennt der Empfänger AAC-ELD (`supportedFormats.screenStream`
  0x1000000, sonst Feature-Bit 21) und ist libfdk-aac da, je 480 Abtastwerte
  ein AAC-ELD-Rahmen wie vom iPhone (`ct` 8, Objekttyp 39, ohne SBR, roh,
  256 kbit/s; `airplay_stream/eld.py` über ctypes, GStreamers `fdkaacenc`
  kann kein ELD). Sonst je 352 Abtastwerte ein ALAC-Rahmen im
  unkomprimierten Modus (verbatim, 1416 Byte, `ct` 2) – kein Encoder nötig,
  ≈ 1,4 Mbit/s. LG-Fernseher (AirPlay 377.40) nehmen ALAC an, spielen es aber
  nicht ab; mit AAC-ELD haben sie Ton.
- RTP über UDP an den Datenport aus der Ton-Antwort (Typ 0x60, SSRC 0,
  Sequenz ab 1, RTP-Zeit ab einer Rahmenlänge). Verschlüsselt mit ChaCha20-Poly1305 und dem
  `shk`: Nonce ein Zähler (8 Byte, ans Paket angehängt), AAD die 8 Byte
  Zeitstempel+SSRC aus dem Kopf.
- Empfänger mit Feature-Bit 61 bekommen RFC 2198 (Typ 0x61). Ein
  unkomprimierter Rahmen ist dafür zu groß (10-Bit-Längenfeld, Datagramm
  ≤ 1472 Byte), das Paket trägt dann nur den aktuellen Rahmen.
- Sync-Pakete an den Steuerport (NTP 0xd4, PTP 0xd7), beim ersten mit
  gesetztem Erweiterungsbit, danach jede Sekunde: „RTP-Zeit − Puffer spielt
  zur Netzzeit T“ – NTP mit Epoche, PTP in Nanosekunden samt Zeitachse.
- Nachforderungen (0xd5) beantwortet der Sender mit dem Originalpaket hinter
  einem 4-Byte-Kopf (0xd6), aus den letzten 512 Paketen; ein abgelaufenes
  bekommt die 8-Byte-Absage.
- Gesendet wird erst ab dem ersten Bild, damit der Ton nicht vorausläuft.

### Uhr

- **NTP:** Der Empfänger fragt unseren Zeitport (fester Bereich
  60000–60010, siehe oben) ab; die Antworten tragen die Uhr seit dem
  Systemstart mit NTP-Epoche, die Bildzeitstempel dieselbe Uhr ohne Epoche
  plus Wiedergabepuffer (`mirror_target_delay_ms`).
- **PTP:** Empfänger mit Bit 41 und Version ≥ 354.54.6. Ein eigener PTP-Dienst
  ist nicht nötig: `X-Apple-RequestReceivedTimestamp` + `X-Apple-ProcessingTime`
  in den Antworten verankern die Uhr, `timingPeerInfo.ClockID` nennt die
  Zeitachse (Kopf-Bytes 40–47). Kommt keine Uhr, gibt es einen neuen Versuch
  mit NTP auf frischer Verbindung, wie ihn auch echte Sender machen.

### Geprüft

Schlüsselableitung, verschlüsseltes Bild, avcC, Kanalschlüssel und
Zeitstempel sind byte-genau gegen doubletake abgeglichen (Testvektoren in
`tests/test_airplay_stream.py`), ebenso ALAC-Rahmen, Ton-Pakete samt RFC 2198
und Sync-Pakete (`tests/test_airplay_audio.py`). Ganze Sitzungen laufen in den Tests gegen
einen Empfänger in Python, der jedes Bild entschlüsselt, und wurden gegen
doubletakes eigenen Test-Empfänger (Profil eines LG-Fernsehers: HKP 3, PTP
ohne Anker → NTP) geprüft, ebenso die Weiternutzung einer pyatv-Kopplung.

## Miracast (Wi-Fi Display, 12/2026)

Fire TV und viele Fernseher („Screen Mirroring“, „Screen Share“) spiegeln nur
über Miracast: kein Cast, kein AirPlay, kein DLNA-Spiegeln. Schwupp spricht
Wi-Fi Display 1.0 selbst (`app/mirror/miracast_stream/`, Engine
`app/mirror/miracast.py`, Receiver `app/receivers/miracast.py`).

### Wi-Fi Direct über NetworkManager

- Gesucht wird auf dem `wifi-p2p`-Gerät, das NetworkManager führt
  (`StartFind` mit 30 s, danach 30 s Pause, alle 2 s die Liste der
  Gegenstellen). Empfänger erkennt Schwupp am WFD-Element (Unterelement 0,
  Gerätetyp Primary Sink oder Dual Role); Telefone und Drucker fallen weg.
  Ein P2P-Gerät, das die Konfiguration auslässt (`unmanaged-devices`), bleibt
  unberührt – so lässt sich Wi-Fi Direct je Gerät freigeben.
- Eine Suche wechselt den Funkkanal. Sie ruht deshalb, solange Schwupp
  irgendetwas sendet (auch zu Cast und AirPlay) und solange eine Gruppe
  steht.
- Verbunden wird mit einer flüchtigen Verbindung des Nutzers
  (`AddAndActivateConnection2`, `persist=volatile`,
  `bind-activation=dbus-client`, `permissions=user:…`): keine Admin-PIN, und
  endet Schwupp unerwartet, löst NetworkManager die Gruppe selbst auf. Unser
  WFD-Element meldet „Source, Sitzung frei, Steuerport 7236“.
- Ist das Gerät Gruppenleiter, verteilt NetworkManager die Adressen
  (`ipv4.method=auto` wird dort zu `shared`).

### Ablauf

1. Schon vor dem Aufbau horcht Schwupp auf TCP 7236 (alle Adressen, weil die
   der Gruppe erst danach feststeht); angenommen wird nur eine Verbindung an
   die eigene Adresse in der Gruppe.
2. **M1** `OPTIONS` mit `Require: org.wfa.wfd1.0`, **M2** fragt der Empfänger
   zurück.
3. **M3** `GET_PARAMETER`: `wfd_video_formats`, `wfd_audio_codecs`,
   `wfd_client_rtp_ports`.
4. Auswahl: Constrained Baseline mit dem höchsten Level, dann das CEA-Format
   bis zur eingestellten Höhe und Bildrate, das der Empfänger nennt und das
   sein Level trägt (720p50/60 braucht 3.2, 1080p bis 30 Bilder 4,
   1080p50/60 4.2); ohne Treffer 640×480p60, das jeder können muss. Ton AAC
   mit 48 kHz Stereo, wenn er es nennt; LPCM nimmt Schwupp nicht. Die
   Bitrate bleibt unter der Obergrenze des Levels.
5. **M4** `SET_PARAMETER` mit genau einem Format, Ton, Präsentations-URL und
   RTP-Port; **M5** `wfd_trigger_method: SETUP`; **M6/M7** schickt der
   Empfänger `SETUP` und `PLAY`.
6. Danach `GET_PARAMETER` als Keep-alive alle 25 s (Sitzung `timeout=30`);
   `wfd_idr_request` erzwingt ein Schlüsselbild, `PAUSE`/`PLAY` halten den
   Strom an und setzen ihn mit Schlüsselbild fort. Am Ende bittet Schwupp mit
   `wfd_trigger_method: TEARDOWN` um das `TEARDOWN` und schließt nach
   spätestens 2 s.

### Strom

Drei Pipelines wie beim AirPlay-Spiegeln: Bild (Aufnahme → H.264 → appsink),
Ton (Monitor der TV-Ausgabe → AAC → appsink) und der Strom (zwei appsrc →
`mpegtsmux alignment=7` → RTP Typ 33 über UDP). Bild auf PID 0x1011, Ton auf
0x1100, wie die Spezifikation es vorgibt. Erst der Strom stempelt beim
Eingang, so laufen Bild und Ton im selben Takt, egal wie die Quellen stempeln.

### Geprüft

Die Tests spielen den Empfänger in Python (`tests/_miracast_sink.py`): der
ganze Ablauf M1–M7, Wünsche des Empfängers, Keep-alive, Abbrüche, und ein
echter Durchlauf durch GStreamer (Testbild und Testton → H.264/AAC → TS →
RTP), bei dem beide PIDs ankommen. NetworkManager spielt eine Attrappe; den
echten Systembus sperren die Tests, weil eine Suche den Funkkanal wechselte.
Gegen einen echten Fernseher ist der Weg noch nicht geprüft.
