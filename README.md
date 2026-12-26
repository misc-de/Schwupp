<p align="center">
  <img src="logo.png" alt="Schwupp" width="128">
</p>

<h1 align="center">Schwupp</h1>

<p align="center">
  Cast your screen, YouTube and media to Chromecast &amp; LG webOS TVs on Linux,
  with native screen mirroring.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/GTK4-libadwaita-green.svg" alt="GTK4 / libadwaita">
</p>

---
⚠️ **AI-assisted project**  

---
**Schwupp** is a self-contained casting app for Linux **desktops** and Linux **phones**
(Phosh, e.g. FuriPhone FLX1). It streams your screen, YouTube and local media to the TV
and supports **both Chromecast / Google TV *and* LG webOS** from a single adaptive
GTK4/libadwaita interface — without depending on external CLI tools like `catt`.

The interface follows your system language (English and German included; English is
the fallback for unsupported locales).

## Features per device

| Feature | Chromecast / Google TV | LG webOS (2024+) | AirPlay 2 (Hisense, Samsung …) |
|---|---|---|---|
| Automatic discovery | ✅ | ✅ | ✅ |
| Music files | ✅ | ✅ | ✅ |
| Video files | ✅ | ✅ | † |
| YouTube | ✅ (TV's own app) | ✅ (TV's own app) | † (as a video stream) |
| Web videos | ✅ | ✅ | † |
| Play / pause / stop, volume | ✅ | ✅ | — |
| Screen mirroring (native, < 1 s) | ✅ | ✅ | — |
| Screen mirroring (AirPlay) | — | — | ✅ |
| Screen mirroring (HLS) | ✅ | ✅ | † |
| Sound while mirroring | ✅ | ✅ | ✅ |

**†** depends on the individual TV. Many AirPlay sets take only audio and refuse
every video request — including YouTube and HLS mirroring, which both arrive as a
video URL. Schwupp finds this out on the first attempt and then stops offering what
that device won't do, so you are not left guessing. Playback controls are not offered
at all on AirPlay: these TVs acknowledge the commands and ignore them.

Most TVs are found and connected automatically. Newer LG webOS TVs (≈2024 and later)
work just like a Chromecast, including screen mirroring.

**AirPlay 2 TVs** (Hisense/VIDAA, Samsung Tizen, Sony, older non-Cast models …) pair
with the code shown on the TV the first time you connect; the pairing is stored, so
this happens only once. Screen mirroring uses the same pairing on these TVs; Apple
devices ask for a separate one — see [Screen mirroring](#screen-mirroring) below.

A TV that offers both Chromecast (or LG webOS) and AirPlay appears twice under its
name, once per protocol (“Chromecast · …” and “AirPlay · …”), so you can pick either.

Do not trust what these TVs advertise: the tested Hisense claims AirPlay video and
refuses every playback request — yet mirroring to it works, with sound. On such a
set, mirroring is how you get any moving picture there, YouTube included.

### Other TVs

**Samsung, Sony, Panasonic, Philips and many Hisense** TVs without AirPlay are also
detected via DLNA and can play your media, web videos and YouTube, with playback and
volume control. (Screen mirroring on these needs a Chromecast.)

### Miracast (Fire TV …)

**Fire TV sticks** and many TVs that offer “Screen Mirroring” or “Screen Share”
speak Miracast. Schwupp mirrors the screen to them with sound, directly over
Wi-Fi Direct: no router in between and no pairing code. They appear as
“Miracast · …”. Miracast devices only mirror; they take no files or links. On a
Fire TV, open *Enable Display Mirroring* in its display settings first: the stick
can be found only while that screen is open.

This needs NetworkManager with Wi-Fi Direct (a `wifi-p2p` device it manages; a
P2P device it leaves unmanaged stays untouched) and a firewall that lets the TV
reach TCP port 7236. The Flatpak cannot use Miracast yet: it has no access to
NetworkManager. A TV that is also found as Chromecast or AirPlay is listed that
way first, and that way is the better one. While Schwupp mirrors or plays
anything, it does not search over Wi-Fi Direct: a search switches the radio
channel and would tear gaps into the stream.

## Screen mirroring

Mirror your desktop to the TV. (Curious how it works? See
[docs/MIRRORING.md](docs/MIRRORING.md).)

On **AirPlay TVs** Schwupp speaks the AirPlay mirroring protocol itself, with
the same screen capture and hardware encoder as for Cast — on a phone that means
no software encoding — and the system sound as AAC-ELD, as an iPhone sends it
(with libfdk-aac; TVs such as LG take ALAC but stay silent with it), or else as
lossless ALAC. Apple TVs and Macs
require FairPlay and therefore need [doubletake](https://github.com/omarroth/doubletake)
(the Flatpak bundles it; pick “AirPlay (doubletake)” for that device in the settings).

The pairing made when connecting covers mirroring too, so the TV asks for its
code only once. The receiver probes a UDP timing port on your machine during
setup. If a firewall drops that, the session comes up but **no picture ever
appears** — so allow the range Schwupp uses:

```bash
sudo ufw allow from <TV-IP> proto udp to any port 60000:60010 comment 'AirPlay Mirroring'
```

Not every AirPlay TV accepts video at all: some only take audio. Schwupp says so
plainly instead of leaving you guessing — and on such a TV, mirroring is the way
to get a picture there, including for YouTube (there is no startable YouTube app
over AirPlay, unlike on LG webOS or Chromecast).

On **Miracast devices** Schwupp builds a Wi-Fi Direct group with the TV, which
then opens the control connection to it. Picture and sound go as H.264
(Constrained Baseline, which every Miracast receiver takes) and AAC in an MPEG
transport stream over RTP, as Wi-Fi Display prescribes; the resolution follows
the settings within what the TV announces.

## Architecture

```
app/
  discovery.py     unified discovery (Cast, webOS, AirPlay, DLNA, Miracast)
  receivers/       device backends behind one interface:
    base.py          Receiver interface + feature gating
    chromecast.py    pychromecast
    webos.py         pywebostv (control/YouTube) + DLNA (media)
    airplay.py       pyatv (AirPlay 2: PIN pairing + play_url)
    dlna.py          generic UPnP media renderers
    miracast.py      Wi-Fi Direct group + control connection of the TV
  dlna.py          minimal UPnP-AVTransport client
  server/          local HTTP server (files w/ Range, HLS, live stream)
  sources/         YouTube / web video (yt-dlp)
  mirror/          pluggable mirror engines (native, airplay, doubletake, hls, dlnats, miracast)
    airplay_stream/  AirPlay mirroring protocol: HAP pairing, RTSP, video stream
    miracast_stream/ Wi-Fi Display: WFD element, RTSP M1–M7, RTP, NetworkManager P2P
  service.py       D-Bus interface for shell quick settings (no window)
  speaker/         all sound of the device to Cast, Sonos, DLNA, AirPlay speakers
  paths.py         locates VERSION/lang (git checkout, prefix, Flatpak)
  updater.py       self-update (git pull or verified ZIP staging)
  ui/              GTK4/libadwaita interface (adaptive desktop/phone)
tests/             protocol, server and config tests — no TV required
```

The GUI only talks to the `Receiver` interface; which actions appear is driven by
`receiver.supports(...)`. Mirror engines share one base class that handles screen
capture selection, the worker thread and error reporting back into the window.

## Sound to speakers

Send **all sound of this device** to a speaker — music apps, videos, calls to the
browser, everything. The device's own speakers go quiet meanwhile; the sound
arrives 2–4 seconds later. Tap "Send sound here" on a device (or the speaker in
the shell's list, see below).

| Speaker | How the sound gets there |
|---|---|
| Chromecast, Nest and other Cast speakers, Cast groups | live MP3 stream (320 kbit/s) the speaker fetches |
| Sonos (room groups as one, e.g. "Kitchen +1") | the same stream under Sonos' radio scheme `x-rincon-mp3radio://` |
| DLNA/UPnP renderers | the same stream, announced as a broadcast |
| AirPlay speakers (`_raop._tcp`) | PipeWire's RAOP sink (`pipewire-zeroconf`) |

A virtual output becomes the default while the sound is sent; its name shows
where the sound goes ("Schwupp → Kitchen"), and the volume keys set its level.
Needs PipeWire (or PulseAudio) with `pactl`; AirPlay speakers need PipeWire's
RAOP module and Avahi. The Sonos and DLNA handling comes from the author's
[Emilia](https://github.com/misc-de/emilia).

## Shell integration

A shell can offer mirroring and sound without opening Schwupp — Phosh's cast
quick setting on the Plinius does this: tap a TV in the list to mirror, a speaker
to send the sound there, tap it again to stop.
Schwupp exports `de.cais.Schwupp.Cast1` at `/de/cais/Schwupp/Cast` on its
application bus name `de.cais.Schwupp`; when Schwupp is not running, D-Bus
starts it without a window (`schwupp --service`), and it quits by itself 30 s
after the last caller is done.

| Member | |
|---|---|
| `StartDiscovery()` / `StopDiscovery()` | search while a caller holds it (ends when the caller leaves the bus) |
| `Connect(s id)` / `Disconnect()` | mirror to a TV or send the sound to a speaker from `Devices`, stop |
| `ConnectDesktop(s id)` | a TV shows a desktop of its own instead of the screen (only with `DesktopAvailable`, see below) |
| `PlayFile(s id, s path)`, `PlayLink(s id, s url)` | a TV plays a video file of this computer, or a link: YouTube in the TV's YouTube app, other pages through yt-dlp |
| `ChooseFile(s id)`, `ChooseLink(s id)` | the same, but Schwupp asks itself: a file dialog, or a field for the link filled from the clipboard |
| `SubmitPin(s pin)` | the code an AirPlay TV shows the first time (`State` is `pin`) |
| `OpenSettings(s id)` | open Schwupp with that device's settings (resolution, bitrate, sound …) |
| `GetSettings(s id) → a{sv}` | the values of a TV (`""`: the defaults for all TVs) with the choices: `engines` `a(ssbs)`, `encoders` `as`, `resolutions` `ai`; per TV also `name`, `kind`, `custom` |
| `SetSetting(s id, s key, v value)` | change one value (`mirror_height`, `mirror_bitrate_kbps`, `mirror_fps`, `mirror_audio`, `mirror_encoder`, `mirror_saturation`, per TV also `mirror_engine`, `airplay_video`); checked, `InvalidArgs` otherwise |
| `ResetDevice(s id)` / `ForgetDevice(s id)` | back to the defaults / also drop it from `KnownDevices` |
| `Devices` `a(ssss)` | id, name, description, icon name — TVs that can mirror and speakers (`audio-speakers-symbolic`) |
| `KnownDevices` `a(ssss)` | TVs with own settings or mirrored before, also while they are not found |
| `ActiveDevice` `s`, `State` `s`, `Error` `s`, `Discovering` `b` | `State`: idle, connecting, pin, starting, streaming |
| `DesktopAvailable` `b`, `Source` `s` | whether `ConnectDesktop` works here; what the active device gets: `""`, `screen`, `desktop`, `video` or `link` |
| `Actions` `a{sas}` | per device what works: `mirror`, `youtube`, `video`, `desktop` (speakers: none) |

**Desktop on the TV.** Where the systemd user unit `plinius-desktop-cast.service`
exists (the Plinius phone, package plinius-desktop), `ConnectDesktop` starts it
first: it makes a virtual screen with a bar, and Schwupp writes that screen's
name into the consent stamp of the screen chooser (xdg-desktop-portal-wlr-plinius),
which then shares exactly that screen, never the phone's in its place. With a
Bluetooth mouse and keyboard the TV is a desktop of its own; when mirroring
ends, the unit stops and the windows go back to the phone.

The settings stay per device in Schwupp: the gear next to a device in the list
opens them without connecting first. A settings app of the desktop can show the
same values through `GetSettings`/`SetSetting` — on the Plinius they are on the
"Streaming" page of GNOME Settings. The config stays in Schwupp's process this way;
nothing else writes the file while the service holds it.

## Installation

### Flatpak (recommended)

Pre-built, **GPG-signed** bundle for **x86_64 and aarch64** — ideal for the
phone, no build tools needed:

```bash
flatpak remote-add --if-not-exists schwupp https://misc-de.github.io/Schwupp/de.cais.Schwupp.flatpakrepo
flatpak install schwupp de.cais.Schwupp
flatpak run de.cais.Schwupp
```

Update later with `flatpak update de.cais.Schwupp`. The signing key is already
embedded in the `.flatpakrepo` file — nothing needs to be imported separately.

The Flatpak brings everything along, including the X11 screen capture element
and `wf-recorder` for wlroots compositors without a screen-cast portal.

> Prefer to run it from a Git checkout, or compile it yourself? See
> [Building from source &amp; project layout](BUILDING.md).

### From a Git checkout

```bash
git clone https://github.com/misc-de/Schwupp.git
cd Schwupp
make venv     # Python environment (uses the system GTK4/GStreamer)
make run
```

The system libraries needed for this route are listed in
[BUILDING.md](BUILDING.md#voraussetzungen). To get an app icon and menu entry,
run `make install PREFIX=$HOME/.local` (no root needed).

## First use

Open **Schwupp** from your app menu. The computer and TV must be on the same network
and the TV must be on. The first time you connect to an LG TV, a pairing dialog appears
on the TV — confirm it with the remote (the key is then stored). On AirPlay TVs
(e.g. Hisense) the TV shows a code instead — type it into the dialog in Schwupp
(also stored, one-time).

On startup Schwupp checks that everything it needs is installed: if something required
is missing it tells you and stops; if only optional parts are missing it lists them and
lets you continue anyway.

## Updates

Installed as a Flatpak: `flatpak update de.cais.Schwupp` (the settings page says
so as well).

Running from a Git checkout: go to **Settings → App → "Check for updates"**.
Schwupp checks for a newer version and updates itself in place — your settings
are kept — and then offers to restart.

## Credits

Schwupp stands on the shoulders of these projects:

| Project | Used for | License |
|---|---|---|
| [pychromecast](https://github.com/home-assistant-libs/pychromecast) | Google Cast protocol | LGPL-2.1 |
| [casttube](https://github.com/ur1katz/casttube) | YouTube playback on Cast devices (bundled with pychromecast) | MIT |
| [pywebostv](https://github.com/supersaiyanmode/PyWebOSTV) | LG webOS SSAP control | MIT |
| [pyatv](https://github.com/postlund/pyatv) | AirPlay 2 pairing & playback (Hisense, Samsung …) | MIT |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | web video extraction (fallback) | Unlicense |
| [python-zeroconf](https://github.com/python-zeroconf/python-zeroconf) | mDNS service discovery | LGPL-2.1 |
| [cryptography](https://github.com/pyca/cryptography) | AES-128-CTR for the native mirror; X25519, Ed25519 and ChaCha20-Poly1305 for AirPlay mirroring | Apache-2.0 / BSD |
| [requests](https://github.com/psf/requests) | HTTP for the updater | Apache-2.0 |
| [PyGObject](https://pygobject.gnome.org/) · [GTK4](https://gtk.org/) · [libadwaita](https://gnome.pages.gitlab.gnome.org/libadwaita/) | the user interface | LGPL |
| [GStreamer](https://gstreamer.freedesktop.org/) | screen capture & H.264 encoding | LGPL |
| [PipeWire](https://pipewire.org/) · [xdg-desktop-portal](https://github.com/flatpak/xdg-desktop-portal) | Wayland screen capture (ScreenCast portal) | MIT / LGPL-2.1 |
| [x264](https://www.videolan.org/developers/x264.html) · [OpenH264](https://github.com/cisco/openh264) | H.264 encoders used through GStreamer / wf-recorder | GPL-2.0 / BSD-2-Clause |
| [libfdk-aac](https://github.com/mstorsjo/fdk-aac) | optional AAC-ELD encoder for the sound of AirPlay mirroring, loaded at run time | Fraunhofer FDK AAC licence |
| [doubletake](https://github.com/omarroth/doubletake) | optional AirPlay mirroring to FairPlay devices; its findings showed which way TVs without FairPlay accept | LGPL-3.0 |
| [wf-recorder](https://github.com/ammen99/wf-recorder) | Wayland capture where no screen-cast portal exists | MIT |
| [LAME](https://lame.sourceforge.io/) | MP3 encoding of the sound for speakers (through GStreamer) | LGPL-2.0 |
| [Emilia](https://github.com/misc-de/emilia) | how Sonos, DLNA and Cast speakers take a live stream (ported to Python by the same author) | GPL-3.0-or-later |

The native Cast-streaming wire format was derived from the public
[Chromium Open Screen Library](https://chromium.googlesource.com/openscreen/) /
`media/cast` sources (no code copied). The self-update flow is modeled on the author's
[DrivePulse](https://github.com/misc-de/DrivePulse) app.

`doubletake` and `wf-recorder` are invoked as separate programs — Schwupp does not
link against them — and the Flatpak ships them as standalone binaries alongside the
app. They keep their own licenses, as do all dependencies; the table above is
informational.

A word of thanks is due for the AirPlay work in particular: mirroring from Linux
was long considered impossible without FairPlay, Apple's DRM. That it works here
rests on years of reverse engineering by the
[UxPlay](https://github.com/antimof/UxPlay) and
[RPiPlay](https://github.com/fd-/rpiplay) projects, which `doubletake` builds on.
Schwupp's own implementation of the protocol (`app/mirror/airplay_stream/`)
follows those public findings; no code was copied.

## License

Released under the [MIT License](LICENSE) © 2026 misc-de.
